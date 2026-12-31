"""Regression tests for the security audit fixes (payments, WebSocket tickets,
registration orphan cleanup, rate limiting, AI endpoints, config).

Each test pins one defect that was present on main and must not come back.
Database and network access are replaced with small fakes so these run
without Postgres or Redis.
"""

from __future__ import annotations

import hashlib
import hmac
import time
import types
import uuid
from decimal import Decimal

import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql

from app.api.v1 import payments as pay
from app.api.v1 import websocket_url as ws
from app.api.v1.ai import _require_org_admin
from app.api.v1.auth import _is_unconfirmed_orphan
from app.core import rate_limit as rl
from app.core.config import Settings
from app.core.otp import PasswordPolicyError, validate_password_strength
from app.core.security import RequestContext

# ─── Fakes ───────────────────────────────────────────────────────────────────


class FakeResult:
    def __init__(self, value=None, rows=None):
        self._value = value
        self._rows = rows or []

    def scalar_one_or_none(self):
        return self._value

    def scalars(self):
        return self

    def all(self):
        return list(self._value or [])

    def first(self):
        if self._rows:
            return self._rows[0]
        return None


class FakeDB:
    def __init__(self, results):
        self._results = list(results)
        self.statements = []
        self.added = []
        self.commits = 0

    async def execute(self, stmt, *args, **kwargs):
        self.statements.append(stmt)
        if self._results:
            return self._results.pop(0)
        return FakeResult()

    def add(self, obj):
        self.added.append(obj)

    async def commit(self):
        self.commits += 1

    async def refresh(self, obj):
        return None


class FakeRequest:
    def __init__(self, body: bytes, headers: dict | None = None):
        self._body = body
        self.headers = headers or {}

    async def body(self):
        return self._body


def _settings(**overrides):
    base = {
        "ENVIRONMENT": "production",
        "RAZORPAY_KEY_ID": "rzp_test_real_looking_id",
        "RAZORPAY_KEY_SECRET": "real_looking_secret",
        "RAZORPAY_WEBHOOK_SECRET": "whsec_real_looking",
        "WS_TICKET_SECRET": "",
        "SUPABASE_JWT_SECRET": "",
    }
    base.update(overrides)
    return types.SimpleNamespace(**base)


def _ctx(org_id: str | None = "org-a", role: str | None = "OWNER") -> RequestContext:
    return RequestContext(organization_id=org_id, organization_role=role, user_id="user-1")


# ─── Payments ────────────────────────────────────────────────────────────────


def test_production_without_razorpay_keys_refuses_intent(monkeypatch):
    """Missing keys in production must not produce a test-mode intent.

    Test-mode intents are confirmed without a payment signature, so this path
    was a way to obtain a paid plan for free.
    """
    monkeypatch.setattr(pay, "settings", _settings(RAZORPAY_KEY_ID="replace_me_razorpay_key_id"))
    plan = types.SimpleNamespace(id=uuid.uuid4(), price_inr=Decimal("499.00"))
    db = FakeDB([FakeResult(value=plan)])
    body = pay.IntentPayload(plan_id=str(plan.id), method="UPI")

    import asyncio

    with pytest.raises(HTTPException) as exc:
        asyncio.run(pay.create_intent(body, _ctx(), db))
    assert exc.value.status_code == 503
    assert db.added == []


def test_development_intent_is_test_mode_and_records_amount_and_method(monkeypatch):
    monkeypatch.setattr(pay, "settings", _settings(ENVIRONMENT="development"))
    plan = types.SimpleNamespace(id=uuid.uuid4(), price_inr=Decimal("499.00"))
    db = FakeDB([FakeResult(value=plan)])
    body = pay.IntentPayload(plan_id=str(plan.id), method="UPI")

    import asyncio

    out = asyncio.run(pay.create_intent(body, _ctx(), db))
    assert out["is_test_mode"] is True
    (event,) = db.added
    assert event.processing_status == "test_mode"
    assert event.payload["amount_inr"] == 499.0
    assert event.payload["method"] == "UPI"
    assert event.payload["organization_id"] == "org-a"


def _intent(org_id: str, status: str):
    return types.SimpleNamespace(
        provider_event_id="pi_abc",
        event_type="intent.created",
        processing_status=status,
        payload={"organization_id": org_id, "plan_id": str(uuid.uuid4()), "provider_order_id": "test_order_1"},
        processed_at=None,
        error_message=None,
    )


