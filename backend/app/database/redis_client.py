"""Async Redis connection utilities and caching helpers.

Provides:
- Singleton Redis connection pool management
- Key-value caching with TTL
- Pub/Sub message handling
- Automatic reconnection and error recovery
- Health check utilities

Redis is used for:
- Session caching (access/refresh tokens)
- Feature vector caching (TTL-based)
- Rate limiting counters
- Pub/Sub broadcasting (prices, signals)
- Celery message broker and result backend
"""

from __future__ import annotations

import asyncio
import fnmatch
import json
import time
import weakref
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from redis.asyncio import Redis
from redis.asyncio.connection import ConnectionPool

from app.core.config import get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

# ─── Singleton Pool ───────────────────────────────────────────────────────


class InMemoryPubSub:
    """Offline pubsub subscription implementation for fallback mode."""

    def __init__(self, cache: InMemoryCache):
        self.cache = cache
        self.subscribed_channels: set[str] = set()
        self.queue: asyncio.Queue = asyncio.Queue()

    async def subscribe(self, *channels: str) -> None:
        for ch in channels:
            self.subscribed_channels.add(ch)
        self.cache.active_pubsubs.add(self)

    async def unsubscribe(self, *channels: str) -> None:
        for ch in channels:
            self.subscribed_channels.discard(ch)
        if not self.subscribed_channels:
            self.cache.active_pubsubs.discard(self)

    async def close(self) -> None:
        self.cache.active_pubsubs.discard(self)

    async def get_message(
        self, ignore_subscribe_messages: bool = False, timeout: float | None = None
    ) -> dict[str, Any] | None:
        """Poll for the next queued message, matching redis-py's pubsub API."""
        _ = ignore_subscribe_messages
        try:
            if timeout is not None:
                return await asyncio.wait_for(self.queue.get(), timeout=timeout)
            return await self.queue.get()
        except TimeoutError:
            return None

    async def listen(self):
        while True:
            try:
                msg = await self.queue.get()
                yield msg
            except asyncio.CancelledError:
                break


