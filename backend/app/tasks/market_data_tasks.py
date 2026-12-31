"""Celery tasks for background market data ingestion."""

import asyncio
import logging
import random
from datetime import UTC, datetime, timedelta

from celery import shared_task
from sqlalchemy import select

from app.database.connection import get_db
from app.models.instrument import Instrument
from app.models.market import Exchange
from app.models.ohlcv import OHLCV
from app.services.ingestion.provider_manager import crypto_provider_manager, provider_manager

logger = logging.getLogger(__name__)

_EXCHANGE_DEFAULTS = {
    "NSE": {"name": "National Stock Exchange", "country": "IN", "timezone": "Asia/Kolkata"},
    "BSE": {"name": "Bombay Stock Exchange", "country": "IN", "timezone": "Asia/Kolkata"},
    "BINANCE": {"name": "Binance", "country": "ZZ", "timezone": "UTC"},
}


async def _get_or_create_exchange(session, code: str) -> Exchange:
    stmt = select(Exchange).where(Exchange.code == code)
    result = await session.execute(stmt)
    exchange = result.scalar_one_or_none()
    if exchange:
        return exchange

    defaults = _EXCHANGE_DEFAULTS.get(code, {"name": code, "country": "IN", "timezone": "UTC"})
    exchange = Exchange(code=code, **defaults)
    session.add(exchange)
    await session.flush()
    return exchange


async def _seed_universe_async():
    nse_provider = next((p for p in provider_manager.providers if p.name == "nse"), None)
    if not nse_provider:
        logger.error("NSE provider not found")
        return

    universe = await nse_provider.get_universe()
    if not universe:
        logger.warning("No universe data fetched")
        return

    async for session in get_db():
        count = 0
        exchange_cache: dict[str, Exchange] = {}
        symbols = {item["symbol"] for item in universe}
        existing_symbols: set[str] = set()
        if symbols:
            res = await session.execute(
                select(Instrument.canonical_symbol).where(Instrument.canonical_symbol.in_(symbols))
            )
            existing_symbols = set(res.scalars().all())
        for item in universe:
            if item["symbol"] in existing_symbols:
                continue
            exchange_code = item["exchange"]
            exchange = exchange_cache.get(exchange_code)
            if not exchange:
                exchange = await _get_or_create_exchange(session, exchange_code)
                exchange_cache[exchange_code] = exchange

            instrument = Instrument(
                canonical_symbol=item["symbol"],
                display_name=item["display_name"],
                exchange_id=exchange.id,
                is_active=True,
            )
            session.add(instrument)
            existing_symbols.add(item["symbol"])
            count += 1
        await session.commit()
        logger.info(f"Seeded {count} new instruments")


@shared_task(name="market_data.seed_universe")
def seed_universe():
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

    loop.run_until_complete(_seed_universe_async())
    return {"status": "success"}


async def _backfill_historical_data_async(years: int = 5):
    async for session in get_db():
        stmt = select(Instrument).where(Instrument.is_active)
        result = await session.execute(stmt)
        instruments = result.scalars().all()

        start = datetime.now(UTC) - timedelta(days=years * 365)
        end = datetime.now(UTC)

        for inst in instruments:
            logger.info(f"Backfilling {inst.canonical_symbol}...")
            try:
                bars = await provider_manager.get_ohlcv(inst.canonical_symbol, "1d", start, end)
                if bars:
                    bar_times = {bar.time for bar in bars}
                    exist_res = await session.execute(
                        select(OHLCV.timestamp).where(
                            OHLCV.instrument_id == inst.id,
                            OHLCV.interval == "1d",
                            OHLCV.timestamp.in_(bar_times),
                        )
                    )
                    existing_times = set(exist_res.scalars().all())
                    for bar in bars:
                        if bar.time in existing_times:
                            continue
                        session.add(
                            OHLCV(
                                instrument_id=inst.id,
                                timestamp=bar.time,
                                interval="1d",
                                open=bar.open,
                                high=bar.high,
                                low=bar.low,
                                close=bar.close,
                                volume=bar.volume,
                                provider="multi_provider",
                            )
                        )
                        existing_times.add(bar.time)
                    await session.commit()
                # Jitter to avoid hammering provider
                await asyncio.sleep(random.uniform(0.5, 2.0))
            except Exception as e:
                logger.error(f"Failed backfilling {inst.canonical_symbol}: {e}")
                await session.rollback()


