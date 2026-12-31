"""Centralized, hardened authentication cookie & CSRF origin helpers."""

from __future__ import annotations

import logging
import re
from typing import Literal
from urllib.parse import urlsplit

from fastapi import HTTPException, Request, Response, status

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_LOCAL_ORIGIN_RE = re.compile(r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$")


def _normalize_origin(raw: str | None) -> str | None:
    if not raw:
        return None
    try:
        parsed = urlsplit(raw.strip())
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def should_use_secure_cookies(
    request: Request | None = None,
    settings: Settings | None = None,
) -> bool:
    """Return True whenever cookies must carry the ``Secure`` attribute."""
    s = settings or get_settings()
    if s.is_production:
        return True
    if s.COOKIE_SECURE is True:
        return True
    if s.COOKIE_SECURE is False:
        return False
    if request is not None:
        if request.url.scheme.lower() == "https":
            return True
        proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        if proto == "https":
            return True
    return False


def _cookie_samesite(settings: Settings) -> Literal["lax", "strict"]:
    raw = str(getattr(settings, "COOKIE_SAMESITE", "lax") or "lax").strip().lower()
    if raw == "strict":
        return "strict"
    return "lax"


def _refresh_cookie_path(settings: Settings) -> str:
    prefix = (settings.API_V1_PREFIX or "/api/v1").rstrip("/")
    return f"{prefix}/auth"


def _mark_auth_response_uncacheable(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"


def set_auth_cookies(
    response: Response,
    access_token: str,
    refresh_token: str | None = None,
    *,
    expires_in: int | None = None,
    request: Request | None = None,
    settings: Settings | None = None,
) -> None:
    """Set hardened HttpOnly, Secure (prod/HTTPS), SameSite auth cookies."""
    s = settings or get_settings()
    secure = should_use_secure_cookies(request=request, settings=s)
    samesite = _cookie_samesite(s)
    domain = (s.COOKIE_DOMAIN or "").strip() or None

    requested_max_age = int(expires_in) if expires_in and expires_in > 0 else s.ACCESS_COOKIE_MAX_AGE_SECONDS
    access_max_age = max(60, min(requested_max_age, s.ACCESS_COOKIE_MAX_AGE_SECONDS))

    response.set_cookie(
        key=s.ACCESS_TOKEN_COOKIE_NAME,
        value=access_token,
        max_age=access_max_age,
        path="/",
        domain=domain,
        secure=secure,
        httponly=True,
        samesite=samesite,
    )

    if refresh_token:
        response.set_cookie(
            key=s.REFRESH_TOKEN_COOKIE_NAME,
            value=refresh_token,
            max_age=s.REFRESH_COOKIE_MAX_AGE_SECONDS,
            path=_refresh_cookie_path(s),
            domain=domain,
            secure=secure,
            httponly=True,
            samesite=samesite,
        )

    _mark_auth_response_uncacheable(response)


def delete_auth_cookies(
    response: Response,
    *,
    request: Request | None = None,
    settings: Settings | None = None,
) -> None:
    """Clear auth cookies using matching path, domain, and security flags."""
    s = settings or get_settings()
    secure = should_use_secure_cookies(request=request, settings=s)
    samesite = _cookie_samesite(s)
    domain = (s.COOKIE_DOMAIN or "").strip() or None

    response.delete_cookie(
        key=s.ACCESS_TOKEN_COOKIE_NAME,
        path="/",
        domain=domain,
        secure=secure,
        httponly=True,
        samesite=samesite,
    )
    response.delete_cookie(
        key=s.REFRESH_TOKEN_COOKIE_NAME,
        path=_refresh_cookie_path(s),
        domain=domain,
        secure=secure,
        httponly=True,
        samesite=samesite,
    )
    _mark_auth_response_uncacheable(response)


def verify_cookie_csrf_origin(
    request: Request,
    settings: Settings | None = None,
) -> None:
    """Guard cookie-authenticated state-changing requests against CSRF."""
    if request.method.upper() not in _MUTATING_METHODS:
        return

    s = settings or get_settings()
    origin = _normalize_origin(request.headers.get("origin")) or _normalize_origin(
        request.headers.get("referer")
    )
    if not origin:
        sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
        if sec_fetch_site in {"same-origin", "same-site"}:
            return
        if sec_fetch_site:
            logger.warning(
                "csrf_sec_fetch_site_rejected sec_fetch_site=%s path=%s",
                sec_fetch_site,
                request.url.path,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Cross-site cookie-authenticated request rejected.",
            )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing Origin/Referer header for cookie-authenticated request.",
        )

    allowed_origins = {_normalize_origin(o) for o in s.BACKEND_CORS_ORIGINS if o}
    allowed_origins.discard(None)
    if origin in allowed_origins:
        return

    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    scheme = proto or request.url.scheme.lower()
    host = (request.headers.get("host") or request.url.netloc or "").strip().lower()
    if host and origin == f"{scheme}://{host}":
        return

    if not s.is_production and _LOCAL_ORIGIN_RE.match(origin):
        return

    logger.warning("csrf_origin_rejected origin=%s path=%s", origin, request.url.path)
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Cross-origin cookie-authenticated request rejected.",
    )
