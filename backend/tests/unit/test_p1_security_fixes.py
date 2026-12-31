"""Targeted regression tests for P1 security, RLS, artifact integrity, and auth fixes."""

from __future__ import annotations

import time
import types
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException, Request

from app.core import artifact_integrity, artifact_store, cookies, entitlements
from app.core.security import RequestContext
from app.database.redis_client import InMemoryCache
from app.models.billing import PlanEntitlement
from app.models.identity import UsageCounter
from app.websocket import ws_auth


def test_verify_artifact_manifest_defaults_true_in_production(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("REQUIRE_ARTIFACT_MANIFEST", raising=False)
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: types.SimpleNamespace(is_production=True),
    )
    artifact = tmp_path / "model.pkl"
    artifact.write_bytes(b"payload")
    with pytest.raises(ValueError, match="Missing required SHA-256 manifest"):
        artifact_integrity.verify_artifact_manifest(artifact)


def test_verify_artifact_manifest_rejects_empty_and_malformed_lines(tmp_path: Path):
    artifact = tmp_path / "model.pkl"
    artifact.write_bytes(b"payload")
    manifest = artifact_integrity.manifest_path_for(artifact)

    for bad_content in ("", "   \n  ", "not-a-sha256-digest  model.pkl\n", "zzzz" * 16 + "\n"):
        manifest.write_text(bad_content, encoding="utf-8")
        with pytest.raises(ValueError):
            artifact_integrity.verify_artifact_manifest(artifact, require_manifest=True)


def test_model_dir_resolves_dynamically(tmp_path: Path, monkeypatch):
    dir_a = tmp_path / "models_a"
    dir_b = tmp_path / "models_b"

    monkeypatch.setattr(
        artifact_store, "get_settings", lambda: types.SimpleNamespace(MODEL_DIR=str(dir_a))
    )
    assert artifact_store.get_model_dir() == dir_a.resolve()
    assert artifact_store.MODEL_DIR == dir_a.resolve()

    monkeypatch.setattr(
        artifact_store, "get_settings", lambda: types.SimpleNamespace(MODEL_DIR=str(dir_b))
    )
    assert artifact_store.get_model_dir() == dir_b.resolve()
    assert artifact_store.MODEL_DIR == dir_b.resolve()


@pytest.mark.asyncio
async def test_online_learner_redis_sha256_verification(monkeypatch):
    redis = InMemoryCache()
    monkeypatch.setattr("app.database.redis_client.get_redis_client", AsyncMock(return_value=redis))

    from research.models.online_learner.adaptive_learner import OnlineAdaptiveLearner

    learner = OnlineAdaptiveLearner()
    assert await learner.save_to_redis("RELIANCE.NS") is True

    loaded = await OnlineAdaptiveLearner.load_from_redis("RELIANCE.NS")
    assert loaded is not None
    assert loaded.features == learner.features

    # Tamper with digest -> must raise ValueError (not silently load)
    await redis.set("nq:v1:online_learner:RELIANCE.NS:sha256", "0" * 64)
    with pytest.raises(ValueError, match="SHA-256 integrity check failed"):
        await OnlineAdaptiveLearner.load_from_redis("RELIANCE.NS")


def test_model_loaders_propagate_integrity_value_error(tmp_path: Path):
    from research.models.lstm_attention.classifier import LSTMAttentionClassifier
    from research.models.online_learner.adaptive_learner import OnlineAdaptiveLearner
    from research.models.pytorch_model.classifier import LSTMDirectionalClassifier
    from research.models.xgboost_model.classifier import XGBoostDirectionalClassifier

    artifact = tmp_path / "tampered.pkl"
    artifact.write_bytes(b"corrupt")
    manifest = artifact_integrity.manifest_path_for(artifact)
    manifest.write_text(("a" * 64) + "  tampered.pkl\n", encoding="utf-8")

    for model_cls in (
        XGBoostDirectionalClassifier,
        LSTMAttentionClassifier,
        LSTMDirectionalClassifier,
        OnlineAdaptiveLearner,
    ):
        with pytest.raises(ValueError, match="SHA-256"):
            model_cls.load(artifact)


@pytest.mark.asyncio
async def test_ws_auth_fails_closed_on_in_memory_cache_in_prod(monkeypatch):
    redis = InMemoryCache()
    monkeypatch.setattr("app.database.redis_client.get_redis_client", AsyncMock(return_value=redis))
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: types.SimpleNamespace(is_production=True, TOKEN_BLACKLIST_ENABLED=True),
    )
    monkeypatch.setattr(ws_auth, "verify_ws_ticket", lambda _tok: "user-123")

    ws = types.SimpleNamespace(close=AsyncMock())
    assert await ws_auth.authenticate_ws(ws, "ticket.sig") is None
    ws.close.assert_awaited_once()
    assert ws.close.call_args.kwargs["code"] == 1008


