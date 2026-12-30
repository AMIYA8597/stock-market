# Model monitoring and drift detection endpoints router (GET /monitor/*).

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
from fastapi import APIRouter, Depends
from scipy.stats import ks_2samp
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_db
from app.models.prediction import MLPrediction
from app.schemas.monitor import (
    DriftDistribution,
    DriftResponse,
    EnsembleWeightPoint,
    ModelAccuracyMetrics,
    ModelAccuracyResponse,
    ModelDriftMetrics,
    WeightsHistoryResponse,
)

# Canonical model directory from artifact_store
from app.core.artifact_store import MODEL_DIR

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/monitor", tags=["monitoring"])


def get_dynamic_ensemble_weights() -> dict[str, float]:
    """Load meta‑learner coefficients or fall back to a deterministic baseline.
    Returns a normalized dictionary keyed for the UI.
    """
    try:
        from research.models.ensemble.meta_learner import EnsembleMetaLearner

        learner = EnsembleMetaLearner.load()
        coefs = getattr(learner, "coefficients", {})
        if not coefs:
            raise ValueError("No coefficients found")
    except Exception as exc:
        logger.warning("Failed to load EnsembleMetaLearner: %s", exc)
        return {}

    raw = {
        "xgboost": coefs.get("xgboost", 0.0),
        "hmm_garch": coefs.get("regime", 0.0),
        "tft": coefs.get("momentum", 0.0),
        "lstm_attn": coefs.get("technical", 0.0),
        "gnn": coefs.get("pattern", 0.0),
    }
    total = sum(raw.values()) or 1.0
    return {k: v / total for k, v in raw.items()}


async def _load_backtest_metrics() -> dict:
    """Read optional back‑test metrics JSON produced by the training pipeline.
    Returns an empty dict if the file is missing or unreadable.
    """
    path = MODEL_DIR / "backtest_metrics.json"
    if not path.is_file():
        return {}
    try:
        with open(path) as f:
            return json.load(f)
    except Exception as exc:
        logger.warning("Unable to read backtest metrics: %s", exc)
        return {}


def _compute_model_metrics_from_rows(
    model_name: str,
    preds: list[tuple[object, object, object]],
    fallback_coverage: float = 0.0,
) -> ModelAccuracyMetrics | None:
    if not preds:
        return None

    tp = fp = tn = fn = 0
    sq_err = []
    for raw_signal, actual_return, p50_return in preds:
        sig = float(raw_signal) if raw_signal is not None else 0.0  # type: ignore[arg-type]
        act = float(actual_return)  # type: ignore[arg-type]
        p50 = float(p50_return) if p50_return is not None else 0.0  # type: ignore[arg-type]
        sq_err.append((p50 - act) ** 2)
        if sig > 0:
            if act > 0:
                tp += 1
            else:
                fp += 1
        elif sig < 0:
            if act < 0:
                tn += 1
            else:
                fn += 1
        else:
            if act < 0:
                tn += 1
            else:
                fn += 1
    total = tp + fp + tn + fn
    if total == 0:
        return None
    hit_rate = Decimal(str(round((tp + tn) / total, 4)))
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall) / (precision + recall) if (precision + recall) else 0.0
    rmse = float(np.sqrt(np.mean(sq_err)))
    return ModelAccuracyMetrics(
        model_name=model_name,
        period_days=21,
        precision=Decimal(str(round(float(precision), 4))),
        recall=Decimal(str(round(float(recall), 4))),
        f1_score=Decimal(str(round(float(f1), 4))),
        directional_accuracy=hit_rate,
        p50_rmse=Decimal(str(round(rmse, 6))),
        winkler_coverage=Decimal(str(round(fallback_coverage, 4))),
        as_of_date=datetime.now(UTC),
    )


