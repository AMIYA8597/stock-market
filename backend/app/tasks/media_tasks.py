"""Background Celery tasks for CPU-heavy image/media processing.

Converts uploaded raster assets to WebP in worker processes using shared
``ArtifactStore`` (never mutating local API pod disk) with retries and DLQ
capture on terminal failures.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from celery import shared_task

from app.core.artifact_store import get_artifact_store
from app.core.image_optimizer import DEFAULT_WEBP_QUALITY, convert_image_to_webp
from app.core.logging import get_logger
from app.database.redis_client import get_redis_client
from app.tasks.base import RetryingDLQTask

logger = get_logger(__name__)

MEDIA_JOB_TTL_SECONDS = 24 * 3600


async def _set_media_status(job_id: str, payload: dict[str, Any]) -> None:
    try:
        redis = await get_redis_client()
        await redis.setex(
            f"nq:media:job:{job_id}",
            MEDIA_JOB_TTL_SECONDS,
            json.dumps(payload, default=str),
        )
    except Exception as exc:
        logger.debug("media_status_write_failed job_id=%s err=%s", job_id, str(exc))


async def _process_media_job(
    job_id: str,
    *,
    source_uri: str,
    dest_key: str | None,
    quality: int,
    max_dimension: int | None,
) -> dict[str, Any]:
    store = get_artifact_store("artifacts")
    raw_bytes = await store.get_bytes(source_uri)
    if raw_bytes is None:
        raise FileNotFoundError(f"Media source not found: {source_uri}")

    optimized = await asyncio.to_thread(
        convert_image_to_webp,
        raw_bytes,
        original_name=Path(source_uri).name,
        quality=quality,
        max_dimension=max_dimension,
        fallback_on_error=False,
    )
    target_key = dest_key or f"media/optimized/{job_id}{optimized.extension}"
    stored = await store.put_bytes(
        target_key,
        optimized.data,
        content_type=optimized.content_type,
    )
    result = {
        "job_id": job_id,
        "status": "completed",
        "source_uri": source_uri,
        "output_uri": stored["uri"],
        "sha256": stored["sha256"],
        "converted": optimized.converted,
        "original_bytes": optimized.original_bytes,
        "output_bytes": optimized.output_bytes,
        "content_type": optimized.content_type,
        "completed_at": datetime.now(UTC).isoformat(),
    }
    await _set_media_status(job_id, result)
    return result


@shared_task(
    name="app.tasks.media_tasks.process_image_asset_task",
    base=RetryingDLQTask,
    bind=True,
    max_retries=3,
    soft_time_limit=60,
    time_limit=90,
)
def process_image_asset_task(
    self: RetryingDLQTask,
    job_id: str,
    source_uri: str,
    dest_key: str | None = None,
    quality: int = DEFAULT_WEBP_QUALITY,
    max_dimension: int | None = None,
) -> dict[str, Any]:
    """Optimize an image stored in ``ArtifactStore`` into WebP inside a worker."""
    attempt = int(getattr(self.request, "retries", 0) or 0) + 1
    try:
        return asyncio.run(
            _process_media_job(
                job_id,
                source_uri=source_uri,
                dest_key=dest_key,
                quality=quality,
                max_dimension=max_dimension,
            )
        )
    except Exception as exc:
        from app.tasks.base import TRANSIENT_EXCEPTIONS

        is_transient = isinstance(exc, TRANSIENT_EXCEPTIONS)
        is_final = (not is_transient) or attempt > int(self.max_retries or 0)
        if is_final:
            asyncio.run(
                _set_media_status(
                    job_id,
                    {
                        "job_id": job_id,
                        "status": "failed" if not is_transient else "dead_letter",
                        "source_uri": source_uri,
                        "error": f"{type(exc).__name__}: {exc}"[:500],
                    },
                )
            )
        raise
