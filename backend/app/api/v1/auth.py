import logging
import uuid

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.cookies import delete_auth_cookies, set_auth_cookies, verify_cookie_csrf_origin
from app.core.dependencies import get_current_user_or_none
from app.core.otp import (
    PasswordPolicyError,
    create_otp,
    hash_password,
    is_account_locked,
    password_needs_rehash,
    record_failed_login,
    reset_failed_login,
    validate_password_strength,
    verify_otp,
    verify_password,
)
from app.core.rate_limit import check_rate_limit, get_client_ip
from app.core.security import RequestContext, ensure_personal_organization, get_current_context
from app.core.test_state import TEST_JWT_SECRET, is_test_mode
from app.database.connection import get_db
from app.models.identity import User
from app.schemas.errors import ErrorCode, ErrorDetail, ErrorResponse
from app.services.email_service import EmailDeliveryError, send_otp_email

logger = logging.getLogger(__name__)
settings = get_settings()
router = APIRouter(prefix="/auth", tags=["auth"])


def _client_ip(request: Request) -> str:
    return get_client_ip(request)


# ─── Request/response models ────────────────────────────────────────────


class CheckEmailRequest(BaseModel):
    email: EmailStr


class CheckEmailResponse(BaseModel):
    exists: bool


class AuthRegister(BaseModel):
    email: EmailStr
    password: str
    full_name: str | None = None


class VerifySignupOTP(BaseModel):
    email: EmailStr
    otp: str = Field(..., min_length=4, max_length=8)
    password: str


class ResendOTPRequest(BaseModel):
    email: EmailStr
    purpose: str = "signup"


class AuthLogin(BaseModel):
    email: EmailStr
    password: str


class AuthRefresh(BaseModel):
    refresh_token: str | None = None


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str | None = None
    token_type: str = "bearer"
    expires_in: int = 3600


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    email: EmailStr
    otp: str = Field(..., min_length=4, max_length=8)
    new_password: str


OTP_ERROR_MESSAGES: dict[str, str] = {
    "not_found": "No verification code found for this email. Please request a new one.",
    "expired": "This code has expired. Please request a new one.",
    "too_many_attempts": "Too many incorrect attempts. Please request a new code.",
    "invalid": "Incorrect verification code.",
}


def _otp_error(reason: str | None) -> HTTPException:
    status_code = 429 if reason == "too_many_attempts" else 400
    return HTTPException(status_code=status_code, detail=OTP_ERROR_MESSAGES.get(reason or "invalid", "Invalid code"))


def _public_supabase_apikey() -> str:
    """Return the least-privilege anon/publishable key for public Supabase Auth calls.

    Never falls back to SUPABASE_SECRET_KEY (service role bypasses RLS) on
    public signup, login, or refresh endpoints.
    """
    anon = (settings.SUPABASE_ANON_KEY or settings.SUPABASE_PUBLISHABLE_KEY or "").strip()
    if anon:
        return anon
    if settings.is_production:
        raise HTTPException(
            status_code=503,
            detail="Authentication service is not configured.",
        )
    return ""


async def _supabase_request(
    method: str, url: str, *, timeout: float = 10.0, **kwargs
) -> httpx.Response:
    """Execute a Supabase Auth HTTP call behind the shared ``auth:supabase`` breaker.

    Trips only on 429, 5xx, or transport failures so normal client errors
    (wrong password 400/401, duplicate signup 409/422) never trip the circuit.
    """
    from app.core.circuit_breaker import get_circuit_breaker, is_trip_worthy_http_status
    from app.core.http_client import build_timeout, get_http_client

    breaker = get_circuit_breaker("auth:supabase")
    breaker.ensure_allowed()
    client = get_http_client()
    try:
        resp = await client.request(
            method, url, timeout=build_timeout(timeout, connect_seconds=5.0, pool_seconds=5.0), **kwargs
        )
    except httpx.HTTPError as exc:
        breaker.record_failure(exc)
        raise
    if is_trip_worthy_http_status(resp.status_code):
        breaker.record_failure(f"HTTP {resp.status_code} from Supabase Auth")
    else:
        breaker.record_success()
    return resp


async def _supabase_delete_user(auth_id: str) -> None:
    """Best-effort: delete a Supabase auth user by UUID. Silently ignores all errors."""
    try:
        await _supabase_request(
            "DELETE",
            f"{settings.SUPABASE_URL}/auth/v1/admin/users/{auth_id}",
            headers={
                "apikey": settings.SUPABASE_SECRET_KEY,
                "Authorization": f"Bearer {settings.SUPABASE_SECRET_KEY}",
            },
            timeout=10.0,
        )
    except Exception:
        pass


