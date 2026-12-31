"""Phase 2: Add concurrent performance indexes and backtest_jobs user FK.

Revision ID: c3d4e5f6a7b8
Revises: b2c3d4e5f6a7
Create Date: 2026-12-30 22:35:00.000000

Live production safety:
- All PostgreSQL indexes are created with ``CREATE INDEX CONCURRENTLY`` inside
  ``autocommit_block()`` so live tables are never write-locked.
- Uses ``if_not_exists=True`` so re-runs are idempotent.
- Adds ``fk_backtest_jobs_user_id_users`` using ``NOT VALID`` + ``VALIDATE CONSTRAINT``
  to avoid write-locking ``backtest_jobs``.
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "c3d4e5f6a7b8"
down_revision: str | None = "b2c3d4e5f6a7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEXES: tuple[tuple[str, str, list[str]], ...] = (
    ("ix_paper_accounts_user_id", "paper_accounts", ["user_id"]),
    ("ix_email_jobs_status", "email_jobs", ["status"]),
    ("ix_blog_posts_status", "blog_posts", ["status"]),
    ("ix_csrf_tokens_expires_at", "csrf_tokens", ["expires_at"]),
    ("ix_alert_events_is_delivered", "alert_events", ["is_delivered"]),
    ("ix_backtest_jobs_status", "backtest_jobs", ["status"]),
    ("ix_api_keys_status", "api_keys", ["status"]),
    ("ix_email_otps_email_created_at", "email_otps", ["email", "created_at"]),
)


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    if is_pg:
        with op.get_context().autocommit_block():
            for idx_name, table_name, columns in _INDEXES:
                op.create_index(
                    idx_name,
                    table_name,
                    columns,
                    unique=False,
                    if_not_exists=True,
                    postgresql_concurrently=True,
                )

        # Ensure backtest_jobs.user_id FK exists without blocking concurrent writes.
        op.execute(
            """
            DO $$
            BEGIN
                IF to_regclass('public.backtest_jobs') IS NOT NULL
                   AND to_regclass('public.users') IS NOT NULL
                   AND NOT EXISTS (
                       SELECT 1
                       FROM pg_constraint
                       WHERE conname = 'fk_backtest_jobs_user_id_users'
                         AND conrelid = 'public.backtest_jobs'::regclass
                   ) THEN
                    ALTER TABLE public.backtest_jobs
                        ADD CONSTRAINT fk_backtest_jobs_user_id_users
                        FOREIGN KEY (user_id) REFERENCES public.users(id)
                        ON DELETE CASCADE NOT VALID;
                END IF;
            END
            $$;
            """
        )
        op.execute(
            """
            DO $$
            BEGIN
                IF EXISTS (
                    SELECT 1
                    FROM pg_constraint
                    WHERE conname = 'fk_backtest_jobs_user_id_users'
                      AND conrelid = 'public.backtest_jobs'::regclass
                      AND NOT convalidated
                ) THEN
                    ALTER TABLE public.backtest_jobs
                        VALIDATE CONSTRAINT fk_backtest_jobs_user_id_users;
                END IF;
            END
            $$;
            """
        )
    else:
        for idx_name, table_name, columns in _INDEXES:
            op.create_index(idx_name, table_name, columns, unique=False, if_not_exists=True)


def downgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    if is_pg:
        op.execute(
            "ALTER TABLE public.backtest_jobs DROP CONSTRAINT IF EXISTS fk_backtest_jobs_user_id_users;"
        )
        with op.get_context().autocommit_block():
            for idx_name, table_name, _ in reversed(_INDEXES):
                op.drop_index(
                    idx_name,
                    table_name=table_name,
                    if_exists=True,
                    postgresql_concurrently=True,
                )
    else:
        for idx_name, table_name, _ in reversed(_INDEXES):
            op.drop_index(idx_name, table_name=table_name, if_exists=True)
