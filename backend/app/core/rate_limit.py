import time
import uuid
from collections import deque
from threading import Lock

from fastapi import HTTPException

from app.core.logging import get_logger
from app.core.test_state import is_test_mode
from app.database.redis_client import _redis_pool_singleton

logger = get_logger(__name__)

# Per-process sliding-window fallback, used only when Redis is unreachable.
# Without it an outage would silently remove the OTP and login throttles.
_local_windows: dict[str, deque[float]] = {}
_local_lock = Lock()
_LOCAL_MAX_KEYS = 10_000


def _check_local_window(key: str, requests: int, window: int) -> None:
    now = time.monotonic()  # process-local clock is correct for process-local state
    with _local_lock:
        if len(_local_windows) > _LOCAL_MAX_KEYS:
            for stale_key in [k for k, v in _local_windows.items() if not v or v[-1] <= now - window]:
                del _local_windows[stale_key]
        bucket = _local_windows.setdefault(key, deque())
        cutoff = now - window
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= requests:
            raise HTTPException(status_code=429, detail="Rate limit exceeded.")
        bucket.append(now)


async def check_rate_limit(key: str, requests: int, window: int) -> None:
    """Check if the given key has exceeded the rate limit.

    Raises HTTPException(429) if exceeded. Shared state lives in Redis and is
    keyed on wall-clock time: time.monotonic() has a different origin on every
    Cloud Run instance, so using it in a shared sorted set would let one
    instance's entries never expire for another.
    """
    if is_test_mode():
        return

    bucket_key = f"rate_limit:{key}"
    now = time.time()
    window_start = now - window

    try:
        redis = await _redis_pool_singleton()
        pipe = redis.pipeline()
        pipe.zremrangebyscore(bucket_key, "-inf", window_start)
        # Unique member per request: two requests in the same timestamp tick
        # must both be counted (a shared member would overwrite and undercount).
        pipe.zadd(bucket_key, {f"{now:.6f}:{uuid.uuid4().hex}": now})
        pipe.zcard(bucket_key)
        pipe.expire(bucket_key, window)
        results = await pipe.execute()
        count = int(results[2])
    except Exception as e:
        # Fail over to the per-process window instead of failing open.
        logger.error("redis_rate_limit_error", error=str(e))
        _check_local_window(key, requests, window)
        return

    if count > requests:
        raise HTTPException(status_code=429, detail="Rate limit exceeded.")
