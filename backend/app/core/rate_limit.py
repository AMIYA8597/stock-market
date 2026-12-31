import time
import uuid
from collections import OrderedDict, deque
from threading import Lock
from typing import Any

from fastapi import HTTPException, Request

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.test_state import is_test_mode
from app.database.redis_client import _redis_pool_singleton

logger = get_logger(__name__)

# Per-process sliding-window fallback, used only when Redis is unreachable.
# Without it an outage would silently remove the OTP and login throttles.
_local_windows: OrderedDict[str, deque[float]] = OrderedDict()
_local_lock = Lock()
_LOCAL_MAX_KEYS = 10_000


def get_client_ip(request: Request | Any) -> str:
    """Extract client IP honoring ``TRUSTED_PROXY_COUNT`` for ``X-Forwarded-For``.

    Indexes from the right so a client-spoofed leftmost header cannot evade
    rate limits when behind a known number of reverse proxies (e.g. Nginx,
    Cloud Run, K8s Ingress).
    """
    settings = get_settings()
    trusted = max(0, int(getattr(settings, "TRUSTED_PROXY_COUNT", 0)))
    direct_ip = request.client.host if getattr(request, "client", None) else "unknown"
    if trusted <= 0:
        return direct_ip
    headers = getattr(request, "headers", {})
    xff = headers.get("x-forwarded-for") or headers.get("X-Forwarded-For")
    if xff:
        parts = [p.strip() for p in xff.split(",") if p.strip()]
        if parts:
            idx = max(0, len(parts) - trusted)
            return parts[idx]
    x_real = headers.get("x-real-ip") or headers.get("X-Real-IP")
    if x_real:
        return x_real.strip()
    return direct_ip


def check_local_window(key: str, requests: int, window: int) -> tuple[bool, int, int]:
    """Check and record a request in the bounded process-local sliding window.

    Returns ``(allowed, remaining, retry_after_seconds)``.
    """
    now = time.monotonic()  # process-local clock is correct for process-local state
    cutoff = now - window
    with _local_lock:
        if len(_local_windows) >= _LOCAL_MAX_KEYS and key not in _local_windows:
            stale = [k for k, v in _local_windows.items() if not v or v[-1] <= cutoff]
            for stale_key in stale:
                del _local_windows[stale_key]
            # Still full with active entries: evict least-recently-used key(s)
            while len(_local_windows) >= _LOCAL_MAX_KEYS:
                _local_windows.popitem(last=False)

        bucket = _local_windows.get(key)
        if bucket is None:
            bucket = deque()
            _local_windows[key] = bucket
        else:
            _local_windows.move_to_end(key)

        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

        if len(bucket) >= requests:
            retry_after = max(1, int(bucket[0] + window - now))
            return False, 0, retry_after

        bucket.append(now)
        remaining = max(0, requests - len(bucket))
        return True, remaining, window


def _check_local_window(key: str, requests: int, window: int) -> None:
    allowed, _, _ = check_local_window(key, requests, window)
    if not allowed:
        raise HTTPException(status_code=429, detail="Rate limit exceeded.")


_LUA_SLIDING_WINDOW = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]
local window_start = now - window

redis.call("ZREMRANGEBYSCORE", key, "-inf", window_start)
local count = redis.call("ZCARD", key)
if count >= limit then
    local oldest = redis.call("ZRANGE", key, 0, 0, "WITHSCORES")
    local retry_after = window
    if oldest and #oldest >= 2 then
        retry_after = math.max(1, math.floor(tonumber(oldest[2]) + window - now))
    end
    return {0, 0, retry_after}
end

redis.call("ZADD", key, now, member)
redis.call("EXPIRE", key, math.ceil(window))
local remaining = math.max(0, limit - (count + 1))
return {1, remaining, math.ceil(window)}
"""


async def check_rate_limit_status(
    key: str, requests: int, window: int
) -> tuple[bool, int, int]:
    """Distributed sliding-window rate limit backed by Redis ZSET.

    Uses a single atomic Lua script on real Redis so concurrent requests across
    multiple replicas never race and rejected requests never extend the window.
    """
    bucket_key = f"rate_limit:{key}"
    now = time.time()
    window_start = now - window
    member = f"{now:.6f}:{uuid.uuid4().hex}"

    try:
        redis = await _redis_pool_singleton()
        if hasattr(redis, "eval"):
            res = await redis.eval(
                _LUA_SLIDING_WINDOW,
                1,
                bucket_key,
                str(now),
                str(window),
                str(requests),
                member,
            )
            return bool(int(res[0])), int(res[1]), max(1, int(res[2]))

        # Fallback for InMemoryCache / unit-test fakes without Lua eval
        pipe = redis.pipeline()
        pipe.zremrangebyscore(bucket_key, "-inf", window_start)
        pipe.zadd(bucket_key, {member: now})
        pipe.zcard(bucket_key)
        pipe.expire(bucket_key, window)
        results = await pipe.execute()
        count = int(results[2])
        if count > requests:
            try:
                if hasattr(redis, "zrem"):
                    await redis.zrem(bucket_key, member)
                oldest = await redis.zrange(bucket_key, 0, 0, withscores=True)
                if oldest:
                    retry_after = max(1, int(oldest[0][1] + window - now))
                else:
                    retry_after = max(1, window)
            except Exception:
                retry_after = max(1, window)
            return False, 0, retry_after
        remaining = max(0, requests - count)
        return True, remaining, max(1, window)
    except Exception as e:
        logger.error("redis_rate_limit_error", error=str(e))
        return check_local_window(key, requests, window)


async def check_rate_limit(key: str, requests: int, window: int) -> None:
    """Check if the given key has exceeded the rate limit.

    Raises HTTPException(429) if exceeded.
    """
    import os

    if os.getenv("ENVIRONMENT", "").strip().lower() not in {"production", "prod"} and is_test_mode():
        return
    allowed, remaining, retry_after = await check_rate_limit_status(key, requests, window)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded.",
            headers={
                "Retry-After": str(retry_after),
                "X-RateLimit-Limit": str(requests),
                "X-RateLimit-Remaining": str(remaining),
            },
        )
