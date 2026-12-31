"""Add preferences (JSONB) and onboarding_completed (Boolean) to users.

Revision ID: f6a7b8c9d0e1
Revises: e5f6a7b8c9d0
Create Date: 2026-12-30 23:59:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "f6a7b8c9d0e1"
down_revision: str | None = "e5f6a7b8c9d0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_cols = {col["name"] for col in inspector.get_columns("users")}

    if "preferences" not in existing_cols:
        json_type = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
        op.add_column("users", sa.Column("preferences", json_type, nullable=True))

    if "onboarding_completed" not in existing_cols:
        op.add_column(
            "users",
            sa.Column(
                "onboarding_completed",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("false"),
            ),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_cols = {col["name"] for col in inspector.get_columns("users")}

    if "onboarding_completed" in existing_cols:
        op.drop_column("users", "onboarding_completed")
    if "preferences" in existing_cols:
        op.drop_column("users", "preferences")
