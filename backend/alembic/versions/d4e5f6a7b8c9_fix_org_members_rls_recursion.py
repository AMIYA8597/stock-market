"""Phase 5: Fix PostgreSQL RLS infinite recursion on org_members via SECURITY DEFINER helpers.

Revision ID: d4e5f6a7b8c9
Revises: c3d4e5f6a7b8
Create Date: 2026-12-30 23:45:00.000000

Live PostgreSQL RLS integration testing (`test_postgres_rls.py`) revealed
PostgreSQL error 42P17 ("infinite recursion detected in policy for relation
org_members") whenever role `nq_api` queried `org_members`, `alerts`, or any
org-scoped table whose policy queried `org_members`.

This migration re-applies the canonical idempotent `alembic/rls.sql`, which
replaces self-referencing subqueries with `SECURITY DEFINER` SQL helpers
(`current_user_org_ids()` and `current_user_admin_org_ids()`) pinned to
`SET search_path = public`.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from alembic import op

revision: str = "d4e5f6a7b8c9"
down_revision: str | None = "c3d4e5f6a7b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    rls_sql_path = Path(__file__).resolve().parent.parent / "rls.sql"
    op.execute(rls_sql_path.read_text(encoding="utf-8"))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # Keep non-recursive policies active on downgrade rather than reintroducing
    # error 42P17 infinite recursion or disabling RLS.
    op.execute("SELECT 1")