@shared_task(name="market_data.backfill_historical_data")
def backfill_historical_data(years: int = 5):
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

    loop.run_until_complete(_backfill_historical_data_async(years=years))
    return {"status": "success"}


async def _seed_crypto_universe_async():
    """Seed active USDT-quoted Binance pairs as Instrument rows (asset_class=CRYPTO)."""
    binance = crypto_provider_manager.providers[0]
    universe = await binance.get_universe()
    if not universe:
        logger.warning("No crypto universe data fetched")
        return

    async for session in get_db():
        exchange = await _get_or_create_exchange(session, "BINANCE")
        count = 0
        symbols = {item["symbol"] for item in universe}
        existing_symbols: set[str] = set()
        if symbols:
            res = await session.execute(
                select(Instrument.canonical_symbol).where(Instrument.canonical_symbol.in_(symbols))
            )
            existing_symbols = set(res.scalars().all())
        for item in universe:
            if item["symbol"] in existing_symbols:
                continue
            session.add(
                Instrument(
                    canonical_symbol=item["symbol"],
                    display_name=item["display_name"],
                    exchange_id=exchange.id,
                    asset_class="CRYPTO",
                    currency=item["quote_asset"],
                    is_active=True,
                )
            )
            existing_symbols.add(item["symbol"])
            count += 1
        await session.commit()
        logger.info(f"Seeded {count} new crypto instruments")


@shared_task(name="market_data.seed_crypto_universe")
def seed_crypto_universe():
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

    loop.run_until_complete(_seed_crypto_universe_async())
    return {"status": "success"}


async def _backfill_crypto_historical_data_async(years: int = 2):
    """Backfill OHLCV history for every active CRYPTO instrument via Binance."""
    async for session in get_db():
        stmt = select(Instrument).where(
            Instrument.is_active, Instrument.asset_class == "CRYPTO"
        )
        result = await session.execute(stmt)
        instruments = result.scalars().all()

        start = datetime.now(UTC) - timedelta(days=years * 365)
        end = datetime.now(UTC)

        for inst in instruments:
            logger.info(f"Backfilling {inst.canonical_symbol}...")
            try:
                bars = await crypto_provider_manager.get_ohlcv(
                    inst.canonical_symbol, "1d", start, end
                )
                if bars:
                    bar_times = {bar.time for bar in bars}
                    exist_res = await session.execute(
                        select(OHLCV.timestamp).where(
                            OHLCV.instrument_id == inst.id,
                            OHLCV.interval == "1d",
                            OHLCV.timestamp.in_(bar_times),
                        )
                    )
                    existing_times = set(exist_res.scalars().all())
                    for bar in bars:
                        if bar.time in existing_times:
                            continue
                        session.add(
                            OHLCV(
                                instrument_id=inst.id,
                                timestamp=bar.time,
                                interval="1d",
                                open=bar.open,
                                high=bar.high,
                                low=bar.low,
                                close=bar.close,
                                volume=bar.volume,
                                provider="binance",
                            )
                        )
                        existing_times.add(bar.time)
                    await session.commit()
                await asyncio.sleep(random.uniform(0.2, 0.6))
            except Exception as e:
                logger.error(f"Failed backfilling {inst.canonical_symbol}: {e}")
                await session.rollback()


@shared_task(name="market_data.backfill_crypto_historical_data")
def backfill_crypto_historical_data(years: int = 2):
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

    loop.run_until_complete(_backfill_crypto_historical_data_async(years=years))
    return {"status": "success"}