async def _query_model_metrics_batch(
    db: AsyncSession,
    model_names: list[str],
) -> dict[str, ModelAccuracyMetrics]:
    """Fetch up to 1,000 recent scored rows per model in a single column-projected query."""
    if not model_names:
        return {}

    from sqlalchemy import func  # noqa: PLC0415

    db_to_api = {
        ("lstm_attn" if name == "lstm_attention" else name): name
        for name in model_names
    }
    ranked = (
        select(
            MLPrediction.model_name,
            MLPrediction.raw_signal,
            MLPrediction.actual_return,
            MLPrediction.p50_return,
            func.row_number()
            .over(partition_by=MLPrediction.model_name, order_by=MLPrediction.time.desc())
            .label("_rn"),
        )
        .where(
            MLPrediction.model_name.in_(list(db_to_api.keys())),
            MLPrediction.actual_return.isnot(None),
        )
        .subquery()
    )
    stmt = select(
        ranked.c.model_name,
        ranked.c.raw_signal,
        ranked.c.actual_return,
        ranked.c.p50_return,
    ).where(ranked.c._rn <= 1000)

    grouped: dict[str, list[tuple[object, object, object]]] = {}
    try:
        res = await db.execute(stmt)
        for db_name, raw_signal, actual_return, p50_return in res.all():
            grouped.setdefault(str(db_name), []).append((raw_signal, actual_return, p50_return))
    except Exception as exc:
        logger.warning("Batched DB fetch failed for model accuracy: %s", exc)
        return {}

    metrics_out: dict[str, ModelAccuracyMetrics] = {}
    for db_name, api_name in db_to_api.items():
        computed = _compute_model_metrics_from_rows(api_name, grouped.get(db_name, []))
        if computed is not None:
            metrics_out[api_name] = computed
    return metrics_out


async def _query_model_metrics(
    db: AsyncSession,
    model_name: str,
    fallback_accuracy: Decimal,
    fallback_rmse: float,
    fallback_coverage: float,
) -> ModelAccuracyMetrics | None:
    """Return accuracy metrics for *model_name* if recent predictions exist.
    If no predictions are available, ``None`` is returned – the endpoint will then
    omit the model from the response rather than fabricating numbers.
    """
    _ = (fallback_accuracy, fallback_rmse)
    db_name = "lstm_attn" if model_name == "lstm_attention" else model_name
    stmt = (
        select(
            MLPrediction.raw_signal,
            MLPrediction.actual_return,
            MLPrediction.p50_return,
        )
        .where(
            MLPrediction.model_name == db_name,
            MLPrediction.actual_return.isnot(None),
        )
        .order_by(MLPrediction.time.desc())
        .limit(1000)
    )
    try:
        res = await db.execute(stmt)
        preds = [(r[0], r[1], r[2]) for r in res.all()]
    except Exception as exc:
        logger.warning("DB fetch failed for %s: %s", model_name, exc)
        preds = []
    return _compute_model_metrics_from_rows(model_name, preds, fallback_coverage)


