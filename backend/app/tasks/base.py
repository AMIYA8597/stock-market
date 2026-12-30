"""Shared Celery base task providing retries, exponential backoff, and DLQ handling."""

from __future__ import annotations

import asyncio
import concurrent.futures
import os
import smtplib
import traceback as tb_mod
from collections.abc import Coroutine
from typing import Any

import httpx
from celery import Task

from app.core.dlq import push_to_dlq_sync
from app.core.logging import get_logger

logger = get_logger(__name__)

_WORKER_LOOP: asyncio.AbstractEventLoop | None = None
_WORKER_LOOP_PID: int | None = None


def run_async_in_worker[T](coro: Coroutine[Any, Any, T]) -> T:
    """Run an async coroutine safely on a reusable per-PID Celery worker loop.

    - Reuses one event loop per worker PID so pooled ``asyncpg``, ``redis``, and
      ``httpx.AsyncClient`` connections remain bound to a live loop across tasks.
    - Recreates the loop automatically after ``fork()`` (PID mismatch).
    - If called while an event loop is already running (e.g. ``task_always_eager``
      inside FastAPI or an async pytest test), runs the coroutine on a single-use
      worker thread with ``asyncio.run`` to avoid nested-loop errors.
    """
    global _WORKER_LOOP, _WORKER_LOOP_PID

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pid = os.getpid()
        if _WORKER_LOOP is None or _WORKER_LOOP.is_closed() or _WORKER_LOOP_PID != pid:
            _WORKER_LOOP = asyncio.new_event_loop()
            _WORKER_LOOP_PID = pid
        asyncio.set_event_loop(_WORKER_LOOP)
        return _WORKER_LOOP.run_until_complete(coro)

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()

# Optional Prometheus metrics (safe no-op if prometheus_client isn't installed)
try:
    from prometheus_client import Counter

    TASK_RETRIES_TOTAL: Counter | None = Counter(
        "nq_celery_task_retries_total",
        "Total Celery task retries",
        ["task_name", "queue"],
    )
    TASK_FAILURES_TOTAL: Counter | None = Counter(
        "nq_celery_task_failures_total",
        "Total terminal Celery task failures moved to DLQ",
        ["task_name", "queue"],
    )
except Exception:  # pragma: no cover
    TASK_RETRIES_TOTAL = None
    TASK_FAILURES_TOTAL = None

TRANSIENT_EXCEPTIONS: tuple[type[BaseException], ...] = (
    ConnectionError,
    TimeoutError,
    OSError,
    httpx.HTTPError,
    smtplib.SMTPException,
)


def _safe_request(task: Task) -> Any:
    """Safely read ``task.request`` even when the task is unbound (unit tests)."""
    if getattr(task, "request_stack", None) is None:
        return None
    try:
        return task.request
    except Exception:
        return None


def _resolve_queue(task: Task) -> str:
    req = _safe_request(task)
    delivery = getattr(req, "delivery_info", None) or {}
    if isinstance(delivery, dict) and delivery.get("routing_key"):
        return str(delivery["routing_key"])
    return str(getattr(task, "queue", None) or "default")


class RetryingDLQTask(Task):
    """Base Celery task with jittered exponential backoff and DLQ capture.

    Subclasses automatically retry transient network/IO errors up to
    ``max_retries`` times. Once retries are exhausted (or a non-retryable error
    occurs), ``on_failure`` logs structured context, increments Prometheus
    counters, and writes a redacted record to the Redis DLQ for inspection and
    replay.
    """

    abstract = True
    autoretry_for = TRANSIENT_EXCEPTIONS
    retry_backoff = True
    retry_backoff_max = 300
    retry_jitter = True
    max_retries = 5

    def on_retry(
        self,
        exc: BaseException,
        task_id: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        einfo: Any,
    ) -> None:
        queue = _resolve_queue(self)
        req = _safe_request(self)
        if TASK_RETRIES_TOTAL is not None:
            TASK_RETRIES_TOTAL.labels(task_name=self.name, queue=queue).inc()
        logger.warning(
            "celery_task_retry",
            task_name=self.name,
            task_id=task_id,
            queue=queue,
            retries=getattr(req, "retries", 0),
            error=str(exc),
        )

    def on_failure(
        self,
        exc: BaseException,
        task_id: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        einfo: Any,
    ) -> None:
        queue = _resolve_queue(self)
        req = _safe_request(self)
        retries = int(getattr(req, "retries", 0) or 0)
        if TASK_FAILURES_TOTAL is not None:
            TASK_FAILURES_TOTAL.labels(task_name=self.name, queue=queue).inc()

        tb_text = (
            str(einfo.traceback)
            if einfo is not None and getattr(einfo, "traceback", None)
            else "".join(tb_mod.format_exception(type(exc), exc, exc.__traceback__))
        )
        push_to_dlq_sync(
            task_name=self.name,
            queue=queue,
            task_id=task_id,
            args=args,
            kwargs=kwargs,
            error=f"{type(exc).__name__}: {exc}",
            traceback_text=tb_text,
            retries=retries,
        )