class InMemoryCache:
    """Bounded in-memory fallback implementing the async Redis subset used in the app.

    Supports TTLs across all keyspaces, LRU eviction on the string store,
    varargs delete/unlink, pattern scanning, pub/sub, and pipelines.
    """

    def __init__(self, max_keys: int = 10_000):
        self.max_keys = max(1, max_keys)
        self.store: OrderedDict[str, Any] = OrderedDict()
        self._expiry: dict[str, float] = {}
        self.hash_store: dict[str, dict[str, int]] = {}
        self.sorted_sets: dict[str, dict[str, float]] = {}
        self.set_store: dict[str, set[str]] = {}
        self.list_store: dict[str, list[Any]] = {}
        self.active_pubsubs: set[InMemoryPubSub] = set()

    def _evict_key(self, key: str) -> None:
        self.store.pop(key, None)
        self.hash_store.pop(key, None)
        self.sorted_sets.pop(key, None)
        self.set_store.pop(key, None)
        self.list_store.pop(key, None)
        self._expiry.pop(key, None)

    def _is_expired(self, key: str) -> bool:
        exp = self._expiry.get(key)
        if exp is not None and time.monotonic() >= exp:
            self._evict_key(key)
            return True
        return False

    def _touch_store(self, key: str) -> None:
        if key in self.store:
            self.store.move_to_end(key)

    def _enforce_capacity(self) -> None:
        while len(self.store) > self.max_keys:
            oldest_key, _ = self.store.popitem(last=False)
            self._expiry.pop(oldest_key, None)
        for bucket in (self.hash_store, self.sorted_sets, self.set_store, self.list_store):
            while len(bucket) > self.max_keys:
                oldest_key = next(iter(bucket))
                bucket.pop(oldest_key, None)
                self._expiry.pop(oldest_key, None)

    def _prune_expired(self) -> None:
        now = time.monotonic()
        expired = [key for key, exp in self._expiry.items() if now >= exp]
        for key in expired:
            self._evict_key(key)

    async def get(self, key: str) -> Any:
        if self._is_expired(key):
            return None
        if key not in self.store:
            return None
        self._touch_store(key)
        return self.store.get(key)

    async def set(
        self, key: str, value: Any, ex: int | None = None, nx: bool = False
    ) -> bool:
        if nx and not self._is_expired(key) and key in self.store:
            return False
        if ex is not None and ex <= 0:
            self._evict_key(key)
            return True
        self.store[key] = value
        self._touch_store(key)
        if ex is not None:
            self._expiry[key] = time.monotonic() + ex
        else:
            # Clear any previous TTL so overwriting without ex persists as in Redis.
            self._expiry.pop(key, None)
        self._enforce_capacity()
        return True

    async def getdel(self, key: str) -> Any:
        if self._is_expired(key):
            return None
        val = self.store.pop(key, None)
        self._expiry.pop(key, None)
        return val

    async def setex(self, key: str, ttl: int, value: Any) -> bool:
        if ttl <= 0:
            self._evict_key(key)
            return True
        self.store[key] = value
        self._touch_store(key)
        self._expiry[key] = time.monotonic() + ttl
        self._enforce_capacity()
        return True

    async def delete(self, *keys: str) -> int:
        deleted = 0
        for key in keys:
            existed = (
                key in self.store
                or key in self.hash_store
                or key in self.sorted_sets
                or key in self.set_store
                or key in self.list_store
            )
            self._evict_key(key)
            if existed:
                deleted += 1
        return deleted

    async def unlink(self, *keys: str) -> int:
        return await self.delete(*keys)

    async def exists(self, *keys: str) -> int:
        count = 0
        for key in keys:
            if self._is_expired(key):
                continue
            if (
                key in self.store
                or key in self.hash_store
                or key in self.sorted_sets
                or key in self.set_store
                or key in self.list_store
            ):
                count += 1
        return count

    async def scan_iter(
        self, match: str | None = None, count: int = 100
    ) -> AsyncIterator[str]:
        _ = count
        self._prune_expired()
        all_keys = (
            set(self.store)
            | set(self.hash_store)
            | set(self.sorted_sets)
            | set(self.set_store)
            | set(self.list_store)
        )
        for key in sorted(all_keys):
            if match is None or fnmatch.fnmatchcase(key, match):
                yield key

    async def info(self) -> dict[str, Any]:
        self._prune_expired()
        return {
            "redis_version": "in-memory",
            "uptime_in_seconds": 0,
            "used_memory": 0,
            "connected_clients": 0,
            "keys": (
                len(self.store)
                + len(self.hash_store)
                + len(self.sorted_sets)
                + len(self.set_store)
                + len(self.list_store)
            ),
        }

    async def smembers(self, key: str) -> set[str]:
        if self._is_expired(key):
            return set()
        return set(self.set_store.get(key, set()))

    async def sadd(self, key: str, *values: str) -> int:
        self._is_expired(key)
        bucket = self.set_store.setdefault(key, set())
        before = len(bucket)
        bucket.update(values)
        self._enforce_capacity()
        return len(bucket) - before

    async def srem(self, key: str, *values: str) -> int:
        if self._is_expired(key):
            return 0
        bucket = self.set_store.setdefault(key, set())
        removed = 0
        for value in values:
            if value in bucket:
                bucket.remove(value)
                removed += 1
        return removed

    async def hincrby(self, key: str, field: str, amount: int = 1) -> int:
        self._is_expired(key)
        bucket = self.hash_store.setdefault(key, {})
        bucket[field] = bucket.get(field, 0) + amount
        self._enforce_capacity()
        return bucket[field]

    async def hdel(self, key: str, *fields: str) -> int:
        if self._is_expired(key):
            return 0
        bucket = self.hash_store.get(key)
        if not bucket:
            return 0
        removed = 0
        for field in fields:
            if field in bucket:
                del bucket[field]
                removed += 1
        if not bucket:
            self.hash_store.pop(key, None)
        return removed

    async def zrem(self, key: str, *members: str) -> int:
        if self._is_expired(key):
            return 0
        bucket = self.sorted_sets.get(key)
        if not bucket:
            return 0
        removed = 0
        for member in members:
            if member in bucket:
                del bucket[member]
                removed += 1
        if not bucket:
            self.sorted_sets.pop(key, None)
        return removed

    async def zremrangebyscore(self, key: str, min_score: str | float, max_score: float) -> int:
        if self._is_expired(key):
            return 0
        bucket = self.sorted_sets.setdefault(key, {})
        lower = float("-inf") if min_score == "-inf" else float(min_score)
        to_delete = [member for member, score in bucket.items() if lower <= score <= max_score]
        for member in to_delete:
            del bucket[member]
        return len(to_delete)

    async def zadd(self, key: str, mapping: dict[str, float]) -> int:
        self._is_expired(key)
        bucket = self.sorted_sets.setdefault(key, {})
        added = 0
        for member, score in mapping.items():
            if member not in bucket:
                added += 1
            bucket[member] = score
        self._enforce_capacity()
        return added

    async def zcard(self, key: str) -> int:
        if self._is_expired(key):
            return 0
        return len(self.sorted_sets.get(key, {}))

    async def expire(self, key: str, ttl: int) -> bool:
        exists = (
            key in self.store
            or key in self.hash_store
            or key in self.sorted_sets
            or key in self.set_store
            or key in self.list_store
        )
        if not exists:
            return False
        if ttl <= 0:
            self._evict_key(key)
            return True
        self._expiry[key] = time.monotonic() + ttl
        return True

    async def zrange(self, key: str, start: int, end: int, withscores: bool = False) -> list[Any]:
        if self._is_expired(key):
            return []
        items = sorted(self.sorted_sets.get(key, {}).items(), key=lambda item: item[1])
        if end == -1:
            selected = items[start:]
        else:
            selected = items[start : end + 1]
        if withscores:
            return selected
        return [member for member, _ in selected]

    async def lpush(self, key: str, *values: Any) -> int:
        self._is_expired(key)
        bucket = self.list_store.setdefault(key, [])
        for val in values:
            bucket.insert(0, val)
        self._enforce_capacity()
        return len(bucket)

    async def lrange(self, key: str, start: int, end: int) -> list[Any]:
        if self._is_expired(key):
            return []
        bucket = self.list_store.get(key, [])
        if end == -1:
            return list(bucket[start:])
        return list(bucket[start : end + 1])

    async def ltrim(self, key: str, start: int, end: int) -> bool:
        if key not in self.list_store:
            return True
        bucket = self.list_store[key]
        if end == -1:
            self.list_store[key] = bucket[start:]
        else:
            self.list_store[key] = bucket[start : end + 1]
        return True

    async def lrem(self, key: str, count: int, value: Any) -> int:
        bucket = self.list_store.get(key)
        if not bucket:
            return 0
        removed = 0
        if count == 0:
            new_bucket = [item for item in bucket if item != value]
            removed = len(bucket) - len(new_bucket)
            self.list_store[key] = new_bucket
        else:
            target = abs(count)
            new_bucket = []
            for item in bucket:
                if item == value and removed < target:
                    removed += 1
                    continue
                new_bucket.append(item)
            self.list_store[key] = new_bucket
        return removed

    def pipeline(self) -> InMemoryPipeline:
        return InMemoryPipeline(self)

    async def publish(self, channel: str, message: str) -> int:
        count = 0
        for ps in list(self.active_pubsubs):
            if channel in ps.subscribed_channels:
                await ps.queue.put({"type": "message", "channel": channel, "data": message})
                count += 1
        return count

    def pubsub(self) -> InMemoryPubSub:
        return InMemoryPubSub(self)

    async def ping(self) -> bool:
        return True

    async def close(self) -> None:
        self.store.clear()
        self._expiry.clear()
        self.hash_store.clear()
        self.sorted_sets.clear()
        self.set_store.clear()
        self.list_store.clear()
        self.active_pubsubs.clear()


