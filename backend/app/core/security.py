from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import APIKeyHeader, OAuth2PasswordBearer
from jose import JWTError, jwt
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.cookies import verify_cookie_csrf_origin
from app.core.http_client import build_timeout, get_http_client
from app.core.logging import user_id_var
from app.database.connection import get_db
from app.models.identity import ApiKey, Organization, OrgMember, User

logger = logging.getLogger(__name__)
settings = get_settings()

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="api/v1/auth/login", auto_error=False)
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


async def ensure_personal_organization(db: AsyncSession, user: User) -> OrgMember:
    """Give a user a personal Organization + membership if they have none.

    Most endpoints (alerts history, billing, etc.) are organization-scoped
    and 403/empty without one. A user created outside the onboarding flow -
    a direct /auth/register call, or JIT provisioning from a bare Supabase
    JWT - would otherwise never get one and be permanently locked out of
    those endpoints.
    """
    existing = await db.execute(select(OrgMember).where(OrgMember.user_id == user.id))
    membership = existing.scalars().first()
    if membership:
        # Heals accounts that got a membership row created with the
        # lowercase "owner" bug below before it was fixed - role_hierarchy
        # only recognizes uppercase role names, so those accounts would
        # otherwise stay 403'd forever even after this fix ships.
        if membership.role != membership.role.upper():
            membership.role = membership.role.upper()
            await db.commit()
        return membership
    org = Organization(
        name=user.full_name or user.email.split("@")[0],
        slug=f"user-{user.id.hex}",
        status="active",
    )
    db.add(org)
    await db.flush()
    # role_hierarchy in dependencies.py's require_role() looks role names up
    # case-sensitively against uppercase keys ("OWNER", "VIEWER", ...) - a
    # lowercase "owner" here silently matched nothing, defaulted to level 0,
    # and made every require_role() check 403 regardless of the org/
    # membership actually existing. Matches the convention already used in
    # organizations.py's own owner-membership creation.
    new_membership = OrgMember(
        organization_id=org.id, user_id=user.id, role="OWNER", status="active"
    )
    db.add(new_membership)
    await db.commit()
    return new_membership


class RequestContext:
    def __init__(
        self,
        user_id: str | None = None,
        organization_id: str | None = None,
        membership_id: str | None = None,
        organization_role: str | None = None,
        platform_role: str | None = None,
        plan_id: str | None = None,
        plan_name: str | None = None,
        entitlements: dict | None = None,
        auth_method: str = "anonymous",
        request_id: str | None = None,
        user: User | None = None,
        scopes: frozenset[str] | None = None,
    ):
        self.user_id = user_id
        self.organization_id = organization_id
        self.membership_id = membership_id
        self.organization_role = organization_role
        self.platform_role = platform_role
        self.plan_id = plan_id
        self.plan_name = plan_name
        self.entitlements = entitlements or {}
        self.auth_method = auth_method
        self.request_id = request_id
        self.user = user
        self.scopes: frozenset[str] = scopes or frozenset()


_jwks_cache: dict[str, Any] = {}
_JWKS_TTL_SECONDS = 3600.0  # re-fetch hourly so rotated signing keys are picked up
_JWKS_RETRY_AFTER_FAILURE_SECONDS = 300.0  # don't re-hit a dead endpoint on every request
_jwks_fetched_at: float = 0.0  # monotonic time of the last successful fetch
_jwks_last_failure: float = 0.0  # monotonic time of the last failed fetch
from collections import OrderedDict

# Short-lived bounded LRU burst cache for verified JWT auth context in production:
# maps (sub, org_header) -> (monotonic_ts, user_id, org_id, membership_id, org_role, platform_role, status, email_verified)
_AUTH_CTX_MAX_SIZE = 5_000
_auth_ctx_cache: OrderedDict[
    tuple[str, str], tuple[float, str, str | None, str | None, str | None, str | None, str, bool]
] = OrderedDict()
_AUTH_CTX_TTL_SECONDS = 15.0


_SAFE_SYMBOL_RE = re.compile(r"^[A-Z0-9._^\-]{1,20}$")


