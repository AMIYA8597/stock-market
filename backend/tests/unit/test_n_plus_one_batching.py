"""Regression tests confirming N+1 query loops are batched."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1 import models as models_api
from app.api.v1 import portfolio as portfolio_api
from app.database.connection import Base
from app.models.alerts import Alert
from app.models.market import Exchange, Instrument, QuoteSnapshot
from app.tasks import alert_tasks as ev


@pytest.mark.asyncio
async def test_alert_evaluator_uses_constant_queries_for_multiple_alerts() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    query_count = 0

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def _count_queries(*_args, **_kwargs) -> None:
        nonlocal query_count
        query_count += 1

    factory = async_sessionmaker(engine, expire_on_commit=False)
    org_id = uuid.uuid4()
    user_id = uuid.uuid4()
    now = datetime.now(UTC)

    async with factory() as session:
        exch = Exchange(code="NSE", name="NSE", country="IN", timezone="Asia/Kolkata")
        session.add(exch)
        await session.flush()

        for i, sym in enumerate(["RELIANCE", "TCS", "INFY", "HDFCBANK", "ICICIBANK"]):
            inst = Instrument(
                canonical_symbol=sym,
                display_name=sym,
                exchange_id=exch.id,
                asset_class="EQUITY",
                is_active=True,
                is_tradable=True,
            )
            session.add(inst)
            await session.flush()
            session.add(
                QuoteSnapshot(
                    instrument_id=inst.id,
                    provider="yfinance",
                    freshness_status="fresh",
                    price=Decimal(100 + i),
                    observed_at=now - timedelta(minutes=1),
                    provider_timestamp=now - timedelta(minutes=1),
                )
            )
            session.add(
                Alert(
                    organization_id=org_id,
                    user_id=user_id,
                    symbol=sym,
                    alert_type="PRICE_ABOVE",
                    threshold=99999.0,  # Won't trigger
                    is_active=True,
                )
            )
        await session.commit()

    query_count = 0
    with patch.object(ev, "async_session_factory", factory):
        await ev.evaluator.evaluate_alerts()

    # Exactly 2 SELECTs regardless of 5 alerts:
    # 1) Active alerts joined with instruments
    # 2) Single batched window query for latest QuoteSnapshot per instrument
    assert query_count == 2
    await engine.dispose()


@pytest.mark.asyncio
async def test_portfolio_get_holdings_calls_batch_quotes_once() -> None:
    uid = uuid.uuid4()
    now = datetime.now(UTC)
    fake_user = SimpleNamespace(id=str(uid))

    wallet_res = MagicMock()
    wallet_res.scalar_one_or_none.return_value = SimpleNamespace(balance=Decimal("50000"))

    pos_res = MagicMock()
    pos_res.scalars.return_value.all.return_value = [
        SimpleNamespace(
            symbol="RELIANCE",
            quantity=Decimal("10"),
            avg_buy_price=Decimal("2500"),
            updated_at=now,
        ),
        SimpleNamespace(
            symbol="TCS",
            quantity=Decimal("5"),
            avg_buy_price=Decimal("3500"),
            updated_at=now,
        ),
    ]

    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[wallet_res, pos_res])

    batch_mock = AsyncMock(
        return_value={"RELIANCE": {"price": 2600}, "TCS": {"price": 3600}}
    )
    single_mock = AsyncMock(side_effect=AssertionError("get_quote should not be called in loop"))

    with (
        patch("app.services.market_data_service.MarketDataService.get_batch_quotes", batch_mock),
        patch("app.services.market_data_service.MarketDataService.get_quote", single_mock),
    ):
        resp = await portfolio_api.get_holdings(current_user=fake_user, db=db)

    assert batch_mock.await_count == 1
    assert set(batch_mock.await_args.args[0]) == {"RELIANCE", "TCS"}
    assert single_mock.await_count == 0
    assert resp.total_current_value == Decimal("44000.00")


@pytest.mark.asyncio
async def test_portfolio_list_portfolios_does_not_double_query_wallet() -> None:
    uid = uuid.uuid4()
    fake_user = SimpleNamespace(id=str(uid))
    holdings_resp = portfolio_api.HoldingsResponse(
        holdings=[],
        total_invested=Decimal("0.00"),
        total_current_value=Decimal("0.00"),
        total_unrealized_pnl=Decimal("0.00"),
        total_unrealized_pnl_pct=Decimal("0.0000"),
        cash_balance=Decimal("12345.67"),
        portfolio_value=Decimal("12345.67"),
        timestamp=datetime.now(UTC),
    )
    account_res = MagicMock()
    account_res.scalar_one_or_none.return_value = Decimal("100000.00")
    db = AsyncMock()
    db.execute = AsyncMock(return_value=account_res)
    with patch.object(portfolio_api, "get_holdings", AsyncMock(return_value=holdings_resp)):
        result = await portfolio_api.list_portfolios(current_user=fake_user, db=db)

    assert db.execute.await_count == 1
    assert result[0]["initial_capital"] == 100000.0
    assert result[0]["cash_balance"] == 12345.67


@pytest.mark.asyncio
async def test_models_accuracy_batch_queries_once() -> None:
    res = MagicMock()
    res.all.return_value = [
        ("tft", 0.5, 0.02, 0.01),
        ("tft", -0.3, -0.01, -0.02),
        ("lstm_attn", 0.8, 0.03, 0.02),
    ]
    db = AsyncMock()
    db.execute = AsyncMock(return_value=res)

    out = await models_api._query_model_metrics_batch(db, ["tft", "lstm_attention"])

    assert db.execute.await_count == 1
    assert set(out.keys()) == {"tft", "lstm_attention"}
    assert out["tft"].directional_accuracy == Decimal("1.0")
    assert out["lstm_attention"].directional_accuracy == Decimal("1.0")


@pytest.mark.asyncio
async def test_upstox_instrument_sync_uses_constant_selects() -> None:
    from app.models.market import InstrumentAlias
    from app.tasks import upstox_instrument_tasks as u_tasks

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, expire_on_commit=False)

    select_count = 0

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def _count_selects(_conn, _cursor, statement, *_args) -> None:
        nonlocal select_count
        if statement.lstrip().upper().startswith("SELECT"):
            select_count += 1

    sample_equities = [
        {
            "exchange": "NSE_EQ",
            "instrument_type": "EQ",
            "trading_symbol": f"SYM{i}",
            "name": f"Company {i}",
            "instrument_key": f"NSE_EQ|INE000A0000{i}",
        }
        for i in range(10)
    ]

    async def _fake_get_db():
        async with factory() as session:
            yield session

    with (
        patch.object(u_tasks, "_fetch_upstox_nse_instruments", AsyncMock(return_value=sample_equities)),
        patch.object(u_tasks, "async_session_factory", factory),
    ):
        summary = await u_tasks._sync_upstox_instruments_async(create_missing=True)

    # Exactly 3 SELECTs regardless of 10 equities:
    # 1) Exchange("NSE"), 2) batch Instruments IN(...), 3) batch InstrumentAlias IN(...)
    assert select_count == 3
    assert summary["new_instruments_created"] == 10
    assert summary["new_aliases_created"] == 10

    # Re-run: all 10 should be skipped as already_aliased, still 3 SELECTs.
    select_count = 0
    with (
        patch.object(u_tasks, "_fetch_upstox_nse_instruments", AsyncMock(return_value=sample_equities)),
        patch.object(u_tasks, "async_session_factory", factory),
    ):
        summary2 = await u_tasks._sync_upstox_instruments_async(create_missing=True)

    assert select_count == 3
    assert summary2["already_aliased"] == 10
    assert summary2["new_instruments_created"] == 0
    assert summary2["new_aliases_created"] == 0
    _ = InstrumentAlias
    await engine.dispose()


@pytest.mark.asyncio
async def test_market_data_seed_universe_uses_constant_selects() -> None:
    from app.tasks import market_data_tasks as md_tasks

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, expire_on_commit=False)

    select_count = 0

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def _count_selects(_conn, _cursor, statement, *_args) -> None:
        nonlocal select_count
        if statement.lstrip().upper().startswith("SELECT"):
            select_count += 1

    fake_nse = SimpleNamespace(
        name="nse",
        get_universe=AsyncMock(
            return_value=[
                {"symbol": f"NSE{i}", "display_name": f"NSE Stock {i}", "exchange": "NSE"}
                for i in range(10)
            ]
        ),
    )

    async def _fake_get_db():
        async with factory() as session:
            yield session

    with (
        patch.object(md_tasks.provider_manager, "providers", [fake_nse]),
        patch.object(md_tasks, "get_db", _fake_get_db),
    ):
        await md_tasks._seed_universe_async()

    # Exactly 2 SELECTs regardless of 10 universe items:
    # 1) batch Instrument.canonical_symbol IN(...), 2) Exchange("NSE") (cached in-loop)
    assert select_count == 2
    await engine.dispose()
