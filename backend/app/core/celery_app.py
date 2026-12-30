"""
Celery application for background task processing.

Used for scheduled data fetching, ML model training, alert evaluation,
transactional emails, billing webhooks, exports, and media processing.
Queues are isolated so heavy ML/backtest/media jobs cannot starve real-time
alerts, auto-trade scans, OTP emails, or payment webhooks.
"""

from __future__ import annotations

from typing import Any

from celery import Celery
from celery.signals import task_failure

from app.core.config import get_settings

settings = get_settings()

_soft_limit = max(30, int(getattr(settings, "CELERY_TASK_SOFT_TIME_LIMIT", 600)))
_hard_limit = max(_soft_limit + 30, int(getattr(settings, "CELERY_TASK_HARD_TIME_LIMIT", 900)))

celery_app = Celery(
    "quantedge",
    broker=settings.CELERY_BROKER_URL,
    backend=settings.CELERY_RESULT_BACKEND,
    include=[
        "app.tasks.ai_tasks",
        "app.tasks.alert_tasks",
        "app.tasks.autotrade_tasks",
        "app.tasks.backtest_tasks",
        "app.tasks.email_tasks",
        "app.tasks.export_tasks",
        "app.tasks.feature_tasks",
        "app.tasks.maintenance_tasks",
        "app.tasks.market_data_tasks",
        "app.tasks.media_tasks",
        "app.tasks.prediction_tasks",
        "app.tasks.regime_tasks",
        "app.tasks.retraining_trigger",
        "app.tasks.sentiment_tasks",
        "app.tasks.upstox_instrument_tasks",
        "app.tasks.webhook_tasks",
    ],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_track_started=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    worker_max_tasks_per_child=200,
    task_soft_time_limit=_soft_limit,
    task_time_limit=_hard_limit,
    task_default_retry_delay=10,
    result_expires=3600,
    broker_connection_retry_on_startup=True,
    broker_pool_limit=20,
    broker_transport_options={
        # Keep visibility timeout comfortably above hard task limit so long ML
        # jobs are not redelivered while still executing.
        "visibility_timeout": max(3600, _hard_limit * 2),
        "socket_keepalive": True,
        "socket_connect_timeout": 5,
        "socket_timeout": 10,
    },
    task_default_queue="default",
    task_routes={
        "evaluate_market_alerts": {"queue": "alerts"},
        "app.tasks.alert_tasks.*": {"queue": "alerts"},
        "run_autotrade_scan": {"queue": "trading"},
        "app.tasks.autotrade_tasks.*": {"queue": "trading"},
        "app.tasks.email_tasks.*": {"queue": "email"},
        "sweep_stuck_email_jobs": {"queue": "email"},
        "app.tasks.webhook_tasks.*": {"queue": "webhooks"},
        "sweep_pending_payment_events": {"queue": "webhooks"},
        "purge_expired_idempotency_keys": {"queue": "default"},
        "app.tasks.maintenance_tasks.*": {"queue": "default"},
        "app.tasks.export_tasks.*": {"queue": "exports"},
        "app.tasks.media_tasks.*": {"queue": "media"},
        "app.tasks.ai_tasks.*": {"queue": "ml"},
        "run_periodic_predictions": {"queue": "ml"},
        "update_regime_states": {"queue": "ml"},
        "build_feature_vectors": {"queue": "ml"},
        "check_model_drift_and_retrain": {"queue": "ml"},
        "check_drift_for_watchlist": {"queue": "ml"},
        "app.tasks.prediction_tasks.*": {"queue": "ml"},
        "app.tasks.regime_tasks.*": {"queue": "ml"},
        "app.tasks.retraining_trigger.*": {"queue": "ml"},
        "app.tasks.feature_tasks.*": {"queue": "ml"},
        "run_backtest_job_task": {"queue": "backtest"},
        "app.tasks.backtest_tasks.*": {"queue": "backtest"},
        "update_news_sentiment": {"queue": "ingestion"},
        "market_data.sync_upstox_instruments": {"queue": "ingestion"},
        "market_data.seed_universe": {"queue": "ingestion"},
        "market_data.backfill_symbol": {"queue": "ingestion"},
        "market_data.seed_crypto_universe": {"queue": "ingestion"},
        "market_data.backfill_crypto_symbol": {"queue": "ingestion"},
        "app.tasks.market_data_tasks.*": {"queue": "ingestion"},
        "app.tasks.sentiment_tasks.*": {"queue": "ingestion"},
        "app.tasks.upstox_instrument_tasks.*": {"queue": "ingestion"},
    },
    task_annotations={
        "*": {"rate_limit": "60/m"},
        "evaluate_market_alerts": {"time_limit": 55, "soft_time_limit": 45, "ignore_result": True},
        "run_autotrade_scan": {"time_limit": 240, "soft_time_limit": 210, "ignore_result": True},
        "sweep_stuck_email_jobs": {"time_limit": 60, "soft_time_limit": 45, "ignore_result": True},
        "sweep_pending_payment_events": {
            "time_limit": 60,
            "soft_time_limit": 45,
            "ignore_result": True,
        },
        "purge_expired_idempotency_keys": {
            "time_limit": 60,
            "soft_time_limit": 45,
            "ignore_result": True,
        },
    },
    task_always_eager=(settings.ENVIRONMENT == "development"),
    beat_schedule={
        "update-news-sentiment-hourly": {
            "task": "update_news_sentiment",
            "schedule": 3600.0,
        },
        "update-regime-states-daily": {
            "task": "update_regime_states",
            "schedule": 86400.0,
        },
        "evaluate-market-alerts-minutely": {
            "task": "evaluate_market_alerts",
            "schedule": 60.0,
        },
        "autotrade-scan-every-5-minutes": {
            "task": "run_autotrade_scan",
            "schedule": 300.0,
        },
        "check-model-drift-daily": {
            "task": "check_drift_for_watchlist",
            "schedule": 86400.0,
        },
        "run-predictions-every-5-min": {
            "task": "run_periodic_predictions",
            "schedule": 300.0,
        },
        "sweep-stuck-email-jobs-every-5-min": {
            "task": "sweep_stuck_email_jobs",
            "schedule": 300.0,
        },
        "sweep-pending-payment-events-every-5-min": {
            "task": "sweep_pending_payment_events",
            "schedule": 300.0,
        },
        "purge-expired-idempotency-keys-hourly": {
            "task": "purge_expired_idempotency_keys",
            "schedule": 3600.0,
        },
    },
)