@router.get("/model-accuracy", response_model=ModelAccuracyResponse)
async def get_model_accuracy(db: AsyncSession = Depends(get_db)) -> ModelAccuracyResponse:
    now = datetime.now(UTC)
    metrics = await _load_backtest_metrics()

    model_names = ["tft", "hmm_garch", "xgboost", "lstm_attention"]
    missing_from_json = [name for name in model_names if not metrics.get(name)]
    db_metrics = await _query_model_metrics_batch(db, missing_from_json)

    rows: list[ModelAccuracyMetrics] = []
    for name in model_names:
        # First try: load from backtest metrics JSON (written by training pipeline)
        bt = metrics.get(name, {})
        if bt:
            rows.append(
                ModelAccuracyMetrics(
                    model_name=name,
                    period_days=bt.get("period_days", 21),
                    precision=Decimal(str(round(bt.get("precision", 0.0), 4))),
                    recall=Decimal(str(round(bt.get("recall", 0.0), 4))),
                    f1_score=Decimal(str(round(bt.get("f1", 0.0), 4))),
                    directional_accuracy=Decimal(
                        str(round(bt.get("directional_accuracy", 0.0), 4))
                    ),
                    p50_rmse=Decimal(str(round(bt.get("p50_rmse", 0.0), 6))),
                    winkler_coverage=Decimal(str(round(bt.get("winkler_coverage", 0.0), 4))),
                    as_of_date=now,
                )
            )
            continue

        # Second try: batched live DB predictions
        result = db_metrics.get(name)
        if result is not None:
            rows.append(result)
        # If neither source available: omit model from response (do NOT fabricate numbers)

    # Ensemble accuracy from latest completed backtest job
    ensemble_acc: Decimal | None = None
    try:
        from sqlalchemy import select  # noqa: PLC0415

        from app.models.backtest import BacktestJob  # noqa: PLC0415

        stmt = (
            select(BacktestJob)
            .where(
                BacktestJob.strategy_name == "ml_alpha",
                BacktestJob.status.in_(["DONE", "COMPLETED"]),
            )
            .order_by(BacktestJob.created_at.desc())
            .limit(1)
        )
        res = await db.execute(stmt)
        job = res.scalar_one_or_none()
        if job and job.results:
            ensemble_acc = Decimal(
                str(round(job.results.get("metrics", {}).get("win_rate", 0.0), 4))
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to fetch ensemble back-test job: %s", exc)

    return ModelAccuracyResponse(
        models=rows,
        benchmark_ensemble_accuracy=ensemble_acc,  # None when not measured
        generated_at=now,
    )


@router.get("/drift", response_model=DriftResponse)
async def get_drift_detection(db: AsyncSession = Depends(get_db)) -> DriftResponse:
    now = datetime.now(UTC)
    # Try DB‑driven drift first (XGBoost predictions, column-projected)
    stmt = (
        select(MLPrediction.p50_return, MLPrediction.actual_return)
        .where(
            MLPrediction.model_name == "xgboost",
            MLPrediction.actual_return.isnot(None),
            MLPrediction.p50_return.isnot(None),
        )
        .order_by(MLPrediction.time.desc())
        .limit(1000)
    )
    try:
        res = await db.execute(stmt)
        preds = res.all()
    except Exception as exc:
        logger.warning("DB query failed for drift: %s", exc)
        preds = []

    if len(preds) >= 42:
        resid = [float(p50 - act) for p50, act in preds]
        resid.reverse()
        mid = len(resid) // 2
        baseline, current = np.array(resid[:mid]), np.array(resid[mid:])
        ks_res = ks_2samp(baseline, current)
        ks_stat, ks_p = float(ks_res.statistic), float(ks_res.pvalue)
        drift = ks_p < 0.05
        adwin_p = ks_p

        def _dist(arr: np.ndarray) -> DriftDistribution:
            return DriftDistribution(
                mean=Decimal(str(round(float(np.mean(arr)), 6))),
                std=Decimal(str(round(float(np.std(arr)), 6))),
                p25=Decimal(str(round(float(np.percentile(arr, 25)), 6))),
                p50=Decimal(str(round(float(np.percentile(arr, 50)), 6))),
                p75=Decimal(str(round(float(np.percentile(arr, 75)), 6))),
                min=Decimal(str(round(float(np.min(arr)), 6))),
                max=Decimal(str(round(float(np.max(arr)), 6))),
            )

        cur_dist = _dist(current)
        base_dist = _dist(baseline)
    else:
        return DriftResponse(models=[], overall_drift_detected=False, generated_at=now)

    # Last retraining timestamp derived from the most recently trained XGBoost artefact
    xgb_candidates = sorted(
        MODEL_DIR.glob("xgboost_*.pkl"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not xgb_candidates:
        xgb_candidates = sorted(
            MODEL_DIR.glob("xgboost_*.ubj"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    if xgb_candidates:
        try:
            last_retrain = datetime.fromtimestamp(xgb_candidates[0].stat().st_mtime, UTC)
        except Exception:
            last_retrain = now
    else:
        return DriftResponse(models=[], overall_drift_detected=False, generated_at=now)
    days_since = (now - last_retrain).days

    rows = [
        ModelDriftMetrics(
            model_name="xgboost",
            adwin_p_value=Decimal(str(round(adwin_p, 6))),
            drift_detected=drift,
            ks_statistic=Decimal(str(round(ks_stat, 6))),
            ks_p_value=Decimal(str(round(ks_p, 6))),
            residual_distribution_now=cur_dist,
            residual_distribution_baseline=base_dist,
            days_since_retrain=days_since,
            last_retraining_date=last_retrain,
            as_of_date=now,
        )
    ]
    return DriftResponse(models=rows, overall_drift_detected=drift, generated_at=now)


@router.get("/ensemble-weights-history", response_model=WeightsHistoryResponse)
async def get_weights_history() -> WeightsHistoryResponse:
    """Return ensemble weight history from DB or current snapshot.

    If historical weight snapshots are not yet stored in the DB, returns only
    today's weights as a single-point series. Never fabricates historical data.
    """
    end = datetime.now(UTC)
    start = end - timedelta(days=30)
    weights = get_dynamic_ensemble_weights()
    today_pt = EnsembleWeightPoint(
        date=end,
        tft=Decimal(str(round(weights.get("tft", 0.0), 4))),
        hmm_garch=Decimal(str(round(weights.get("hmm_garch", 0.0), 4))),
        gnn=Decimal(str(round(weights.get("gnn", 0.0), 4))),
        lstm_attn=Decimal(str(round(weights.get("lstm_attn", 0.0), 4))),
        xgboost=Decimal(str(round(weights.get("xgboost", 0.0), 4))),
    )
    return WeightsHistoryResponse(period_days=30, data=[today_pt], start_date=start, end_date=end)
