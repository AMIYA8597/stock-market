import hashlib
import hmac
import secrets
import time
import uuid
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.core.config import get_settings
from app.core.dependencies import get_current_user

router = APIRouter(prefix="/websocket_url")

_TICKET_TTL_SECONDS = 60

# Used only outside production when no secret is configured. Random per
# process, so a dev ticket can never be forged from source code, and tickets
# issued by one process are simply not accepted by another (they are short-lived).
_DEV_EPHEMERAL_SECRET = secrets.token_bytes(32)


def _ticket_secret() -> bytes | None:
    """Return the HMAC key for WebSocket tickets, or None if tickets must be refused.

    A publicly known constant must never be a signing key: anyone could mint a
    ticket for any user id and attach to that user's private WebSocket channels.
    In production with no configured secret we fail closed (None).
    """
    settings = get_settings()
    configured = (settings.WS_TICKET_SECRET or settings.SUPABASE_JWT_SECRET or "").strip()
    if configured:
        return configured.encode("utf-8")
    if settings.ENVIRONMENT == "production":
        return None
    return _DEV_EPHEMERAL_SECRET


def sign_ws_ticket(user_id: str, ttl_seconds: int = _TICKET_TTL_SECONDS) -> str:
    """Create a short-lived HMAC-SHA256 signed ticket usable across stateless instances.

    Raises RuntimeError when no ticket secret is configured in production.
    """
    key = _ticket_secret()
    if key is None:
        raise RuntimeError("WebSocket ticket secret is not configured (set WS_TICKET_SECRET).")
    exp = int(time.time()) + ttl_seconds
    nonce = uuid.uuid4().hex[:12]
    payload = f"{user_id}.{exp}.{nonce}"
    sig = hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_ws_ticket(ticket: str) -> str | None:
    """Verify an HMAC-SHA256 signed WebSocket ticket and return user_id if valid."""
    if not ticket or "." not in ticket:
        return None
    parts = ticket.split(".")
    if len(parts) != 4:
        return None
    user_id, exp_str, nonce, sig = parts
    if not user_id or not nonce or not sig:
        return None
    try:
        exp = int(exp_str)
    except ValueError:
        return None
    if time.time() > exp:
        return None
    key = _ticket_secret()
    if key is None:
        return None
    payload = f"{user_id}.{exp_str}.{nonce}"
    expected_sig = hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return None
    return user_id


@router.get("/ws_url", tags=["debug"])
async def get_ws_url(request: Request) -> dict[str, str]:
    """Return the WebSocket URL for clients.

    Derives the URL strictly from trusted server configuration
    (`WEBSOCKET_URL`, `PUBLIC_API_BASE_URL`, or an allowlisted host in
    `ALLOWED_HOSTS`) rather than blindly trusting forwarded headers.
    """
    from urllib.parse import urlparse

    settings = get_settings()
    configured = settings.WEBSOCKET_URL
    if "localhost" not in configured and "127.0.0.1" not in configured:
        return {"ws_url": configured}

    public_api = (settings.PUBLIC_API_BASE_URL or "").strip().rstrip("/")
    if public_api:
        parsed = urlparse(public_api)
        if parsed.netloc:
            ws_scheme = "wss" if parsed.scheme == "https" else "ws"
            return {"ws_url": f"{ws_scheme}://{parsed.netloc}/ws"}

    allowed_hosts = {
        h.strip().lower().split(":")[0]
        for h in (settings.ALLOWED_HOSTS or [])
        if h.strip() and h.strip() != "*"
    }
    req_host = (request.url.netloc or "").strip()
    req_hostname = req_host.split(":")[0].lower()
    if req_hostname and req_hostname in allowed_hosts and req_hostname not in {"localhost", "127.0.0.1", "testserver"}:
        ws_scheme = "wss" if request.url.scheme in {"https", "wss"} else "ws"
        return {"ws_url": f"{ws_scheme}://{req_host}/ws"}

    return {"ws_url": configured}


@router.post("/ticket", tags=["websocket"])
async def create_ws_ticket(user=Depends(get_current_user)) -> dict[str, str]:
    """Generate a short-lived ticket for WebSocket authentication."""
    if isinstance(user, dict):
        user_id = str(user.get("id") or user.get("user_id") or "")
    else:
        user_id = str(getattr(user, "id", getattr(user, "user_id", "")))
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unable to identify authenticated user.",
        )
    try:
        ticket = sign_ws_ticket(user_id, ttl_seconds=_TICKET_TTL_SECONDS)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Realtime connections are not configured on this server.",
        ) from exc

    from app.database.redis_client import cache_set, get_redis_client

    try:
        redis = await get_redis_client()
        await cache_set(
            redis,
            f"ws:ticket:{ticket}",
            user_id,
            ttl=timedelta(seconds=_TICKET_TTL_SECONDS),
        )
    except Exception:
        # Stateless HMAC verification still works across all instances
        pass

    return {"ticket": ticket}
