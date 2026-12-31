"""Unit tests enforcing stateless API node behavior & distributed coordination."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core import safety
from app.core.artifact_store import ArtifactStore, _safe_local_path
from app.core.distributed_lock import RedisDistributedLock, make_instance_id
from app.database.redis_client import InMemoryCache
from app.services.upstox_service import UpstoxService
from app.tasks import backtest_tasks
from app.websocket import ws_auth


async def test_distributed_lock_mutual_exclusion_renew_and_release():
    redis = InMemoryCache()
    lock_a = RedisDistributedLock("nq:lock:test", ttl_seconds=30, owner_id="pod-a", redis_client=redis)
    lock_b = RedisDistributedLock("nq:lock:test", ttl_seconds=30, owner_id="pod-b", redis_client=redis)

    assert await lock_a.acquire() is True
    assert await lock_b.acquire() is False
    assert await lock_a.renew(45) is True
    # Another pod cannot release pod-a's lock
    assert await lock_b.release() is False
    assert await lock_a.release() is True
    # Now pod-b can acquire
    assert await lock_b.acquire() is True
    assert await lock_b.release() is True


async def test_distributed_lock_fails_closed_on_redis_error_in_prod(monkeypatch):
    class _BrokenRedis:
        async def set(self, *args, **kwargs):
            raise ConnectionError("redis down")

    monkeypatch.setattr(
        "app.core.distributed_lock.get_settings",
        lambda: SimpleNamespace(REDIS_URL="redis://redis:6379/0", is_production=True),
    )
    lock = RedisDistributedLock("nq:lock:leader", redis_client=_BrokenRedis())
    assert await lock.acquire() is False


def test_make_instance_id_is_unique():
    ids = {make_instance_id() for _ in range(50)}
    assert len(ids) == 50


async def test_upstox_shared_session_does_not_leak_token_in_status(monkeypatch):
    redis = InMemoryCache()
    monkeypatch.setattr("app.database.redis_client.get_redis_client", AsyncMock(return_value=redis))

    await UpstoxService.persist_shared_session(
        authenticated=True,
        profile={"user_name": "Alice"},
        connection_status="connected",
        access_token="super-secret-upstox-token",
    )
    status = await UpstoxService.get_shared_status()
    assert status == {
        "authenticated": True,
        "profile": {"user_name": "Alice"},
        "connection_status": "connected",
    }
    assert "super-secret-upstox-token" not in json.dumps(status)
    assert await redis.get("nq:v1:upstox:access_token") == "super-secret-upstox-token"


async def test_kill_switch_broadcast_and_reset_clears_stuck_on_state(monkeypatch):
    redis = InMemoryCache()
    monkeypatch.setattr(safety, "get_redis_client", AsyncMock(return_value=redis))

    engaged = await safety.engage_kill_switch(reason="risk_breach", triggered_by=None, db=None)
    assert engaged["active"] is True
    assert safety.is_kill_switch_active_cached() is True

    # Fail-safe: a missing Redis key must NEVER auto-disengage an active kill switch.
    await redis.delete(safety.KILL_SWITCH_REDIS_KEY)
    status = await safety.get_kill_switch_status()
    assert status["active"] is True
    assert safety.is_kill_switch_active_cached() is True

    # Explicit reset disengages the kill switch.
    await safety.reset_kill_switch(reason="cleanup", triggered_by=None, db=None)
    assert safety.is_kill_switch_active_cached() is False

    # Direct pub/sub broadcast application
    safety.apply_kill_switch_broadcast({"active": True, "reason": "remote_stop"})
    assert safety.is_kill_switch_active_cached() is True
    await safety.reset_kill_switch(reason="cleanup", triggered_by=None, db=None)
    assert safety.is_kill_switch_active_cached() is False


async def test_backtest_progress_stored_in_shared_redis(monkeypatch):
    redis = InMemoryCache()
    monkeypatch.setattr("app.database.redis_client.get_redis_client", AsyncMock(return_value=redis))

    await backtest_tasks.set_backtest_progress("job-xyz", 42)
    # Simulate reading on another replica with empty local dict
    backtest_tasks.BACKTEST_PROGRESS.pop("job-xyz", None)
    assert await backtest_tasks.get_backtest_progress("job-xyz") == 42

    await backtest_tasks.clear_backtest_progress("job-xyz")
    assert await backtest_tasks.get_backtest_progress("job-xyz") is None


async def test_ws_auth_rejects_replayed_hmac_ticket(monkeypatch):
    redis = InMemoryCache()
    monkeypatch.setattr("app.database.redis_client.get_redis_client", AsyncMock(return_value=redis))
    monkeypatch.setattr(ws_auth, "verify_ws_ticket", lambda _tok: "user-123")

    ws1 = SimpleNamespace(close=AsyncMock())
    ws2 = SimpleNamespace(close=AsyncMock())

    assert await ws_auth.authenticate_ws(ws1, "ticket.sig") == "user-123"
    assert await ws_auth.authenticate_ws(ws2, "ticket.sig") is None
    ws2.close.assert_awaited_once()


def test_artifact_store_blocks_path_traversal(tmp_path):
    with pytest.raises(ValueError):
        _safe_local_path(tmp_path, "../../etc/passwd")
    assert ArtifactStore.parse_uri("supabase://ml-artifacts/models/a.pkl") == (
        "ml-artifacts",
        "models/a.pkl",
    )
