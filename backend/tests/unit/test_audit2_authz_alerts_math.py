"""Regression tests for the second full-repo audit (2026-12-25), part 2:
authorization, alerts, risk math, RSI, WebSocket accounting, background tasks.
"""

from __future__ import annotations

import asyncio
import types
import uuid

import numpy as np
import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql

from app.api.v1 import websocket_url as ws
from app.core.security import RequestContext


class _Result:
    def __init__(self, value=None, row=None):
        self._value, self._row = value, row

    def scalar_one_or_none(self):
        return self._value

    def first(self):
        return self._row


class _RecordingDB:
    def __init__(self, results):
        self._results = list(results)
        self.statements = []
        self.commits = 0

    async def execute(self, stmt, *_a, **_k):
        self.statements.append(stmt)
        return self._results.pop(0) if self._results else _Result()

    async def commit(self):
        self.commits += 1


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect()))


# ─── Backtest jobs are scoped to their owner ─────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["get_backtest_status", "get_backtest_results"])
async def test_backtest_job_lookup_is_scoped_to_caller(route):
    from app.api.v1 import backtest

    caller = types.SimpleNamespace(id=uuid.uuid4())
    db = _RecordingDB([_Result(None)])
    with pytest.raises(HTTPException) as exc:
        await getattr(backtest, route)(str(uuid.uuid4()), current_user=caller, db=db)
    assert exc.value.status_code == 404
    assert "backtest_jobs.user_id" in _sql(db.statements[0])


def test_backtest_progress_store_is_importable_and_ws_has_no_fake_equity():
    import inspect

    from app.tasks.backtest_tasks import BACKTEST_PROGRESS
    from app.websocket import router as ws_router

    assert isinstance(BACKTEST_PROGRESS, dict)
    src = inspect.getsource(ws_router.ws_backtest_progress)
    assert "equity_value" not in src
    assert "app.api.v1.backtest import BACKTEST_PROGRESS" not in src


# ─── Admin role changes cannot hand over ownership ───────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("caller_role", "target_role", "new_role", "expected"),
    [
        ("ADMIN", "VIEWER", "OWNER", 403),
        ("ADMIN", "OWNER", "VIEWER", 403),
        ("OWNER", "VIEWER", "ADMIN", 200),
    ],
)
async def test_admin_role_change_guards(caller_role, target_role, new_role, expected):
    from app.api.v1 import admin

    target_id = uuid.uuid4()
    target_user = types.SimpleNamespace(
        id=target_id, email="t@example.com", full_name=None, status="active"
    )
    db = _RecordingDB([_Result(row=(types.SimpleNamespace(role=target_role), target_user))])
    ctx = RequestContext(
        user_id=str(uuid.uuid4()),
        organization_id=str(uuid.uuid4()),
        organization_role=caller_role,
    )
    req = admin.UpdateRoleRequest(role=new_role)
    if expected == 200:
        out = await admin.update_user_role(str(target_id), req, ctx=ctx, db=db)
        assert out["id"] == str(target_id)
        assert db.commits == 1
    else:
        with pytest.raises(HTTPException) as exc:
            await admin.update_user_role(str(target_id), req, ctx=ctx, db=db)
        assert exc.value.status_code == expected
        assert db.commits == 0


@pytest.mark.asyncio
async def test_admin_cannot_change_own_role():
    from app.api.v1 import admin

    me = uuid.uuid4()
    user = types.SimpleNamespace(id=me, email="me@example.com", full_name=None, status="active")
    db = _RecordingDB([_Result(row=(types.SimpleNamespace(role="ADMIN"), user))])
    ctx = RequestContext(
        user_id=str(me), organization_id=str(uuid.uuid4()), organization_role="OWNER"
    )
    with pytest.raises(HTTPException) as exc:
        await admin.update_user_role(
            str(me), admin.UpdateRoleRequest(role="VIEWER"), ctx=ctx, db=db
        )
    assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_invitation_rejects_unknown_and_owner_roles_from_admin():
    from app.api.v1 import organizations as orgs

    org = str(uuid.uuid4())
    ctx = RequestContext(user_id=str(uuid.uuid4()), organization_id=org, organization_role="ADMIN")
    for role, code in (("GOD", 400), ("OWNER", 403)):
        with pytest.raises(HTTPException) as exc:
            await orgs.invite_member(
                org,
                orgs.InviteRequest(email="x@example.com", role=role),
                ctx=ctx,
                db=_RecordingDB([]),
            )
        assert exc.value.status_code == code


