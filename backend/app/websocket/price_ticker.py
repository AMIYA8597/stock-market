# backend/app/websocket/price_ticker.py
"""Real-time price ticker – publishes ticks and signals to Redis channel 'prices.ticks'."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pandas as pd
from redis.asyncio import Redis

from app.database.connection import async_session_factory
from app.services.market_data_service import MarketDataService
from app.services.paper_trading import PaperTradingService

logger = logging.getLogger(__name__)

from app.core.distributed_lock import RedisDistributedLock, make_instance_id

_LEADER_LOCK_KEY = "nq:lock:price_ticker"
_LEADER_LOCK_TTL = 45
_INSTANCE_ID = make_instance_id()
_LEADER_LOCK: RedisDistributedLock | None = None
_MAX_SYMBOLS_PER_CYCLE = 250


def is_market_hours() -> bool:
    """Check if Indian stock market is open (9:15 AM - 3:30 PM IST, Mon-Fri)."""
    ist = timezone(timedelta(hours=5, minutes=30))
    now = datetime.now(ist)
    if now.weekday() >= 5:
        return False
    market_open = now.replace(hour=9, minute=15, second=0, microsecond=0)
    market_close = now.replace(hour=15, minute=30, second=0, microsecond=0)
    return market_open <= now <= market_close


def _compute_indicators_sync(
    hist: list[dict[str, Any]], price: float
) -> tuple[float | None, float | None, float | None, float | None, float | None, float | None]:
    """Run synchronous pandas-ta calculations in a worker thread."""
    closes = [float(h["close"]) for h in hist] + [price]
    closes_df = pd.DataFrame({"close": closes})
    ema9 = closes_df.ta.ema(close="close", length=9)
    ema21 = closes_df.ta.ema(close="close", length=21)
    rsi = closes_df.ta.rsi(close="close", length=14)
    macd_df = closes_df.ta.macd(close="close", fast=12, slow=26, signal=9)

    ema9_val = float(ema9.iloc[-1]) if ema9 is not None and not pd.isna(ema9.iloc[-1]) else None
    ema21_val = float(ema21.iloc[-1]) if ema21 is not None and not pd.isna(ema21.iloc[-1]) else None
    rsi_val = float(rsi.iloc[-1]) if rsi is not None and not pd.isna(rsi.iloc[-1]) else None
    macd_val = macd_sig = macd_h = None
    if macd_df is not None:
        if not pd.isna(macd_df.iloc[-1, 0]):
            macd_val = float(macd_df.iloc[-1, 0])
        if not pd.isna(macd_df.iloc[-1, 1]):
            macd_h = float(macd_df.iloc[-1, 1])
        if not pd.isna(macd_df.iloc[-1, 2]):
            macd_sig = float(macd_df.iloc[-1, 2])
    return ema9_val, ema21_val, rsi_val, macd_val, macd_sig, macd_h


async def _try_acquire_leader_lock(redis: Redis) -> bool:
    """Acquire or atomically renew the cluster-wide ticker lease (fail-closed)."""
    global _LEADER_LOCK
    if _LEADER_LOCK is None or _LEADER_LOCK._explicit_redis is not redis:
        _LEADER_LOCK = RedisDistributedLock(
            _LEADER_LOCK_KEY,
            ttl_seconds=_LEADER_LOCK_TTL,
            owner_id=_INSTANCE_ID,
            redis_client=redis,
        )
    if _LEADER_LOCK.acquired:
        if await _LEADER_LOCK.renew(_LEADER_LOCK_TTL):
            return True
    return await _LEADER_LOCK.acquire()


async def run_price_ticker(redis: Redis) -> None:
    """Leader-elected loop fetching and broadcasting active symbols to Redis."""
    logger.info("Starting run_price_ticker background loop")

    from sqlalchemy import select

    from app.models.paper_trading import PaperOrder, PaperPosition
    from app.models.watchlist import UserWatchlist

    while True:
        try:
            is_leader = await _try_acquire_leader_lock(redis)
            if not is_leader:
                await asyncio.sleep(10)
                continue

            market_open = is_market_hours()

            symbols_to_poll: set[str] = set(MarketDataService.NSE_NIFTY50[:5])
            pending_order_symbols: set[str] = set()

            try:
                async with async_session_factory() as session:
                    wl_res = await session.execute(
                        select(UserWatchlist.symbol).distinct().limit(_MAX_SYMBOLS_PER_CYCLE)
                    )
                    symbols_to_poll.update([s for s in wl_res.scalars().all() if s])

                    pp_res = await session.execute(
                        select(PaperPosition.symbol).distinct().limit(_MAX_SYMBOLS_PER_CYCLE)
                    )
                    symbols_to_poll.update([s for s in pp_res.scalars().all() if s])

                    # Fetch only symbols that actually have PENDING orders once per cycle
                    # instead of opening a DB session for every symbol every tick.
                    po_res = await session.execute(
                        select(PaperOrder.symbol).where(PaperOrder.status == "PENDING").distinct()
                    )
                    pending_order_symbols = {
                        str(s).upper() for s in po_res.scalars().all() if s
                    }
                    symbols_to_poll.update(pending_order_symbols)
            except Exception as db_err:
                logger.debug(f"Failed to fetch symbols from DB: {db_err}")

            try:
                active_from_redis = await redis.smembers("active_symbols")
                if active_from_redis:
                    for item in active_from_redis:
                        sym_str = item.decode("utf-8") if isinstance(item, bytes) else str(item)
                        if sym_str:
                            symbols_to_poll.add(sym_str)
            except Exception as redis_err:
                logger.debug(f"Failed to fetch active_symbols from Redis: {redis_err}")

            symbols_list = sorted(symbols_to_poll)[:_MAX_SYMBOLS_PER_CYCLE]
            if not symbols_list:
                await asyncio.sleep(10)
                continue

            batch_quotes = await MarketDataService.get_batch_quotes(symbols_list)
            batch_start_time = time.monotonic()

            for sym in symbols_list:
                try:
                    quote = batch_quotes.get(sym)
                    if not quote or quote.get("price") is None:
                        continue

                    normalized_symbol = str(quote["symbol"])
                    price = float(quote["price"])
                    skip_heavy_calcs = (time.monotonic() - batch_start_time) > 2.0

                    ema9_val = ema21_val = rsi_val = None
                    macd_val = macd_sig = macd_h = None
                    if not skip_heavy_calcs:
                        try:
                            hist = await MarketDataService.get_history(
                                normalized_symbol, interval="1d", period="3mo"
                            )
                            if hist and len(hist) >= 10:
                                (
                                    ema9_val,
                                    ema21_val,
                                    rsi_val,
                                    macd_val,
                                    macd_sig,
                                    macd_h,
                                ) = await asyncio.to_thread(_compute_indicators_sync, hist, price)
                        except Exception as ind_err:
                            logger.warning(
                                f"Failed to calculate indicators for tick {normalized_symbol}: {ind_err}"
                            )

                    tick = {
                        "type": "tick",
                        "symbol": normalized_symbol,
                        "payload": {
                            "price": price,
                            "change": float(quote.get("change", 0.0)),
                            "change_pct": float(quote.get("change_pct", 0.0)),
                            "market_closed": not market_open,
                            "ema9": ema9_val,
                            "ema21": ema21_val,
                            "rsi": rsi_val,
                            "macd": macd_val,
                            "macd_signal": macd_sig,
                            "macd_hist": macd_h,
                        },
                        "ts": datetime.now(UTC).isoformat(),
                        "source": quote.get("source", "unknown"),
                    }

                    try:
                        await redis.publish("prices.ticks", json.dumps(tick, default=str))
                    except Exception as pe:
                        logger.warning(f"Failed to publish tick to Redis for {sym}: {pe}")

                    if (
                        normalized_symbol.upper() in pending_order_symbols
                        or sym.upper() in pending_order_symbols
                    ):
                        try:
                            async with async_session_factory() as session:
                                await PaperTradingService.check_and_execute_limit_orders(
                                    session, normalized_symbol, Decimal(str(price))
                                )
                        except Exception as order_err:
                            logger.error(
                                f"Error checking limit orders for {normalized_symbol}: {order_err}"
                            )

                    if not skip_heavy_calcs:
                        try:
                            from app.services.prediction_engine import _cache_fetch

                            pred = await _cache_fetch(normalized_symbol)
                            if pred and pred.get("is_computed", False):
                                ens = pred.get("ensemble", {})
                                rsi_str = f"{rsi_val:.1f}" if rsi_val is not None else "N/A"
                                macd_str = f"{macd_val:.2f}" if macd_val is not None else "N/A"
                                ema9_str = f"{ema9_val:.2f}" if ema9_val is not None else "N/A"
                                rationale = (
                                    f"RSI is {rsi_str}. MACD is {macd_str}. Price is ₹{price:,.2f} "
                                    f"vs EMA9 ₹{ema9_str}. Ensemble suggests {ens.get('direction')} "
                                    f"(Conf: {ens.get('confidence', 0.5) * 100:.1f}%)."
                                )
                                signal_msg = {
                                    "type": "signal",
                                    "symbol": normalized_symbol,
                                    "payload": {
                                        "direction": ens.get("direction", "NEUTRAL"),
                                        "confidence": float(ens.get("confidence", 0.5)),
                                        "raw_ensemble": float(ens.get("raw_ensemble", 0.0)),
                                        "stop_loss": float(ens.get("stop_loss", price)),
                                        "take_profit": float(ens.get("take_profit", price)),
                                        "rationale": rationale,
                                    },
                                    "ts": datetime.now(UTC).isoformat(),
                                    "source": "system",
                                }
                                await redis.publish(
                                    "prices.ticks", json.dumps(signal_msg, default=str)
                                )
                        except Exception as sig_err:
                            logger.warning(
                                f"Failed to emit cached signal for tick {normalized_symbol}: {sig_err}"
                            )
                except Exception as e:
                    logger.debug(f"Ticker processing failed for symbol={sym}: {e}")

        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"Error in run_price_ticker loop: {e}", exc_info=True)

        sleep_time = 10 if market_open else 300
        await asyncio.sleep(sleep_time)
