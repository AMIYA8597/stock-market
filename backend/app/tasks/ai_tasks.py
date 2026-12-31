"""Background Celery task for AI ensemble training (offloaded from POST /ai/train)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

from celery import shared_task

from app.core.logging import get_logger
from app.database.connection import async_session_factory
from app.database.redis_client import get_redis_client
from app.services.ai_service import train_model
from app.tasks.base import RetryingDLQTask

logger = get_logger(__name__)

AI_JOB_TTL_SECONDS = 24 * 3600


async def _set_ai_job_status(job_id: str, payload: dict[str, Any]) -> None:
    try:
        redis = await get_redis_client()
        await redis.setex(
            f"nq:ai:train:{job_id}",
            AI_JOB_TTL_SECONDS,
            json.dumps(payload, default=str),
        )
    except Exception as exc:
        logger.debug("ai_train_status_write_failed job_id=%s err=%s", job_id, str(exc))


async def _run_train_job(job_id: str) -> dict[str, Any]:
    await _set_ai_job_status(job_id, {"job_id": job_id, "status": "running"})
    async with async_session_factory() as db:
        summary = await train_model(db)
    status = "completed" if summary.get("trained", 0) > 0 else "no_models_trained"
    payload = {
        "job_id": job_id,
        "status": status,
        "attempted": summary.get("attempted", 0),
        "trained": summary.get("trained", 0),
        "completed_at": datetime.now(UTC).isoformat(),
    }
    await _set_ai_job_status(job_id, payload)
    return payload


@shared_task(
    name="app.tasks.ai_tasks.train_ensemble_task",
    base=RetryingDLQTask,
    bind=True,
    max_retries=2,
    soft_time_limit=600,
    time_limit=720,
)
def train_ensemble_task(self: RetryingDLQTask, job_id: str) -> dict[str, Any]:
    """Run ensemble model training inside the ``ml`` Celery worker queue."""
    attempt = int(getattr(self.request, "retries", 0) or 0) + 1
    try:
        return asyncio.run(_run_train_job(job_id))
    except Exception as exc:
        from app.tasks.base import TRANSIENT_EXCEPTIONS

        is_transient = isinstance(exc, TRANSIENT_EXCEPTIONS)
        is_final = (not is_transient) or attempt > int(self.max_retries or 0)
        if is_final:
            asyncio.run(
                _set_ai_job_status(
                    job_id,
                    {
                        "job_id": job_id,
                        "status": "failed" if not is_transient else "dead_letter",
                        "error": f"{type(exc).__name__}: {exc}"[:500],
                    },
                )
            )
        raise
