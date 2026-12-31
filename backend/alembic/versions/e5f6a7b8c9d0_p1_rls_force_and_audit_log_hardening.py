"""P1 Security: FORCE RLS on all tables, harden audit_log_insert, add usage_counters unique index.

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
Create Date: 2026-12-30 23:55:00.000000

Applies:
1. Partial unique index ``uq_usage_counters_org_metric_period`` on
   ``usage_counters (organization_id, metric, period_start, period_end)``
   WHERE ``organization_id IS NOT NULL`` so atomic PostgreSQL
   ``INSERT ... ON CONFLICT DO UPDATE`` quota enforcement is race-free.
2. Canonical idempotent ``alembic/rls.sql``, which enforces:
   - Explicit ``NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE`` on ``nq_api``
   - ``ALTER TABLE ... FORCE ROW LEVEL SECURITY`` across all 48 protected tables
   - Least-privilege ``ALTER DEFAULT PRIVILEGES`` for future tables/sequences/functions
   - ``audit_log_insert`` disallowing ``actor_user_id IS NULL`` for non-system callers
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from alembic import op

revision: str = "e5f6a7b8c9d0"
down_revision: str | None = "d4e5f6a7b8c9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # Deduplicate any pre-existing conflicting usage_counters rows safely before
    # creating the partial unique index (keeps the highest current_count row).
    op.execute(
        """
        DO $$
        BEGIN
            IF to_regclass('public.usage_counters') IS NOT NULL THEN
                DELETE FROM public.usage_counters a
                USING public.usage_counters b
                WHERE a.organization_id IS NOT NULL
                  AND a.organization_id = b.organization_id
                  AND a.metric = b.metric
                  AND a.period_start = b.period_start
                  AND a.period_end = b.period_end
                  AND (
                      a.current_count < b.current_count
                      OR (a.current_count = b.current_count AND a.id::text < b.id::text)
                  );
                CREATE UNIQUE INDEX IF NOT EXISTS uq_usage_counters_org_metric_period
                    ON public.usage_counters (organization_id, metric, period_start, period_end)
                    WHERE organization_id IS NOT NULL;
            END IF;
        END
        $$;
        """
    )

    rls_sql_path = Path(__file__).resolve().parent.parent / "rls.sql"
    op.execute(rls_sql_path.read_text(encoding="utf-8"))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # Preserve hardened RLS policies on downgrade; only drop the added unique index.
    op.execute("DROP INDEX IF EXISTS public.uq_usage_counters_org_metric_period")
