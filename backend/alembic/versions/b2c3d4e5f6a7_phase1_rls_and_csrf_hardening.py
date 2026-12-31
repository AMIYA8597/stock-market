"""Phase 1: Align PostgreSQL RLS across all tables, append-only audit_log, and harden csrf_tokens.

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f7
Create Date: 2026-12-30 00:00:00.000000

Backwards-compatible and idempotent:
- Standardizes RLS helper functions on app.user_id, app.auth_id, app.is_system
- Enables RLS on all 48 application tables
- Adds full SELECT/INSERT/UPDATE/DELETE policies for user-owned tables
- Adds policies for previously policy-less RLS-enabled tables
- Revokes UPDATE, DELETE on audit_log from nq_api (append-only)
- Hashes any legacy plaintext csrf_tokens.token values (SHA-256) and adds FK on user_id -> users.id
"""
from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from alembic import op

revision: str = "b2c3d4e5f6a7"
down_revision: str | None = "a1b2c3d4e5f7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # 1. Harden csrf_tokens: store SHA-256 hashes (varchar(64)) and enforce FK on users.id.
    op.execute(
        """
        DO $$
        BEGIN
            IF to_regclass('public.csrf_tokens') IS NOT NULL THEN
                -- Remove expired/unparseable tokens so UUID conversion succeeds cleanly.
                DELETE FROM public.csrf_tokens
                WHERE user_id IS NULL
                   OR user_id::text !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$';

                -- Remove orphaned rows whose user no longer exists before adding FK.
                DELETE FROM public.csrf_tokens c
                WHERE NOT EXISTS (
                    SELECT 1 FROM public.users u WHERE u.id::text = c.user_id::text
                );

                -- Hash any non-SHA256 plaintext tokens using built-in sha256().
                UPDATE public.csrf_tokens
                SET token = encode(sha256(convert_to(token, 'UTF8')), 'hex')
                WHERE token !~ '^[0-9a-f]{64}$';

                ALTER TABLE public.csrf_tokens
                    ALTER COLUMN token TYPE varchar(64);

                IF EXISTS (
                    SELECT 1
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = 'csrf_tokens'
                      AND column_name = 'user_id'
                      AND data_type <> 'uuid'
                ) THEN
                    ALTER TABLE public.csrf_tokens
                        ALTER COLUMN user_id TYPE uuid USING user_id::uuid;
                END IF;

                IF NOT EXISTS (
                    SELECT 1
                    FROM pg_constraint
                    WHERE conname = 'fk_csrf_tokens_user_id_users'
                      AND conrelid = 'public.csrf_tokens'::regclass
                ) THEN
                    ALTER TABLE public.csrf_tokens
                        ADD CONSTRAINT fk_csrf_tokens_user_id_users
                        FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
                END IF;
            END IF;
        END
        $$;
        """
    )

    # 2. Apply canonical idempotent RLS policy file.
    rls_sql_path = Path(__file__).resolve().parent.parent / "rls.sql"
    rls_sql = rls_sql_path.read_text(encoding="utf-8")
    op.execute(rls_sql)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # Restore write grants on audit_log and drop FK on csrf_tokens; keep RLS enabled
    # to avoid accidentally exposing production data on rollback.
    op.execute(
        """
        DO $$
        BEGIN
            IF to_regclass('public.audit_log') IS NOT NULL
               AND EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'nq_api') THEN
                GRANT UPDATE, DELETE ON public.audit_log TO nq_api;
            END IF;

            IF to_regclass('public.csrf_tokens') IS NOT NULL
               AND EXISTS (
                   SELECT 1 FROM pg_constraint
                   WHERE conname = 'fk_csrf_tokens_user_id_users'
                     AND conrelid = 'public.csrf_tokens'::regclass
               ) THEN
                ALTER TABLE public.csrf_tokens
                    DROP CONSTRAINT fk_csrf_tokens_user_id_users;
            END IF;
        END
        $$;
        """
    )