@pytest.mark.asyncio
async def test_sync_upstox_instruments_requires_org_admin():
    from app.api.v1 import market

    ctx = RequestContext(user_id=str(uuid.uuid4()), organization_role="VIEWER")
    with pytest.raises(HTTPException) as exc:
        await market.sync_upstox_instruments(force=False, ctx=ctx)
    assert exc.value.status_code == 403


# ─── Upstox OAuth state ──────────────────────────────────────────────────────


def test_upstox_state_round_trip_and_tamper(monkeypatch):
    from app.api.v1 import auth

    monkeypatch.setattr(ws, "_ticket_secret", lambda: b"k" * 32)
    state = auth.sign_upstox_state("user-1")
    assert auth.verify_upstox_state(state) == "user-1"
    _uid, exp, nonce, sig = state.split(".")
    assert auth.verify_upstox_state(f"user-2.{exp}.{nonce}.{sig}") is None
    assert auth.verify_upstox_state("garbage") is None
    # A WebSocket ticket signed with the same key must not pass as OAuth state.
    ticket = ws.sign_ws_ticket("user-1", ttl_seconds=60)
    assert auth.verify_upstox_state(ticket) is None


@pytest.mark.asyncio
async def test_upstox_callback_rejects_missing_state():
    from app.api.v1 import auth

    with pytest.raises(HTTPException) as exc:
        await auth.upstox_callback(code="abc", error=None, state=None)
    assert exc.value.status_code == 400


# ─── Alerts ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("kind", "threshold", "price", "prev", "expected"),
    [
        ("PRICE_ABOVE", 100, 100, None, True),
        ("PRICE_ABOVE", 100, 99.9, None, False),
        ("PRICE_BELOW", 100, 100, None, True),
        ("PERCENT_UP", 5, 105, 100, True),
        ("PERCENT_UP", 5, 104.9, 100, False),
        ("PERCENT_DOWN", 5, 95, 100, True),
        ("PERCENT_DOWN", 5, 105, 100, False),
        ("PERCENT_UP", 5, 105, None, False),
        ("RSI_OB", 30, 10, 100, False),
    ],
)
def test_alert_condition_met(kind, threshold, price, prev, expected):
    from app.services.alert_rules import alert_condition_met

    assert alert_condition_met(kind, threshold, price, prev) is expected


def test_alert_create_rejects_types_that_would_never_fire():
    from pydantic import ValidationError

    from app.api.v1.alerts import AlertCreate

    ok = AlertCreate(symbol=" reliance ", alert_type="price_above", threshold=2500)
    assert (ok.symbol, ok.alert_type) == ("RELIANCE", "PRICE_ABOVE")
    for bad in (
        {"symbol": "X", "alert_type": "RSI_OB", "threshold": 30},
        {"symbol": "X", "alert_type": "PRICE_ABOVE", "threshold": 0},
        {"symbol": "X", "alert_type": "PRICE_ABOVE", "threshold": float("nan")},
    ):
        with pytest.raises(ValidationError):
            AlertCreate(**bad)


@pytest.mark.asyncio
async def test_alert_trigger_records_event_and_notification():
    from app.models.alerts import AlertEvent
    from app.models.notification import Notification
    from app.services.alert_rules import record_alert_trigger

    class _Session:
        def __init__(self):
            self.added = []

        def add(self, obj):
            self.added.append(obj)

    alert = types.SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        alert_type="PRICE_ABOVE",
        threshold=100.0,
        is_active=True,
        last_triggered_at=None,
    )
    session = _Session()
    await record_alert_trigger(session, alert, "RELIANCE", 101.5)
    assert alert.is_active is False and alert.last_triggered_at is not None
    assert {type(o) for o in session.added} == {AlertEvent, Notification}
    note = next(o for o in session.added if isinstance(o, Notification))
    assert note.user_id == alert.user_id and "RELIANCE" in note.message


