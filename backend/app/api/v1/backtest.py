"""Backtest execution endpoints router (POST/GET /backtest/*)."""

from __future__ import annotations

# import random  # removed per policy
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user, get_db, get_rate_limiter
from app.core.numeric import safe_round
from app.models.backtest import BacktestJob
from app.schemas.backtest import (
    BacktestMetrics,
    BacktestRequest,
    BacktestResultsResponse,
    BacktestRunResponse,
    BacktestStatusResponse,
    DrawdownPoint,
    EquityCurvePoint,
    TradeLogEntry,
)
from app.tasks.backtest_tasks import run_backtest_job_task

router = APIRouter(prefix="/backtest", tags=["backtest"])


@router.get("/strategies")
async def get_backtest_strategies():
    """List available backtest strategies — both legacy metadata and real strategy plugins."""
    from research.strategies.registry import list_strategies

    # Real registered strategies (with actual implementations)
    registered = list_strategies()

    # Legacy strategy metadata (not yet backed by implementations)
    legacy = [
        {
            "name": "momentum",
            "display_name": "Momentum Strategy",
            "description": "Buy stocks with strong recent price momentum (21-day returns), sell when momentum fades.",
            "params": {"lookback_days": 21, "top_n": 10, "rebalance_days": 5},
            "status": "metadata_only",
        },
        {
            "name": "mean_reversion",
            "display_name": "Mean Reversion Strategy",
            "description": "Buy oversold stocks (RSI < 30), sell overbought stocks (RSI > 70).",
            "params": {"rsi_period": 14, "oversold": 30, "overbought": 70},
            "status": "metadata_only",
        },
        {
            "name": "trend_following",
            "display_name": "Trend Following (SMA Crossover)",
            "description": "Long when short SMA crosses above long SMA, exit on reverse crossover.",
            "params": {"short_window": 20, "long_window": 50},
            "status": "metadata_only",
        },
        {
            "name": "breakout",
            "display_name": "Donchian Breakout",
            "description": "Enter on N-day high breakout, exit on N/2-day low breakdown.",
            "params": {"entry_period": 20, "exit_period": 10},
            "status": "metadata_only",
        },
        {
            "name": "ensemble_signal",
            "display_name": "ML Ensemble Signal",
            "description": "Trade based on the NeuroQuant 7-layer ML ensemble signal direction and confidence.",
            "params": {"min_confidence": 0.65, "regime_filter": True},
            "status": "metadata_only",
        },
        {
            "name": "pairs_trading",
            "display_name": "Statistical Pairs Trading",
            "description": "Trade mean-reverting pairs based on cointegration and z-score deviation.",
            "params": {"lookback_days": 60, "entry_z": 2.0, "exit_z": 0.5},
            "status": "metadata_only",
        },
    ]

    return {
        "strategies": [
            {
                "name": s["name"],
                "display_name": s["name"].replace("_", " ").title(),
                "description": s["description"],
                "params": s["default_params"],
                "version": s["version"],
                "status": "active",
            }
            for s in registered
        ]
        + legacy,
    }


_BACKGROUND_TASKS: set = set()


def _caller_id(current_user) -> UUID:
    """UUID of the authenticated caller (a User row, or a JWT-claims dict)."""
    if isinstance(current_user, dict):
        return UUID(str(current_user.get("sub")))
    return UUID(str(getattr(current_user, "id", None) or current_user.user_id))


