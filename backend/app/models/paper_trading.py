import uuid
from datetime import UTC, date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, Index, Numeric, String, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.connection import Base


class PaperWallet(Base):
    __tablename__ = "paper_wallets"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    balance: Mapped[float] = mapped_column(Numeric(18, 2), default=100000.00)
    locked_margin: Mapped[float] = mapped_column(Numeric(18, 2), default=0.00)
    realized_pnl: Mapped[float] = mapped_column(Numeric(18, 2), default=0.00)
    daily_loss_limit: Mapped[float] = mapped_column(Numeric(18, 2), default=5000.00)
    daily_realized_loss: Mapped[float] = mapped_column(Numeric(18, 2), default=0.00)
    last_reset_date: Mapped[date] = mapped_column(Date, default=date.today)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC), onupdate=lambda: datetime.now(UTC))


class PaperOrder(Base):
    __tablename__ = "paper_orders"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    symbol: Mapped[str] = mapped_column(String(100), nullable=False)
    side: Mapped[str] = mapped_column(String(10), nullable=False)  # BUY, SELL
    quantity: Mapped[float] = mapped_column(Numeric(18, 6), nullable=False)
    price: Mapped[float | None] = mapped_column(Numeric(18, 6))  # Execution price
    order_type: Mapped[str] = mapped_column(String(20), nullable=False)  # MARKET, LIMIT
    limit_price: Mapped[float | None] = mapped_column(Numeric(18, 6))
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="PENDING")  # PENDING, FILLED, CANCELLED, REJECTED
    brokerage: Mapped[float] = mapped_column(Numeric(18, 6), default=0.0)
    stt: Mapped[float] = mapped_column(Numeric(18, 6), default=0.0)
    slippage: Mapped[float] = mapped_column(Numeric(18, 6), default=0.0)
    net_amount: Mapped[float] = mapped_column(Numeric(18, 6), default=0.0)
    signal_relation: Mapped[str | None] = mapped_column(String(50))  # AGREEMENT, AGAINST, INDEPENDENT
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC), onupdate=lambda: datetime.now(UTC))
    __table_args__ = (
        Index("ix_paper_orders_user_timestamp", "user_id", "timestamp"),
        Index(
            "ix_paper_orders_pending_symbol",
            "symbol",
            "status",
            postgresql_where=text("status = 'PENDING'"),
        ),
    )


class PaperPosition(Base):
    __tablename__ = "paper_positions"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    symbol: Mapped[str] = mapped_column(String(100), nullable=False)
    quantity: Mapped[float] = mapped_column(Numeric(18, 6), nullable=False)
    avg_buy_price: Mapped[float] = mapped_column(Numeric(18, 6), nullable=False)
    realized_pnl: Mapped[float] = mapped_column(Numeric(18, 6), default=0.00)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC), onupdate=lambda: datetime.now(UTC))
    __table_args__ = (UniqueConstraint("user_id", "symbol", name="uq_paper_pos_user_symbol"),)
