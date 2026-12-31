"""Database schema integrity integration tests."""

from __future__ import annotations

import pytest
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import create_async_engine

import app.models  # noqa: F401 - register all ORM tables on Base.metadata
from app.database.connection import Base

REQUIRED_TABLES = {
    "users",
    "organizations",
    "org_members",
    "alerts",
    "paper_orders",
    "paper_wallets",
    "notifications",
    "trade_journals",
    "user_watchlists",
    "audit_log",
    "idempotency_keys",
    "email_otps",
    "csrf_tokens",
    "plans",
    "payment_events",
}


@pytest.mark.asyncio
async def test_schema():
    """Verify full ORM metadata creates cleanly with primary keys and required tables."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

            def _inspect_schema(sync_conn):
                inspector = inspect(sync_conn)
                table_names = set(inspector.get_table_names())
                missing = REQUIRED_TABLES - table_names
                assert not missing, f"Missing required schema tables: {sorted(missing)}"

                for tbl in sorted(REQUIRED_TABLES):
                    pk = inspector.get_pk_constraint(tbl)
                    assert pk and pk.get("constrained_columns"), (
                        f"Table {tbl} is missing a primary key constraint"
                    )
                    cols = {c["name"] for c in inspector.get_columns(tbl)}
                    if tbl in {
                        "alerts",
                        "paper_orders",
                        "paper_wallets",
                        "notifications",
                        "trade_journals",
                        "user_watchlists",
                    }:
                        assert "user_id" in cols, f"Tenant table {tbl} missing user_id column"

            await conn.run_sync(_inspect_schema)
    finally:
        await engine.dispose()
