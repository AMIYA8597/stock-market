"""Scheduled maintenance and housekeeping tasks for long-running reliability."""

from __future__ import annotations

import asyncio

from celery import shared_task

from app.core.idempotency import purge_expired_idempotency_keys
from app.core.logging import get_logger
from app.database.connection import async_session_factory
from app.tasks.base import RetryingDLQTask

logger = get_logger(__name__)


async def _purge_expired_idempotency_keys_async(batch_size: int = 1000) -> int:
    async with async_session_factory() as db:
        deleted = await purge_expired_idempotency_keys(db, batch_size=batch_size)
    if deleted:
        logger.info("idempotency_keys_purged", deleted=deleted)
    return deleted


@shared_task(
    name="purge_expired_idempotency_keys",
    base=RetryingDLQTask,
    max_retries=2,
    soft_time_limit=45,
    time_limit=60,
    ignore_result=True,
)
def purge_expired_idempotency_keys_task(batch_size: int = 1000) -> int:
    """Periodically remove expired ``idempotency_keys`` rows to bound table size."""
    return asyncio.run(_purge_expired_idempotency_keys_async(batch_size=batch_size))