async def _supabase_confirm_email(auth_id: str) -> int | None:
    """Mark a Supabase auth user's email as confirmed via the admin API.

    Returns the HTTP status code, or None if the request could not be sent.
    Never logs the response body (it contains the full user record).
    """
    try:
        resp = await _supabase_request(
            "PUT",
            f"{settings.SUPABASE_URL}/auth/v1/admin/users/{auth_id}",
            json={"email_confirm": True},
            headers={
                "apikey": settings.SUPABASE_SECRET_KEY,
                "Authorization": f"Bearer {settings.SUPABASE_SECRET_KEY}",
            },
            timeout=10.0,
        )
    except Exception as exc:
        logger.warning(f"Supabase email confirm request failed: {type(exc).__name__}")
        return None
    if resp.status_code != 200:
        logger.warning(f"Supabase email confirm returned status={resp.status_code}")
    return resp.status_code


def _is_email_not_confirmed(resp: httpx.Response) -> bool:
    """True if a Supabase password-grant error means 'email not confirmed'."""
    try:
        body = resp.json()
    except Exception:
        return False
    if not isinstance(body, dict):
        return False
    if body.get("error_code") == "email_not_confirmed":
        return True
    text = " ".join(str(body.get(k) or "") for k in ("msg", "error_description", "message"))
    return "not confirmed" in text.lower()


async def _supabase_find_user_by_email(email: str) -> dict | None:
    """Look up a Supabase auth user by exact email via the admin API.

    Returns the admin user record (id, email_confirmed_at, ...) or None when
    not found or on any failure.
    """
    try:
        resp = await _supabase_request(
            "GET",
            f"{settings.SUPABASE_URL}/auth/v1/admin/users",
            params={"filter": email, "page": 1, "per_page": 50},
            headers={
                "apikey": settings.SUPABASE_SECRET_KEY,
                "Authorization": f"Bearer {settings.SUPABASE_SECRET_KEY}",
            },
            timeout=10.0,
        )
        if resp.status_code == 200:
            for u in (resp.json().get("users") or []):
                if (u.get("email") or "").lower() == email:
                    return u
    except Exception:
        pass
    return None


def _is_unconfirmed_orphan(user: dict) -> bool:
    """True only for a Supabase auth user that never confirmed its email.

    Orphan cleanup exists for an abandoned signup (local commit or OTP send
    failed, so no local row exists). A user whose email IS confirmed is a real
    account and must never be deleted by an unauthenticated register call.
    """
    return not user.get("email_confirmed_at") and not user.get("confirmed_at")


def _password_policy_error(exc: PasswordPolicyError) -> HTTPException:
    return HTTPException(
        status_code=400,
        detail=ErrorResponse.create(
            code=ErrorCode.PASSWORD_TOO_WEAK,
            message="Password does not meet security requirements",
            details=[
                ErrorDetail(field="password", code=ErrorCode.PASSWORD_TOO_WEAK, message=reason)
                for reason in exc.reasons
            ],
        ).dict(),
    )


def _issue_test_token(user: User) -> TokenResponse:
    import time as _time

    import jwt

    now = int(_time.time())
    expires_in = min(3600, settings.ACCESS_COOKIE_MAX_AGE_SECONDS)
    secret = settings.SUPABASE_JWT_SECRET or TEST_JWT_SECRET
    token = jwt.encode(
        {
            "sub": str(user.auth_id),
            "type": "access",
            "aud": "authenticated",
            "iat": now,
            "exp": now + expires_in,
        },
        secret,
        algorithm="HS256",
    )
    return TokenResponse(access_token=token, refresh_token="test_refresh", expires_in=expires_in)


# ─── Email existence check (drives the "Account not found" login UX) ───


@router.post("/check-email", response_model=CheckEmailResponse)
async def check_email(payload: CheckEmailRequest, request: Request, db: AsyncSession = Depends(get_db)):
    await check_rate_limit(f"check-email:{_client_ip(request)}", requests=30, window=60)
    email = payload.email.strip().lower()
    result = await db.execute(select(User).where(User.email == email))
    return CheckEmailResponse(exists=result.scalars().first() is not None)


# ─── Registration + signup OTP ──────────────────────────────────────────