@router.post("/run", response_model=BacktestRunResponse, status_code=202)
async def post_backtest_run(
    request: BacktestRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    # No plan/entitlement gate here on purpose: the premium gate was removed
    # in 06511cd because no plan grants "backtest" to a new user's personal
    # organization, so every non-paying user got a 403.
    _rate_limit: None = Depends(get_rate_limiter(requests=2, window=60)),
) -> Any:
    from app.core.idempotency import run_idempotent

    caller_id = _caller_id(current_user)

    async def _op() -> BacktestRunResponse:
        job_id = uuid4()
        new_job = BacktestJob(
            id=job_id,
            user_id=caller_id,
            strategy_name=request.strategy_name,
            strategy_params=request.strategy_params or {},
            universe=request.universe,
            date_from=request.date_from,
            date_to=request.date_to,
            initial_capital=request.initial_capital,
            status="PENDING",
        )
        db.add(new_job)
        await db.commit()

        # Trigger Celery task, or run as background async task if Celery broker is unreachable
        try:
            run_backtest_job_task.delay(str(job_id))
        except Exception:
            import asyncio

            from app.tasks.backtest_tasks import run_backtest_async

            # Keep a strong reference: the event loop only holds weak references
            # to tasks, so an unreferenced task can be garbage-collected mid-run.
            task = asyncio.create_task(run_backtest_async(str(job_id)))
            _BACKGROUND_TASKS.add(task)
            task.add_done_callback(_BACKGROUND_TASKS.discard)

        days = max((request.date_to - request.date_from).days, 1)
        estimate = min(3600, 30 + len(request.universe) * days // 20)

        return BacktestRunResponse(
            job_id=str(job_id),
            status="PENDING",
            estimated_seconds=estimate,
            universe_size=len(request.universe),
            period_days=days,
            strategy_name=request.strategy_name,
        )

    return await run_idempotent(
        db,
        scope="POST:/api/v1/backtest/run",
        actor_key=f"user:{caller_id}",
        raw_key=idempotency_key,
        payload=request.model_dump(mode="json"),
        operation=_op,
        status_code=202,
    )


@router.get("/status/{job_id}", response_model=BacktestStatusResponse)
async def get_backtest_status(
    job_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> BacktestStatusResponse:
    try:
        job_uuid = UUID(job_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid job ID format.")

    # Scope to the caller: a job id alone must not expose another user's
    # backtest (404, not 403, so ids of other users' jobs are not confirmed).
    stmt = select(BacktestJob).where(
        BacktestJob.id == job_uuid, BacktestJob.user_id == _caller_id(current_user)
    )
    res = await db.execute(stmt)
    job = res.scalar_one_or_none()

    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")

    progress_pct = job.progress if job.progress is not None else 0
    if job.status == "DONE":
        progress_pct = 100

    return BacktestStatusResponse(
        job_id=str(job.id),
        status=job.status,
        progress_pct=progress_pct,
        error_message=job.error_message,
    )


@router.get("/results/{job_id}", response_model=BacktestResultsResponse)
async def get_backtest_results(
    job_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> BacktestResultsResponse:
    try:
        job_uuid = UUID(job_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid job ID format.")

    # Scope to the caller: a job id alone must not expose another user's
    # backtest (404, not 403, so ids of other users' jobs are not confirmed).
    stmt = select(BacktestJob).where(
        BacktestJob.id == job_uuid, BacktestJob.user_id == _caller_id(current_user)
    )
    res = await db.execute(stmt)
    job = res.scalar_one_or_none()

    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")

    if job.status != "DONE" or not job.results:
        raise HTTPException(status_code=400, detail="Job is not completed yet or has no results.")

    results = job.results

    # We construct the response based on the schema and what we saved in backtest_tasks
    # If the metrics are missing, we mock them for now.
    metrics = results.get("metrics", {})

    return BacktestResultsResponse(
        job_id=str(job.id),
        strategy_name=job.strategy_name,
        universe=job.universe,
        date_from=job.date_from,
        date_to=job.date_to,
        initial_capital=job.initial_capital,
        completed_at=datetime.now(UTC),
        status=job.status,
        metrics=BacktestMetrics(
            total_return=safe_round(metrics.get("total_return", 0), 4),
            cagr=safe_round(metrics.get("cagr", 0), 4),
            sharpe=safe_round(metrics.get("sharpe", 0), 4),
            sharpe_ratio=safe_round(metrics.get("sharpe", 0), 4),
            sortino_ratio=safe_round(metrics.get("sortino_ratio", 0), 4),
            max_drawdown=safe_round(metrics.get("max_drawdown", 0), 4),
            max_drawdown_duration_days=metrics.get("max_drawdown_duration_days", 0),
            win_rate=safe_round(metrics.get("win_rate", 0), 4),
            profit_factor=safe_round(metrics.get("profit_factor", 0), 4),
            avg_win=safe_round(metrics.get("avg_win", 0), 4),
            avg_loss=safe_round(metrics.get("avg_loss", 0), 4),
            payoff_ratio=safe_round(metrics.get("payoff_ratio", 0), 4),
            num_trades=metrics.get("num_trades", 0),
            gross_profit=safe_round(metrics.get("gross_profit", 0), 4),
            gross_loss=safe_round(metrics.get("gross_loss", 0), 4),
            expectancy=safe_round(metrics.get("expectancy", 0), 4),
            omega_ratio=safe_round(metrics.get("omega_ratio", 0), 4),
            calmar_ratio=safe_round(metrics.get("calmar_ratio", 0), 4),
            tail_ratio=safe_round(metrics.get("tail_ratio", 0), 4),
            serenity_ratio=safe_round(metrics.get("serenity_ratio", 0), 4),
            deflated_sharpe=safe_round(metrics.get("deflated_sharpe", 0), 4),
        ),
        equity_curve=[EquityCurvePoint(**pt) for pt in results.get("equity_curve", [])],
        drawdown_series=[DrawdownPoint(**pt) for pt in results.get("drawdown_series", [])],
        trade_log=[TradeLogEntry(**tr) for tr in results.get("trade_log", [])],
        monte_carlo=None,
        statistical_tests=None,
        walk_forward=None,
    )