def safe_model_artifact_path(base_dir: Path, prefix: str, symbol: str, suffix: str = ".pkl") -> Path:
    """Build and verify a model artifact path strictly contained inside `base_dir`.

    Prevents path traversal (e.g. `symbol='../../tmp/evil'`) before any
    artifact deserialization.
    """
    clean_symbol = (symbol or "").strip().upper()
    if not _SAFE_SYMBOL_RE.fullmatch(clean_symbol):
        raise HTTPException(status_code=400, detail="Invalid symbol format.")
    resolved_base = base_dir.resolve()
    candidate = (resolved_base / f"{prefix}{clean_symbol}{suffix}").resolve()
    if not candidate.is_relative_to(resolved_base):
        raise HTTPException(status_code=400, detail="Invalid model artifact path.")
    return candidate


def resolve_platform_role(user: User | None) -> str | None:
    """Return 'SUPERADMIN' iff the user is explicitly configured as a platform admin.

    Platform-wide privilege must NEVER be derived from OrgMember.role, because
    every registered user automatically gets role='OWNER' in their personal org.
    """
    if user is None or not getattr(user, "email_verified", False):
        return None
    s = get_settings()
    uid = str(getattr(user, "id", "") or "").strip()
    email = str(getattr(user, "email", "") or "").strip().lower()
    if uid and uid in set(s.PLATFORM_ADMIN_USER_IDS):
        return "SUPERADMIN"
    if email and email in set(s.PLATFORM_ADMIN_EMAILS):
        return "SUPERADMIN"
    return None


AUTH_CTX_INVALIDATE_CHANNEL = "auth:ctx:invalidate"


def invalidate_auth_context_cache(sub: str | None = None) -> None:
    """Clear the local short-lived auth context cache after user/org mutations."""
    if not sub:
        _auth_ctx_cache.clear()
        return
    for key in [k for k in _auth_ctx_cache if k[0] == str(sub)]:
        _auth_ctx_cache.pop(key, None)


async def invalidate_auth_context_cache_distributed(sub: str | None = None) -> None:
    """Invalidate auth context cache locally AND broadcast to all replicas."""
    invalidate_auth_context_cache(sub)
    try:
        from app.database.redis_client import get_redis_client

        redis = await get_redis_client()
        if hasattr(redis, "publish"):
            await redis.publish(AUTH_CTX_INVALIDATE_CHANNEL, json.dumps({"sub": sub}))
    except Exception as exc:
        logger.debug("auth_ctx_invalidation_broadcast_failed: %s", exc)


async def _fetch_jwks_async() -> dict[str, Any] | None:
    """Fetch and TTL-cache Supabase's JWKS document asynchronously (non-blocking)."""
    global _jwks_fetched_at, _jwks_last_failure
    now = time.monotonic()
    if _jwks_cache.get("keys") and (now - _jwks_fetched_at) < _JWKS_TTL_SECONDS:
        return _jwks_cache
    if not settings.SUPABASE_URL:
        return None
    if _jwks_last_failure and (now - _jwks_last_failure) < _JWKS_RETRY_AFTER_FAILURE_SECONDS:
        return _jwks_cache if _jwks_cache.get("keys") else None

    from app.core.circuit_breaker import (
        CircuitOpenError,
        get_circuit_breaker,
        is_trip_worthy_http_status,
    )

    breaker = get_circuit_breaker(
        "auth:supabase_jwks", failure_threshold=3, recovery_timeout_seconds=60.0
    )
    try:
        breaker.ensure_allowed()
    except CircuitOpenError:
        return _jwks_cache if _jwks_cache.get("keys") else None

    import httpx

    jwks_url = settings.SUPABASE_URL.rstrip("/") + "/auth/v1/.well-known/jwks.json"
    try:
        client = get_http_client(timeout_seconds=5.0, connect_timeout_seconds=3.0)
        resp = await client.get(
            jwks_url,
            timeout=build_timeout(5.0, connect_seconds=3.0, pool_seconds=3.0),
        )
        status_code = getattr(resp, "status_code", 200)
        if isinstance(status_code, int) and is_trip_worthy_http_status(status_code):
            breaker.record_failure(f"HTTP {status_code} from JWKS")
        resp.raise_for_status()
        data = resp.json()
        breaker.record_success()
        if data.get("keys"):
            _jwks_cache.clear()
            _jwks_cache.update(data)
            _jwks_fetched_at = now
            _jwks_last_failure = 0.0
            return _jwks_cache
    except Exception as exc:  # noqa: BLE001 - network/JWKS fetch failure, fall back to HS256
        if not isinstance(exc, httpx.HTTPStatusError):
            breaker.record_failure(exc)
        _jwks_last_failure = now
        logger.warning(f"Supabase JWKS async fetch failed, falling back to HS256 secret: {exc}")
    return _jwks_cache if _jwks_cache.get("keys") else None


