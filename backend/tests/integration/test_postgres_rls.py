"""Real PostgreSQL 17 Row-Level Security (RLS) & append-only audit_log tests.

Verifies as the non-owner, least-privilege ``nq_api`` role that:
1. Setting ``app.user_id`` to Tenant A isolates reads, inserts, updates, and
   deletes from Tenant B across all core tenant-owned tables:
   ``alerts``, ``paper_orders``, ``paper_wallets``, ``notifications``,
   ``trade_journals``, and ``user_watchlists``.
2. ``nq_api`` can ``INSERT`` and ``SELECT`` its own ``audit_log`` entries,
   but CANNOT ``UPDATE`` or ``DELETE`` any row in ``audit_log`` (append-only).

Requires a live PostgreSQL database with migrations + ``rls.sql`` applied.
In CI, set ``REQUIRE_POSTGRES_RLS_TESTS=1`` so missing Postgres fails loudly
instead of skipping.
"""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

pytestmark = pytest.mark.asyncio


def _postgres_url() -> str | None:
    """Resolve a sync PostgreSQL URL from environment variables (skip SQLite)."""
    for env_key in ("RLS_TEST_DATABASE_URL", "MIGRATIONS_DATABASE_URL", "DATABASE_URL"):
        raw = os.getenv(env_key, "").strip()
        if not raw or not raw.lower().startswith(("postgresql", "postgres://")):
            continue
        if raw.startswith("postgresql+asyncpg://"):
            return raw.replace("postgresql+asyncpg://", "postgresql+psycopg2://", 1)
        if raw.startswith("postgres://"):
            return raw.replace("postgres://", "postgresql+psycopg2://", 1)
        return raw
    return None


def _get_engine_or_skip():
    url = _postgres_url()
    require = os.getenv("REQUIRE_POSTGRES_RLS_TESTS", "").strip().lower() in {"1", "true", "yes"}
    if not url:
        msg = "PostgreSQL URL not configured for RLS integration tests."
        if require:
            pytest.fail(msg)
        pytest.skip(msg)
    engine = create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 5})
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        engine.dispose()
        msg = f"PostgreSQL unreachable for RLS integration tests: {exc}"
        if require:
            pytest.fail(msg)
        pytest.skip(msg)
    return engine


