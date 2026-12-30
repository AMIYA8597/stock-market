"""Centralized Redis cache-aside layer for the NeuroQuant backend.

Provides a single source of truth for:
- Versioned, namespaced cache keys (``nq:v1:...``)
- Conservative domain TTL policies
- Async cache-aside ``get_or_set`` with per-key singleflight coalescing
  (thundering-herd protection) and event-loop-safe in-flight tracking
- Batch ``delete`` / ``SCAN``-based pattern invalidation (never ``KEYS *``)
- Domain invalidation hooks for write paths and background workers
- Lightweight in-process cache hit/miss/error/invalidation counters

Gracefully degrades on Redis errors and works identically with the bounded
``InMemoryCache`` fallback when ``REDIS_URL`` is unset or unreachable.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Final

from app.core.logging import get_logger
from app.database.redis_client import get_redis_client

logger = get_logger(__name__)

CACHE_KEY_PREFIX: Final[str] = "nq:v1"
DEFAULT_MAX_VALUE_BYTES: Final[int] = 1_048_576  # 1 MiB safety cap per key
_SCAN_BATCH_SIZE: Final[int] = 200
_DELETE_CHUNK_SIZE: Final[int] = 100


class _CacheMissType:
    """Sentinel distinguishing a cache miss from a cached ``None`` value."""

    def __repr__(self) -> str:
        return "CACHE_MISS"


CACHE_MISS: Final[_CacheMissType] = _CacheMissType()


class CacheTTL:
    """Centralized TTL policy (seconds) for cached hot read paths."""

    MARKET_INDICES: Final[int] = 15
    MARKET_MOVERS: Final[int] = 30
    MARKET_HEATMAP: Final[int] = 30
    MARKET_GLOBAL_CONTEXT: Final[int] = 30
    MARKET_STATUS: Final[int] = 15
    MARKET_UNIVERSE: Final[int] = 300

    BLOG_LIST: Final[int] = 300
    BLOG_POST: Final[int] = 300

    PAYMENTS_PLANS: Final[int] = 600
    PAYMENTS_SUBSCRIPTION: Final[int] = 60

    WATCHLIST: Final[int] = 60

    ALERTS_LIST: Final[int] = 30
    ALERTS_HISTORY: Final[int] = 15

    SCREENER: Final[int] = 30


def _digest_params(params: dict[str, Any]) -> str:
    """Build a stable short SHA-256 hex digest for cache key parameters."""
    canonical = json.dumps(params, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


class CacheKey:
    """Canonical namespaced cache key builders."""

    @staticmethod
    def market_indices() -> str:
        return f"{CACHE_KEY_PREFIX}:market:indices"

    @staticmethod
    def market_movers(exchange: str, mover_type: str) -> str:
        return f"{CACHE_KEY_PREFIX}:market:movers:{exchange.upper()}:{mover_type.lower()}"

    @staticmethod
    def market_heatmap(exchange: str, metric: str) -> str:
        return f"{CACHE_KEY_PREFIX}:market:heatmap:{exchange.upper()}:{metric.lower()}"

    @staticmethod
    def market_universe(limit: int, offset: int) -> str:
        return f"{CACHE_KEY_PREFIX}:market:universe:{limit}:{offset}"

    @staticmethod
    def market_global_context() -> str:
        return f"{CACHE_KEY_PREFIX}:market:global_context"

    @staticmethod
    def market_status() -> str:
        return f"{CACHE_KEY_PREFIX}:market:status"

    @staticmethod
    def blog_list(limit: int, offset: int = 0) -> str:
        return f"{CACHE_KEY_PREFIX}:blog:list:{limit}:{offset}"

    @staticmethod
    def blog_post(slug: str) -> str:
        return f"{CACHE_KEY_PREFIX}:blog:post:{slug}"

    @staticmethod
    def payments_plans() -> str:
        return f"{CACHE_KEY_PREFIX}:payments:plans"

    @staticmethod
    def payments_subscription(org_id: str) -> str:
        return f"{CACHE_KEY_PREFIX}:payments:sub:{org_id}"

    @staticmethod
    def watchlist(user_id: str, list_id: int) -> str:
        return f"{CACHE_KEY_PREFIX}:watchlist:{user_id}:{list_id}"

    @staticmethod
    def alerts_list(org_id: str, limit: int = 50, offset: int = 0) -> str:
        return f"{CACHE_KEY_PREFIX}:alerts:list:{org_id}:{limit}:{offset}"

    @staticmethod
    def alerts_history(org_id: str, limit: int, offset: int = 0) -> str:
        return f"{CACHE_KEY_PREFIX}:alerts:history:{org_id}:{limit}:{offset}"

    @staticmethod
    def screener(params: dict[str, Any]) -> str:
        return f"{CACHE_KEY_PREFIX}:screener:{_digest_params(params)}"


@dataclass
class CacheStats:
    """Lightweight in-process counters for cache observability."""

    hits: int = 0
    misses: int = 0
    sets: int = 0
    skipped: int = 0
    errors: int = 0
    invalidations: int = 0
    coalesced: int = 0

    def as_dict(self) -> dict[str, Any]:
        total_reads = self.hits + self.misses
        return {
            "hits": self.hits,
            "misses": self.misses,
            "hit_rate": round(self.hits / total_reads, 4) if total_reads > 0 else None,
            "sets": self.sets,
            "skipped": self.skipped,
            "errors": self.errors,
            "invalidations": self.invalidations,
            "coalesced": self.coalesced,
        }

    def reset(self) -> None:
        self.hits = 0
        self.misses = 0
        self.sets = 0
        self.skipped = 0
        self.errors = 0
        self.invalidations = 0
        self.coalesced = 0


class CacheService:
    """Centralized async Redis cache-aside service with singleflight coalescing."""

    def __init__(
        self,
        max_value_bytes: int = DEFAULT_MAX_VALUE_BYTES,
        client_factory: Callable[[], Awaitable[Any]] | None = None,
    ) -> None:
        self.max_value_bytes = max_value_bytes
        self._client_factory = client_factory
        self._inflight: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Future[Any]]] = {}
        self.stats = CacheStats()

    async def _get_client(self) -> Any:
        if self._client_factory is not None:
            return await self._client_factory()
        return await get_redis_client()

    async def get(self, key: str) -> Any:
        """Fetch and JSON-deserialize *key*, returning ``CACHE_MISS`` on miss/error."""
        from app.core.telemetry import start_span

        with start_span("cache.get", kind="client", attributes={"db.system": "redis"}) as span:
            try:
                client = await self._get_client()
                raw = await client.get(key)
            except Exception as exc:
                self.stats.errors += 1
                logger.warning("cache_service_get_error", key=key, error=str(exc))
                return CACHE_MISS

            if raw is None:
                self.stats.misses += 1
                span.set_attribute("cache.hit", False)
                return CACHE_MISS

            try:
                value = json.loads(raw) if isinstance(raw, (str, bytes, bytearray)) else raw
            except (TypeError, ValueError) as exc:
                self.stats.errors += 1
                logger.warning("cache_service_decode_error", key=key, error=str(exc))
                return CACHE_MISS

            self.stats.hits += 1
            span.set_attribute("cache.hit", True)
            return value

    async def set(self, key: str, value: Any, ttl_seconds: int) -> bool:
        """JSON-serialize and store *value* with a positive TTL."""
        if ttl_seconds <= 0:
            return False

        try:
            serialized = json.dumps(value, default=str, separators=(",", ":"))
        except (TypeError, ValueError) as exc:
            self.stats.errors += 1
            logger.warning("cache_service_encode_error", key=key, error=str(exc))
            return False

        encoded_size = len(serialized.encode("utf-8"))
        if encoded_size > self.max_value_bytes:
            self.stats.skipped += 1
            logger.warning(
                "cache_service_value_too_large",
                key=key,
                bytes=encoded_size,
                limit=self.max_value_bytes,
            )
            return False

        # Apply small positive TTL jitter (up to +10%) on longer-lived keys to
        # spread expirations and prevent synchronized cache stampedes at scale.
        effective_ttl = int(ttl_seconds)
        if effective_ttl >= 30:
            effective_ttl += random.randint(0, max(1, effective_ttl // 10))

        from app.core.telemetry import start_span

        with start_span("cache.set", kind="client", attributes={"db.system": "redis"}):
            try:
                client = await self._get_client()
                await client.setex(key, effective_ttl, serialized)
                self.stats.sets += 1
                return True
            except Exception as exc:
                self.stats.errors += 1
                logger.warning("cache_service_set_error", key=key, error=str(exc))
                return False

    async def get_or_set[T](
        self,
        key: str,
        loader: Callable[[], Awaitable[T]],
        ttl_seconds: int,
        *,
        cache_none: bool = False,
        should_cache: Callable[[T], bool] | None = None,
    ) -> T:
        """Return cached value for *key*, or compute via *loader* with singleflight.

        Concurrent misses for the same *key* on the same event loop share a
        single ``loader()`` invocation to prevent thundering herds. Loader
        exceptions propagate to all waiters and never poison the cache.
        """
        cached = await self.get(key)
        if cached is not CACHE_MISS:
            return cached  # type: ignore[no-any-return]

        loop = asyncio.get_running_loop()
        existing = self._inflight.get(key)
        if existing is not None and existing[0] is loop and not existing[1].done():
            self.stats.coalesced += 1
            return await asyncio.shield(existing[1])  # type: ignore[no-any-return]

        fut: asyncio.Future[Any] = loop.create_future()
        # Prevent "Future exception was never retrieved" when no other waiter joined.
        fut.add_done_callback(lambda f: None if f.cancelled() else f.exception())
        self._inflight[key] = (loop, fut)
        try:
            value = await loader()
            allow_store = (value is not None or cache_none) and (
                should_cache(value) if should_cache is not None else True
            )
            if allow_store:
                await self.set(key, value, ttl_seconds)
            else:
                self.stats.skipped += 1
            if not fut.done():
                fut.set_result(value)
            return value
        except BaseException as exc:
            if not fut.done():
                fut.set_exception(exc)
            raise
        finally:
            current = self._inflight.get(key)
            if current is not None and current[1] is fut:
                self._inflight.pop(key, None)

    async def delete(self, *keys: str) -> int:
        """Delete one or more exact keys (prefers non-blocking ``UNLINK``)."""
        valid_keys = [k for k in keys if k]
        if not valid_keys:
            return 0
        try:
            client = await self._get_client()
            unlink = getattr(client, "unlink", None)
            if callable(unlink):
                deleted = int(await unlink(*valid_keys))
            else:
                deleted = int(await client.delete(*valid_keys))
            self.stats.invalidations += deleted
            return deleted
        except Exception as exc:
            self.stats.errors += 1
            logger.warning("cache_service_delete_error", keys=valid_keys, error=str(exc))
            return 0

    async def invalidate_pattern(self, pattern: str) -> int:
        """Delete all keys matching glob *pattern* via ``SCAN`` (never ``KEYS *``)."""
        deleted_total = 0
        try:
            client = await self._get_client()
            batch: list[str] = []
            async for key in client.scan_iter(match=pattern, count=_SCAN_BATCH_SIZE):
                batch.append(str(key))
                if len(batch) >= _DELETE_CHUNK_SIZE:
                    deleted_total += await self.delete(*batch)
                    batch.clear()
            if batch:
                deleted_total += await self.delete(*batch)
        except Exception as exc:
            self.stats.errors += 1
            logger.warning("cache_service_invalidate_pattern_error", pattern=pattern, error=str(exc))
        return deleted_total

    def reset_state(self) -> None:
        """Clear in-process counters and in-flight tracking (intended for tests)."""
        self._inflight.clear()
        self.stats.reset()


default_cache = CacheService()


# ─── Module-Level Convenience API ──────────────────────────────────────────

async def cached_get(key: str) -> Any:
    return await default_cache.get(key)


async def cached_set(key: str, value: Any, ttl_seconds: int) -> bool:
    return await default_cache.set(key, value, ttl_seconds)


async def get_or_set[T](
    key: str,
    loader: Callable[[], Awaitable[T]],
    ttl_seconds: int,
    *,
    cache_none: bool = False,
    should_cache: Callable[[T], bool] | None = None,
) -> T:
    return await default_cache.get_or_set(
        key,
        loader,
        ttl_seconds,
        cache_none=cache_none,
        should_cache=should_cache,
    )


async def delete_keys(*keys: str) -> int:
    return await default_cache.delete(*keys)


async def invalidate_pattern(pattern: str) -> int:
    return await default_cache.invalidate_pattern(pattern)


def get_cache_stats() -> dict[str, Any]:
    return default_cache.stats.as_dict()


# ─── Domain Invalidation Hooks ─────────────────────────────────────────────

async def invalidate_blog(slug: str | None = None) -> int:
    """Invalidate blog list caches and optionally a single post."""
    deleted = 0
    if slug:
        deleted += await default_cache.delete(CacheKey.blog_post(slug))
    deleted += await default_cache.invalidate_pattern(f"{CACHE_KEY_PREFIX}:blog:list:*")
    return deleted


async def invalidate_market_universe() -> int:
    """Invalidate all paginated instrument universe entries."""
    return await default_cache.invalidate_pattern(f"{CACHE_KEY_PREFIX}:market:universe:*")


async def invalidate_market_snapshots() -> int:
    """Invalidate cached indices, global context, movers, and heatmap views."""
    deleted = await default_cache.delete(
        CacheKey.market_indices(),
        CacheKey.market_global_context(),
    )
    deleted += await default_cache.invalidate_pattern(f"{CACHE_KEY_PREFIX}:market:movers:*")
    deleted += await default_cache.invalidate_pattern(f"{CACHE_KEY_PREFIX}:market:heatmap:*")
    return deleted


async def invalidate_subscription(org_id: str | None) -> int:
    """Invalidate cached active subscription for an organization."""
    if not org_id:
        return 0
    return await default_cache.delete(CacheKey.payments_subscription(str(org_id)))


async def invalidate_watchlist(user_id: str, list_id: int | None = None) -> int:
    """Invalidate a user's watchlist cache (single tab or all tabs)."""
    if list_id is not None:
        return await default_cache.delete(CacheKey.watchlist(str(user_id), list_id))
    return await default_cache.invalidate_pattern(f"{CACHE_KEY_PREFIX}:watchlist:{user_id}:*")


async def invalidate_alerts(org_id: str | None) -> int:
    """Invalidate cached alert definitions and history for an organization."""
    if not org_id:
        return 0
    oid = str(org_id)
    deleted = await default_cache.invalidate_pattern(f"{CACHE_KEY_PREFIX}:alerts:list:{oid}:*")
    deleted += await default_cache.invalidate_pattern(f"{CACHE_KEY_PREFIX}:alerts:history:{oid}:*")
    return deleted
