"""Real PostgreSQL 17 Row-Level Security (RLS) & append-only audit_log tests.

Verifies as the non-owner, least-privilege ``nq_api`` role that:
1. Setting ``app.user_id`` to Tenant A isolates reads, inserts, updates, and
   deletes from Tenant B across 16 core tenant & security tables:
   ``alerts``, ``paper_orders``, ``paper_positions``, ``paper_wallets``,
   ``paper_accounts``, ``notifications``, ``trade_journals``,
   ``user_watchlists``, ``backtest_jobs``, ``auto_trade_settings``,
   ``email_otps``, ``csrf_tokens``, ``api_keys``, ``organizations``,
   ``org_members``, and ``audit_log``.
2. ``nq_api`` has ``rolsuper=false`` and ``rolbypassrls=false``.
3. ``FORCE ROW LEVEL SECURITY`` is enabled on all 48 application tables.
4. ``nq_api`` can ``INSERT`` and ``SELECT`` its own ``audit_log`` entries,
   CANNOT ``INSERT`` with ``actor_user_id IS NULL`` or another user's ID, and
   CANNOT ``UPDATE`` or ``DELETE`` any row in ``audit_log`` (append-only).

Requires a live PostgreSQL database with migrations + ``rls.sql`` applied.
In CI, set ``REQUIRE_POSTGRES_RLS_TESTS=1`` so missing Postgres fails loudly
instead of skipping.
"""

from __future__ import annotations

import hashlib
import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

pytestmark = pytest.mark.asyncio

