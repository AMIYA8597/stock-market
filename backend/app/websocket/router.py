"""WebSocket endpoints for prices, signals, alerts, and backtest progress."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

# Logging
from app.core.logging import get_logger

# Import MarketDataService for real quotes
from app.services.market_data_service import MarketDataService

# Import prediction engine for real signal streaming
from app.services.prediction_engine import get_full_prediction

logger = get_logger(__name__)

from app.websocket.connection_manager import get_connection_manager

router = APIRouter(prefix="/ws")

_MAX_SYMBOLS_PER_SOCKET = 50
_ACTIVE_SYMBOLS_TTL_SECONDS = 300


def _validate_ws_origin(websocket: WebSocket) -> bool:
    """Validate WebSocket Origin header against configured CORS allowlist."""
    origin = websocket.headers.get("origin")
    if not origin:
        return True
    try:
        from app.core.config import get_settings

        settings = get_settings()
        allowed = {o.rstrip("/").lower() for o in (settings.BACKEND_CORS_ORIGINS or []) if o}
        if not allowed:
            return not settings.is_production
        return origin.rstrip("/").lower() in allowed
    except Exception:
        return False


async def _check_ws_origin_or_close(websocket: WebSocket) -> bool:
    if _validate_ws_origin(websocket):
        return True
    await websocket.close(code=1008, reason="Origin not allowed")
    return False


async def _increment_active_symbol(redis_client, sym: str) -> None:
    try:
        count = await redis_client.hincrby("active_symbol_counts", sym, 1)
        await redis_client.setex(f"active_symbol_hb:{sym}", _ACTIVE_SYMBOLS_TTL_SECONDS, "1")
        if hasattr(redis_client, "expire"):
            await redis_client.expire("active_symbol_counts", _ACTIVE_SYMBOLS_TTL_SECONDS * 2)
        if count == 1:
            await redis_client.sadd("active_symbols", sym)
    except Exception:
        pass


async def _decrement_active_symbol(redis_client, sym: str) -> None:
    try:
        count = await redis_client.hincrby("active_symbol_counts", sym, -1)
        if count <= 0:
            await redis_client.srem("active_symbols", sym)
            await redis_client.hdel("active_symbol_counts", sym)
            await redis_client.delete(f"active_symbol_hb:{sym}")
    except Exception:
        pass


def _symbol_channels(symbol: str) -> tuple[str, str]:
    clean = symbol.upper().strip()
    base = clean.split(".", 1)[0]
    return f"market:{clean}", f"market:{base}"


# Removed dead ws_portfolio_feed route (unused)
# @router.websocket("/portfolio")
# async def ws_portfolio_feed(websocket: WebSocket):
#     manager = get_connection_manager()
#     channel = "portfolio:live"
#     await manager.connect(websocket, channel)
#     try:
#         while True:
#             await websocket.receive_text()
#     except WebSocketDisconnect:
#         await manager.disconnect(websocket, channel)


@router.websocket("/prices")
async def ws_prices(websocket: WebSocket, ticket: str = ""):
    if not await _check_ws_origin_or_close(websocket):
        return
    from app.database.redis_client import get_redis_client
    from app.websocket.ws_auth import authenticate_ws

    user_id = await authenticate_ws(websocket, ticket)
    if not user_id:
        return

    # Live ticks arrive via ConnectionManager's single shared Redis Pub/Sub
    # listener (zero per-client Redis pubsub connections).
    manager = get_connection_manager()
    await manager.connect(websocket)
    subscribed_symbols: set[str] = set()
    redis_client = await get_redis_client()

    try:
        while True:
            payload = await websocket.receive_json()
            action = str(payload.get("action", "")).lower()
            symbols = [str(s).upper().strip() for s in payload.get("symbols", []) if s]
            if action == "subscribe":
                remaining = max(0, _MAX_SYMBOLS_PER_SOCKET - len(subscribed_symbols))
                new_syms = [s for s in symbols if s not in subscribed_symbols][:remaining]
                for sym in new_syms:
                    subscribed_symbols.add(sym)
                    ch_exact, ch_base = _symbol_channels(sym)
                    await manager.subscribe(websocket, ch_exact)
                    if ch_base != ch_exact:
                        await manager.subscribe(websocket, ch_base)
                    await _increment_active_symbol(redis_client, sym)

                if new_syms:
                    try:
                        quotes = await MarketDataService.get_batch_quotes(new_syms[:25])
                        for sym, q in quotes.items():
                            if q and q.get("price") is not None:
                                await manager.send_personal(
                                    websocket,
                                    {
                                        "type": "tick",
                                        "symbol": q.get("symbol", sym),
                                        "payload": {
                                            "price": float(q["price"]),
                                            "change": float(q.get("change", 0.0)),
                                            "change_pct": float(q.get("change_pct", 0.0)),
                                        },
                                        "ts": datetime.now(UTC).isoformat(),
                                        "source": q.get("source", "yfinance"),
                                    },
                                )
                    except Exception as q_err:
                        logger.debug(f"Error sending initial quote snapshot: {q_err}")
            elif action == "unsubscribe":
                for sym in symbols:
                    if sym in subscribed_symbols:
                        subscribed_symbols.remove(sym)
                        ch_exact, ch_base = _symbol_channels(sym)
                        await manager.unsubscribe(websocket, ch_exact)
                        if ch_base != ch_exact:
                            await manager.unsubscribe(websocket, ch_base)
                        await _decrement_active_symbol(redis_client, sym)
    except WebSocketDisconnect:
        pass
    except asyncio.CancelledError:
        pass
    except Exception as e:
        logger.debug(f"ws_prices connection error: {e}")
    finally:
        for sym in list(subscribed_symbols):
            await _decrement_active_symbol(redis_client, sym)
        await manager.disconnect(websocket)


@router.websocket("/signals")
async def ws_signals(websocket: WebSocket, ticket: str = ""):
    if not await _check_ws_origin_or_close(websocket):
        return
    from app.websocket.ws_auth import authenticate_ws

    user_id = await authenticate_ws(websocket, ticket)
    if not user_id:
        return
    """Stream real signal_update messages from the 7-layer prediction engine.

    Each subscribed symbol is computed via get_full_prediction (with a 60s in-process
    cache). Instruments where the engine returns is_computed=False are skipped — never
    replaced with random data.
    """
    manager = get_connection_manager()
    await manager.connect(websocket)
    channel = "signals:global"
    await manager.subscribe(websocket, channel)
    subscribed_symbols: set[str] = set()
    try:
        while True:
            # Receive subscription messages with a 2-second timeout
            try:
                payload = await asyncio.wait_for(websocket.receive_json(), timeout=2.0)
                action = str(payload.get("action", "")).lower()
                symbols = [str(s).upper() for s in payload.get("symbols", [])]
                if action == "subscribe":
                    remaining = max(0, _MAX_SYMBOLS_PER_SOCKET - len(subscribed_symbols))
                    new_syms = [s for s in symbols if s and s not in subscribed_symbols][:remaining]
                    subscribed_symbols.update(new_syms)
                elif action == "unsubscribe":
                    subscribed_symbols.difference_update(symbols)
            except TimeoutError:
                pass
            except WebSocketDisconnect:
                break
            except Exception:
                pass

            if subscribed_symbols:
                from app.database.redis_client import cache_get, cache_set, get_redis

                redis = await get_redis()
                for symbol in sorted(subscribed_symbols):
                    result = await cache_get(redis, f"ws:signal:{symbol}")
                    if not result:
                        try:
                            result = await get_full_prediction(symbol)
                            if result and result.get("is_computed", False):
                                from datetime import timedelta

                                await cache_set(
                                    redis, f"ws:signal:{symbol}", result, ttl=timedelta(seconds=60)
                                )
                        except Exception as e:
                            logger.debug(
                                "ws_signals_prediction_error symbol=%s error=%s", symbol, str(e)
                            )
                            result = None

                    if not result or not result.get("is_computed", False):
                        continue

                    ens = result.get("ensemble", {})
                    direction = ens.get("direction", "NEUTRAL")
                    signal_score = ens.get("raw_ensemble", 0.0)
                    confidence = ens.get("confidence", 0.5)

                    try:
                        await manager.send_personal(
                            websocket,
                            {
                                "type": "signal",
                                "symbol": symbol,
                                "payload": {
                                    "signal": round(float(signal_score), 4),
                                    "confidence": round(float(confidence), 4),
                                    "direction": direction,
                                },
                                "ts": datetime.now(UTC).isoformat(),
                                "source": "system",
                            },
                        )
                    except Exception as e:
                        logger.debug("ws_signals_send_error symbol=%s error=%s", symbol, str(e))

            # Rate-limit: avoid hammering the prediction engine
            await asyncio.sleep(5.0)
    except WebSocketDisconnect:
        pass
    finally:
        await manager.disconnect(websocket)


@router.websocket("/alerts")
async def ws_alerts(websocket: WebSocket, ticket: str = ""):
    if not await _check_ws_origin_or_close(websocket):
        return
    from app.websocket.ws_auth import authenticate_ws

    user_id = await authenticate_ws(websocket, ticket)
    if not user_id:
        return
    manager = get_connection_manager()
    await manager.connect(websocket)
    await manager.subscribe(websocket, f"alerts:{user_id}")
    await manager.subscribe(websocket, "signals:alerts")
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        await manager.disconnect(websocket)


@router.websocket("/backtest-progress")
async def ws_backtest_progress(websocket: WebSocket, ticket: str):
    if not await _check_ws_origin_or_close(websocket):
        return
    from uuid import UUID

    from sqlalchemy import select

    from app.database.connection import async_session_factory
    from app.models.backtest import BacktestJob
    from app.websocket.ws_auth import authenticate_ws

    user_id_str = await authenticate_ws(websocket, ticket)
    if not user_id_str:
        return

    manager = get_connection_manager()
    await manager.connect(websocket)
    # Tenant-isolated channel matching backtest_tasks.py (never broadcast one
    # user's backtest progress to every connected client).
    channel = f"backtest:{user_id_str}"
    await manager.subscribe(websocket, channel)

    subscribed_job_id = None

    try:
        while True:
            try:
                msg = await asyncio.wait_for(websocket.receive_json(), timeout=1.0)
                if isinstance(msg, dict) and msg.get("action") == "subscribe":
                    requested_job_id = msg.get("job_id")
                    if requested_job_id:
                        # Verify ownership
                        try:
                            job_uuid = UUID(requested_job_id)
                            async with async_session_factory() as session:
                                stmt = select(BacktestJob).where(
                                    BacktestJob.id == job_uuid,
                                    BacktestJob.user_id == UUID(user_id_str),
                                )
                                res = await session.execute(stmt)
                                job = res.scalar_one_or_none()
                                if job:
                                    subscribed_job_id = requested_job_id
                        except Exception:
                            pass
            except TimeoutError:
                pass
            except WebSocketDisconnect:
                break
            except Exception:
                pass

            if subscribed_job_id:
                from app.tasks.backtest_tasks import get_backtest_progress

                pct = await get_backtest_progress(subscribed_job_id)
                if pct is None:
                    try:
                        job_uuid = UUID(subscribed_job_id)
                        async with async_session_factory() as session:
                            stmt = select(BacktestJob).where(
                                BacktestJob.id == job_uuid,
                                BacktestJob.user_id == UUID(user_id_str),
                            )
                            res = await session.execute(stmt)
                            job = res.scalar_one_or_none()
                            if job:
                                if job.status in ("COMPLETED", "DONE", "FAILED"):
                                    pct = 100
                                else:
                                    pct = int(job.progress or 0)
                            else:
                                pct = 0
                    except Exception:
                        pct = 0

                await manager.send_personal(
                    websocket,
                    {
                        "type": "progress",
                        "symbol": None,
                        "payload": {
                            "job_id": subscribed_job_id,
                            "pct": pct,
                            "current_date": datetime.now(UTC).date().isoformat(),
                        },
                        "ts": datetime.now(UTC).isoformat(),
                        "source": "system",
                    },
                )
                if pct >= 100:
                    await asyncio.sleep(2.0)
            else:
                await asyncio.sleep(2.0)
    except WebSocketDisconnect:
        pass
    finally:
        await manager.disconnect(websocket)


@router.websocket("/stream")
async def ws_stream(websocket: WebSocket, ticket: str = ""):
    if not await _check_ws_origin_or_close(websocket):
        return
    import time

    from app.database.redis_client import cache_get, get_redis_client
    from app.services.prediction_engine import _cache_fetch
    from app.websocket.ws_auth import authenticate_ws

    user_id = await authenticate_ws(websocket, ticket, allow_anonymous=True)
    if not user_id:
        return

    redis = await get_redis_client()
    manager = get_connection_manager()
    await manager.connect(websocket)

    if user_id != "anonymous":
        await manager.subscribe(websocket, f"alerts:{user_id}")
        await manager.subscribe(websocket, "signals:alerts")

    # Ticks fan out from ConnectionManager's single shared Redis Pub/Sub listener
    # via "market:{SYMBOL}" channels (zero per-client Redis connections).
    subscribed_price_symbols: set[str] = set()
    subscribed_signal_symbols: set[str] = set()
    last_signal_sent_at: dict[str, float] = {}

    async def send_initial_quotes(symbols: list[str]) -> None:
        try:
            quotes = await MarketDataService.get_batch_quotes(symbols[:25])
            for sym, q in quotes.items():
                if q and q.get("price") is not None:
                    await manager.send_personal(
                        websocket,
                        {
                            "type": "tick",
                            "symbol": q.get("symbol", sym),
                            "payload": {
                                "price": float(q["price"]),
                                "change": float(q.get("change", 0.0)),
                                "change_pct": float(q.get("change_pct", 0.0)),
                            },
                            "ts": datetime.now(UTC).isoformat(),
                            "source": q.get("source", "live"),
                        },
                    )
        except Exception as exc:
            logger.debug("ws_stream_initial_quotes_error error=%s", str(exc))

    bg_tasks: set[asyncio.Task] = set()

    try:
        while True:
            try:
                payload = await asyncio.wait_for(websocket.receive_json(), timeout=2.0)
                action = str(payload.get("action", "")).lower()
                channel = str(payload.get("channel", "")).lower()
                symbols = [str(s).upper().strip() for s in payload.get("symbols", []) if s]

                if action == "subscribe":
                    if channel in ("prices", ""):
                        remaining = max(0, _MAX_SYMBOLS_PER_SOCKET - len(subscribed_price_symbols))
                        new_price_syms = [
                            s for s in symbols if s not in subscribed_price_symbols
                        ][:remaining]
                        for symbol in new_price_syms:
                            subscribed_price_symbols.add(symbol)
                            ch_exact, ch_base = _symbol_channels(symbol)
                            await manager.subscribe(websocket, ch_exact)
                            if ch_base != ch_exact:
                                await manager.subscribe(websocket, ch_base)
                            if user_id != "anonymous":
                                await _increment_active_symbol(redis, symbol)
                        if new_price_syms:
                            t = asyncio.create_task(send_initial_quotes(new_price_syms))
                            bg_tasks.add(t)
                            t.add_done_callback(bg_tasks.discard)
                    if channel in ("signals", ""):
                        remaining_sig = max(
                            0, _MAX_SYMBOLS_PER_SOCKET - len(subscribed_signal_symbols)
                        )
                        for sym in symbols:
                            if len(subscribed_signal_symbols) >= _MAX_SYMBOLS_PER_SOCKET:
                                break
                            subscribed_signal_symbols.add(sym)
                            if remaining_sig <= 0:
                                break
                elif action == "unsubscribe":
                    if channel in ("prices", ""):
                        for symbol in symbols:
                            if symbol in subscribed_price_symbols:
                                subscribed_price_symbols.remove(symbol)
                                ch_exact, ch_base = _symbol_channels(symbol)
                                await manager.unsubscribe(websocket, ch_exact)
                                if ch_base != ch_exact:
                                    await manager.unsubscribe(websocket, ch_base)
                                if user_id != "anonymous":
                                    await _decrement_active_symbol(redis, symbol)
                    if channel in ("signals", ""):
                        subscribed_signal_symbols.difference_update(symbols)
            except TimeoutError:
                pass
            except WebSocketDisconnect:
                break
            except Exception:
                pass

            if subscribed_signal_symbols:
                now_mono = time.monotonic()
                for symbol in sorted(subscribed_signal_symbols):
                    if now_mono - last_signal_sent_at.get(symbol, 0.0) < 15.0:
                        continue
                    result = await _cache_fetch(symbol)
                    if not result:
                        result = await cache_get(redis, f"ws:signal:{symbol}")
                    if not result or not result.get("is_computed", False):
                        continue

                    last_signal_sent_at[symbol] = now_mono
                    ens = result.get("ensemble", {})
                    direction = ens.get("direction", "NEUTRAL")
                    signal_score = ens.get("raw_ensemble", 0.0)
                    confidence = ens.get("confidence", 0.5)

                    try:
                        await manager.send_personal(
                            websocket,
                            {
                                "type": "signal",
                                "symbol": symbol,
                                "payload": {
                                    "signal": round(float(signal_score), 4),
                                    "confidence": round(float(confidence), 4),
                                    "direction": direction,
                                },
                                "ts": datetime.now(UTC).isoformat(),
                                "source": "system",
                            },
                        )
                    except Exception:
                        pass

    except WebSocketDisconnect:
        pass
    finally:
        for t in list(bg_tasks):
            t.cancel()
        if user_id != "anonymous":
            for sym in list(subscribed_price_symbols):
                await _decrement_active_symbol(redis, sym)
        await manager.disconnect(websocket)
