"""Background Celery tasks for asynchronous CSV/JSON data exports.

Large user exports (order history, positions, alert events) run off the HTTP
pods, upload output bytes to shared ``ArtifactStore``, and persist job status
in Redis so any API replica can report progress and download location.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
from datetime import UTC, datetime
from typing import Any, Literal

from celery import shared_task
from sqlalchemy import select

from app.core.artifact_store import get_artifact_store
from app.core.logging import get_logger
from app.database.connection import async_session_factory
from app.database.redis_client import get_redis_client
from app.models.alerts import AlertEvent
from app.models.paper_trading import PaperOrder, PaperPosition
from app.tasks.base import RetryingDLQTask

logger = get_logger(__name__)

EXPORT_STATUS_TTL_SECONDS = 24 * 3600
MAX_EXPORT_ROWS = 50_000


async def _set_export_status(job_id: str, payload: dict[str, Any]) -> None:
    try:
        redis = await get_redis_client()
        await redis.setex(
            f"nq:export:job:{job_id}",
            EXPORT_STATUS_TTL_SECONDS,
            json.dumps(payload, default=str),
        )
    except Exception as exc:
        logger.debug("export_status_write_failed job_id=%s err=%s", job_id, str(exc))


def _serialize_rows(rows: list[dict[str, Any]], fmt: Literal["csv", "json"]) -> tuple[bytes, str, str]:
    if fmt == "json":
        return json.dumps(rows, default=str).encode("utf-8"), "application/json", ".json"
    buf = io.StringIO()
    if rows:
        writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    return buf.getvalue().encode("utf-8"), "text/csv; charset=utf-8", ".csv"


async def _run_export(
    job_id: str,
    *,
    export_type: str,
    user_id: str,
    organization_id: str | None,
    fmt: Literal["csv", "json"],
) -> dict[str, Any]:
    await _set_export_status(
        job_id,
        {"job_id": job_id, "status": "running", "export_type": export_type, "format": fmt},
    )

    rows: list[dict[str, Any]] = []
    async with async_session_factory() as db:
        if export_type == "paper_orders":
            res = await db.execute(
                select(PaperOrder)
                .where(PaperOrder.user_id == user_id)
                .order_by(PaperOrder.timestamp.desc())
                .limit(MAX_EXPORT_ROWS)
            )
            rows = [
                {
                    "id": str(o.id),
                    "symbol": o.symbol,
                    "side": o.side,
                    "order_type": o.order_type,
                    "quantity": str(o.quantity),
                    "price": str(o.price) if o.price is not None else "",
                    "status": o.status,
                    "net_amount": str(o.net_amount),
                    "timestamp": o.timestamp.isoformat() if o.timestamp else "",
                }
                for o in res.scalars().all()
            ]
        elif export_type == "paper_positions":
            res = await db.execute(
                select(PaperPosition)
                .where(PaperPosition.user_id == user_id)
                .limit(MAX_EXPORT_ROWS)
            )
            rows = [
                {
                    "id": str(p.id),
                    "symbol": p.symbol,
                    "quantity": str(p.quantity),
                    "avg_buy_price": str(p.avg_buy_price),
                    "realized_pnl": str(p.realized_pnl),
                }
                for p in res.scalars().all()
            ]
        elif export_type == "alert_events":
            if not organization_id:
                raise ValueError("organization_id is required for alert_events export")
            res = await db.execute(
                select(AlertEvent)
                .where(AlertEvent.organization_id == organization_id)
                .order_by(AlertEvent.created_at.desc())
                .limit(MAX_EXPORT_ROWS)
            )
            rows = [
                {
                    "id": str(e.id),
                    "alert_id": str(e.alert_id),
                    "event_data": json.dumps(e.event_data, default=str),
                    "created_at": e.created_at.isoformat() if e.created_at else "",
                }
                for e in res.scalars().all()
            ]
        else:
            raise ValueError(f"Unsupported export_type: {export_type}")

    data, content_type, ext = _serialize_rows(rows, fmt)
    store = get_artifact_store("artifacts")
    stored = await store.put_bytes(
        f"exports/{user_id}/{job_id}{ext}",
        data,
        content_type=content_type,
    )
    status_payload = {
        "job_id": job_id,
        "status": "completed",
        "export_type": export_type,
        "format": fmt,
        "row_count": len(rows),
        "uri": stored["uri"],
        "sha256": stored["sha256"],
        "completed_at": datetime.now(UTC).isoformat(),
    }
    await _set_export_status(job_id, status_payload)
    return status_payload


@shared_task(
    name="app.tasks.export_tasks.generate_export_job",
    base=RetryingDLQTask,
    bind=True,
    max_retries=3,
    soft_time_limit=120,
    time_limit=180,
)
def generate_export_job(
    self: RetryingDLQTask,
    job_id: str,
    export_type: str,
    user_id: str,
    organization_id: str | None = None,
    fmt: Literal["csv", "json"] = "csv",
) -> dict[str, Any]:
    """Generate a CSV/JSON export off the API loop and store it in ``ArtifactStore``."""
    attempt = int(getattr(self.request, "retries", 0) or 0) + 1
    try:
        return asyncio.run(
            _run_export(
                job_id,
                export_type=export_type,
                user_id=user_id,
                organization_id=organization_id,
                fmt=fmt,
            )
        )
    except Exception as exc:
        from app.tasks.base import TRANSIENT_EXCEPTIONS

        is_transient = isinstance(exc, TRANSIENT_EXCEPTIONS)
        is_final = (not is_transient) or attempt > int(self.max_retries or 0)
        if is_final:
            asyncio.run(
                _set_export_status(
                    job_id,
                    {
                        "job_id": job_id,
                        "status": "failed" if not is_transient else "dead_letter",
                        "error": f"{type(exc).__name__}: {exc}"[:500],
                    },
                )
            )
        raise