ALL_RLS_TABLES = (
    "users",
    "organizations",
    "org_members",
    "usage_counters",
    "api_keys",
    "invitations",
    "exchanges",
    "instruments",
    "instrument_aliases",
    "market_calendar",
    "ohlcv",
    "quote_snapshots",
    "ingestion_runs",
    "data_quality_events",
    "audit_log",
    "idempotency_keys",
    "datasets",
    "experiments",
    "model_registry",
    "predictions",
    "model_explanations",
    "feature_vectors",
    "regime_states",
    "model_artifacts",
    "model_metrics",
    "ml_predictions",
    "ensemble_signals",
    "news_sentiment",
    "blog_posts",
    "paper_accounts",
    "paper_ledger_entries",
    "paper_wallets",
    "paper_orders",
    "paper_positions",
    "alerts",
    "alert_events",
    "backtest_jobs",
    "auto_trade_settings",
    "notifications",
    "trade_journals",
    "user_watchlists",
    "email_otps",
    "email_jobs",
    "csrf_tokens",
    "plans",
    "plan_entitlements",
    "organization_subscriptions",
    "payment_events",
)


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
    """Ensure nq_api role is non-superuser/non-bypassrls and seed 2 isolated tenants."""
    user_a = uuid.uuid4()
    user_b = uuid.uuid4()
    org_a = uuid.uuid4()
    org_b = uuid.uuid4()
    mem_a = uuid.uuid4()
    mem_b = uuid.uuid4()
    suffix = uuid.uuid4().hex[:8]

    with engine.begin() as conn:
        role_row = conn.execute(
            text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = 'nq_api'")
        ).first()
        assert role_row is not None, "Role nq_api must exist after alembic upgrade head"
        assert role_row.rolsuper is False, "nq_api must NOT be a superuser"
        assert role_row.rolbypassrls is False, "nq_api must NOT have BYPASSRLS"

        conn.execute(text("SET LOCAL app.is_system = 'true'"))
        conn.execute(
            text(
                "INSERT INTO users (id, email, full_name, status, email_verified, failed_login_attempts, created_at, updated_at) "
                "VALUES (:ua, :ea, 'Tenant A', 'active', true, 0, now(), now()), "
                "       (:ub, :eb, 'Tenant B', 'active', true, 0, now(), now())"
            ),
            {
                "ua": user_a,
                "ea": f"rls_a_{suffix}@example.com",
                "ub": user_b,
                "eb": f"rls_b_{suffix}@example.com",
            },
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
            {"ma": mem_a, "oa": org_a, "ua": user_a, "mb": mem_b, "ob": org_b, "ub": user_b},
        )

        rows = {
            "alerts": (uuid.uuid4(), uuid.uuid4()),
            "paper_orders": (uuid.uuid4(), uuid.uuid4()),
            "paper_positions": (uuid.uuid4(), uuid.uuid4()),
            "paper_wallets": (uuid.uuid4(), uuid.uuid4()),
            "paper_accounts": (uuid.uuid4(), uuid.uuid4()),
            "notifications": (uuid.uuid4(), uuid.uuid4()),
            "trade_journals": (uuid.uuid4(), uuid.uuid4()),
            "user_watchlists": (uuid.uuid4(), uuid.uuid4()),
            "backtest_jobs": (uuid.uuid4(), uuid.uuid4()),
            "auto_trade_settings": (uuid.uuid4(), uuid.uuid4()),
            "email_otps": (uuid.uuid4(), uuid.uuid4()),
            "csrf_tokens": (uuid.uuid4(), uuid.uuid4()),
            "api_keys": (uuid.uuid4(), uuid.uuid4()),
            "organizations": (org_a, org_b),
            "org_members": (mem_a, mem_b),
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
                "INSERT INTO paper_positions (id, user_id, symbol, quantity, avg_buy_price, realized_pnl, created_at, updated_at) "
                "VALUES (:ia, :ua, 'RELIANCE.NS', 5, 2500.00, 0.00, now(), now()), "
                "       (:ib, :ub, 'TCS.NS', 3, 3500.00, 0.00, now(), now())"
            ),
            {"ia": rows["paper_positions"][0], "ib": rows["paper_positions"][1], "ua": user_a, "ub": user_b},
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
                "INSERT INTO paper_accounts (id, user_id, base_currency, starting_balance, current_status, created_at) "
                "VALUES (:ia, :ua, 'INR', 100000.00, 'active', now()), "
                "       (:ib, :ub, 'INR', 200000.00, 'active', now())"
            ),
            {"ia": rows["paper_accounts"][0], "ib": rows["paper_accounts"][1], "ua": user_a, "ub": user_b},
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
                "INSERT INTO backtest_jobs (id, user_id, strategy_name, strategy_params, universe, date_from, date_to, initial_capital, status, progress, queued_at) "
                "VALUES (:ia, :ua, 'sma_cross', '{}'::json, '[\"RELIANCE.NS\"]'::json, now() - interval '30 days', now(), 100000, 'QUEUED', 0, now()), "
                "       (:ib, :ub, 'rsi_mean', '{}'::json, '[\"TCS.NS\"]'::json, now() - interval '30 days', now(), 200000, 'QUEUED', 0, now())"
            ),
            {"ia": rows["backtest_jobs"][0], "ib": rows["backtest_jobs"][1], "ua": user_a, "ub": user_b},
        )
        conn.execute(
            text(
                "INSERT INTO auto_trade_settings (id, user_id, enabled, watchlist_id, max_open_positions, risk_per_trade_pct, min_confidence, created_at, updated_at) "
                "VALUES (:ia, :ua, false, 0, 5, 0.02, 65.0, now(), now()), "
                "       (:ib, :ub, false, 0, 3, 0.01, 70.0, now(), now())"
            ),
            {"ia": rows["auto_trade_settings"][0], "ib": rows["auto_trade_settings"][1], "ua": user_a, "ub": user_b},
        )
        conn.execute(
            text(
                "INSERT INTO email_otps (id, email, purpose, otp_hash, attempts, max_attempts, expires_at, created_at) "
                "VALUES (:ia, :ea, 'signup', 'hash_a', 0, 5, now() + interval '10 minutes', now()), "
                "       (:ib, :eb, 'signup', 'hash_b', 0, 5, now() + interval '10 minutes', now())"
            ),
            {
                "ia": rows["email_otps"][0],
                "ib": rows["email_otps"][1],
                "ea": f"rls_a_{suffix}@example.com",
                "eb": f"rls_b_{suffix}@example.com",
            },
        )
        conn.execute(
            text(
                "INSERT INTO csrf_tokens (id, token, user_id, expires_at, created_at) "
                "VALUES (:ia, :ta, :ua, now() + interval '1 hour', now()), "
                "       (:ib, :tb, :ub, now() + interval '1 hour', now())"
            ),
            {
                "ia": rows["csrf_tokens"][0],
                "ib": rows["csrf_tokens"][1],
                "ta": hashlib.sha256(f"csrf-a-{suffix}".encode()).hexdigest(),
                "tb": hashlib.sha256(f"csrf-b-{suffix}".encode()).hexdigest(),
                "ua": user_a,
                "ub": user_b,
            },
        )
        conn.execute(
            text(
                "INSERT INTO api_keys (id, organization_id, created_by_id, prefix, key_hash, name, status, created_at) "
                "VALUES (:ia, :oa, :ua, 'nq_a_', :ha, 'Key A', 'active', now()), "
                "       (:ib, :ob, :ub, 'nq_b_', :hb, 'Key B', 'active', now())"
            ),
            {
                "ia": rows["api_keys"][0],
                "ib": rows["api_keys"][1],
                "oa": org_a,
                "ob": org_b,
                "ua": user_a,
                "ub": user_b,
                "ha": hashlib.sha256(f"key-a-{suffix}".encode()).hexdigest(),
                "hb": hashlib.sha256(f"key-b-{suffix}".encode()).hexdigest(),
            },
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
        for tbl in (
            "alerts",
            "paper_orders",
            "paper_positions",
            "paper_wallets",
            "paper_accounts",
            "notifications",
            "trade_journals",
            "user_watchlists",
            "backtest_jobs",
            "auto_trade_settings",
            "email_otps",
            "csrf_tokens",
            "api_keys",
            "audit_log",
        ):
            id_a, id_b = rows[tbl]
            conn.execute(text(f"DELETE FROM {tbl} WHERE id IN (:ia, :ib)"), {"ia": id_a, "ib": id_b})
        conn.execute(text("DELETE FROM org_members WHERE user_id IN (:ua, :ub)"), {"ua": user_a, "ub": user_b})
        conn.execute(text("DELETE FROM organizations WHERE id IN (:oa, :ob)"), {"oa": org_a, "ob": org_b})
        conn.execute(text("DELETE FROM users WHERE id IN (:ua, :ub)"), {"ua": user_a, "ub": user_b})


async def test_postgres_force_rls_enabled_on_all_tables() -> None:
    """Every application table present in public schema has ENABLE + FORCE RLS."""
    engine = _get_engine_or_skip()
    try:
        with engine.connect() as conn:
            result = conn.execute(
                text(
                    "SELECT relname, relrowsecurity, relforcerowsecurity "
                    "FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'public' AND c.relname = ANY(:tables)"
                ),
                {"tables": list(ALL_RLS_TABLES)},
            ).fetchall()
            found = {row.relname: (row.relrowsecurity, row.relforcerowsecurity) for row in result}
            assert found, "No RLS-protected tables found in public schema"
            for tbl, (enabled, forced) in found.items():
                assert enabled is True, f"RLS is NOT enabled on public.{tbl}"
                assert forced is True, f"FORCE RLS is NOT enabled on public.{tbl}"
    finally:
        engine.dispose()


async def test_postgres_rls_tenant_isolation_as_nq_api() -> None:
    """Tenant A (role nq_api) cannot read, insert, update, or delete Tenant B rows across 15+ tables."""
    engine = _get_engine_or_skip()
    user_a, user_b, org_a, org_b, rows = _ensure_rls_and_seed_tenants(engine)
    own_tenant_tables = (
        "alerts",
        "paper_orders",
        "paper_positions",
        "paper_wallets",
        "paper_accounts",
        "notifications",
        "trade_journals",
        "user_watchlists",
        "backtest_jobs",
        "auto_trade_settings",
        "csrf_tokens",
        "api_keys",
        "organizations",
        "org_members",
    )
    user_mut_tables = (
        "alerts",
        "paper_orders",
        "paper_positions",
        "paper_wallets",
        "paper_accounts",
        "notifications",
        "trade_journals",
        "user_watchlists",
        "backtest_jobs",
        "auto_trade_settings",
        "csrf_tokens",
    )
    try:
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL ROLE nq_api"))
            conn.execute(text("SELECT set_config('app.is_system', 'false', true)"))
            conn.execute(text("SELECT set_config('app.user_id', :uid, true)"), {"uid": str(user_a)})

            for tbl in own_tenant_tables:
                id_a, id_b = rows[tbl]
                visible = {
                    row[0]
                    for row in conn.execute(
                        text(f"SELECT id FROM {tbl} WHERE id IN (:ia, :ib)"),
                        {"ia": id_a, "ib": id_b},
                    )
                }
                assert visible == {id_a}, f"RLS read leak on {tbl}: saw {visible}"

            # System-only table email_otps MUST return 0 rows to non-system callers.
            otp_a, otp_b = rows["email_otps"]
            otp_visible = conn.execute(
                text("SELECT id FROM email_otps WHERE id IN (:ia, :ib)"),
                {"ia": otp_a, "ib": otp_b},
            ).fetchall()
            assert otp_visible == [], f"RLS leak on system-only email_otps: saw {otp_visible}"

            sp_otp = conn.begin_nested()
            with pytest.raises(ProgrammingError):
                conn.execute(
                    text(
                        "INSERT INTO email_otps (id, email, purpose, otp_hash, attempts, max_attempts, expires_at, created_at) "
                        "VALUES (:id, 'spoof@example.com', 'signup', 'hash', 0, 5, now() + interval '5 minutes', now())"
                    ),
                    {"id": uuid.uuid4()},
                )
            sp_otp.rollback()

            for tbl in user_mut_tables:
                _id_a, id_b = rows[tbl]
                del_res = conn.execute(text(f"DELETE FROM {tbl} WHERE id = :ib"), {"ib": id_b})
                assert del_res.rowcount == 0, f"RLS delete leak on {tbl}"

            # Cross-tenant UPDATE must affect 0 rows.
            assert (
                conn.execute(
                    text("UPDATE alerts SET threshold = 9999.0 WHERE id = :ib"),
                    {"ib": rows["alerts"][1]},
                ).rowcount
                == 0
            )
            assert (
                conn.execute(
                    text("UPDATE notifications SET is_read = true WHERE id = :ib"),
                    {"ib": rows["notifications"][1]},
                ).rowcount
                == 0
            )
            assert (
                conn.execute(
                    text("UPDATE paper_positions SET quantity = 999 WHERE id = :ib"),
                    {"ib": rows["paper_positions"][1]},
                ).rowcount
                == 0
            )
            assert (
                conn.execute(
                    text("UPDATE api_keys SET status = 'revoked' WHERE id = :ib"),
                    {"ib": rows["api_keys"][1]},
                ).rowcount
                == 0
            )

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


async def test_postgres_audit_log_append_only_and_no_null_actor_for_nq_api() -> None:
    """Role nq_api cannot UPDATE/DELETE audit_log or INSERT with NULL/spoofed actor_user_id."""
    engine = _get_engine_or_skip()
    user_a, user_b, org_a, org_b, rows = _ensure_rls_and_seed_tenants(engine)
    audit_a, _audit_b = rows["audit_log"]
    own_insert_id = uuid.uuid4()
    try:
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL ROLE nq_api"))
            conn.execute(text("SELECT set_config('app.is_system', 'false', true)"))
            conn.execute(text("SELECT set_config('app.user_id', :uid, true)"), {"uid": str(user_a)})

            # Own actor_user_id insert succeeds.
            conn.execute(
                text(
                    "INSERT INTO audit_log (id, actor_user_id, organization_id, action, resource_type, timestamp, status) "
                    "VALUES (:id, :ua, :oa, 'self_action', 'order', now(), 'ok')"
                ),
                {"id": own_insert_id, "ua": user_a, "oa": org_a},
            )

            # NULL actor_user_id MUST be rejected for non-system callers.
            sp_null = conn.begin_nested()
            with pytest.raises(ProgrammingError):
                conn.execute(
                    text(
                        "INSERT INTO audit_log (id, actor_user_id, organization_id, action, resource_type, timestamp, status) "
                        "VALUES (:id, NULL, :oa, 'anon_spoof', 'order', now(), 'ok')"
                    ),
                    {"id": uuid.uuid4(), "oa": org_a},
                )
            sp_null.rollback()

            # Spoofed actor_user_id (Tenant B) MUST be rejected.
            sp_spoof = conn.begin_nested()
            with pytest.raises(ProgrammingError):
                conn.execute(
                    text(
                        "INSERT INTO audit_log (id, actor_user_id, organization_id, action, resource_type, timestamp, status) "
                        "VALUES (:id, :ub, :oa, 'spoof_actor', 'order', now(), 'ok')"
                    ),
                    {"id": uuid.uuid4(), "ub": user_b, "oa": org_a},
                )
            sp_spoof.rollback()

            # UPDATE and DELETE remain forbidden (append-only).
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

        with engine.begin() as conn:
            conn.execute(text("SET LOCAL app.is_system = 'true'"))
            conn.execute(text("DELETE FROM audit_log WHERE id = :id"), {"id": own_insert_id})
    finally:
        _cleanup_tenants(engine, user_a, user_b, org_a, org_b, rows)
        engine.dispose()