def _get_cached_jwks() -> dict[str, Any] | None:
    """Return cached JWKS without performing blocking network I/O."""
    if _jwks_cache.get("keys") and (time.monotonic() - _jwks_fetched_at) < _JWKS_TTL_SECONDS:
        return _jwks_cache
    return _jwks_cache if _jwks_cache.get("keys") else None


_ALLOWED_JWKS_ALGS = frozenset({"ES256", "ES384", "RS256", "RS384", "EdDSA"})


def _verify_token_with_jwks(token: str, jwks: dict[str, Any] | None) -> dict[str, Any]:
    from app.core.test_state import is_test_mode

    try:
        header = jwt.get_unverified_header(token)
        if jwks and header.get("kid"):
            key = next((k for k in jwks["keys"] if k.get("kid") == header["kid"]), None)
            if key is not None:
                alg = str(key.get("alg") or header.get("alg") or "ES256")
                if alg not in _ALLOWED_JWKS_ALGS:
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail="Unsupported token signing algorithm",
                        headers={"WWW-Authenticate": "Bearer"},
                    )
                return jwt.decode(
                    token,
                    key,
                    algorithms=[alg],
                    audience="authenticated",
                )

        # Legacy/dev fallback: shared HS256 secret.
        secret = settings.SUPABASE_JWT_SECRET
        if not settings.is_production and is_test_mode() and not secret:
            from app.core.test_state import TEST_JWT_SECRET

            secret = TEST_JWT_SECRET
        if not secret:
            logger.warning(
                "JWT has no JWKS kid match and SUPABASE_JWT_SECRET is not configured — "
                "token cannot be verified. Set SUPABASE_JWT_SECRET for HS256 fallback."
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication credentials could not be verified",
                headers={"WWW-Authenticate": "Bearer"},
            )

        return jwt.decode(
            token,
            secret,
            algorithms=["HS256"],
            audience="authenticated",
        )
    except JWTError as e:
        logger.error(f"JWT verification failed: {e}")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )


def verify_supabase_token(token: str) -> dict[str, Any]:
    """Verify Supabase JWT token signature using cached JWKS or HS256 secret."""
    from app.core.test_state import is_test_mode

    jwks = None if is_test_mode() else _get_cached_jwks()
    return _verify_token_with_jwks(token, jwks)


async def verify_supabase_token_async(token: str) -> dict[str, Any]:
    """Verify Supabase JWT token signature asynchronously with TTL-cached JWKS."""
    from app.core.test_state import is_test_mode

    jwks = None if is_test_mode() else await _fetch_jwks_async()
    return _verify_token_with_jwks(token, jwks)


async def set_rls_context(
    db: AsyncSession,
    *,
    user_id: str | None = None,
    auth_id: str | None = None,
    is_system: bool = False,
) -> None:
    """Set standardized PostgreSQL session GUCs for RLS policies."""
    await db.execute(
        text(
            "SELECT "
            "set_config('app.user_id', :uid, true), "
            "set_config('app.auth_id', :aid, true), "
            "set_config('app.is_system', :sys, true), "
            "set_config('request.jwt.claim.sub', :uid, true)"
        ),
        {
            "uid": str(user_id or ""),
            "aid": str(auth_id or ""),
            "sys": "true" if is_system else "false",
        },
    )


