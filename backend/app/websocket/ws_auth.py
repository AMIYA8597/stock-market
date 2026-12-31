import hashlib

from fastapi import WebSocket

from app.api.v1.websocket_url import verify_ws_ticket
from app.core.logging import get_logger
from app.core.security import verify_supabase_token_async
from app.database.redis_client import InMemoryCache

logger = get_logger(__name__)

_TICKET_USED_TTL_SECONDS = 60


def _is_degraded_redis(redis: object) -> bool:
    """Return True when Redis has degraded to process-local InMemoryCache."""
    return isinstance(redis, InMemoryCache)


async def _consume_redis_key(redis, key: str) -> str | None:
    """Atomically get and delete *key* so tickets are strictly single-use."""
    if hasattr(redis, "getdel"):
        val = await redis.getdel(key)
        return str(val) if val else None
    val = await redis.get(key)
    if val:
        await redis.delete(key)
        return str(val)
    return None


async def authenticate_ws(
    websocket: WebSocket, token: str, allow_anonymous: bool = False
) -> str | None:
    from app.core.config import get_settings

    settings = get_settings()

    if not token:
        if allow_anonymous:
            return "anonymous"
        await websocket.close(code=1008, reason="Missing token")
        return None

    # 1. Check HMAC-signed ticket with atomic single-use nonce consumption
    hmac_user_id = verify_ws_ticket(token)
    if hmac_user_id:
        try:
            from app.database.redis_client import get_redis_client

            redis = await get_redis_client()
            if settings.is_production and _is_degraded_redis(redis):
                logger.error("WS auth failed closed in production: Redis degraded to InMemoryCache")
                await websocket.close(code=1008, reason="Authentication service unavailable")
                return None
            await redis.delete(f"ws:ticket:{token}")
            digest = hashlib.sha256(token.encode("utf-8")).hexdigest()[:32]
            marked = await redis.set(
                f"ws:ticket:used:{digest}", "1", ex=_TICKET_USED_TTL_SECONDS, nx=True
            )
            if not marked:
                logger.warning("WS ticket replay rejected")
                await websocket.close(code=1008, reason="Ticket already used")
                return None
        except Exception as exc:
            if settings.is_production:
                logger.error(f"WS ticket replay check failed in production (fail closed): {exc}")
                await websocket.close(code=1008, reason="Authentication service unavailable")
                return None
            logger.debug(f"WS ticket replay check skipped in non-prod: {exc}")
        return hmac_user_id

    # 2. Check Redis-stored ticket (atomic GETDEL)
    try:
        from app.database.redis_client import get_redis_client

        redis = await get_redis_client()
        if settings.is_production and _is_degraded_redis(redis):
            logger.error("WS auth failed closed in production: Redis degraded to InMemoryCache")
            await websocket.close(code=1008, reason="Authentication service unavailable")
            return None
        cached_user_id = await _consume_redis_key(redis, f"ws:ticket:{token}")
        if cached_user_id:
            return cached_user_id
    except Exception as exc:
        if settings.is_production:
            logger.error(f"WS Redis ticket lookup failed in production (fail closed): {exc}")
            await websocket.close(code=1008, reason="Authentication service unavailable")
            return None

    # 3. Check raw Supabase JWT (async JWKS verification + revocation watermark)
    try:
        payload = await verify_supabase_token_async(token)
        user_id = payload.get("sub")
        if not user_id:
            if allow_anonymous:
                return "anonymous"
            await websocket.close(code=1008, reason="Invalid token payload")
            return None

        if settings.TOKEN_BLACKLIST_ENABLED:
            try:
                from app.database.redis_client import get_redis_client

                redis = await get_redis_client()
                if settings.is_production and _is_degraded_redis(redis):
                    logger.error(
                        "WS revocation check failed closed in production: Redis degraded to InMemoryCache"
                    )
                    await websocket.close(code=1008, reason="Authentication service unavailable")
                    return None
                revoked_raw = await redis.get(f"auth:revoked_after:{user_id}")
                token_iat = payload.get("iat")
                if revoked_raw and (token_iat is None or int(token_iat) <= int(revoked_raw)):
                    logger.info(f"WS revoked JWT rejected for sub={user_id}")
                    await websocket.close(code=1008, reason="Session has been logged out")
                    return None
            except Exception as exc:
                if settings.is_production:
                    logger.error(f"WS revocation check failed in production (fail closed): {exc}")
                    await websocket.close(code=1008, reason="Authentication service unavailable")
                    return None
                logger.warning(f"WS revocation check failed in non-prod: {exc}")

        return str(user_id)
    except Exception as e:
        logger.debug(f"WS auth failed: {e}")
        if allow_anonymous:
            return "anonymous"
        try:
            await websocket.close(code=1008, reason="Authentication failed")
        except Exception:
            pass
        return None