# ─── Portfolio risk metrics ──────────────────────────────────────────────────


def test_risk_metrics_sortino_and_beta_are_textbook():
    from app.api.v1.portfolio import compute_risk_metrics

    rng = np.random.default_rng(7)
    bench = 100 * np.cumprod(1 + rng.normal(0, 0.01, 80))
    port = 100 * np.cumprod(1 + rng.normal(0.0004, 0.012, 80))
    m = compute_risk_metrics(list(port), list(bench))

    pr = np.diff(port) / port[:-1]
    br = np.diff(bench) / bench[:-1]
    downside = np.sqrt(np.mean(np.minimum(pr, 0) ** 2)) * np.sqrt(252)
    beta = np.cov(pr, br)[0][1] / np.var(br, ddof=1)
    assert m["sortino_ratio"] == pytest.approx(np.mean(pr) * 252 / downside)
    assert m["beta"] == pytest.approx(beta)
    assert m["treynor_ratio"] == pytest.approx(np.mean(pr) * 252 / beta)
    assert m["information_ratio"] != 0.0


def test_risk_metrics_flat_benchmark_has_no_invented_beta():
    from app.api.v1.portfolio import compute_risk_metrics

    m = compute_risk_metrics([100, 101, 99, 102], [50, 50, 50, 50])
    assert m["beta"] == 0.0
    assert m["sortino_ratio"] != m["sharpe_ratio"]


# ─── Wilder RSI ──────────────────────────────────────────────────────────────


def test_wilder_rsi_flat_is_neutral_and_matches_hand_computation():
    from app.core.numeric import wilder_rsi

    assert wilder_rsi([10.0] * 40) == 50.0
    assert wilder_rsi([1, 2, 3]) == 50.0
    assert wilder_rsi(list(range(1, 40))) == 100.0
    closes = np.array(
        [44, 44.34, 44.09, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08,
         45.89, 46.03, 45.61, 46.28, 46.28, 46.00, 46.03, 46.41, 46.22, 45.64]
    )  # fmt: skip
    d = np.diff(closes)
    g, lo = np.clip(d, 0, None), np.clip(-d, 0, None)
    ag, al = g[:14].mean(), lo[:14].mean()
    for x, y in zip(g[14:], lo[14:], strict=True):
        ag, al = (ag * 13 + x) / 14, (al * 13 + y) / 14
    assert wilder_rsi(closes) == pytest.approx(100 - 100 / (1 + ag / al))


# ─── WebSocket manager: double disconnect keeps per-IP accounting ────────────


class _WS:
    def __init__(self, host="1.2.3.4"):
        self.client = types.SimpleNamespace(host=host)

    async def accept(self):
        return None

    async def send_text(self, _m):
        return None


@pytest.mark.asyncio
async def test_ws_double_disconnect_does_not_free_another_connections_slot():
    from app.core.websocket_manager import ConnectionManager

    mgr = ConnectionManager()
    a, b = _WS(), _WS()
    await mgr.connect(a)
    await mgr.connect(b)
    assert mgr._ip_counts["1.2.3.4"] == 2
    await mgr.disconnect(a)
    await mgr.disconnect(a)  # heartbeat finally + endpoint finally
    assert mgr._ip_counts["1.2.3.4"] == 1
    await mgr.disconnect(b)
    assert "1.2.3.4" not in mgr._ip_counts


# ─── Background tasks ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_spawn_once_dedupes_in_flight_refreshes():
    from app.core.background import spawn_once

    calls = 0
    gate = asyncio.Event()

    async def refresh():
        nonlocal calls
        calls += 1
        await gate.wait()

    first = spawn_once("refresh:X", refresh())
    second = spawn_once("refresh:X", refresh())
    assert first is not None and second is None
    gate.set()
    await first
    third = spawn_once("refresh:X", refresh())
    assert third is not None
    await third
    assert calls == 2