def test_confirm_rejects_intent_from_another_organization(monkeypatch):
    monkeypatch.setattr(pay, "settings", _settings(ENVIRONMENT="development"))
    intent = _intent("org-a", "test_mode")
    db = FakeDB([FakeResult(value=intent)])

    import asyncio

    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            pay.confirm_intent(
                pay.ConfirmPayload(intent_id="pi_abc", razorpay_payment_id="pay_1"),
                _ctx(org_id="org-b"),
                db,
            )
        )
    assert exc.value.status_code == 404
    assert intent.processing_status == "test_mode"  # untouched


def test_confirm_refuses_test_mode_intent_in_production(monkeypatch):
    monkeypatch.setattr(pay, "settings", _settings(ENVIRONMENT="production"))
    intent = _intent("org-a", "test_mode")
    db = FakeDB([FakeResult(value=intent)])

    import asyncio

    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            pay.confirm_intent(
                pay.ConfirmPayload(intent_id="pi_abc", razorpay_payment_id="pay_1"),
                _ctx(org_id="org-a"),
                db,
            )
        )
    assert exc.value.status_code == 409
    assert intent.processing_status == "test_mode"


def test_webhook_duplicate_delivery_is_acknowledged(monkeypatch):
    """A redelivered event must return 200, not re-insert and fail on the unique key."""
    # Placeholder secret + development: verification is skipped, so the body is processed.
    monkeypatch.setattr(
        pay, "settings", _settings(ENVIRONMENT="development", RAZORPAY_WEBHOOK_SECRET="replace_me_webhook")
    )
    db = FakeDB([FakeResult(rows=[("existing-id",)])])
    raw = b'{"id": "evt_1", "event": "subscription.charged", "payload": null}'

    import asyncio

    out = asyncio.run(pay.razorpay_webhook(FakeRequest(raw), db))
    assert out == {"status": "duplicate"}
    assert db.added == []


def test_webhook_tolerates_null_nested_payload(monkeypatch):
    monkeypatch.setattr(
        pay, "settings", _settings(ENVIRONMENT="development", RAZORPAY_WEBHOOK_SECRET="replace_me_webhook")
    )
    from app.core.celery_app import celery_app
    from app.tasks import webhook_tasks

    class _FakeSessionCM:
        def __init__(self, db_obj):
            self._db = db_obj

        async def __aenter__(self):
            return self._db

        async def __aexit__(self, *_exc):
            return False

    audit_holder: list[object] = []

    class _TrackingDB(FakeDB):
        def add(self, obj):
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()
            audit_holder.append(obj)
            super().add(obj)

    db = _TrackingDB([FakeResult(rows=[])])
    raw = b'{"id": "evt_2", "event": "subscription.charged", "payload": null}'

    monkeypatch.setattr(celery_app.conf, "task_always_eager", True)
    monkeypatch.setattr(
        webhook_tasks,
        "async_session_factory",
        lambda: _FakeSessionCM(FakeDB([FakeResult(value=audit_holder[0])])),
    )

    import asyncio

    out = asyncio.run(pay.razorpay_webhook(FakeRequest(raw), db))
    assert out == {"status": "ok"}
    assert len(audit_holder) == 1
    assert audit_holder[0].processing_status == "ignored"


def test_webhook_refuses_unsigned_event_in_production(monkeypatch):
    monkeypatch.setattr(pay, "settings", _settings(ENVIRONMENT="production", RAZORPAY_WEBHOOK_SECRET="replace_me_x"))
    db = FakeDB([])

    import asyncio

    with pytest.raises(HTTPException) as exc:
        asyncio.run(pay.razorpay_webhook(FakeRequest(b"{}"), db))
    assert exc.value.status_code == 503


