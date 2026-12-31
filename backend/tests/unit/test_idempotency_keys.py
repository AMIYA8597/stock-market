"""Unit tests for Idempotency-Key validation, storage, replay, and endpoint wiring."""

from __future__ import annotations

import hashlib
import hmac
import json
import types
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError

from app.core.idempotency import (
    IDEMPOTENCY_HEADER,
    IDEMPOTENCY_REPLAY_HEADER,
    claim_idempotency_key,
    compute_request_hash,
    run_idempotent,
    validate_idempotency_key,
)
from app.models.idempotency import IdempotencyKey


class _FakeResult:
    def __init__(self, row=None):
        self._row = row

    def scalar_one_or_none(self):
        return self._row

    def first(self):
        return (self._row,) if self._row is not None else None


class _FakeIdempotencyDB:
    """In-memory stand-in for AsyncSession supporting IdempotencyKey unique constraint."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str, str], IdempotencyKey] = {}
        self.added: list[object] = []
        self.committed = 0
        self.rolled_back = 0
        self.simulate_race_winner: IdempotencyKey | None = None

    def add(self, obj: object) -> None:
        self.added.append(obj)
        if isinstance(obj, IdempotencyKey):
            self._pending = obj

    async def execute(self, stmt, *args, **kwargs):
        text = str(stmt)
        if "DELETE FROM idempotency_keys" in text:
            # Remove matching processing record on abort
            for k in list(self.rows.keys()):
                if self.rows[k].status == "processing":
                    del self.rows[k]
            return _FakeResult(None)
        if "SELECT idempotency_keys." in text:
            # Return latest matching row by id or (scope, actor, key)
            params = stmt.compile().params
            if "id_1" in params:
                target_id = params["id_1"]
                for row in self.rows.values():
                    if row.id == target_id:
                        return _FakeResult(row)
                return _FakeResult(None)
            scope = params.get("scope_1")
            actor = params.get("actor_key_1")
            key = params.get("idempotency_key_1")
            return _FakeResult(self.rows.get((scope, actor, key)))
        return _FakeResult(None)

    async def commit(self) -> None:
        pending = getattr(self, "_pending", None)
        if pending is not None:
            self._pending = None
            ukey = (pending.scope, pending.actor_key, pending.idempotency_key)
            if self.simulate_race_winner is not None:
                self.rows[ukey] = self.simulate_race_winner
                self.simulate_race_winner = None
                raise IntegrityError("INSERT", {}, Exception("duplicate key"))
            if ukey in self.rows:
                raise IntegrityError("INSERT", {}, Exception("duplicate key"))
            self.rows[ukey] = pending
        self.committed += 1

    async def rollback(self) -> None:
        self._pending = None
        self.rolled_back += 1

    async def delete(self, obj: object) -> None:
        if isinstance(obj, IdempotencyKey):
            self.rows.pop((obj.scope, obj.actor_key, obj.idempotency_key), None)

    async def refresh(self, obj: object) -> None:
        return None


def test_validate_idempotency_key_accepts_valid_and_none() -> None:
    assert validate_idempotency_key(None) is None
    assert validate_idempotency_key("  req_12345678  ") == "req_12345678"
    assert validate_idempotency_key(str(uuid.uuid4())) is not None
    assert validate_idempotency_key("order:2026-12-29/abc_123.xyz") == "order:2026-12-29/abc_123.xyz"


@pytest.mark.parametrize(
    "bad_key",
    [
        "",
        "   ",
        "short",
        "a" * 129,
        "has space 12345",
        "bad;drop table;",
        "emoji_🔑_123456",
    ],
)
def test_validate_idempotency_key_rejects_invalid(bad_key: str) -> None:
    with pytest.raises(HTTPException) as exc:
        validate_idempotency_key(bad_key)
    assert exc.value.status_code == 400


def test_compute_request_hash_is_order_independent() -> None:
    h1 = compute_request_hash({"b": 2, "a": 1})
    h2 = compute_request_hash({"a": 1, "b": 2})
    h3 = compute_request_hash({"a": 1, "b": 3})
    assert h1 == h2
    assert h1 != h3


@pytest.mark.asyncio
async def test_run_idempotent_executes_once_and_replays_response() -> None:
    db = _FakeIdempotencyDB()
    calls = 0

    async def _op():
        nonlocal calls
        calls += 1
        return {"intent_id": "pi_abc123", "status": "created"}

    first = await run_idempotent(
        db,
        scope="POST:/api/v1/payments/intents",
        actor_key="org:1",
        raw_key="idem-key-0001",
        payload={"plan_id": "p1", "method": "UPI"},
        operation=_op,
        status_code=200,
    )
    assert first == {"intent_id": "pi_abc123", "status": "created"}
    assert calls == 1

    replay = await run_idempotent(
        db,
        scope="POST:/api/v1/payments/intents",
        actor_key="org:1",
        raw_key="idem-key-0001",
        payload={"method": "UPI", "plan_id": "p1"},  # same content, different order
        operation=_op,
        status_code=200,
    )
    assert isinstance(replay, JSONResponse)
    assert replay.status_code == 200
    assert replay.headers[IDEMPOTENCY_REPLAY_HEADER] == "true"
    assert replay.headers[IDEMPOTENCY_HEADER] == "idem-key-0001"
    assert json.loads(replay.body.decode("utf-8")) == first
    assert calls == 1


@pytest.mark.asyncio
async def test_run_idempotent_rejects_mismatched_payload_with_422() -> None:
    db = _FakeIdempotencyDB()

    await run_idempotent(
        db,
        scope="POST:/api/v1/paper-trade/order",
        actor_key="user:1",
        raw_key="order-key-0001",
        payload={"symbol": "RELIANCE", "quantity": 10},
        operation=AsyncMock(return_value={"order_id": "o1"}),
    )

    with pytest.raises(HTTPException) as exc:
        await run_idempotent(
            db,
            scope="POST:/api/v1/paper-trade/order",
            actor_key="user:1",
            raw_key="order-key-0001",
            payload={"symbol": "RELIANCE", "quantity": 999},
            operation=AsyncMock(return_value={"order_id": "o2"}),
        )
    assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_run_idempotent_aborts_on_failure_allowing_retry() -> None:
    db = _FakeIdempotencyDB()
    attempts = 0

    async def _flaky():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("transient db error")
        return {"ok": True}

    with pytest.raises(RuntimeError, match="transient db error"):
        await run_idempotent(
            db,
            scope="POST:/api/v1/payments/confirm",
            actor_key="org:1",
            raw_key="confirm-key-0001",
            payload={"intent_id": "pi_1"},
            operation=_flaky,
        )

    out = await run_idempotent(
        db,
        scope="POST:/api/v1/payments/confirm",
        actor_key="org:1",
        raw_key="confirm-key-0001",
        payload={"intent_id": "pi_1"},
        operation=_flaky,
    )
    assert out == {"ok": True}
    assert attempts == 2


@pytest.mark.asyncio
async def test_claim_handles_tenant_isolation_and_expiry() -> None:
    db = _FakeIdempotencyDB()
    h = compute_request_hash({"x": 1})
    c1 = await claim_idempotency_key(
        db, scope="POST:/test", actor_key="user:A", key="shared-key-1", request_hash=h
    )
    c2 = await claim_idempotency_key(
        db, scope="POST:/test", actor_key="user:B", key="shared-key-1", request_hash=h
    )
    assert c1.is_replay is False
    assert c2.is_replay is False

    # Same actor while processing -> 409 Conflict
    with pytest.raises(HTTPException) as exc:
        await claim_idempotency_key(
            db, scope="POST:/test", actor_key="user:A", key="shared-key-1", request_hash=h
        )
    assert exc.value.status_code == 409

    # Expired row is replaced cleanly
    row = db.rows[("POST:/test", "user:A", "shared-key-1")]
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    c3 = await claim_idempotency_key(
        db, scope="POST:/test", actor_key="user:A", key="shared-key-1", request_hash=h
    )
    assert c3.is_replay is False


@pytest.mark.asyncio
async def test_claim_handles_concurrent_integrity_error_race() -> None:
    db = _FakeIdempotencyDB()
    h = compute_request_hash({"amount": 100})
    winner = IdempotencyKey(
        id=uuid.uuid4(),
        scope="POST:/api/v1/payments/intents",
        actor_key="org:1",
        idempotency_key="race-key-0001",
        request_hash=h,
        status="completed",
        response_status_code=200,
        response_body={"intent_id": "pi_winner"},
        expires_at=datetime.now(UTC) + timedelta(hours=24),
    )
    db.simulate_race_winner = winner

    claim = await claim_idempotency_key(
        db,
        scope="POST:/api/v1/payments/intents",
        actor_key="org:1",
        key="race-key-0001",
        request_hash=h,
    )
    assert claim.is_replay is True
    assert claim.response_body == {"intent_id": "pi_winner"}


@pytest.mark.asyncio
async def test_razorpay_webhook_concurrent_duplicate_returns_200_duplicate() -> None:
    from app.api.v1 import payments

    body = json.dumps({"event": "subscription.charged", "payload": {}}).encode("utf-8")
    secret = "whsec_test_secret"
    sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()

    fake_req = MagicMock()
    fake_req.body = AsyncMock(return_value=body)
    fake_req.headers = {
        "x-razorpay-signature": sig,
        "x-razorpay-event-id": "evt_dup_race_1",
    }

    fake_db = MagicMock()
    fake_db.execute = AsyncMock(return_value=_FakeResult(None))  # SELECT missed (race)
    fake_db.add = MagicMock()
    fake_db.commit = AsyncMock(side_effect=IntegrityError("INSERT", {}, Exception("unique")))
    fake_db.rollback = AsyncMock()

    with patch.object(payments, "settings", types.SimpleNamespace(
        RAZORPAY_WEBHOOK_SECRET=secret,
        ENVIRONMENT="production",
    )):
        resp = await payments.razorpay_webhook(request=fake_req, db=fake_db)

    assert resp == {"status": "duplicate"}
    fake_db.rollback.assert_awaited_once()
    fake_db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_razorpay_webhook_without_event_id_uses_deterministic_sha256() -> None:
    from app.api.v1 import payments
    from app.core.celery_app import celery_app

    body = json.dumps({"event": "subscription.activated", "payload": {"k": "v"}}).encode("utf-8")
    expected_event_id = f"evt_sha256_{hashlib.sha256(body).hexdigest()[:40]}"
    secret = "whsec_test_secret"
    sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()

    fake_req = MagicMock()
    fake_req.body = AsyncMock(return_value=body)
    fake_req.headers = {"x-razorpay-signature": sig}

    captured = []
    fake_db = MagicMock()
    fake_db.execute = AsyncMock(return_value=_FakeResult(None))
    fake_db.add = captured.append
    fake_db.commit = AsyncMock()
    fake_db.refresh = AsyncMock()

    prev_eager = celery_app.conf.task_always_eager
    celery_app.conf.task_always_eager = True
    try:
        with (
            patch.object(payments, "settings", types.SimpleNamespace(
                RAZORPAY_WEBHOOK_SECRET=secret,
                ENVIRONMENT="production",
            )),
            patch("app.tasks.webhook_tasks.process_payment_event_by_id", AsyncMock()),
        ):
            await payments.razorpay_webhook(request=fake_req, db=fake_db)
    finally:
        celery_app.conf.task_always_eager = prev_eager

    assert len(captured) == 1
    assert captured[0].provider_event_id == expected_event_id


@pytest.mark.asyncio
async def test_paper_order_endpoint_replays_on_idempotency_key() -> None:
    from app.api.v1.paper_trading import OrderRequest, submit_order

    db = _FakeIdempotencyDB()
    fake_user = types.SimpleNamespace(id=uuid.uuid4())
    fake_order = types.SimpleNamespace(
        id=uuid.uuid4(),
        symbol="RELIANCE",
        side="BUY",
        quantity=5.0,
        price=2500.0,
        order_type="MARKET",
        status="FILLED",
        net_amount=-12500.0,
        signal_relation="INDEPENDENT",
        timestamp=datetime.now(UTC),
    )
    req = OrderRequest(symbol="RELIANCE", side="BUY", quantity=5, order_type="MARKET")
    mock_place = AsyncMock(return_value=fake_order)

    with patch("app.api.v1.paper_trading.PaperTradingService.place_order", mock_place):
        r1 = await submit_order(
            request=req, db=db, current_user=fake_user, idempotency_key="order-idem-0001"
        )
        r2 = await submit_order(
            request=req, db=db, current_user=fake_user, idempotency_key="order-idem-0001"
        )

    assert r1["success"] is True
    assert isinstance(r2, JSONResponse)
    assert r2.headers[IDEMPOTENCY_REPLAY_HEADER] == "true"
    assert json.loads(r2.body.decode("utf-8"))["order"]["id"] == str(fake_order.id)
    assert mock_place.await_count == 1


@pytest.mark.asyncio
async def test_run_idempotent_does_not_cache_5xx_json_response() -> None:
    db = _FakeIdempotencyDB()
    attempts = 0

    async def _op():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return JSONResponse(status_code=503, content={"detail": "down"})
        return {"ok": True}

    r1 = await run_idempotent(
        db,
        scope="POST:/api/v1/payments/intents",
        actor_key="org:1",
        raw_key="retry-5xx-0001",
        payload={"a": 1},
        operation=_op,
    )
    assert isinstance(r1, JSONResponse)
    assert r1.status_code == 503

    r2 = await run_idempotent(
        db,
        scope="POST:/api/v1/payments/intents",
        actor_key="org:1",
        raw_key="retry-5xx-0001",
        payload={"a": 1},
        operation=_op,
    )
    assert r2 == {"ok": True}
    assert attempts == 2