class InMemoryPipeline:
    def __init__(self, cache: InMemoryCache):
        self.cache = cache
        self.operations: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def zremrangebyscore(self, *args: Any, **kwargs: Any) -> InMemoryPipeline:
        self.operations.append(("zremrangebyscore", args, kwargs))
        return self

    def zadd(self, *args: Any, **kwargs: Any) -> InMemoryPipeline:
        self.operations.append(("zadd", args, kwargs))
        return self

    def zcard(self, *args: Any, **kwargs: Any) -> InMemoryPipeline:
        self.operations.append(("zcard", args, kwargs))
        return self

    def expire(self, *args: Any, **kwargs: Any) -> InMemoryPipeline:
        self.operations.append(("expire", args, kwargs))
        return self

    async def execute(self) -> list[Any]:
        results: list[Any] = []
        for method_name, args, kwargs in self.operations:
            method = getattr(self.cache, method_name)
            results.append(await method(*args, **kwargs))
        self.operations.clear()
        return results


@dataclass
class _LoopRedisState:
    pool: ConnectionPool | None = None
    client: Redis | InMemoryCache | None = None
    lock: asyncio.Lock | None = None
    last_ping_mono: float = 0.0
    fallback_until_mono: float = 0.0


# Bind Redis pools/clients per running event loop so asyncio.run() workers,
# Celery hooks, and pytest tests never share async sockets across loops.
_loop_states: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, _LoopRedisState] = (
    weakref.WeakKeyDictionary()
)
# Shared fallback instance used when REDIS_URL is unset so in-memory caches
# remain consistent across helper loops within the same process.
_shared_fallback_cache: InMemoryCache | None = None
# Backward-compatible module-level pointers reflecting the most recent loop.
_redis_pool: ConnectionPool | None = None
_redis_client: Redis | InMemoryCache | None = None
_last_ping_mono: float = 0.0
_fallback_until_mono: float = 0.0
_HEALTH_PING_INTERVAL_SECONDS: float = 30.0