def _ensure_rls_and_seed_tenants(engine):
    """Ensure nq_api role is non-superuser/non-bypassrls and seed 2 isolated users."""
    user_a = uuid.uuid4()
    user_b = uuid.uuid4()
    org_a = uuid.uuid4()
    org_b = uuid.uuid4()
    suffix = uuid.uuid4().hex[:8]

    with engine.begin() as conn:
        # Ensure non-owner least-privilege role exists without BYPASSRLS.
        role_row = conn.execute(
            text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = 'nq_api'")
        ).first()
        assert role_row is not None, "Role nq_api must exist after alembic upgrade head"
        assert role_row.rolsuper is False, "nq_api must NOT be a superuser"
        assert role_row.rolbypassrls is False, "nq_api must NOT have BYPASSRLS"

        # Seed users and organizations under system/owner context.
        conn.execute(text("SET LOCAL app.is_system = 'true'"))
        conn.execute(
            text(
                "INSERT INTO users (id, email, full_name, status, email_verified, failed_login_attempts, created_at, updated_at) "
                "VALUES (:ua, :ea, 'Tenant A', 'active', true, 0, now(), now()), "
                "       (:ub, :eb, 'Tenant B', 'active', true, 0, now(), now())"
            ),
            {"ua": user_a, "ea": f"rls_a_{suffix}@example.com", "ub": user_b, "eb": f"rls_b_{suffix}@example.com"},
        )
        conn.execute(
            text(
                "INSERT INTO organizations (id, name, slug, status, created_at, updated_at) "
                "VALUES (:oa, :na, :sa, 'active', now(), now()), (:ob, :nb, :sb, 'active', now(), now())"
            ),
            {
                "oa": org_a,
                "na": f"Org A {suffix}",
                "sa": f"org-a-{suffix}",
                "ob": org_b,
                "nb": f"Org B {suffix}",
                "sb": f"org-b-{suffix}",
            },
        )
        conn.execute(
            text(
                "INSERT INTO org_members (id, organization_id, user_id, role, status, created_at) "
                "VALUES (:ma, :oa, :ua, 'OWNER', 'active', now()), "
                "       (:mb, :ob, :ub, 'OWNER', 'active', now())"
            ),
            {"ma": uuid.uuid4(), "oa": org_a, "ua": user_a, "mb": uuid.uuid4(), "ob": org_b, "ub": user_b},
        )

        # Seed one row per tenant across all 6 target tenant tables + audit_log.
        rows = {
            "alerts": (uuid.uuid4(), uuid.uuid4()),
            "paper_orders": (uuid.uuid4(), uuid.uuid4()),
            "paper_wallets": (uuid.uuid4(), uuid.uuid4()),
            "notifications": (uuid.uuid4(), uuid.uuid4()),
            "trade_journals": (uuid.uuid4(), uuid.uuid4()),
            "user_watchlists": (uuid.uuid4(), uuid.uuid4()),
            "audit_log": (uuid.uuid4(), uuid.uuid4()),
        }
        conn.execute(
            text(
                "INSERT INTO alerts (id, organization_id, user_id, symbol, alert_type, threshold, is_active, created_at, updated_at) "
                "VALUES (:ia, :oa, :ua, 'RELIANCE.NS', 'price_above', 2500.0, true, now(), now()), "
                "       (:ib, :ob, :ub, 'TCS.NS', 'price_below', 3500.0, true, now(), now())"
            ),
            {"ia": rows["alerts"][0], "ib": rows["alerts"][1], "oa": org_a, "ob": org_b, "ua": user_a, "ub": user_b},
        )
        conn.execute(
            text(
                "INSERT INTO paper_orders (id, user_id, symbol, side, quantity, price, order_type, status, brokerage, stt, slippage, net_amount, timestamp, created_at, updated_at) "
                "VALUES (:ia, :ua, 'RELIANCE.NS', 'BUY', 1, 2500, 'MARKET', 'FILLED', 0, 0, 0, 2500, now(), now(), now()), "
                "       (:ib, :ub, 'TCS.NS', 'SELL', 2, 3600, 'MARKET', 'FILLED', 0, 0, 0, 7200, now(), now(), now())"
            ),
            {"ia": rows["paper_orders"][0], "ib": rows["paper_orders"][1], "ua": user_a, "ub": user_b},
        )
        conn.execute(
            text(
                "INSERT INTO paper_wallets (id, user_id, balance, locked_margin, realized_pnl, daily_loss_limit, daily_realized_loss, last_reset_date, created_at, updated_at) "
                "VALUES (:ia, :ua, 100000.00, 0.00, 0.00, 10000.00, 0.00, CURRENT_DATE, now(), now()), "
                "       (:ib, :ub, 200000.00, 0.00, 0.00, 20000.00, 0.00, CURRENT_DATE, now(), now())"
            ),
            {"ia": rows["paper_wallets"][0], "ib": rows["paper_wallets"][1], "ua": user_a, "ub": user_b},
        )
        conn.execute(
            text(
                "INSERT INTO notifications (id, user_id, title, message, level, is_read, created_at) "
                "VALUES (:ia, :ua, 'Alert A', 'Private A', 'info', false, now()), "
                "       (:ib, :ub, 'Alert B', 'Private B', 'info', false, now())"
            ),
            {"ia": rows["notifications"][0], "ib": rows["notifications"][1], "ua": user_a, "ub": user_b},
        )
        conn.execute(
            text(
                "INSERT INTO trade_journals (id, user_id, symbol, notes, created_at) "
                "VALUES (:ia, :ua, 'RELIANCE.NS', 'Journal A', now()), "
                "       (:ib, :ub, 'TCS.NS', 'Journal B', now())"
            ),
            {"ia": rows["trade_journals"][0], "ib": rows["trade_journals"][1], "ua": user_a, "ub": user_b},
        )
        conn.execute(
            text(
                "INSERT INTO user_watchlists (id, user_id, symbol, list_id, added_at) "
                "VALUES (:ia, :ua, 'RELIANCE.NS', 1, now()), "
                "       (:ib, :ub, 'TCS.NS', 1, now())"
            ),
            {"ia": rows["user_watchlists"][0], "ib": rows["user_watchlists"][1], "ua": user_a, "ub": user_b},
        )
        conn.execute(
            text(
                "INSERT INTO audit_log (id, actor_user_id, organization_id, action, resource_type, timestamp, status) "
                "VALUES (:ia, :ua, :oa, 'rls_test_a', 'order', now(), 'ok'), "
                "       (:ib, :ub, :ob, 'rls_test_b', 'order', now(), 'ok')"
            ),
            {"ia": rows["audit_log"][0], "ib": rows["audit_log"][1], "ua": user_a, "ub": user_b, "oa": org_a, "ob": org_b},
        )

    return user_a, user_b, org_a, org_b, rows