@router.post("/register", status_code=status.HTTP_201_CREATED)
async def register(
    payload: AuthRegister,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    email = payload.email.strip().lower()
    await check_rate_limit(f"register:{_client_ip(request)}", requests=10, window=3600)

    try:
        validate_password_strength(payload.password, email=email)
    except PasswordPolicyError as exc:
        raise _password_policy_error(exc) from exc

    try:
        existing = await db.execute(select(User).where(User.email == email))
    except Exception as exc:
        logger.error(f"register: DB query failed: {type(exc).__name__}: {exc}")
        raise HTTPException(
            status_code=503,
            detail="Service temporarily unavailable. Please try again in a moment.",
        ) from exc
    if existing.scalars().first():
        raise HTTPException(
            status_code=409,
            detail="An account with this email already exists. Try signing in, or use Forgot Password.",
        )

    if is_test_mode():
        try:
            user = User(
                email=email,
                full_name=payload.full_name,
                auth_id=uuid.uuid4().hex,
                status="active",
                email_verified=False,
                password_hash=hash_password(payload.password),
            )
            db.add(user)
            await db.commit()
            await db.refresh(user)
            _auth_id = user.auth_id
            _user_id = user.id
        except Exception as exc:
            await db.rollback()
            raise HTTPException(status_code=409, detail="Email already registered") from exc
    else:
        # Before creating a new Supabase auth user, clean up any orphaned one
        # (a previous signup where local DB commit or OTP email failed, leaving
        # a Supabase auth record with no matching local row).
        orphan = await _supabase_find_user_by_email(email)
        if orphan and orphan.get("id") and _is_unconfirmed_orphan(orphan):
            await _supabase_delete_user(str(orphan["id"]))

        _anon_key = _public_supabase_apikey()
        try:
            from app.core.circuit_breaker import CircuitOpenError

            resp = await _supabase_request(
                "POST",
                f"{settings.SUPABASE_URL}/auth/v1/signup",
                json={"email": email, "password": payload.password},
                headers={"apikey": _anon_key},
            )
            resp.raise_for_status()
        except CircuitOpenError as e:
            raise HTTPException(
                status_code=503,
                detail="Authentication service temporarily unavailable. Please try again shortly.",
                headers={"Retry-After": str(max(1, int(e.retry_after_seconds)))},
            ) from e
        except httpx.HTTPStatusError as e:
            try:
                detail = e.response.json().get("msg") or e.response.json().get("error_description")
            except Exception:
                detail = None
            raise HTTPException(status_code=400, detail=detail or "Registration failed") from e
        except httpx.HTTPError as e:
            raise HTTPException(status_code=502, detail="Could not reach the auth service") from e

        try:
            data = resp.json()
        except Exception as exc:
            logger.error(f"register: Supabase signup response not JSON: {exc}, body={resp.text[:200]}")
            raise HTTPException(status_code=502, detail="Auth service returned unexpected response") from exc
        # Status only: when Supabase "Confirm email" is off, the signup
        # body includes a live access_token, so it must never be logged.
        logger.info("supabase_signup_response status=%s", resp.status_code)

        # Supabase GoTrue signup responses:
        # - New user: {user: {id: "...", identities: [...], ...}}
        # - Existing confirmed user: {user: {id: "...", identities: [], ...}} or {user: null}
        # - Existing unconfirmed: returns the user again (re-sends confirmation)
        try:
            user_obj = data if isinstance(data, dict) and "id" in data else (data.get("user") or {})
            auth_id = user_obj.get("id")
            identities = user_obj.get("identities")
        except Exception as exc:
            logger.error(f"register: Supabase response parse failed: {exc}, data={str(data)[:200]}")
            raise HTTPException(status_code=502, detail="Auth service returned unexpected response format") from exc

        if not auth_id:
            # Supabase still returned user:null despite orphan cleanup — the
            # account is genuinely confirmed and in active use.
            raise HTTPException(
                status_code=409,
                detail="An account with this email already exists. Try signing in, or use Forgot Password.",
            )

        if isinstance(identities, list) and len(identities) == 0:
            raise HTTPException(
                status_code=409,
                detail="An account with this email already exists. Try signing in, or use Forgot Password.",
            )

        try:
            user = User(
                email=email,
                full_name=payload.full_name,
                auth_id=auth_id,
                status="active",
                email_verified=False,
            )
            db.add(user)
            await db.commit()
            await db.refresh(user)
            # Capture before ensure_personal_organization commits and expires user.
            _auth_id = user.auth_id
            _user_id = user.id
        except Exception:
            await db.rollback()
            # Local insert failed — roll back Supabase too so no orphan is created.
            await _supabase_delete_user(auth_id)
            raise HTTPException(
                status_code=500,
                detail="Registration failed due to a server error. Please try again.",
            ) from None

    try:
        await ensure_personal_organization(db, user)
    except Exception as exc:
        logger.error(f"ensure_personal_organization failed: {type(exc).__name__}: {exc}")
        raise HTTPException(status_code=500, detail="Registration failed while setting up your account. Please try again.") from exc

    # If no email provider is configured (and not in test mode), skip OTP and auto-verify.
    # In test mode the OTP path is used so tests can monkeypatch OTP generation.
    if not settings.email_delivery_configured and not is_test_mode():
        try:
            user.email_verified = True
            await db.commit()
        except Exception as exc:
            logger.error(f"email_verified commit failed: {type(exc).__name__}: {exc}")
            raise HTTPException(status_code=500, detail="Registration failed while finalizing your account. Please try again.") from exc
        confirm_status = await _supabase_confirm_email(_auth_id)
        try:
            resp = await _supabase_request(
                "POST",
                f"{settings.SUPABASE_URL}/auth/v1/token?grant_type=password",
                json={"email": email, "password": payload.password},
                headers={"apikey": _anon_key},
            )
            # Status only - the body is a live access/refresh token pair.
            logger.info(f"register: Supabase token status={resp.status_code}")
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            # The account exists and is verified; only the automatic
            # sign-in failed. Report success and let the frontend send
            # the user to the login page, instead of a 401 that leaves
            # them stuck on the register form with an error.
            logger.warning(
                f"register: auto sign-in failed for user {_user_id} "
                f"(confirm_status={confirm_status}): {type(exc).__name__}"
            )
            return {
                "status": "created",
                "login_required": True,
                "message": "Account created. Please sign in.",
            }
        try:
            await db.refresh(user)
            await reset_failed_login(db, user)
        except Exception as exc:
            logger.warning(f"register: reset_failed_login non-fatal failure: {exc}")
        tokens = TokenResponse(
            access_token=data["access_token"],
            refresh_token=data.get("refresh_token"),
            expires_in=data.get("expires_in", 3600),
        )
        set_auth_cookies(
            response,
            tokens.access_token,
            tokens.refresh_token,
            expires_in=tokens.expires_in,
            request=request,
        )
        return tokens

    code = await create_otp(db, email, "signup")
    try:
        await send_otp_email(email, code, "signup")
    except EmailDeliveryError as exc:
        # OTP email send failed — roll back the local user row and the Supabase auth
        # user so the person can retry registration cleanly once email is working.
        try:
            await db.delete(user)
            await db.commit()
        except Exception:
            await db.rollback()
        if not is_test_mode():
            await _supabase_delete_user(user.auth_id)
        raise HTTPException(
            status_code=503,
            detail="Could not send verification email. Please try again later.",
        ) from exc

    return {"email": email, "message": "Verification code sent to your email."}


@router.post("/verify-signup-otp", response_model=TokenResponse)
async def verify_signup_otp(
    payload: VerifySignupOTP,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    email = payload.email.strip().lower()
    await check_rate_limit(f"verify-otp-ip:{_client_ip(request)}", requests=30, window=600)
    await check_rate_limit(f"verify-otp:{email}", requests=10, window=600)

    result = await verify_otp(db, email, "signup", payload.otp)
    if not result.ok:
        raise _otp_error(result.reason)

    user_result = await db.execute(select(User).where(User.email == email))
    user = user_result.scalars().first()
    if not user:
        raise HTTPException(status_code=404, detail="Account not found")

    user.email_verified = True
    await db.commit()
    await ensure_personal_organization(db, user)

    if is_test_mode():
        if not user.password_hash or not verify_password(payload.password, user.password_hash):
            raise HTTPException(status_code=401, detail="Verified, but automatic sign-in failed. Please log in manually.")
        if password_needs_rehash(user.password_hash):
            user.password_hash = hash_password(payload.password)
        await reset_failed_login(db, user)
        tokens = _issue_test_token(user)
        set_auth_cookies(
            response,
            tokens.access_token,
            tokens.refresh_token,
            expires_in=tokens.expires_in,
            request=request,
        )
        return tokens

    # Best-effort: keep Supabase's own confirmation state consistent too.
    # Our local email_verified flag (checked by /auth/login and
    # get_current_context) is what actually gates access either way.
    try:
        await _supabase_request(
            "PUT",
            f"{settings.SUPABASE_URL}/auth/v1/admin/users/{user.auth_id}",
            json={"email_confirm": True},
            headers={
                "apikey": settings.SUPABASE_SECRET_KEY,
                "Authorization": f"Bearer {settings.SUPABASE_SECRET_KEY}",
            },
        )
    except Exception as exc:
        logger.warning(f"Failed to mark Supabase email confirmed for user {user.id}: {exc}")

    try:
        resp = await _supabase_request(
            "POST",
            f"{settings.SUPABASE_URL}/auth/v1/token?grant_type=password",
            json={"email": email, "password": payload.password},
            headers={"apikey": _public_supabase_apikey()},
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        raise HTTPException(
            status_code=401,
            detail="Verified, but automatic sign-in failed. Please log in manually.",
        ) from exc

    await reset_failed_login(db, user)
    tokens = TokenResponse(
        access_token=data["access_token"],
        refresh_token=data.get("refresh_token"),
        expires_in=data.get("expires_in", 3600),
    )
    set_auth_cookies(
        response,
        tokens.access_token,
        tokens.refresh_token,
        expires_in=tokens.expires_in,
        request=request,
    )
    return tokens


@router.post("/resend-otp", status_code=status.HTTP_202_ACCEPTED)
async def resend_otp(payload: ResendOTPRequest, request: Request, db: AsyncSession = Depends(get_db)):
    email = payload.email.strip().lower()
    if payload.purpose not in {"signup", "password_reset"}:
        raise HTTPException(status_code=400, detail="Invalid purpose")

    await check_rate_limit(f"resend-otp-ip:{_client_ip(request)}", requests=10, window=3600)
    await check_rate_limit(f"resend-otp:{email}", requests=3, window=3600)

    result = await db.execute(select(User).where(User.email == email))
    user = result.scalars().first()
    # Same response regardless of whether the account exists or is already
    # verified, so this endpoint can't be used to probe account existence.
    if user and (payload.purpose == "password_reset" or not user.email_verified):
        code = await create_otp(db, email, payload.purpose)
        try:
            from app.services.email_service import enqueue_otp_email

            await enqueue_otp_email(email, code, payload.purpose)
        except EmailDeliveryError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    return {"message": "If a verification code can be sent to that address, it's on its way."}


# ─── Login ───────────────────────────────────────────────────────────────


@router.post("/login", response_model=TokenResponse)
async def login(
    payload: AuthLogin,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    email = payload.email.strip().lower()
    await check_rate_limit(f"login:{_client_ip(request)}", requests=20, window=60)
    await check_rate_limit(f"login-email:{email}", requests=15, window=300)

    try:
        result = await db.execute(select(User).where(User.email == email))
    except Exception as exc:
        logger.error(f"login: DB query failed: {type(exc).__name__}: {exc}")
        raise HTTPException(
            status_code=503,
            detail="Service temporarily unavailable. Please try again in a moment.",
        ) from exc
    user = result.scalars().first()
    if not user:
        raise HTTPException(status_code=404, detail="Account not found. Please register your account first.")

    if is_account_locked(user):
        raise HTTPException(
            status_code=429,
            detail=ErrorResponse.create(
                code=ErrorCode.ACCOUNT_LOCKED,
                message="Account locked due to too many failed attempts. Try again in a few minutes, or reset your password.",
            ).dict(),
        )

    if not user.email_verified:
        raise HTTPException(
            status_code=403,
            detail="Please verify your email before signing in. Check your inbox for the verification code, or request a new one.",
        )

    invalid_credentials = HTTPException(
        status_code=401,
        detail=ErrorResponse.create(code=ErrorCode.INVALID_CREDENTIALS, message="Incorrect password.").dict(),
    )

    if is_test_mode():
        if not user.password_hash or not verify_password(payload.password, user.password_hash):
            await record_failed_login(db, user)
            raise invalid_credentials
        if password_needs_rehash(user.password_hash):
            user.password_hash = hash_password(payload.password)
        await reset_failed_login(db, user)
        tokens = _issue_test_token(user)
        set_auth_cookies(
            response,
            tokens.access_token,
            tokens.refresh_token,
            expires_in=tokens.expires_in,
            request=request,
        )
        return tokens

    async def _password_grant() -> httpx.Response:
        return await _supabase_request(
            "POST",
            f"{settings.SUPABASE_URL}/auth/v1/token?grant_type=password",
            json={"email": email, "password": payload.password},
            headers={"apikey": _public_supabase_apikey()},
        )

    try:
        from app.core.circuit_breaker import CircuitOpenError

        resp = await _password_grant()
        if (
            resp.status_code >= 400
            and user.email_verified
            and user.auth_id
            and _is_email_not_confirmed(resp)
        ):
            # Our DB says the email is verified (signup OTP, or auto-verify
            # when SendGrid is off) but Supabase's own confirmed flag was
            # never set - e.g. the admin confirm call failed at signup.
            # Heal it and retry once, instead of reporting a correct
            # password as "Incorrect password" and counting it toward
            # the lockout.
            if await _supabase_confirm_email(str(user.auth_id)) == 200:
                resp = await _password_grant()
        resp.raise_for_status()
        data = resp.json()
    except CircuitOpenError as exc:
        raise HTTPException(
            status_code=503,
            detail="Authentication service temporarily unavailable. Please try again shortly.",
            headers={"Retry-After": str(max(1, int(exc.retry_after_seconds)))},
        ) from exc
    except httpx.HTTPStatusError as exc:
        await record_failed_login(db, user)
        raise invalid_credentials from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Could not reach the auth service. Please try again.") from exc

    await reset_failed_login(db, user)
    tokens = TokenResponse(
        access_token=data["access_token"],
        refresh_token=data.get("refresh_token"),
        expires_in=data.get("expires_in", 3600),
    )
    set_auth_cookies(
        response,
        tokens.access_token,
        tokens.refresh_token,
        expires_in=tokens.expires_in,
        request=request,
    )
    return tokens


@router.post("/refresh", response_model=TokenResponse)
async def refresh(
    request: Request,
    response: Response,
    payload: AuthRefresh | None = None,
    db: AsyncSession = Depends(get_db),
):
    await check_rate_limit(f"refresh:{_client_ip(request)}", requests=30, window=60)
    refresh_token = payload.refresh_token if payload and payload.refresh_token else None
    if not refresh_token:
        refresh_token = request.cookies.get(settings.REFRESH_TOKEN_COOKIE_NAME)
        if refresh_token:
            verify_cookie_csrf_origin(request, settings=settings)
    if not refresh_token:
        raise HTTPException(status_code=401, detail="Missing refresh token")
    if is_test_mode():
        result = await db.execute(select(User))
        user = result.scalars().first()
        import time as _time
        import uuid as _uuid

        import jwt

        now = int(_time.time())
        expires_in = min(3600, settings.ACCESS_COOKIE_MAX_AGE_SECONDS)
        secret = settings.SUPABASE_JWT_SECRET or TEST_JWT_SECRET
        token = jwt.encode(
            {
                "sub": str(user.auth_id) if user and hasattr(user, "auth_id") else "test",
                "type": "access",
                "aud": "authenticated",
                "iat": now,
                "exp": now + expires_in,
                "jti": str(_uuid.uuid4()),
            },
            secret,
            algorithm="HS256",
        )
        tokens = TokenResponse(access_token=token, refresh_token="test_refresh_new", expires_in=expires_in)
        set_auth_cookies(
            response,
            tokens.access_token,
            tokens.refresh_token,
            expires_in=tokens.expires_in,
            request=request,
        )
        return tokens

    try:
        from app.core.circuit_breaker import CircuitOpenError

        resp = await _supabase_request(
            "POST",
            f"{settings.SUPABASE_URL}/auth/v1/token?grant_type=refresh_token",
            json={"refresh_token": refresh_token},
            headers={"apikey": _public_supabase_apikey()},
        )
        resp.raise_for_status()
        data = resp.json()
        tokens = TokenResponse(
            access_token=data["access_token"],
            refresh_token=data.get("refresh_token"),
            expires_in=data.get("expires_in", 3600),
        )
        set_auth_cookies(
            response,
            tokens.access_token,
            tokens.refresh_token,
            expires_in=tokens.expires_in,
            request=request,
        )
        return tokens
    except CircuitOpenError as exc:
        raise HTTPException(
            status_code=503,
            detail="Authentication service temporarily unavailable. Please try again shortly.",
            headers={"Retry-After": str(max(1, int(exc.retry_after_seconds)))},
        ) from exc
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Invalid refresh token") from exc


# ─── Forgot / reset password ─────────────────────────────────────────────


@router.post("/forgot-password", status_code=status.HTTP_202_ACCEPTED)
async def forgot_password(payload: ForgotPasswordRequest, request: Request, db: AsyncSession = Depends(get_db)):
    email = payload.email.strip().lower()
    await check_rate_limit(f"forgot-password-ip:{_client_ip(request)}", requests=10, window=3600)
    await check_rate_limit(f"forgot-password:{email}", requests=3, window=3600)

    result = await db.execute(select(User).where(User.email == email))
    user = result.scalars().first()
    if user:
        code = await create_otp(db, email, "password_reset")
        try:
            from app.services.email_service import enqueue_otp_email

            await enqueue_otp_email(email, code, "password_reset")
        except EmailDeliveryError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    # Generic response regardless of whether the email is registered, so
    # this endpoint can't be used to enumerate accounts.
    return {"message": "If that email is registered, we've sent a password reset code."}


@router.post("/reset-password")
async def reset_password(
    payload: ResetPasswordRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    email = payload.email.strip().lower()
    await check_rate_limit(f"reset-password-ip:{_client_ip(request)}", requests=20, window=600)
    await check_rate_limit(f"reset-password:{email}", requests=10, window=600)

    try:
        validate_password_strength(payload.new_password, email=email)
    except PasswordPolicyError as exc:
        raise _password_policy_error(exc) from exc

    result = await verify_otp(db, email, "password_reset", payload.otp)
    if not result.ok:
        raise _otp_error(result.reason)

    user_result = await db.execute(select(User).where(User.email == email))
    user = user_result.scalars().first()
    if not user:
        raise HTTPException(status_code=404, detail="Account not found")

    if is_test_mode():
        user.password_hash = hash_password(payload.new_password)
    else:
        try:
            from app.core.circuit_breaker import CircuitOpenError

            resp = await _supabase_request(
                "PUT",
                f"{settings.SUPABASE_URL}/auth/v1/admin/users/{user.auth_id}",
                json={"password": payload.new_password},
                headers={
                    "apikey": settings.SUPABASE_SECRET_KEY,
                    "Authorization": f"Bearer {settings.SUPABASE_SECRET_KEY}",
                },
            )
            resp.raise_for_status()
        except CircuitOpenError as exc:
            raise HTTPException(
                status_code=503,
                detail="Authentication service temporarily unavailable. Please try again shortly.",
                headers={"Retry-After": str(max(1, int(exc.retry_after_seconds)))},
            ) from exc
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail="Could not reset password. Please try again.") from exc

    user.failed_login_attempts = 0
    user.locked_until = None
    await db.commit()
    import time

    from app.core.security import invalidate_auth_context_cache_distributed
    from app.database.redis_client import get_redis_client

    if user.auth_id:
        ttl = max(3600, settings.ACCESS_COOKIE_MAX_AGE_SECONDS)
        try:
            redis = await get_redis_client()
            await redis.setex(f"auth:revoked_after:{user.auth_id}", ttl, str(int(time.time())))
        except Exception as exc:
            logger.warning(f"reset_password_revocation_write_failed user_id={user.id}: {exc}")
        await invalidate_auth_context_cache_distributed(str(user.auth_id))
    delete_auth_cookies(response, request=request)
    return {"message": "Password updated. You can now sign in with your new password."}


# ─── Session ──────────────────────────────────────────────────────────────

@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request, current_user: User | None = Depends(get_current_user_or_none)):
    if not current_user:
        raise HTTPException(status_code=401, detail="Unauthorized")
    import time

    from app.core.security import invalidate_auth_context_cache_distributed
    from app.database.redis_client import get_redis_client

    # Record revocation watermark in Redis so every replica rejects JWTs issued
    # before logout (and broadcast local auth-context cache invalidation).
    ttl = max(3600, settings.ACCESS_COOKIE_MAX_AGE_SECONDS)
    try:
        redis = await get_redis_client()
        revoked_ts = int(time.time())
        await redis.setex(f"auth:revoked_after:{current_user.auth_id}", ttl, str(revoked_ts))
    except Exception as exc:
        logger.warning(f"logout_revocation_write_failed user_id={current_user.id}: {exc}")
    await invalidate_auth_context_cache_distributed(str(current_user.auth_id))
    resp = Response(status_code=status.HTTP_204_NO_CONTENT)
    delete_auth_cookies(resp, request=request)
    return resp


@router.get("/me")
async def me(current_user: User | None = Depends(get_current_user_or_none)):
    if not current_user:
        raise HTTPException(status_code=401, detail="Unauthorized")
    return {
        "id": str(current_user.id),
        "email": current_user.email,
        "full_name": current_user.full_name,
        "status": current_user.status,
        "email_verified": current_user.email_verified,
    }


_UPSTOX_STATE_TTL_SECONDS = 600


def _upstox_state_sig(key: bytes, payload: str) -> str:
    import hashlib
    import hmac

    # Domain-separated from WebSocket tickets, which share the key.
    return hmac.new(key, f"upstox-oauth|{payload}".encode(), hashlib.sha256).hexdigest()


def sign_upstox_state(user_id: str) -> str:
    import secrets
    import time

    from app.api.v1.websocket_url import _ticket_secret

    key = _ticket_secret()
    if key is None:
        raise RuntimeError("OAuth state signing is not configured on this server.")
    payload = f"{user_id}.{int(time.time()) + _UPSTOX_STATE_TTL_SECONDS}.{secrets.token_hex(8)}"
    return f"{payload}.{_upstox_state_sig(key, payload)}"


def verify_upstox_state(state: str) -> str | None:
    import hmac
    import time

    from app.api.v1.websocket_url import _ticket_secret

    parts = state.split(".")
    if len(parts) != 4:
        return None
    user_id, exp_str, _nonce, sig = parts
    key = _ticket_secret()
    if key is None or not exp_str.isdigit() or time.time() > int(exp_str):
        return None
    if not hmac.compare_digest(sig, _upstox_state_sig(key, ".".join(parts[:3]))):
        return None
    return user_id


async def _is_org_admin(user: User) -> bool:
    from sqlalchemy import select

    from app.database.connection import async_session_factory
    from app.models.identity import OrgMember

    try:
        async with async_session_factory() as db:
            res = await db.execute(
                select(OrgMember.id).where(
                    OrgMember.user_id == user.id,
                    OrgMember.role.in_(("OWNER", "ADMIN")),
                    OrgMember.status == "active",
                )
            )
            return res.first() is not None
    except Exception:
        return False


# The router already has prefix="/auth"; the old "/auth/upstox/login-url" path
# was served at /api/v1/auth/auth/upstox/login-url. That legacy path is kept
# (hidden from the schema) so anything already pointing at it still works.
@router.get("/upstox/login-url")
@router.get("/auth/upstox/login-url", include_in_schema=False)
async def upstox_login_url(ctx: RequestContext = Depends(get_current_context)):
    # The Upstox session is one server-wide connection shared across all users,
    # so only a platform administrator may start (and therefore replace) it.
    from app.core.rbac import Permission, enforce_permission

    enforce_permission(ctx, Permission.PLATFORM_BROKER_MANAGE)
    try:
        from app.services.upstox_service import UpstoxService
        url = UpstoxService.get_login_url(state=sign_upstox_state(str(ctx.user_id)))
        return {"login_url": url}
    except (ValueError, RuntimeError) as e:
        return {"login_url": None, "error": str(e)}


# The router already has prefix="/auth"; the old "/auth/upstox/status" path
# was served at /api/v1/auth/auth/upstox/status. That legacy path is kept
# (hidden from the schema) so anything already pointing at it still works.
@router.get("/upstox/status")
@router.get("/auth/upstox/status", include_in_schema=False)
async def upstox_auth_status(current_user: User | None = Depends(get_current_user_or_none)):
    # Requires a signed-in user. The connected Upstox account belongs to the
    # operator, so its profile is only shown to organization admins.
    if not current_user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")
    from app.core.security import resolve_platform_role
    from app.services.upstox_service import UpstoxService

    is_platform_admin = resolve_platform_role(current_user) == "SUPERADMIN"
    status_info = await UpstoxService.get_shared_status()
    return {
        "authenticated": bool(status_info.get("authenticated")),
        "profile": status_info.get("profile") if is_platform_admin else None,
        "connection_status": status_info.get("connection_status", "disconnected"),
    }


# The router already has prefix="/auth"; the old "/auth/upstox/callback" path
# was served at /api/v1/auth/auth/upstox/callback. That legacy path is kept
# (hidden from the schema) so anything already pointing at it still works.
@router.get("/upstox/callback")
@router.get("/auth/upstox/callback", include_in_schema=False)
async def upstox_callback(
    code: str | None = None, error: str | None = None, state: str | None = None
):
    if error or not code:
        raise HTTPException(status_code=400, detail=error or "No authorization code received")
    # Without a signed state anyone could hand the server their own code and
    # replace its broker session (OAuth login CSRF).
    if not state or verify_upstox_state(state) is None:
        raise HTTPException(status_code=400, detail="Invalid or expired OAuth state")
    # Atomically consume the OAuth state nonce in Redis so it cannot be replayed
    # across any replica during its 600s TTL window.
    try:
        from app.database.redis_client import get_redis_client

        redis = await get_redis_client()
        nonce = state.split(".")[2]
        marked = await redis.set(
            f"oauth:state:used:{nonce}", "1", ex=_UPSTOX_STATE_TTL_SECONDS, nx=True
        )
        if marked is False:
            raise HTTPException(status_code=400, detail="OAuth state has already been used")
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning(f"upstox_state_nonce_check_failed: {exc}")
    try:
        from app.services.upstox_service import UpstoxService
        result = await UpstoxService.exchange_code_for_token(code)
        return {"success": True, "profile": result.get("user_profile")}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