def _get_loop_state() -> _LoopRedisState:
    loop = asyncio.get_running_loop()
    state = _loop_states.get(loop)
    if state is None:
        state = _LoopRedisState(lock=asyncio.Lock())
        _loop_states[loop] = state
    elif state.lock is None:
        state.lock = asyncio.Lock()
    return state


def _get_redis_lock() -> asyncio.Lock:
    state = _get_loop_state()
    assert state.lock is not None
    return state.lock


def _get_fallback_cache() -> InMemoryCache:
    global _shared_fallback_cache
    if _shared_fallback_cache is None:
        _shared_fallback_cache = InMemoryCache()
    return _shared_fallback_cache


async def _disconnect_pool(pool: ConnectionPool | None) -> None:
    if pool is None:
        return
    try:
        await pool.disconnect()
    except Exception:
        pass


async def _redis_pool_singleton() -> Redis:
    """Get or create a per-event-loop Redis connection pool.

    Uses per-event-loop state + locking, throttled health PINGs, and
    cooldown-based recovery so a transient Redis outage does not permanently
    pin the worker to ``InMemoryCache``, and separate event loops never collide.
    """
    global _redis_client, _redis_pool, _last_ping_mono, _fallback_until_mono

    current_settings = get_settings()
    redis_url = current_settings.REDIS_URL
    state = _get_loop_state()
    now = time.monotonic()
    client = state.client
    if client is not None:
        if isinstance(client, InMemoryCache):
            if not redis_url or now < state.fallback_until_mono:
                return client  # type: ignore[return-value]
        elif now - state.last_ping_mono < _HEALTH_PING_INTERVAL_SECONDS:
            return client  # type: ignore[return-value]
        else:
            try:
                await client.ping()
                state.last_ping_mono = now
                _last_ping_mono = now
                return client  # type: ignore[return-value]
            except Exception:
                # Re-enter lock to rotate pool cleanly
                pass

    assert state.lock is not None
    async with state.lock:
        now = time.monotonic()
        current_settings = get_settings()
        redis_url = current_settings.REDIS_URL
        client = state.client
        if client is not None:
            if isinstance(client, InMemoryCache):
                if not redis_url or now < state.fallback_until_mono:
                    return client  # type: ignore[return-value]
            elif now - state.last_ping_mono < _HEALTH_PING_INTERVAL_SECONDS:
                return client  # type: ignore[return-value]
            else:
                try:
                    await client.ping()
                    state.last_ping_mono = now
                    _last_ping_mono = now
                    return client  # type: ignore[return-value]
                except Exception:
                    old_pool = state.pool
                    state.client = None
                    state.pool = None
                    state.last_ping_mono = 0.0
                    _redis_client = None
                    _redis_pool = None
                    _last_ping_mono = 0.0
                    await _disconnect_pool(old_pool)

        if not redis_url:
            logger.info("REDIS_URL not configured, using in-memory cache")
            fallback = _get_fallback_cache()
            state.client = fallback
            state.fallback_until_mono = float("inf")
            _redis_client = fallback
            _fallback_until_mono = float("inf")
            return fallback  # type: ignore[return-value]

        new_pool: ConnectionPool | None = None
        try:
            connect_timeout = float(getattr(current_settings, "REDIS_CONNECT_TIMEOUT", 1.0))
            socket_timeout = float(getattr(current_settings, "REDIS_SOCKET_TIMEOUT", 2.0))
            new_pool = ConnectionPool.from_url(
                redis_url,
                max_connections=current_settings.REDIS_MAX_CONNECTIONS,
                decode_responses=True,
                socket_connect_timeout=connect_timeout,
                socket_timeout=socket_timeout,
                socket_keepalive=True,
                retry_on_timeout=True,
                health_check_interval=30,
            )
            new_client = Redis(connection_pool=new_pool)

            # Test connection
            await new_client.ping()
            old_pool = state.pool
            state.pool = new_pool
            state.client = new_client
            state.last_ping_mono = time.monotonic()
            state.fallback_until_mono = 0.0
            _redis_pool = new_pool
            _redis_client = new_client
            _last_ping_mono = state.last_ping_mono
            _fallback_until_mono = 0.0
            if old_pool is not None and old_pool is not new_pool:
                await _disconnect_pool(old_pool)

            logger.info(
                "redis_client_initialized",
                redis_url=redis_url.split("@")[1] if "@" in redis_url else "***",
                max_connections=current_settings.REDIS_MAX_CONNECTIONS,
            )
            return new_client

        except Exception as e:
            await _disconnect_pool(new_pool)
            retry_after = float(getattr(current_settings, "REDIS_FALLBACK_RETRY_SECONDS", 15.0))
            logger.warning(
                "Redis connection failed, falling back to in-memory cache for %.0fs: %s",
                retry_after,
                str(e),
            )
            fallback = state.client if isinstance(state.client, InMemoryCache) else _get_fallback_cache()
            state.client = fallback
            state.last_ping_mono = 0.0
            state.fallback_until_mono = time.monotonic() + retry_after
            _redis_client = fallback
            _last_ping_mono = 0.0
            _fallback_until_mono = state.fallback_until_mono
            return fallback  # type: ignore[return-value]