@pytest.mark.asyncio
async def test_ws_auth_uses_async_verify_and_enforces_revocation(monkeypatch):
    redis = InMemoryCache()
    now = int(time.time())
    await redis.set("auth:revoked_after:sub-revoked", str(now))

    monkeypatch.setattr("app.database.redis_client.get_redis_client", AsyncMock(return_value=redis))
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: types.SimpleNamespace(is_production=False, TOKEN_BLACKLIST_ENABLED=True),
    )
    monkeypatch.setattr(ws_auth, "verify_ws_ticket", lambda _tok: None)
    verify_async = AsyncMock(return_value={"sub": "sub-revoked", "iat": now - 10})
    monkeypatch.setattr(ws_auth, "verify_supabase_token_async", verify_async)

    ws = types.SimpleNamespace(close=AsyncMock())
    assert await ws_auth.authenticate_ws(ws, "raw.jwt.token") is None
    verify_async.assert_awaited_once_with("raw.jwt.token")
    ws.close.assert_awaited_once()
    assert ws.close.call_args.kwargs["code"] == 1008


@pytest.mark.asyncio
async def test_require_quota_increments_and_rejects_429():
    org_id = uuid.uuid4()
    user_id = uuid.uuid4()
    now = datetime.now(UTC)

    ent = PlanEntitlement(
        plan_id=uuid.uuid4(), feature_key="backtests", is_enabled=True, quota_limit=2
    )
    counter = UsageCounter(
        id=uuid.uuid4(),
        organization_id=org_id,
        user_id=user_id,
        metric="backtests",
        period_start=now - timedelta(days=1),
        period_end=now + timedelta(days=1),
        current_count=1,
        limit_count=2,
    )

    class _Res:
        def __init__(self, obj):
            self._obj = obj

        def scalars(self):
            return self

        def first(self):
            return self._obj

    class _DB:
        def __init__(self):
            self.items = [ent, counter]
            self.flushed = 0

        async def execute(self, _stmt):
            return _Res(self.items.pop(0))

        async def flush(self):
            self.flushed += 1

    ctx = RequestContext(user_id=str(user_id), organization_id=str(org_id))
    dep = entitlements.require_quota("backtests", increment=1)

    db1 = _DB()
    assert await dep(ctx=ctx, db=db1) is ctx
    assert counter.current_count == 2
    assert db1.flushed == 1

    db2 = _DB()
    with pytest.raises(HTTPException) as exc:
        await dep(ctx=ctx, db=db2)
    assert exc.value.status_code == 429


@pytest.mark.asyncio
async def test_require_quota_postgres_upsert_marks_session_dirty_and_rejects_429():
    org_id = uuid.uuid4()
    user_id = uuid.uuid4()

    ent = PlanEntitlement(
        plan_id=uuid.uuid4(), feature_key="backtests", is_enabled=True, quota_limit=2
    )

    class _Res:
        def __init__(self, obj):
            self._obj = obj

        def scalars(self):
            return self

        def first(self):
            return self._obj

    class _PgBind:
        dialect = types.SimpleNamespace(name="postgresql")

    class _PgDB:
        def __init__(self, upsert_row):
            self.items = [ent, None, upsert_row]
            self.flushed = 0
            self.info = {}

        def get_bind(self):
            return _PgBind()

        async def execute(self, _stmt):
            return _Res(self.items.pop(0))

        async def flush(self):
            self.flushed += 1

    ctx = RequestContext(user_id=str(user_id), organization_id=str(org_id))
    dep = entitlements.require_quota("backtests", increment=1)

    db_ok = _PgDB(upsert_row=(1, 2))
    assert await dep(ctx=ctx, db=db_ok) is ctx
    assert db_ok.info.get("dirty_core_write") is True
    assert db_ok.flushed == 1

    db_full = _PgDB(upsert_row=None)
    with pytest.raises(HTTPException) as exc:
        await dep(ctx=ctx, db=db_full)
    assert exc.value.status_code == 429


def test_pytorch_lstm_fit_uses_window_size_not_seq_len():
    import pandas as pd

    from research.models.pytorch_model.classifier import LSTMDirectionalClassifier

    clf = LSTMDirectionalClassifier(window_size=5)
    df = pd.DataFrame({"ret_1d": [0.01] * 8})
    y = pd.Series([1, 0] * 4)
    # Must return cleanly without AttributeError on missing `self.seq_len`.
    assert clf.fit(df, y) is clf


def test_csrf_sec_fetch_site_fallback():
    s = types.SimpleNamespace(
        is_production=True,
        BACKEND_CORS_ORIGINS=["https://app.example.com"],
    )

    def _req(headers):
        return Request(
            {
                "type": "http",
                "method": "POST",
                "scheme": "https",
                "path": "/api/v1/auth/logout",
                "headers": [(b"host", b"api.example.com")]
                + [(k.lower().encode(), v.encode()) for k, v in headers.items()],
                "server": ("api.example.com", 443),
            }
        )

    cookies.verify_cookie_csrf_origin(_req({"Sec-Fetch-Site": "same-origin"}), settings=s)
    cookies.verify_cookie_csrf_origin(_req({"Sec-Fetch-Site": "same-site"}), settings=s)

    with pytest.raises(HTTPException) as exc_cross:
        cookies.verify_cookie_csrf_origin(_req({"Sec-Fetch-Site": "cross-site"}), settings=s)
    assert exc_cross.value.status_code == 403

    with pytest.raises(HTTPException) as exc_none:
        cookies.verify_cookie_csrf_origin(_req({}), settings=s)
    assert exc_none.value.status_code == 403
