"""Unit tests for the centralized Redis cache layer and hardened InMemoryCache."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import pytest

from app.core import cache as cache_mod
from app.core.cache import (
    CACHE_MISS,
    CacheKey,
    CacheService,
    invalidate_alerts,
    invalidate_blog,
    invalidate_market_snapshots,
    invalidate_market_universe,
    invalidate_subscription,
    invalidate_watchlist,
)
from app.database import redis_client as rc
from app.database.redis_client import InMemoryCache, cache_set


@pytest.fixture
def mem_cache() -> InMemoryCache:
    return InMemoryCache(max_keys=5)


@pytest.fixture
def cache_service(mem_cache: InMemoryCache) -> CacheService:
    async def _factory() -> InMemoryCache:
        return mem_cache

    return CacheService(max_value_bytes=1024, client_factory=_factory)


@pytest.mark.asyncio
async def test_in_memory_cache_lru_and_ttl_semantics(mem_cache: InMemoryCache) -> None:
    # Clearing TTL on overwrite without ex
    await mem_cache.set("k", "v1", ex=60)
    assert "k" in mem_cache._expiry
    await mem_cache.set("k", "v2")
    assert "k" not in mem_cache._expiry
    assert await mem_cache.get("k") == "v2"

    # Non-positive TTL deletes/ignores
    assert await mem_cache.setex("ephemeral", 0, "gone") is True
    assert await mem_cache.get("ephemeral") is None

    # LRU eviction keeps max_keys (5)
    for i in range(6):
        await mem_cache.set(f"item:{i}", i)
    assert len(mem_cache.store) == 5
    # Oldest key "k" should have been evicted
    assert await mem_cache.get("k") is None
    assert await mem_cache.get("item:5") == 5


@pytest.mark.asyncio
async def test_in_memory_expire_applies_to_all_keyspaces(mem_cache: InMemoryCache) -> None:
    await mem_cache.zadd("rl:user1", {"req-1": 1.0})
    assert await mem_cache.expire("rl:user1", 10) is True
    assert "rl:user1" in mem_cache._expiry

    await mem_cache.sadd("set:k", "a")
    assert await mem_cache.expire("set:k", 10) is True

    await mem_cache.hincrby("hash:k", "f", 1)
    assert await mem_cache.expire("hash:k", 10) is True

    # Delete removes expiry across varargs
    deleted = await mem_cache.delete("rl:user1", "set:k", "hash:k", "missing")
    assert deleted == 3
    assert "rl:user1" not in mem_cache._expiry
    assert await mem_cache.exists("rl:user1", "set:k", "hash:k") == 0

    # Expiring immediately with ttl <= 0 evicts sorted set
    await mem_cache.zadd("rl:user2", {"req-2": 2.0})
    assert await mem_cache.expire("rl:user2", 0) is True
    assert await mem_cache.zcard("rl:user2") == 0


@pytest.mark.asyncio
async def test_in_memory_scan_iter_matches_glob(mem_cache: InMemoryCache) -> None:
    await mem_cache.set("nq:v1:blog:list:10", "a")
    await mem_cache.set("nq:v1:blog:list:20", "b")
    await mem_cache.set("nq:v1:blog:post:hello", "c")
    await mem_cache.set("nq:v1:market:indices", "d")

    matched = [k async for k in mem_cache.scan_iter(match="nq:v1:blog:list:*")]
    assert matched == ["nq:v1:blog:list:10", "nq:v1:blog:list:20"]


@pytest.mark.asyncio
async def test_redis_pool_singleton_throttles_health_pings() -> None:
    fake_redis = AsyncMock()
    fake_redis.ping = AsyncMock(return_value=True)

    state = rc._get_loop_state()
    orig_client = state.client
    orig_ping = state.last_ping_mono
    try:
        state.client = fake_redis
        state.last_ping_mono = 100.0
        with patch.object(rc.time, "monotonic", return_value=105.0):
            c1 = await rc._redis_pool_singleton()
            c2 = await rc._redis_pool_singleton()
        assert c1 is fake_redis and c2 is fake_redis
        assert fake_redis.ping.await_count == 0

        with patch.object(rc.time, "monotonic", return_value=140.0):
            await rc._redis_pool_singleton()
        assert fake_redis.ping.await_count == 1
    finally:
        state.client = orig_client
        state.last_ping_mono = orig_ping


@pytest.mark.asyncio
async def test_cache_set_helper_handles_timedelta_int_and_zero(mem_cache: InMemoryCache) -> None:
    assert await cache_set(mem_cache, "a", {"x": Decimal("1.5"), "t": datetime(2026, 1, 1, tzinfo=UTC)}, ttl=timedelta(seconds=30)) is True
    assert await cache_set(mem_cache, "b", {"x": 2}, ttl=30) is True
    assert await cache_set(mem_cache, "c", {"x": 3}, ttl=0) is False
    assert await mem_cache.get("c") is None


@pytest.mark.asyncio
async def test_cache_service_distinguishes_miss_and_none(cache_service: CacheService) -> None:
    assert await cache_service.get("missing") is CACHE_MISS

    await cache_service.set("none_val", None, ttl_seconds=60)
    await cache_service.set("false_val", False, ttl_seconds=60)
    await cache_service.set("zero_val", 0, ttl_seconds=60)
    await cache_service.set("empty_list", [], ttl_seconds=60)

    assert await cache_service.get("none_val") is None
    assert await cache_service.get("false_val") is False
    assert await cache_service.get("zero_val") == 0
    assert await cache_service.get("empty_list") == []


@pytest.mark.asyncio
async def test_cache_service_size_guard_and_ttl_guard(cache_service: CacheService) -> None:
    assert await cache_service.set("too_big", "x" * 2048, ttl_seconds=60) is False
    assert await cache_service.get("too_big") is CACHE_MISS
    assert await cache_service.set("bad_ttl", "ok", ttl_seconds=0) is False
    assert cache_service.stats.skipped == 1


@pytest.mark.asyncio
async def test_get_or_set_singleflight_and_should_cache(cache_service: CacheService) -> None:
    calls = 0

    async def _loader() -> dict[str, int]:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.02)
        return {"value": 42}

    results = await asyncio.gather(
        *[cache_service.get_or_set("k:sf", _loader, ttl_seconds=30) for _ in range(8)]
    )
    assert calls == 1
    assert all(r == {"value": 42} for r in results)
    assert cache_service.stats.coalesced == 7

    # Subsequent call hits cache directly
    hit = await cache_service.get_or_set("k:sf", _loader, ttl_seconds=30)
    assert hit == {"value": 42}
    assert calls == 1

    # should_cache=False skips storing
    empty_calls = 0

    async def _empty_loader() -> dict[str, list]:
        nonlocal empty_calls
        empty_calls += 1
        return {"items": []}

    await cache_service.get_or_set(
        "k:empty", _empty_loader, 30, should_cache=lambda p: bool(p["items"])
    )
    await cache_service.get_or_set(
        "k:empty", _empty_loader, 30, should_cache=lambda p: bool(p["items"])
    )
    assert empty_calls == 2


@pytest.mark.asyncio
async def test_get_or_set_cache_none_and_error_propagation(cache_service: CacheService) -> None:
    calls = 0

    async def _none_loader() -> None:
        nonlocal calls
        calls += 1
        return None

    # Default cache_none=False does not cache None
    assert await cache_service.get_or_set("k:none1", _none_loader, 30) is None
    assert await cache_service.get_or_set("k:none1", _none_loader, 30) is None
    assert calls == 2

    # cache_none=True caches None
    calls = 0
    assert await cache_service.get_or_set("k:none2", _none_loader, 30, cache_none=True) is None
    assert await cache_service.get_or_set("k:none2", _none_loader, 30, cache_none=True) is None
    assert calls == 1

    async def _boom() -> dict[str, int]:
        raise RuntimeError("db down")

    with pytest.raises(RuntimeError, match="db down"):
        await cache_service.get_or_set("k:err", _boom, 30)
    assert await cache_service.get("k:err") is CACHE_MISS


@pytest.mark.asyncio
async def test_cache_service_degrades_gracefully_on_redis_failure() -> None:
    broken = AsyncMock()
    broken.get = AsyncMock(side_effect=ConnectionError("redis down"))
    broken.setex = AsyncMock(side_effect=ConnectionError("redis down"))
    broken.unlink = AsyncMock(side_effect=ConnectionError("redis down"))

    async def _factory() -> AsyncMock:
        return broken

    svc = CacheService(client_factory=_factory)
    val = await svc.get_or_set("k:deg", lambda: asyncio.sleep(0, result={"ok": True}), 30)
    assert val == {"ok": True}
    assert await svc.delete("k:deg") == 0
    assert svc.stats.errors >= 3


@pytest.mark.asyncio
async def test_domain_invalidation_hooks_and_key_normalization() -> None:
    mem = InMemoryCache(max_keys=100)

    async def _factory() -> InMemoryCache:
        return mem

    test_svc = CacheService(client_factory=_factory)
    with patch.object(cache_mod, "default_cache", test_svc):
        await test_svc.set(CacheKey.blog_list(10), {"items": []}, 60)
        await test_svc.set(CacheKey.blog_list(20), {"items": []}, 60)
        await test_svc.set(CacheKey.blog_post("intro"), {"slug": "intro"}, 60)
        assert await invalidate_blog("intro") == 3

        await test_svc.set(CacheKey.market_universe(50, 0), {"instruments": []}, 60)
        await test_svc.set(CacheKey.market_universe(100, 50), {"instruments": []}, 60)
        assert await invalidate_market_universe() == 2

        await test_svc.set(CacheKey.market_indices(), {"indices": []}, 60)
        await test_svc.set(CacheKey.market_global_context(), {"indices": []}, 60)
        await test_svc.set(CacheKey.market_movers("nse", "GAINERS"), {"assets": []}, 60)
        await test_svc.set(CacheKey.market_heatmap("nse", "RETURN_1D"), {"sectors": {}}, 60)
        assert await invalidate_market_snapshots() == 4

        await test_svc.set(CacheKey.payments_subscription("org-1"), {"id": "sub"}, 60)
        assert await invalidate_subscription("org-1") == 1
        assert await invalidate_subscription(None) == 0

        await test_svc.set(CacheKey.watchlist("user-1", 0), {"symbols": ["RELIANCE"]}, 60)
        await test_svc.set(CacheKey.watchlist("user-1", 1), {"symbols": ["TCS"]}, 60)
        assert await invalidate_watchlist("user-1", 0) == 1
        assert await test_svc.get(CacheKey.watchlist("user-1", 1)) == {"symbols": ["TCS"]}
        assert await invalidate_watchlist("user-1") == 1

        await test_svc.set(CacheKey.alerts_list("org-1"), {"alerts": []}, 60)
        await test_svc.set(CacheKey.alerts_history("org-1", 20), [], 60)
        await test_svc.set(CacheKey.alerts_history("org-1", 50), [], 60)
        assert await invalidate_alerts("org-1") == 3

    assert CacheKey.market_movers("nse", "GAINERS") == "nq:v1:market:movers:NSE:gainers"
    assert CacheKey.screener({"a": 1, "b": 2}) == CacheKey.screener({"b": 2, "a": 1})