def test_payment_history_is_scoped_to_the_callers_organization(monkeypatch):
    """History must filter on the organization. Without the filter any signed-in
    user could read every organization's payment intents."""
    monkeypatch.setattr(pay, "settings", _settings(ENVIRONMENT="development"))
    db = FakeDB([FakeResult(value=[])])

    import asyncio

    asyncio.run(pay.get_payment_history(limit=20, ctx=_ctx(org_id="org-a"), db=db))
    sql = str(db.statements[0].compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "organization_id" in sql
    assert "org-a" in sql
    assert "intent.created" in sql


def test_is_production_normalizes_case_and_whitespace(monkeypatch):
    monkeypatch.setattr(pay, "settings", _settings(ENVIRONMENT="  Production "))
    assert pay._is_production() is True


# ─── WebSocket tickets ───────────────────────────────────────────────────────


@pytest.fixture
def ws_config(monkeypatch):
    def apply(**overrides):
        monkeypatch.setattr(ws, "get_settings", lambda: _settings(**overrides))

    return apply


def test_ticket_roundtrip_with_configured_secret(ws_config):
    ws_config(WS_TICKET_SECRET="s" * 40)
    ticket = ws.sign_ws_ticket("user-42")
    assert ws.verify_ws_ticket(ticket) == "user-42"


def test_forged_ticket_signed_with_old_public_constant_is_rejected(ws_config):
    """The previous fallback key was the string 'neuroquant-ws-hmac-key', which
    appears in the public source. A ticket signed with it must never verify."""
    ws_config(ENVIRONMENT="production")
    exp = int(time.time()) + 60
    payload = f"victim-user.{exp}.abcdef123456"
    sig = hmac.new(b"neuroquant-ws-hmac-key", payload.encode(), hashlib.sha256).hexdigest()
    assert ws.verify_ws_ticket(f"{payload}.{sig}") is None


def test_production_without_any_secret_refuses_to_sign(ws_config):
    ws_config(ENVIRONMENT="production")
    with pytest.raises(RuntimeError):
        ws.sign_ws_ticket("user-42")


def test_production_without_any_secret_rejects_all_tickets(ws_config):
    ws_config(ENVIRONMENT="production")
    exp = int(time.time()) + 60
    assert ws.verify_ws_ticket(f"user-42.{exp}.nonce.deadbeef") is None


def test_ticket_secret_precedence_is_ws_then_jwt(ws_config):
    ws_config(WS_TICKET_SECRET="a" * 40, SUPABASE_JWT_SECRET="b" * 40, ENVIRONMENT="production")
    ticket = ws.sign_ws_ticket("user-42")
    # Same ticket must not verify under the JWT secret alone: WS_TICKET_SECRET wins.
    ws_config(SUPABASE_JWT_SECRET="b" * 40, ENVIRONMENT="production")
    assert ws.verify_ws_ticket(ticket) is None


def test_development_without_secret_still_roundtrips(ws_config):
    ws_config(ENVIRONMENT="development")
    ticket = ws.sign_ws_ticket("user-42")
    assert ws.verify_ws_ticket(ticket) == "user-42"


# ─── Registration orphan cleanup ─────────────────────────────────────────────


def test_confirmed_supabase_user_is_never_treated_as_orphan():
    assert _is_unconfirmed_orphan({"id": "x", "email_confirmed_at": "2026-01-01T00:00:00Z"}) is False
    assert _is_unconfirmed_orphan({"id": "x", "confirmed_at": "2026-01-01T00:00:00Z"}) is False


def test_unconfirmed_supabase_user_is_an_orphan():
    assert _is_unconfirmed_orphan({"id": "x", "email_confirmed_at": None, "confirmed_at": None}) is True
    assert _is_unconfirmed_orphan({"id": "x"}) is True


# ─── Rate limiting ───────────────────────────────────────────────────────────


class FakePipe:
    def __init__(self, redis):
        self._redis = redis
        self._ops = []

    def zremrangebyscore(self, key, low, high):
        self._ops.append(("rem", key, high))

    def zadd(self, key, mapping):
        self._ops.append(("add", key, mapping))

    def zcard(self, key):
        self._ops.append(("card", key))

    def expire(self, key, ttl):
        self._ops.append(("exp", key, ttl))

    async def execute(self):
        results = []
        for op in self._ops:
            if op[0] == "rem":
                zset = self._redis.zsets.setdefault(op[1], {})
                self._redis.last_window_start = op[2]
                for member, score in list(zset.items()):
                    if score <= op[2]:
                        del zset[member]
                results.append(0)
            elif op[0] == "add":
                self._redis.zsets.setdefault(op[1], {}).update(op[2])
                results.append(1)
            elif op[0] == "card":
                results.append(len(self._redis.zsets.setdefault(op[1], {})))
            else:
                results.append(True)
        return results


class FakeRedis:
    def __init__(self):
        self.zsets: dict[str, dict[str, float]] = {}
        self.last_window_start = None

    def pipeline(self):
        return FakePipe(self)


@pytest.fixture
def live_rate_limits(monkeypatch):
    monkeypatch.setattr(rl, "is_test_mode", lambda: False)


def test_rate_limit_uses_wall_clock_for_the_shared_window(monkeypatch, live_rate_limits):
    """time.monotonic() is per process, so a shared Redis window must use wall
    clock time. Otherwise instances with different boot times corrupt each other."""
    redis = FakeRedis()

    async def fake_pool():
        return redis

    monkeypatch.setattr(rl, "_redis_pool_singleton", fake_pool)
    monkeypatch.setattr(rl.time, "time", lambda: 1_000_000.0)

    import asyncio

    asyncio.run(rl.check_rate_limit(f"wallclock:{uuid.uuid4()}", requests=5, window=60))
    assert redis.last_window_start == pytest.approx(1_000_000.0 - 60)


def test_rate_limit_counts_same_tick_requests_separately(monkeypatch, live_rate_limits):
    redis = FakeRedis()

    async def fake_pool():
        return redis

    monkeypatch.setattr(rl, "_redis_pool_singleton", fake_pool)
    monkeypatch.setattr(rl.time, "time", lambda: 2_000_000.0)
    key = f"sametick:{uuid.uuid4()}"

    import asyncio

    async def run():
        await rl.check_rate_limit(key, requests=2, window=60)
        await rl.check_rate_limit(key, requests=2, window=60)
        with pytest.raises(HTTPException) as exc:
            await rl.check_rate_limit(key, requests=2, window=60)
        assert exc.value.status_code == 429

    asyncio.run(run())


def test_rate_limit_fails_over_to_local_window_when_redis_is_down(monkeypatch, live_rate_limits):
    """Previously a Redis error disabled every limit (fail open), including OTP
    and login throttles. The per-process window must still enforce the limit."""

    async def broken_pool():
        raise ConnectionError("redis unreachable")

    monkeypatch.setattr(rl, "_redis_pool_singleton", broken_pool)
    key = f"outage:{uuid.uuid4()}"

    import asyncio

    async def run():
        for _ in range(3):
            await rl.check_rate_limit(key, requests=3, window=60)
        with pytest.raises(HTTPException) as exc:
            await rl.check_rate_limit(key, requests=3, window=60)
        assert exc.value.status_code == 429

    asyncio.run(run())


# ─── AI endpoints ────────────────────────────────────────────────────────────


def test_training_requires_organization_admin():
    with pytest.raises(HTTPException) as exc:
        _require_org_admin(_ctx(role="USER"))
    assert exc.value.status_code == 403
    with pytest.raises(HTTPException) as exc:
        _require_org_admin(_ctx(role=None))
    assert exc.value.status_code == 403


def test_training_allows_owner_and_admin():
    _require_org_admin(_ctx(role="OWNER"))
    _require_org_admin(_ctx(role="ADMIN"))


# ─── Config ──────────────────────────────────────────────────────────────────


def test_environment_is_normalized_so_production_guards_still_apply(monkeypatch):
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    cfg = Settings(
        _env_file=None,
        ENVIRONMENT="  Production ",
        DATABASE_URL="postgresql+asyncpg://nq_api:not-a-default@db.example.com:5432/app",
        REDIS_URL="redis://cache.example.com:6379/0",
        WS_TICKET_SECRET="prod-ws-ticket-secret-32-chars-minimum",
        METRICS_TOKEN="prod-metrics-token-32-chars-minimum",
        ALLOWED_HOSTS=["api.neuroquant.example"],
        RAZORPAY_KEY_ID="rzp_live_example_key",
        RAZORPAY_KEY_SECRET="rzp_live_example_secret",
        RAZORPAY_WEBHOOK_SECRET="whsec_live_example_secret",
    )
    assert cfg.ENVIRONMENT == "production"
    assert cfg.is_production is True


def test_production_blocks_supabase_pooler_postgres_superuser():
    with pytest.raises(ValueError, match="postgres superuser"):
        Settings(
            _env_file=None,
            ENVIRONMENT="production",
            DATABASE_URL="postgresql+asyncpg://postgres.projref123:secret@pooler.supabase.com:6543/postgres",
            REDIS_URL="redis://cache.example.com:6379/0",
            WS_TICKET_SECRET="prod-ws-ticket-secret-32-chars-minimum",
            METRICS_TOKEN="prod-metrics-token-32-chars-minimum",
            ALLOWED_HOSTS=["api.neuroquant.example"],
            RAZORPAY_KEY_ID="rzp_live_example_key",
            RAZORPAY_KEY_SECRET="rzp_live_example_secret",
            RAZORPAY_WEBHOOK_SECRET="whsec_live_example_secret",
        )


def test_production_requires_ws_secret_metrics_token_hosts_and_non_placeholder_razorpay():
    base = dict(
        _env_file=None,
        ENVIRONMENT="production",
        DATABASE_URL="postgresql+asyncpg://nq_api:not-a-default@db.example.com:5432/app",
        REDIS_URL="redis://cache.example.com:6379/0",
        WS_TICKET_SECRET="prod-ws-ticket-secret-32-chars-minimum",
        METRICS_TOKEN="prod-metrics-token-32-chars-minimum",
        ALLOWED_HOSTS=["api.neuroquant.example"],
        RAZORPAY_KEY_ID="rzp_live_example_key",
        RAZORPAY_KEY_SECRET="rzp_live_example_secret",
        RAZORPAY_WEBHOOK_SECRET="whsec_live_example_secret",
    )
    with pytest.raises(ValueError, match="WS_TICKET_SECRET"):
        Settings(**{**base, "WS_TICKET_SECRET": ""})
    with pytest.raises(ValueError, match="METRICS_TOKEN"):
        Settings(**{**base, "METRICS_TOKEN": ""})
    with pytest.raises(ValueError, match="ALLOWED_HOSTS"):
        Settings(**{**base, "ALLOWED_HOSTS": ["*"]})
    with pytest.raises(ValueError, match="RAZORPAY_KEY_ID"):
        Settings(**{**base, "RAZORPAY_KEY_ID": "replace_me_razorpay_key_id"})


def test_is_test_mode_always_false_in_production(monkeypatch):
    from app.core.test_state import is_test_mode

    monkeypatch.setenv("PYTEST_CURRENT_TEST", "tests/foo.py::test_bar")
    monkeypatch.setenv("ENVIRONMENT", "production")
    assert is_test_mode() is False


@pytest.mark.asyncio
async def test_dlq_redacts_otp_positional_args_and_blocks_replay():
    from app.core.dlq import push_to_dlq, requeue_dlq_entry

    class FakeRedis:
        def __init__(self):
            self.store = {}
            self.lists = {}

        async def setex(self, k, ttl, v):
            self.store[k] = v

        async def get(self, k):
            return self.store.get(k)

        async def lpush(self, k, v):
            self.lists.setdefault(k, []).insert(0, v)

        async def ltrim(self, k, start, end):
            pass

        async def llen(self, k):
            return len(self.lists.get(k, []))

    redis = FakeRedis()
    rec = await push_to_dlq(
        task_name="app.tasks.email_tasks.send_otp_email_task",
        queue="email",
        args=("user@example.com", "123456", "signup"),
        kwargs={"payload": {"otp_code": "123456", "expires_minutes": 10}},
        error="SMTP timeout",
        redis_client=redis,
    )
    assert "123456" not in str(rec["args"])
    assert "123456" not in str(rec["kwargs"])
    assert rec["kwargs"]["payload"]["otp_code"] == "[REDACTED]"
    with pytest.raises(ValueError, match="Refusing to replay"):
        await requeue_dlq_entry(rec["id"], redis_client=redis)


@pytest.mark.asyncio
async def test_safety_kill_switch_does_not_disengage_on_redis_miss(monkeypatch):
    from app.core import safety

    class EmptyRedis:
        async def get(self, k):
            return None

        async def set(self, k, v):
            pass

        async def delete(self, k):
            pass

    async def fake_redis():
        return EmptyRedis()

    monkeypatch.setattr(safety, "get_redis_client", fake_redis)
    monkeypatch.delenv("AUTOTRADE_ENABLED", raising=False)
    safety.reset_local_kill_switch_for_tests()
    await safety.engage_kill_switch(reason="test_emergency")
    status = await safety.get_kill_switch_status()
    assert status["active"] is True
    safety.reset_local_kill_switch_for_tests()


@pytest.mark.asyncio
async def test_ws_auth_rejects_replay_when_redis_set_nx_returns_none(monkeypatch):
    from app.api.v1.websocket_url import sign_ws_ticket
    from app.websocket import ws_auth

    class ReplayRedis:
        async def delete(self, k):
            return 0

        async def set(self, k, v, ex=None, nx=False):
            return None  # redis-py returns None on NX collision!

    async def fake_redis():
        return ReplayRedis()

    closed = []

    class FakeWS:
        async def close(self, code=1000, reason=""):
            closed.append((code, reason))

    monkeypatch.setenv("WS_TICKET_SECRET", "test-ws-secret-for-unit-tests-12345")
    monkeypatch.setattr("app.database.redis_client.get_redis_client", fake_redis)
    ticket = sign_ws_ticket("user-123", ttl_seconds=60)
    res = await ws_auth.authenticate_ws(FakeWS(), ticket)
    assert res is None
    assert closed and closed[0][0] == 1008


# ─── Password policy ─────────────────────────────────────────────────────────


def test_short_email_local_part_does_not_block_ordinary_passwords():
    """An email local part of 'a' used to reject every password containing 'a'."""
    validate_password_strength("Aa1!xyzWordpass", email="a@example.com")


def test_distinctive_email_local_part_is_still_blocked():
    with pytest.raises(PasswordPolicyError) as exc:
        validate_password_strength("Jdoe42!!Strong", email="jdoe42@example.com")
    assert any("email" in r for r in exc.value.reasons)