async def create_pubsub_client() -> Redis | InMemoryCache:
    """Create a dedicated Redis client for long-lived Pub/Sub subscriptions.

    Uses ``socket_timeout=None`` so blocking ``get_message`` calls never trip
    the short command timeout configured on the main cache pool.
    """
    current_settings = get_settings()
    if not current_settings.REDIS_URL:
        return await _redis_pool_singleton()
    connect_timeout = float(getattr(current_settings, "REDIS_CONNECT_TIMEOUT", 1.0))
    return Redis.from_url(
        current_settings.REDIS_URL,
        decode_responses=True,
        socket_connect_timeout=connect_timeout,
        socket_timeout=None,
        socket_keepalive=True,
        health_check_interval=30,
    )


async def get_redis_client() -> Redis:
    """Get Redis async client (alias for _redis_pool_singleton).

    Provides clean API for getting Redis client in dependency injection.

    Returns:
        Redis: Async Redis client.

    Raises:
        ConnectionError: If unable to connect.

    Example:
        from app.core.dependencies import get_redis

        @app.get("/cache")
        async def get_cache(redis: Annotated[Redis, Depends(get_redis)]):
            value = await redis.get("key")
            return value
    """
    return await _redis_pool_singleton()


async def get_redis() -> Redis:
    """Compatibility alias for legacy imports expecting get_redis."""
    return await get_redis_client()