@task_failure.connect
def _capture_unhandled_task_failure(
    sender: Any = None,
    task_id: str | None = None,
    exception: BaseException | None = None,
    args: tuple[Any, ...] | None = None,
    kwargs: dict[str, Any] | None = None,
    einfo: Any = None,
    **extra: Any,
) -> None:
    """Safety net: capture failures from tasks that do not inherit ``RetryingDLQTask``."""
    from app.tasks.base import RetryingDLQTask

    if sender is not None and isinstance(sender, RetryingDLQTask):
        return  # already captured by RetryingDLQTask.on_failure

    from app.core.dlq import push_to_dlq_sync

    req = getattr(sender, "request", None)
    delivery = getattr(req, "delivery_info", None) or {}
    queue = (
        str(delivery["routing_key"])
        if isinstance(delivery, dict) and delivery.get("routing_key")
        else "default"
    )
    retries = int(getattr(req, "retries", 0) or 0)
    push_to_dlq_sync(
        task_name=str(getattr(sender, "name", "unknown")),
        queue=queue,
        task_id=task_id,
        args=args or (),
        kwargs=kwargs or {},
        error=f"{type(exception).__name__}: {exception}" if exception else "Task failed",
        traceback_text=str(getattr(einfo, "traceback", "")) if einfo else None,
        retries=retries,
    )


# Ensure standalone Celery workers (which never import app.main) propagate
# W3C traceparent headers between producers and task executions.
try:
    from app.core.telemetry import connect_celery_tracing

    connect_celery_tracing()
except Exception:  # pragma: no cover - defensive during minimal bootstrap
    pass
