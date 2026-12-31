"""Celery periodic task for ML predictions during NSE market hours."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from celery import shared_task
from sqlalchemy.engine import Engine

logger = logging.getLogger(__name__)

NSE_OPEN_HOUR = 9
NSE_OPEN_MINUTE = 15
NSE_CLOSE_HOUR = 15
NSE_CLOSE_MINUTE = 30

DEFAULT_SYMBOLS = ["RELIANCE.NS", "TCS.NS", "INFY.NS", "HDFCBANK.NS", "SBIN.NS"]


def _is_market_hours(now: datetime | None = None) -> bool:
    """Check if current time is within NSE trading hours (9:15-15:30 IST, weekdays)."""
    import zoneinfo

    if now is None:
        now = datetime.now(UTC)

    ist = zoneinfo.ZoneInfo("Asia/Kolkata")
    ist_now = now.astimezone(ist)

    if ist_now.weekday() >= 5:
        return False

    market_open = ist_now.replace(
        hour=NSE_OPEN_HOUR, minute=NSE_OPEN_MINUTE, second=0, microsecond=0,
    )
    market_close = ist_now.replace(
        hour=NSE_CLOSE_HOUR, minute=NSE_CLOSE_MINUTE, second=0, microsecond=0,
    )
    return market_open <= ist_now <= market_close


@shared_task(name="run_periodic_predictions", bind=True, max_retries=0)
def run_periodic_predictions(self: object) -> dict:
    """Run ML predictions for all tracked symbols. Skips outside market hours."""
    if not _is_market_hours():
        logger.info("Outside NSE market hours, skipping predictions")
        return {"status": "skipped", "reason": "outside_market_hours"}

    results = {}
    for symbol in DEFAULT_SYMBOLS:
        try:
            result = _run_single_prediction(symbol)
            results[symbol] = result
        except Exception:
            logger.exception("Prediction failed for %s", symbol)
            results[symbol] = {"status": "error"}

    return {"status": "completed", "predictions": results}


def _run_single_prediction(symbol: str) -> dict:
    """Run prediction for a single symbol, store result, and broadcast via WebSocket."""
    from app.services.prediction_engine import get_full_prediction
    from app.tasks.base import run_async_in_worker

    prediction = run_async_in_worker(get_full_prediction(symbol))

    try:
        _store_prediction(symbol, prediction)
    except Exception:
        logger.exception("Failed to store prediction for %s", symbol)

    try:
        _broadcast_prediction(symbol, prediction)
    except Exception:
        logger.exception("Failed to broadcast prediction for %s", symbol)

    raw_signal, p50_return, confidence, regime, source = _extract_prediction_fields(prediction)
    return {
        "symbol": symbol,
        "signal": raw_signal,
        "raw_signal": raw_signal,
        "p50_return": p50_return,
        "confidence": confidence,
        "regime": regime,
        "data_source": source,
        "timestamp": datetime.now(UTC).isoformat(),
    }


_SYNC_ENGINE: Engine | None = None


def _get_sync_engine() -> Engine:
    """Reuse a single pooled sync SQLAlchemy engine across prediction task runs."""
    global _SYNC_ENGINE
    if _SYNC_ENGINE is None:
        from sqlalchemy import create_engine

        from app.core.config import get_settings

        settings = get_settings()
        sync_url = str(settings.DATABASE_URL).replace("+asyncpg", "+psycopg2")
        engine_kwargs: dict = {
            "pool_size": 2,
            "max_overflow": 2,
            "pool_timeout": int(getattr(settings, "DB_POOL_TIMEOUT", 10)),
            "pool_pre_ping": True,
            "pool_recycle": 1800,
        }
        if sync_url.startswith("postgresql"):
            timeout_ms = int(getattr(settings, "DB_STATEMENT_TIMEOUT_MS", 15000))
            connect_s = int(getattr(settings, "DB_POOL_TIMEOUT", 10))
            engine_kwargs["connect_args"] = {
                "connect_timeout": connect_s,
                "options": f"-c statement_timeout={timeout_ms}",
            }
        _SYNC_ENGINE = create_engine(sync_url, **engine_kwargs)
    return _SYNC_ENGINE


def _extract_prediction_fields(prediction: dict[str, Any]) -> tuple[float | None, float | None, float | None, str | None, str]:
    """Read actual keys returned by ``prediction_engine.get_full_prediction``."""
    raw_ensemble = prediction.get("ensemble")
    ensemble: dict[str, Any] = raw_ensemble if isinstance(raw_ensemble, dict) else {}
    raw_sig = ensemble.get("raw_ensemble")
    if raw_sig is None:
        raw_sig = prediction.get("ensemble_signal")
    confidence = ensemble.get("confidence")
    if confidence is None:
        confidence = prediction.get("confidence")
    raw_quantile = prediction.get("quantile")
    quantile: dict[str, Any] = raw_quantile if isinstance(raw_quantile, dict) else {}
    p50 = quantile.get("p50_return")
    if p50 is None:
        p50 = prediction.get("expected_return_pct")
    regime = prediction.get("regime")
    if isinstance(regime, dict):
        regime = regime.get("regime") or regime.get("state")
    source = str(prediction.get("data_source") or "unknown")
    return (
        float(raw_sig) if raw_sig is not None else None,
        float(p50) if p50 is not None else None,
        float(confidence) if confidence is not None else None,
        str(regime) if regime is not None else None,
        source,
    )


def _store_prediction(symbol: str, prediction: dict) -> None:
    """Store prediction in the database using actual ``MLPrediction`` ORM columns."""
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from app.models.instrument import Instrument
    from app.models.prediction import MLPrediction

    raw_signal, p50_return, _conf, _regime, _source = _extract_prediction_fields(prediction)
    engine = _get_sync_engine()

    with Session(engine) as session:
        inst = session.execute(
            select(Instrument.id).where(Instrument.canonical_symbol == symbol.upper().strip())
        ).scalar_one_or_none()
        record = MLPrediction(
            symbol_id=inst,
            model_name="ensemble_v1",
            time=datetime.now(UTC),
            raw_signal=raw_signal,
            p50_return=p50_return,
        )
        session.add(record)
        session.commit()


def _broadcast_prediction(symbol: str, prediction: dict) -> None:
    """Push prediction to connected WebSocket clients via Redis pub/sub."""
    try:
        from app.core.websocket_manager import ws_manager
        from app.tasks.base import run_async_in_worker

        raw_signal, _p50, confidence, regime, source = _extract_prediction_fields(prediction)
        payload = {
            "type": "prediction",
            "symbol": symbol,
            "data": {
                "signal": raw_signal,
                "confidence": confidence,
                "regime": regime,
                "timestamp": datetime.now(UTC).isoformat(),
                "data_source": source,
            },
        }
        run_async_in_worker(ws_manager.broadcast(f"market:{symbol}", payload))
    except ImportError:
        logger.debug("WebSocket manager not available")