async def close_redis() -> None:
    """Close Redis connection pool for the active event loop.

    Should be called during application shutdown.
    """
    global _redis_client, _redis_pool, _last_ping_mono, _fallback_until_mono

    try:
        state = _get_loop_state()
        client = state.client
        pool = state.pool
        state.client = None
        state.pool = None
        state.last_ping_mono = 0.0
        state.fallback_until_mono = 0.0
    except RuntimeError:
        client = _redis_client
        pool = _redis_pool

    _redis_client = None
    _redis_pool = None
    _last_ping_mono = 0.0
    _fallback_until_mono = 0.0

    try:
        if client and not isinstance(client, InMemoryCache):
            await client.aclose()
            logger.info("redis_client_closed")
    except Exception as e:
        logger.warning("redis_close_error: %s", str(e))
    finally:
        await _disconnect_pool(pool)


# ─── Cache Helpers ────────────────────────────────────────────────────────
async def cache_get(
    redis: Redis,
    key: str,
    default: Any = None,
) -> Any:
    """Get value from Redis cache with JSON deserialization.

    Args:
        redis: Redis client instance.
        key: Cache key.
        default: Default value if key doesn't exist.

    Returns:
        The cached value (JSON-deserialized) or default.

    Raises:
        None: Exceptions are logged and default is returned.

    Example:
        value = await cache_get(redis, "user:123", default={})
    """
    try:
        value = await redis.get(key)
        if value is None:
            return default

        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value  # Return as string if not JSON

    except Exception as e:
        logger.warning("cache_get_error key=%s error=%s", key, str(e))
        return default


async def cache_set(
    redis: Redis,
    key: str,
    value: Any,
    ttl: timedelta | int | float | None = None,
) -> bool:
    """Set value in Redis cache with JSON serialization.

    Args:
        redis: Redis client instance.
        key: Cache key.
        value: Value to cache (JSON-serialized with ``default=str`` for dict/list).
        ttl: Time-to-live duration (timedelta or seconds; None = no expiration).

    Returns:
        bool: True if set successfully, False otherwise.
    """
    try:
        # Serialize value
        if isinstance(value, (dict, list)):
            serialized = json.dumps(value, default=str)
        else:
            serialized = str(value)

        # Set with or without TTL
        if ttl is not None:
            ttl_seconds = int(ttl.total_seconds()) if isinstance(ttl, timedelta) else int(ttl)
            if ttl_seconds <= 0:
                return False
            result = await redis.setex(key, ttl_seconds, serialized)
        else:
            result = await redis.set(key, serialized)

        return bool(result)

    except Exception as e:
        logger.warning("cache_set_error key=%s error=%s", key, str(e))
        return False


async def cache_delete(redis: Redis, key: str) -> bool:
    """Delete value from Redis cache.

    Args:
        redis: Redis client instance.
        key: Cache key to delete.

    Returns:
        bool: True if key existed and was deleted.

    Raises:
        None: Exceptions are logged and False is returned.
    """
    try:
        result = await redis.delete(key)
        return bool(result)
    except Exception as e:
        logger.warning("cache_delete_error key=%s error=%s", key, str(e))
        return False


async def cache_exists(redis: Redis, key: str) -> bool:
    """Check if key exists in Redis cache.

    Args:
        redis: Redis client instance.
        key: Cache key to check.

    Returns:
        bool: True if key exists.

    Raises:
        None: Exceptions are logged and False is returned.
    """
    try:
        result = await redis.exists(key)
        return bool(result)
    except Exception as e:
        logger.warning("cache_exists_error key=%s error=%s", key, str(e))
        return False


# Sensible default TTLs (seconds) for hot read paths.
CACHE_TTL_QUOTE: int = 15
CACHE_TTL_WATCHLIST: int = 60
CACHE_TTL_MARKET_STATUS: int = 15
CACHE_TTL_SCREENER: int = 30