async def get_current_context(
    request: Request,
    token: Annotated[str | None, Depends(oauth2_scheme)],
    api_key: Annotated[str | None, Depends(api_key_header)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> RequestContext:
    """Resolve current context from token or API key."""
    req_id = getattr(request.state, "request_id", None)

    # 1. API Key Auth
    if api_key:
        import hashlib

        presented_hash = hashlib.sha256(api_key.encode()).hexdigest()
        api_key_res = await db.execute(
            select(ApiKey).where(ApiKey.key_hash == presented_hash, ApiKey.status == "active")
        )
        api_key_record = api_key_res.scalars().first()
        if not api_key_record:
            raise HTTPException(status_code=401, detail="Invalid API Key")
        if api_key_record.expires_at is not None:
            from datetime import UTC, datetime

            expires_at = api_key_record.expires_at
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=UTC)
            if datetime.now(UTC) >= expires_at:
                raise HTTPException(status_code=401, detail="API Key expired")

        raw_scopes = api_key_record.scopes or ""
        parsed_scopes = frozenset(
            token.strip().lower()
            for part in raw_scopes.split(",")
            for token in part.split()
            if token.strip() and not token.strip().lower().startswith("platform:")
        )
        ctx = RequestContext(
            user_id=str(api_key_record.created_by_id) if api_key_record.created_by_id else None,
            organization_id=str(api_key_record.organization_id),
            auth_method="API_KEY",
            request_id=req_id,
            scopes=parsed_scopes,
        )

        # Set standardized RLS context for the transaction (API key)
        if ctx.user_id:
            request.state.user_id = ctx.user_id
            user_id_var.set(ctx.user_id)
            await set_rls_context(db, user_id=ctx.user_id, auth_id=None, is_system=False)

        return ctx

    # 2. Supabase JWT Auth (Authorization header preferred; HttpOnly cookie fallback with CSRF guard)
    used_cookie_auth = False
    if not token:
        cookie_token = request.cookies.get(settings.ACCESS_TOKEN_COOKIE_NAME)
        if cookie_token:
            token = cookie_token
            used_cookie_auth = True
    if token and used_cookie_auth:
        verify_cookie_csrf_origin(request, settings=settings)

    if token:
        try:
            payload = await verify_supabase_token_async(token)
        except HTTPException:
            raise
        except Exception as exc:
            logger.error("JWT verification crashed: %s", exc, exc_info=True)
            raise HTTPException(status_code=401, detail="Authentication failed") from exc
        sub = payload.get("sub")
        if not sub:
            raise HTTPException(status_code=401, detail="Invalid token payload")

        import time

        from app.core.test_state import is_test_mode

        org_header = request.headers.get("X-Organization-ID") or ""
        cache_key = (str(sub), org_header)
        now = time.monotonic()

        if not is_test_mode():
            if settings.TOKEN_BLACKLIST_ENABLED:
                # Enforce cross-pod logout revocation watermark before accepting cache
                try:
                    from app.database.redis_client import get_redis_client

                    redis = await get_redis_client()
                    revoked_raw = await redis.get(f"auth:revoked_after:{sub}")
                    token_iat = payload.get("iat")
                    if revoked_raw and (token_iat is None or int(token_iat) <= int(revoked_raw)):
                        raise HTTPException(status_code=401, detail="Session has been logged out")
                except HTTPException:
                    raise
                except Exception as exc:
                    if settings.is_production:
                        logger.error("token_revocation_check_failed_prod: %s", exc)
                        raise HTTPException(
                            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Authentication service temporarily unavailable.",
                        ) from exc
                    logger.warning("token_revocation_check_failed: %s", exc)

            cached = _auth_ctx_cache.get(cache_key)
            if cached and (now - cached[0]) < _AUTH_CTX_TTL_SECONDS:
                _auth_ctx_cache.move_to_end(cache_key)
                _, c_uid, c_org_id, c_mem_id, c_role, c_platform_role, c_status, c_verified = cached
                if c_status != "active":
                    raise HTTPException(status_code=403, detail="User account suspended")
                if not c_verified and not request.url.path.rstrip("/").endswith("/auth/me"):
                    raise HTTPException(
                        status_code=403,
                        detail="Please verify your email before continuing. Check your inbox for the verification code.",
                    )
                # Preserve standardized Postgres RLS session context even on cache hits
                if c_uid:
                    request.state.user_id = c_uid
                    user_id_var.set(c_uid)
                await set_rls_context(db, user_id=c_uid, auth_id=str(sub), is_system=False)
                return RequestContext(
                    user_id=c_uid,
                    organization_id=c_org_id,
                    membership_id=c_mem_id,
                    organization_role=c_role,
                    platform_role=c_platform_role,
                    auth_method="SUPABASE_JWT",
                    request_id=req_id,
                )

        # In a real flow, we map `sub` (auth_id) to our internal User
        try:
            user_res = await db.execute(select(User).where(User.auth_id == sub))
        except Exception as exc:
            logger.error("DB query for user by auth_id failed: %s", exc, exc_info=True)
            raise HTTPException(
                status_code=500, detail="Database error during authentication"
            ) from exc
        user = user_res.scalars().first()
        if not user:
            # A valid Supabase-signed token proves this account is real and
            # confirmed - so a missing local row means our own /auth/register
            # never ran for it (e.g. a client that called supabase-js
            # directly), not that the user is unauthorized. Provision it now
            # instead of hard-failing every authenticated request forever.
            email = payload.get("email")
            if not email:
                raise HTTPException(status_code=401, detail="Token missing email claim")
            user_meta = payload.get("user_metadata") if isinstance(payload.get("user_metadata"), dict) else {}
            is_verified = bool(
                payload.get("email_verified")
                or payload.get("email_confirmed_at")
                or user_meta.get("email_verified")
            )
            user = User(
                email=email,
                full_name=user_meta.get("full_name"),
                auth_id=sub,
                status="active",
                email_verified=is_verified,
            )
            db.add(user)
            try:
                await db.commit()
                await db.refresh(user)
            except Exception:
                await db.rollback()
                # Lost a race with a concurrent request provisioning the same
                # user; re-fetch rather than surface a spurious 500.
                user_res = await db.execute(select(User).where(User.auth_id == sub))
                user = user_res.scalars().first()
                if not user:
                    raise HTTPException(status_code=401, detail="User profile not found")

        if user.status != "active":
            raise HTTPException(status_code=403, detail="User account suspended")

        # Authoritative OTP-verification gate. /auth/login already checks
        # this before issuing tokens, but a Supabase JWT can also be
        # obtained by calling Supabase's own auth API directly with the
        # public anon key (bypassing our /auth/register + OTP flow
        # entirely) - so this must be enforced here too, since this is the
        # function every protected endpoint actually goes through. /auth/me
        # is exempted so the frontend can detect "authenticated but
        # unverified" and prompt for the OTP rather than getting a bare 403.
        if not user.email_verified and not request.url.path.rstrip("/").endswith("/auth/me"):
            raise HTTPException(
                status_code=403,
                detail="Please verify your email before continuing. Check your inbox for the verification code.",
            )

        # Self-healing: also covers accounts created before this org-
        # provisioning existed, not just ones JIT-provisioned just above.
        try:
            default_membership = await ensure_personal_organization(db, user)
        except HTTPException:
            raise
        except Exception as exc:
            logger.error(
                "ensure_personal_organization failed for user %s: %s",
                user.id,
                exc,
                exc_info=True,
            )
            raise HTTPException(
                status_code=500,
                detail="Failed to provision user organization",
            ) from exc

        # Resolve organization
        org_id = request.headers.get("X-Organization-ID")

        membership = None
        if org_id:
            import uuid as _uuid

            try:
                _uuid.UUID(org_id)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="Invalid X-Organization-ID header") from exc
            if (
                default_membership
                and str(default_membership.organization_id) == org_id
                and default_membership.status == "active"
            ):
                membership = default_membership
            else:
                res = await db.execute(
                    select(OrgMember).where(
                        OrgMember.user_id == user.id,
                        OrgMember.organization_id == org_id,
                        OrgMember.status == "active",
                    )
                )
                membership = res.scalars().first()
            if not membership:
                raise HTTPException(status_code=403, detail="Not a member of this organization")
        else:
            # Reuse membership returned by ensure_personal_organization if active
            if default_membership and default_membership.status == "active":
                membership = default_membership
                org_id = str(membership.organization_id)
            else:
                res = await db.execute(
                    select(OrgMember)
                    .where(OrgMember.user_id == user.id, OrgMember.status == "active")
                    .limit(1)
                )
                membership = res.scalars().first()
                if membership:
                    org_id = str(membership.organization_id)

        platform_role = resolve_platform_role(user)
        ctx = RequestContext(
            user_id=str(user.id),
            organization_id=org_id,
            membership_id=str(membership.id) if membership else None,
            organization_role=membership.role if membership else None,
            platform_role=platform_role,
            auth_method="SUPABASE_JWT",
            request_id=req_id,
            user=user,
        )

        if not is_test_mode() and user.email_verified and user.status == "active":
            if len(_auth_ctx_cache) >= _AUTH_CTX_MAX_SIZE:
                # Sweep expired entries first, then evict LRU if still full
                expired_keys = [
                    k for k, v in _auth_ctx_cache.items() if (now - v[0]) >= _AUTH_CTX_TTL_SECONDS
                ]
                for ek in expired_keys:
                    _auth_ctx_cache.pop(ek, None)
                while len(_auth_ctx_cache) >= _AUTH_CTX_MAX_SIZE:
                    _auth_ctx_cache.popitem(last=False)
            _auth_ctx_cache[cache_key] = (
                now,
                ctx.user_id,
                ctx.organization_id,
                ctx.membership_id,
                ctx.organization_role,
                ctx.platform_role,
                user.status,
                bool(user.email_verified),
            )

        # Set standardized RLS context for the transaction (JWT cache miss)
        if ctx.user_id:
            request.state.user_id = ctx.user_id
            user_id_var.set(ctx.user_id)
            await set_rls_context(db, user_id=ctx.user_id, auth_id=str(sub), is_system=False)

        return ctx

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated",
        headers={"WWW-Authenticate": "Bearer"},
    )