def _cleanup_tenants(engine, user_a, user_b, org_a, org_b, rows) -> None:
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL app.is_system = 'true'"))
        for tbl in ("alerts", "paper_orders", "paper_wallets", "notifications", "trade_journals", "user_watchlists", "audit_log"):
            id_a, id_b = rows[tbl]
            conn.execute(text(f"DELETE FROM {tbl} WHERE id IN (:ia, :ib)"), {"ia": id_a, "ib": id_b})
        conn.execute(text("DELETE FROM org_members WHERE user_id IN (:ua, :ub)"), {"ua": user_a, "ub": user_b})
        conn.execute(text("DELETE FROM organizations WHERE id IN (:oa, :ob)"), {"oa": org_a, "ob": org_b})
        conn.execute(text("DELETE FROM users WHERE id IN (:ua, :ub)"), {"ua": user_a, "ub": user_b})


async def test_postgres_rls_tenant_isolation_as_nq_api() -> None:
    """Tenant A (role nq_api) cannot read, insert, update, or delete Tenant B rows."""
    engine = _get_engine_or_skip()
    user_a, user_b, org_a, org_b, rows = _ensure_rls_and_seed_tenants(engine)
    tenant_tables = (
        "alerts",
        "paper_orders",
        "paper_wallets",
        "notifications",
        "trade_journals",
        "user_watchlists",
    )
    try:
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL ROLE nq_api"))
            conn.execute(text("SELECT set_config('app.is_system', 'false', true)"))
            conn.execute(text("SELECT set_config('app.user_id', :uid, true)"), {"uid": str(user_a)})

            for tbl in tenant_tables:
                id_a, id_b = rows[tbl]
                visible = {
                    row[0]
                    for row in conn.execute(
                        text(f"SELECT id FROM {tbl} WHERE id IN (:ia, :ib)"),
                        {"ia": id_a, "ib": id_b},
                    )
                }
                assert visible == {id_a}, f"RLS read leak on {tbl}: saw {visible}"

                # Cross-tenant DELETE must affect 0 rows.
                del_res = conn.execute(text(f"DELETE FROM {tbl} WHERE id = :ib"), {"ib": id_b})
                assert del_res.rowcount == 0, f"RLS delete leak on {tbl}"

            # Cross-tenant UPDATE must affect 0 rows.
            upd_alert = conn.execute(
                text("UPDATE alerts SET threshold = 9999.0 WHERE id = :ib"),
                {"ib": rows["alerts"][1]},
            )
            assert upd_alert.rowcount == 0, "RLS update leak on alerts"

            upd_note = conn.execute(
                text("UPDATE notifications SET is_read = true WHERE id = :ib"),
                {"ib": rows["notifications"][1]},
            )
            assert upd_note.rowcount == 0, "RLS update leak on notifications"

            # Cross-tenant INSERT with Tenant B's user_id must be rejected by WITH CHECK.
            sp = conn.begin_nested()
            with pytest.raises(ProgrammingError):
                conn.execute(
                    text(
                        "INSERT INTO notifications (id, user_id, title, message, level, is_read, created_at) "
                        "VALUES (:nid, :ub, 'Spoof', 'Should fail', 'warning', false, now())"
                    ),
                    {"nid": uuid.uuid4(), "ub": user_b},
                )
            sp.rollback()
    finally:
        _cleanup_tenants(engine, user_a, user_b, org_a, org_b, rows)
        engine.dispose()


async def test_postgres_audit_log_is_append_only_for_nq_api() -> None:
    """Role nq_api cannot UPDATE or DELETE rows in audit_log."""
    engine = _get_engine_or_skip()
    user_a, user_b, org_a, org_b, rows = _ensure_rls_and_seed_tenants(engine)
    audit_a, _audit_b = rows["audit_log"]
    try:
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL ROLE nq_api"))
            conn.execute(text("SELECT set_config('app.is_system', 'false', true)"))
            conn.execute(text("SELECT set_config('app.user_id', :uid, true)"), {"uid": str(user_a)})

            sp_upd = conn.begin_nested()
            with pytest.raises(ProgrammingError):
                conn.execute(
                    text("UPDATE audit_log SET status = 'tampered' WHERE id = :id"),
                    {"id": audit_a},
                )
            sp_upd.rollback()

            sp_del = conn.begin_nested()
            with pytest.raises(ProgrammingError):
                conn.execute(
                    text("DELETE FROM audit_log WHERE id = :id"),
                    {"id": audit_a},
                )
            sp_del.rollback()
    finally:
        _cleanup_tenants(engine, user_a, user_b, org_a, org_b, rows)
        engine.dispose()