async def get_or_set_json(
    key: str,
    ttl: int | float | timedelta,
    loader: Callable[[], Awaitable[Any]],
) -> Any:
    """Cache-aside helper that reads/writes JSON via the loop-bound Redis client.

    Falls back cleanly to calling ``loader()`` if Redis fails.
    """
    ttl_seconds = int(ttl.total_seconds()) if isinstance(ttl, timedelta) else int(ttl)
    try:
        redis = await get_redis_client()
        raw = await redis.get(key)
        if raw is not None:
            if isinstance(raw, (bytes, bytearray)):
                raw = raw.decode("utf-8", errors="replace")
            if isinstance(raw, str):
                return json.loads(raw)
            return raw
    except Exception as exc:
        logger.debug("get_or_set_json_read_error key=%s error=%s", key, exc)

    value = await loader()
    if value is not None and ttl_seconds > 0:
        try:
            redis = await get_redis_client()
            await redis.setex(key, ttl_seconds, json.dumps(value, default=str))
        except Exception as exc:
            logger.debug("get_or_set_json_write_error key=%s error=%s", key, exc)
    return value


async def invalidate_pattern(prefix: str) -> int:
    """Delete keys matching ``prefix`` (appends ``*`` if no glob is present).

    Uses ``SCAN`` iteration (never ``KEYS *``) and deletes in chunks of 100.
    """
    pattern = prefix if any(ch in prefix for ch in ("*", "?", "[")) else f"{prefix}*"
    deleted = 0
    try:
        redis = await get_redis_client()
        batch: list[str] = []
        async for key in redis.scan_iter(match=pattern, count=200):
            batch.append(key.decode("utf-8") if isinstance(key, bytes) else str(key))
            if len(batch) >= 100:
                deleted += int(await redis.delete(*batch))
                batch.clear()
        if batch:
            deleted += int(await redis.delete(*batch))
    except Exception as exc:
        logger.debug("invalidate_pattern_error pattern=%s error=%s", pattern, exc)
    return deleted


# ─── Publish/Subscribe Helpers ────────────────────────────────────────────
async def publish_message(
    redis: Redis,
    channel: str,
    message: dict[str, Any],
) -> int:
    """Publish message to Redis Pub/Sub channel.

    Args:
        redis: Redis client instance.
        channel: Channel name to publish to.
        message: Message dict (will be JSON-serialized).

    Returns:
        int: Number of subscribers that received the message.

    Raises:
        None: Exceptions are logged and 0 is returned.

    Example:
        subscribers = await publish_message(
            redis,
            "prices:AAPL",
            {"price": 150.25, "timestamp": 1234567890}
        )
    """
    try:
        serialized = json.dumps(message, default=str)
        count = await redis.publish(channel, serialized)
        logger.debug(
            "message_published",
            channel=channel,
            subscribers=count,
            message_size=len(serialized),
        )
        return count
    except Exception as e:
        logger.warning("publish_message_error channel=%s error=%s", channel, str(e))
        return 0


# ─── Health Check ────────────────────────────────────────────────────────
async def get_redis_health() -> dict[str, Any]:
    """Check Redis server health and pool status.

    Args:
        None

    Returns:
        dict: {
            "connected": bool,
            "server_info": dict or str,
            "memory_used_mb": float,
            "connected_clients": int,
        }

    Raises:
        None: Returns partial health info even if checks fail.
    """
    health = {
        "connected": False,
        "server_info": None,
        "memory_used_mb": 0,
        "connected_clients": 0,
    }

    try:
        redis = await _redis_pool_singleton()
        if isinstance(redis, InMemoryCache):
            health["connected"] = False
            health["mode"] = "in_memory_fallback"
            return health
        await redis.ping()
        health["connected"] = True
        health["mode"] = "redis"

        # Get server info
        info = await redis.info()
        if info:
            health["server_info"] = {
                "redis_version": info.get("redis_version"),
                "uptime_seconds": info.get("uptime_in_seconds"),
            }
            # Memory is in bytes
            memory_bytes = info.get("used_memory", 0)
            health["memory_used_mb"] = round(memory_bytes / (1024 * 1024), 2)
            health["connected_clients"] = info.get("connected_clients", 0)

    except Exception as e:
        logger.warning("redis_health_check_error: %s", str(e))

    return health
