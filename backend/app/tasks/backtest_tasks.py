"""Celery tasks for executing backtest jobs."""

import asyncio
import logging
from datetime import UTC, datetime
from uuid import UUID

import numpy as np
from celery import shared_task
from sqlalchemy import select

from app.core.background import spawn
from app.database.connection import async_session_factory
from app.models.backtest import BacktestJob
from app.models.market import OHLCV, Instrument
from app.websocket.connection_manager import get_connection_manager

ws_manager = get_connection_manager()
from research.backtesting.analytics import (
    cagr,
    calculate_turnover,
    calmar_ratio,
    max_drawdown,
    sharpe_ratio,
    sortino_ratio,
    trade_metrics,
)
from research.backtesting.engine import EventDrivenBacktester

logger = logging.getLogger(__name__)

# Latest progress (0-100) per job id for /ws/backtest-progress.
# Shared Redis key is authoritative across API/worker replicas; this dict is
# kept only for backward compatibility with local tests/fallback.
BACKTEST_PROGRESS: dict[str, int] = {}
_PROGRESS_TTL_SECONDS = 3600


async def set_backtest_progress(job_id: str, pct: int) -> None:
    """Write backtest progress to shared Redis so every replica can read it."""
    clamped = max(0, min(100, int(pct)))
    BACKTEST_PROGRESS[job_id] = clamped
    try:
        from app.database.redis_client import get_redis_client

        redis = await get_redis_client()
        await redis.setex(f"nq:backtest:progress:{job_id}", _PROGRESS_TTL_SECONDS, str(clamped))
    except Exception:
        pass


async def clear_backtest_progress(job_id: str) -> None:
    BACKTEST_PROGRESS.pop(job_id, None)
    try:
        from app.database.redis_client import get_redis_client

        redis = await get_redis_client()
        await redis.delete(f"nq:backtest:progress:{job_id}")
    except Exception:
        pass