# ── Field Encryption ──

_fernet_cipher = None


def _get_fernet_cipher():
    global _fernet_cipher
    if _fernet_cipher is not None:
        return _fernet_cipher
    settings = get_settings()
    if not settings.FIELD_ENCRYPTION_KEY:
        if settings.ENCRYPTION_ENABLED:
            raise RuntimeError("FIELD_ENCRYPTION_KEY required when ENCRYPTION_ENABLED=true")
        return None
    try:
        from cryptography.fernet import Fernet

        _fernet_cipher = Fernet(settings.FIELD_ENCRYPTION_KEY.encode())
    except ImportError:
        if settings.ENCRYPTION_ENABLED:
            raise RuntimeError("cryptography is required when ENCRYPTION_ENABLED=true")
        return None
    except Exception as e:
        raise RuntimeError(f"Invalid FIELD_ENCRYPTION_KEY: {e}")
    return _fernet_cipher


def encrypt_field(plaintext: str) -> str:
    settings = get_settings()
    if not settings.ENCRYPTION_ENABLED:
        return plaintext
    cipher = _get_fernet_cipher()
    if cipher is None:
        return plaintext
    try:
        return cipher.encrypt(plaintext.encode()).decode()
    except Exception as e:
        logger.error("encrypt_field_error error=%s", str(e))
        raise ValueError(f"Field encryption failed: {e}") from e


def decrypt_field(ciphertext: str) -> str:
    settings = get_settings()
    if not settings.ENCRYPTION_ENABLED:
        return ciphertext
    cipher = _get_fernet_cipher()
    if cipher is None:
        return ciphertext
    try:
        return cipher.decrypt(ciphertext.encode()).decode()
    except Exception as e:
        logger.error("decrypt_field_error error=%s", str(e))
        raise ValueError("Field decryption failed: invalid token or key") from e
