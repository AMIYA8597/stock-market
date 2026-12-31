"""Add composite and partial scalability indexes for hot query paths.

Revision ID: f8a2c4e1b903
Revises: c0698f36e21e
Create Date: 2026-12-29 18:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f8a2c4e1b903"
down_revision: str | None = "c0698f36e21e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Paper trading hot paths (history pagination + pending limit-order scans)
    op.create_index("ix_paper_orders_user_timestamp", "paper_orders", ["user_id", "timestamp"])
    op.create_index(
        "ix_paper_orders_pending_symbol",
        "paper_orders",
        ["symbol", "status"],
        postgresql_where=sa.text("status = 'PENDING'"),
    )

    # Market time-series hot paths
    op.create_index("ix_ohlcv_inst_interval_ts", "ohlcv", ["instrument_id", "interval", "timestamp"])
    op.create_index(
        "ix_quote_snapshots_inst_observed", "quote_snapshots", ["instrument_id", "observed_at"]
    )

    # Alerts & notifications
    op.create_index("ix_alerts_org_created", "alerts", ["organization_id", "created_at"])
    op.create_index(
        "ix_alerts_active_symbol",
        "alerts",
        ["symbol"],
        postgresql_where=sa.text("is_active IS TRUE"),
    )
    op.create_index(
        "ix_alert_events_org_created", "alert_events", ["organization_id", "created_at"]
    )
    op.create_index(
        "ix_notifications_user_read_created", "notifications", ["user_id", "is_read", "created_at"]
    )

    # Quant signals, regimes, sentiment
    op.create_index("ix_regime_states_symbol_time", "regime_states", ["symbol_id", "time"])
    op.create_index("ix_ensemble_signals_symbol_time", "ensemble_signals", ["symbol_id", "time"])
    op.create_index(
        "ix_news_sentiment_symbol_published", "news_sentiment", ["symbol_id", "published_at"]
    )

    # Billing
    op.create_index(
        "ix_org_subscriptions_status_plan", "organization_subscriptions", ["status", "plan_id"]
    )
    op.create_index(
        "ix_payment_events_type_status_received",
        "payment_events",
        ["event_type", "processing_status", "received_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_payment_events_type_status_received", table_name="payment_events")
    op.drop_index("ix_org_subscriptions_status_plan", table_name="organization_subscriptions")
    op.drop_index("ix_news_sentiment_symbol_published", table_name="news_sentiment")
    op.drop_index("ix_ensemble_signals_symbol_time", table_name="ensemble_signals")
    op.drop_index("ix_regime_states_symbol_time", table_name="regime_states")
    op.drop_index("ix_notifications_user_read_created", table_name="notifications")
    op.drop_index("ix_alert_events_org_created", table_name="alert_events")
    op.drop_index("ix_alerts_active_symbol", table_name="alerts")
    op.drop_index("ix_alerts_org_created", table_name="alerts")
    op.drop_index("ix_quote_snapshots_inst_observed", table_name="quote_snapshots")
    op.drop_index("ix_ohlcv_inst_interval_ts", table_name="ohlcv")
    op.drop_index("ix_paper_orders_pending_symbol", table_name="paper_orders")
    op.drop_index("ix_paper_orders_user_timestamp", table_name="paper_orders")