async def get_backtest_progress(job_id: str) -> int | None:
    """Read live backtest progress from shared Redis (fallback to local dict)."""
    try:
        from app.database.redis_client import get_redis_client

        redis = await get_redis_client()
        raw = await redis.get(f"nq:backtest:progress:{job_id}")
        if raw is not None:
            return int(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    except Exception:
        pass
    return BACKTEST_PROGRESS.get(job_id)


async def run_backtest_async(job_id: str) -> None:
    """Async execution of the backtest job."""
    async with async_session_factory() as db:
        stmt = select(BacktestJob).where(BacktestJob.id == UUID(job_id))
        res = await db.execute(stmt)
        job = res.scalar_one_or_none()

        if not job:
            logger.error(f"BacktestJob {job_id} not found.")
            return

        progress_channel = f"backtest:{getattr(job, 'user_id', 'unknown')}"
        try:
            # 1. Atomically claim PENDING/QUEUED job so redelivered tasks never double-execute
            if getattr(job, "status", None) in ("PENDING", "QUEUED"):
                from sqlalchemy import update as _update

                claim_res = await db.execute(
                    _update(BacktestJob)
                    .where(
                        BacktestJob.id == job.id,
                        BacktestJob.status.in_(("PENDING", "QUEUED")),
                    )
                    .values(status="RUNNING")
                    .returning(BacktestJob.id)
                )
                if claim_res.scalar_one_or_none() is None:
                    logger.info(f"BacktestJob {job_id} already claimed or finished; skipping.")
                    return
            await set_backtest_progress(job_id, 0)
            job.status = "RUNNING"
            await db.commit()
            await ws_manager.broadcast(
                progress_channel, {"job_id": job_id, "status": "RUNNING", "progress": 0}
            )

            # 2. Validate universe & honor date_from / date_to / strategy_name / strategy_params
            universe = [str(s).strip() for s in (job.universe or []) if str(s).strip()]
            if not universe:
                raise ValueError("Backtest universe cannot be empty.")

            from datetime import date as _date

            raw_from = getattr(job, "date_from", None)
            raw_to = getattr(job, "date_to", None)
            date_from = raw_from if isinstance(raw_from, (_date, datetime)) else None
            date_to = raw_to if isinstance(raw_to, (_date, datetime)) else None
            raw_strat = getattr(job, "strategy_name", None)
            strategy_name = raw_strat.strip() if isinstance(raw_strat, str) else ""
            raw_params = getattr(job, "strategy_params", None)
            strategy_params = raw_params if isinstance(raw_params, dict) else {}

            import pandas as pd

            universe_symbols = list(dict.fromkeys(universe))
            total_initial_capital = float(job.initial_capital)

            def _to_utc_ts(val: _date | datetime) -> pd.Timestamp:
                ts = pd.Timestamp(val)
                return ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")

            date_from_ts = _to_utc_ts(date_from) if date_from is not None else None
            date_to_ts = _to_utc_ts(date_to) if date_to is not None else None

            if len(universe_symbols) > 1:
                logger.info(
                    "BacktestJob %s multi-symbol universe requested (%d symbols)",
                    job_id,
                    len(universe_symbols),
                )

            per_symbol_frames: list[tuple[str, pd.DataFrame]] = []

            for sym in universe_symbols:
                inst_res = await db.execute(
                    select(Instrument).where(Instrument.canonical_symbol == sym)
                )
                inst = inst_res.scalars().first()
                if not inst:
                    df_sym = pd.DataFrame()
                else:
                    ohlcv_filters = [OHLCV.instrument_id == inst.id, OHLCV.interval == "1d"]
                    if date_from is not None:
                        ohlcv_filters.append(OHLCV.timestamp >= date_from)
                    if date_to is not None:
                        ohlcv_filters.append(OHLCV.timestamp <= date_to)
                    ohlcv_res = await db.execute(
                        select(OHLCV).where(*ohlcv_filters).order_by(OHLCV.timestamp.asc())
                    )
                    bars = ohlcv_res.scalars().all()
                    if not bars:
                        df_sym = pd.DataFrame()
                    else:
                        df_sym = pd.DataFrame(
                            [
                                {
                                    "time": b.timestamp,
                                    "open": float(b.open),
                                    "high": float(b.high),
                                    "low": float(b.low),
                                    "close": float(b.close),
                                    "volume": float(b.volume),
                                }
                                for b in bars
                            ]
                        )
                if not df_sym.empty and "time" in df_sym.columns:
                    df_sym["time"] = pd.to_datetime(df_sym["time"], utc=True)
                    df_sym.set_index("time", inplace=True)
                    df_sym.sort_index(inplace=True)
                    if date_from_ts is not None:
                        df_sym = df_sym[df_sym.index >= date_from_ts]
                    if date_to_ts is not None:
                        df_sym = df_sym[df_sym.index <= date_to_ts]

                if df_sym.empty or len(df_sym) < 5:
                    from app.core.test_state import is_test_mode

                    if not is_test_mode():
                        try:
                            from app.services.market_data_service import MarketDataService

                            live_bars = await MarketDataService.get_history(sym, "1d", "2y")
                            if live_bars and len(live_bars) >= 5:
                                df_sym = pd.DataFrame(
                                    [
                                        {
                                            "time": b.get("time") or b.get("timestamp"),
                                            "open": float(b.get("open", 0)),
                                            "high": float(b.get("high", 0)),
                                            "low": float(b.get("low", 0)),
                                            "close": float(b.get("close", 0)),
                                            "volume": float(b.get("volume", 0)),
                                        }
                                        for b in live_bars
                                    ]
                                )
                                df_sym["time"] = pd.to_datetime(df_sym["time"], utc=True)
                                df_sym.set_index("time", inplace=True)
                                df_sym.sort_index(inplace=True)
                                if date_from_ts is not None:
                                    df_sym = df_sym[df_sym.index >= date_from_ts]
                                if date_to_ts is not None:
                                    df_sym = df_sym[df_sym.index <= date_to_ts]
                        except Exception as hist_err:
                            logger.warning(
                                f"Live history fallback failed for backtest {sym}: {hist_err}"
                            )

                if df_sym.empty or len(df_sym) < 5:
                    if len(universe_symbols) == 1:
                        raise ValueError(f"Not enough historical data for {sym}.")
                    logger.warning(
                        "BacktestJob %s skipping %s: insufficient historical data (%d bars).",
                        job_id,
                        sym,
                        len(df_sym),
                    )
                    continue

                per_symbol_frames.append((sym, df_sym))

            if not per_symbol_frames:
                raise ValueError(
                    f"Not enough historical data for any symbol in universe {universe_symbols}."
                )

            # 3. Fetch Real ML Signals from Database for each symbol (strictly date-filtered)
            from app.models.signal import EnsembleSignal

            prepared_runs: list[tuple[str, pd.DataFrame, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []
            for sym, df_sym in per_symbol_frames:
                prices_sym = df_sym["close"].values
                dates_sym = df_sym.index.astype(str).values

                sig_filters = [
                    EnsembleSignal.symbol_id
                    == (
                        select(Instrument.id)
                        .where(Instrument.canonical_symbol == sym)
                        .scalar_subquery()
                    )
                ]
                if date_from is not None:
                    sig_filters.append(EnsembleSignal.time >= date_from)
                if date_to is not None:
                    sig_filters.append(EnsembleSignal.time <= date_to)

                sig_stmt = (
                    select(EnsembleSignal)
                    .where(*sig_filters)
                    .order_by(EnsembleSignal.time.asc())
                )
                sig_res = await db.execute(sig_stmt)
                signal_records = sig_res.scalars().all()

                # Align signals with dates (and enforce date_from/date_to bounds strictly)
                sig_dict: dict[str, float] = {}
                kelly_dict: dict[str, float] = {}
                for r in signal_records:
                    sig_ts = pd.Timestamp(r.time)
                    if sig_ts.tzinfo is None:
                        sig_ts = sig_ts.tz_localize("UTC")
                    else:
                        sig_ts = sig_ts.tz_convert("UTC")
                    if date_from_ts is not None and sig_ts < date_from_ts:
                        continue
                    if date_to_ts is not None and sig_ts > date_to_ts:
                        continue
                    d_str = sig_ts.strftime("%Y-%m-%d")
                    sig_dict[d_str] = float(r.signal)
                    kelly_dict[d_str] = (
                        float(r.kelly_fraction) if r.kelly_fraction is not None else 0.05
                    )

                signals_sym = np.zeros(len(dates_sym))
                kellys_sym = np.ones(len(dates_sym)) * 0.05

                for i, d in enumerate(dates_sym):
                    d_str = str(d).split("T")[0].split(" ")[0]
                    if d_str in sig_dict:
                        signals_sym[i] = sig_dict[d_str]
                        kellys_sym[i] = kelly_dict[d_str]
                    else:
                        signals_sym[i] = 0.0

                if not sig_dict:
                    # Honor explicitly requested research strategies if registered;
                    # never silently substitute SMA(10)/SMA(30) for missing ML signals.
                    strat_signals = None
                    if strategy_name:
                        try:
                            from research.strategies.base import TradeDirection
                            from research.strategies.registry import get_strategy

                            strategy = get_strategy(
                                strategy_name, params=strategy_params or None
                            )
                            strategy.reset()
                            ind_df = strategy.compute_indicators(df_sym.reset_index())
                            strat_arr = np.zeros(len(dates_sym), dtype=float)
                            for bar_idx in range(len(ind_df)):
                                bar_sigs = strategy.generate_signals(ind_df, bar_idx)
                                if not bar_sigs:
                                    continue
                                last_sig = bar_sigs[-1]
                                if last_sig.direction == TradeDirection.LONG:
                                    strat_arr[bar_idx] = 1.0
                                elif last_sig.direction == TradeDirection.SHORT:
                                    strat_arr[bar_idx] = -1.0
                            strat_signals = strat_arr
                        except Exception as strat_exc:
                            logger.warning(
                                "strategy_dispatch_failed name=%s err=%s",
                                strategy_name,
                                strat_exc,
                            )
                    if strat_signals is not None:
                        signals_sym = np.nan_to_num(strat_signals, nan=0.0)
                        kellys_sym = np.ones(len(dates_sym)) * float(
                            strategy_params.get("kelly_fraction", 0.05)
                        )
                    elif len(per_symbol_frames) == 1:
                        raise ValueError(
                            f"No EnsembleSignal records found for {sym} in the requested window. "
                            "Run signal generation or specify a supported strategy_name."
                        )
                    else:
                        logger.warning(
                            "BacktestJob %s skipping %s: no EnsembleSignal records in window.",
                            job_id,
                            sym,
                        )
                        continue

                prepared_runs.append((sym, df_sym, prices_sym, dates_sym, signals_sym, kellys_sym))

            if not prepared_runs:
                raise ValueError(
                    f"No EnsembleSignal records found for universe {universe_symbols} in the requested window. "
                    "Run signal generation or specify a supported strategy_name."
                )

            # 4. Run Event-Driven Engine for EVERY valid symbol & aggregate portfolio equity
            per_symbol_capital = total_initial_capital / len(prepared_runs)
            loop = asyncio.get_running_loop()

            def _broadcast_progress(pct: int) -> None:
                BACKTEST_PROGRESS[job_id] = pct
                spawn(set_backtest_progress(job_id, pct))
                spawn(
                    ws_manager.broadcast(
                        progress_channel,
                        {"job_id": job_id, "status": "RUNNING", "progress": pct},
                    )
                )

            num_runs = len(prepared_runs)
            equity_series_list: list[pd.Series] = []
            pnl_series_list: list[pd.Series] = []
            trade_log_entries: list[dict] = []
            total_turnover = 0.0

            for run_idx, (sym, _df_sym, prices_sym, dates_sym, signals_sym, kellys_sym) in enumerate(
                prepared_runs
            ):
                base_pct = int(run_idx * 100 / num_runs)
                span_pct = max(1, int(100 / num_runs))

                from collections.abc import Callable

                def _make_progress_cb(
                    _base: int = base_pct, _span: int = span_pct
                ) -> Callable[[int], None]:
                    def progress_cb(pct: int) -> None:
                        scaled = _base + int(max(0, min(100, pct)) * _span / 100)
                        loop.call_soon_threadsafe(_broadcast_progress, scaled)

                    return progress_cb

                backtester = EventDrivenBacktester(
                    prices=prices_sym,
                    signals=signals_sym,
                    dates=dates_sym,
                    initial_capital=per_symbol_capital,
                    kelly_fraction=kellys_sym,
                    target_vol=float(strategy_params.get("target_vol", 0.15)),
                )

                # The engine is synchronous CPU work. Running it on the event loop
                # froze every other request in the API process for the whole run.
                result = await asyncio.to_thread(
                    backtester.run, progress_callback=_make_progress_cb()
                )

                sym_date_strs = [str(d).split("T")[0].split(" ")[0] for d in dates_sym]
                sym_date_index = {d: i for i, d in enumerate(sym_date_strs)}

                equity_series_list.append(
                    pd.Series(np.asarray(result.equity_curve, dtype=float), index=sym_date_strs, name=sym)
                )
                pnl_series_list.append(
                    pd.Series(np.asarray(result.pnl, dtype=float), index=sym_date_strs, name=sym)
                )
                total_turnover += float(
                    calculate_turnover(result.positions, prices_sym, total_initial_capital)
                )

                for tr in result.trades_log:
                    d_str = str(tr["date"]).split("T")[0].split(" ")[0]
                    idx = sym_date_index.get(d_str)
                    pnl_val = float(result.pnl[idx]) if idx is not None else 0.0
                    qty = float(tr["qty"])
                    if qty == 0:
                        continue
                    trade_log_entries.append(
                        {
                            "date": d_str,
                            "symbol": sym,
                            "direction": tr["side"],
                            "quantity": abs(qty),
                            "price": float(tr["price"]),
                            "pnl": pnl_val,
                        }
                    )

            # Aggregate portfolio equity & PnL on sorted union of trading dates
            date_strs = sorted({d for s in equity_series_list for d in s.index})
            equity_df = pd.DataFrame(index=date_strs)
            pnl_df = pd.DataFrame(index=date_strs)
            for s in equity_series_list:
                # Hold cash (per_symbol_capital) before a symbol's first bar; carry forward after.
                aligned = s.groupby(level=0).last().reindex(date_strs).ffill().fillna(per_symbol_capital)
                equity_df[s.name] = aligned
            for s in pnl_series_list:
                aligned_pnl = s.groupby(level=0).sum().reindex(date_strs).fillna(0.0)
                pnl_df[s.name] = aligned_pnl

            portfolio_equity = equity_df.sum(axis=1).to_numpy(dtype=float)
            portfolio_pnl = pnl_df.sum(axis=1).to_numpy(dtype=float)
            prev_equity = np.roll(portfolio_equity, 1)
            daily_returns = np.zeros_like(portfolio_equity, dtype=float)
            if len(portfolio_equity) > 1:
                valid = prev_equity[1:] != 0
                daily_returns[1:][valid] = (
                    portfolio_equity[1:][valid] / prev_equity[1:][valid] - 1.0
                )
            trade_log_entries.sort(key=lambda item: item["date"])

            # 5. Compute Portfolio Metrics
            dd, dd_dur = max_drawdown(portfolio_equity)
            win_rate, profit_factor, expectancy = trade_metrics(portfolio_pnl)

            trades = portfolio_pnl[portfolio_pnl != 0]
            wins = trades[trades > 0]
            losses = trades[trades < 0]
            gross_profit = float(wins.sum()) if len(wins) else 0.0
            gross_loss = float(losses.sum()) if len(losses) else 0.0
            avg_win = float(wins.mean()) if len(wins) else 0.0
            avg_loss = float(losses.mean()) if len(losses) else 0.0
            payoff_ratio = float(abs(avg_win / avg_loss)) if avg_loss != 0 else 0.0

            total_return = (
                float(portfolio_equity[-1] / portfolio_equity[0] - 1.0)
                if len(portfolio_equity) >= 2 and portfolio_equity[0] != 0
                else 0.0
            )
            sharpe = float(sharpe_ratio(daily_returns))
            sortino = float(sortino_ratio(daily_returns))
            calmar = float(calmar_ratio(portfolio_equity))

            positive_sum = float(daily_returns[daily_returns > 0].sum())
            negative_sum = float(-daily_returns[daily_returns < 0].sum())
            omega_ratio = positive_sum / negative_sum if negative_sum > 0 else 0.0
            tail_ratio = (
                float(abs(np.percentile(daily_returns, 95) / np.percentile(daily_returns, 5)))
                if len(daily_returns) > 0 and np.percentile(daily_returns, 5) != 0
                else 0.0
            )
            # Serenity ratio: CAGR / Ulcer Index (RMS of drawdowns, penalizes depth+duration of DDs)
            running_max = np.maximum.accumulate(portfolio_equity)
            drawdown_series = np.where(
                running_max > 0, (portfolio_equity - running_max) / running_max, 0.0
            )
            ulcer_index = (
                float(np.sqrt(np.mean(np.square(drawdown_series)))) if len(drawdown_series) else 0.0
            )
            serenity_ratio = (
                float(cagr(portfolio_equity) / ulcer_index) if ulcer_index > 0 else 0.0
            )
            # Deflated Sharpe: penalize the raw Sharpe by sample-size uncertainty (simplified — not a
            # full multiple-testing correction, just a real, computed confidence discount).
            n_obs = len(daily_returns)
            deflated_sharpe = (
                float(sharpe * np.sqrt(max(n_obs - 1, 1) / max(n_obs, 1))) if n_obs > 0 else 0.0
            )

            metrics = {
                "total_return": total_return,
                "cagr": float(cagr(portfolio_equity)),
                "sharpe": sharpe,
                "sharpe_ratio": sharpe,
                "sortino_ratio": sortino,
                "calmar_ratio": calmar,
                "omega_ratio": omega_ratio,
                "max_drawdown": float(dd),
                "max_drawdown_duration_days": int(dd_dur),
                "win_rate": float(win_rate),
                "profit_factor": float(profit_factor),
                "avg_win": avg_win,
                "avg_loss": avg_loss,
                "payoff_ratio": payoff_ratio,
                "num_trades": int(len(trades)),
                "gross_profit": gross_profit,
                "gross_loss": gross_loss,
                "tail_ratio": tail_ratio,
                "serenity_ratio": serenity_ratio,
                "deflated_sharpe": deflated_sharpe,
                "expectancy": float(expectancy),
                "turnover": total_turnover,
            }

            # 6. Save Results — build response-schema-shaped structures (EquityCurvePoint,
            # DrawdownPoint, TradeLogEntry all expect per-date mapping objects, not bare arrays).
            equity_curve_points = [
                {"date": d, "portfolio_value": float(v)}
                for d, v in zip(date_strs, portfolio_equity, strict=False)
            ]
            drawdown_series_points = [
                {"date": d, "drawdown_pct": float(dd_val * 100)}
                for d, dd_val in zip(date_strs, drawdown_series, strict=False)
            ]

            job.results = {
                "metrics": metrics,
                "equity_curve": equity_curve_points,
                "drawdown_series": drawdown_series_points,
                "trade_log": trade_log_entries,
                "daily_returns": daily_returns.tolist(),
                "dates": date_strs,
            }
            job.status = "DONE"
            job.completed_at = datetime.now(UTC)

            await db.commit()
            await clear_backtest_progress(job_id)
            await ws_manager.broadcast(
                progress_channel,
                {"job_id": job_id, "status": "DONE", "progress": 100, "metrics": metrics},
            )

            logger.info(f"BacktestJob {job_id} completed successfully.")

        except Exception as e:
            logger.exception(f"BacktestJob {job_id} failed: {e}")
            try:
                await db.rollback()
            except Exception:
                pass
            job.status = "FAILED"
            job.results = {"error": str(e)}
            job.completed_at = datetime.now(UTC)
            await db.commit()
            await clear_backtest_progress(job_id)
            await ws_manager.broadcast(
                progress_channel,
                {"job_id": job_id, "status": "FAILED", "progress": 100, "error": "Backtest execution failed."},
            )


@shared_task(name="run_backtest_job_task")
def run_backtest_job_task(job_id: str) -> None:
    """Celery task entry point to run backtest.

    In a real worker process there's no event loop running, so asyncio.run() works
    directly. In dev (task_always_eager=True) this executes inline inside the FastAPI
    request's own event loop, where asyncio.run() would raise — run it on a separate
    thread with its own loop in that case instead.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(run_backtest_async(job_id))
        return

    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(asyncio.run, run_backtest_async(job_id)).result()
