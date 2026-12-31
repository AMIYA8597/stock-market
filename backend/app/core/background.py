"""Managed asyncio background tasks with supervision, backoff, and shutdown.

The event loop keeps only weak references to tasks, so a bare
``asyncio.create_task(coro)`` whose result is discarded can be collected
before it finishes.

- ``spawn`` holds a strong reference until completion and records failures.
- ``spawn_once`` deduplicates concurrent refreshes under a single key.
- ``spawn_supervised`` restarts long-running loops with exponential backoff
  and jitter while honoring ``CancelledError`` for clean shutdown.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable, Coroutine
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from app.core.metrics import (
    BACKGROUND_TASK_FAILURES_TOTAL,
    BACKGROUND_TASK_RESTARTS_TOTAL,
)

logger = logging.getLogger(__name__)

_TASKS: set[asyncio.Task[Any]] = set()
_IN_FLIGHT: dict[str, asyncio.Task[Any]] = {}
_SUPERVISED: dict[str, SupervisedTaskState] = {}
_SHUTTING_DOWN = False


@dataclass
class SupervisedTaskState:
    name: str
    task: asyncio.Task[Any] | None = None
    restarts: int = 0
    failures: int = 0
    last_error: str | None = None
    last_started_at: float | None = None
    status: str = "starting"


def _on_done(task: asyncio.Task[Any]) -> None:
    _TASKS.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        task_name = task.get_name()
        BACKGROUND_TASK_FAILURES_TOTAL.labels(task=task_name).inc()
        logger.warning("Background task %s failed: %r", task_name, exc)


def spawn(coro: Coroutine[Any, Any, Any], *, name: str | None = None) -> asyncio.Task[Any]:
    task = asyncio.create_task(coro, name=name)
    _TASKS.add(task)
    task.add_done_callback(_on_done)
    return task


def spawn_once(key: str, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any] | None:
    """Like ``spawn`` but at most one live task per ``key``.

    Used for stale-cache refreshes: without it every request that sees a stale
    entry starts another identical upstream fetch.
    """
    running = _IN_FLIGHT.get(key)
    if running is not None and not running.done():
        coro.close()
        return None
    task = spawn(coro, name=key)
    _IN_FLIGHT[key] = task
    task.add_done_callback(
        lambda t: _IN_FLIGHT.pop(key, None) if _IN_FLIGHT.get(key) is t else None
    )
    return task


def spawn_supervised(
    name: str,
    coro_factory: Callable[[], Awaitable[Any]],
    *,
    max_restarts: int = 10,
    base_backoff: float = 1.0,
    max_backoff: float = 60.0,
    healthy_reset_seconds: float = 60.0,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> asyncio.Task[Any]:
    """Run a long-lived coroutine factory under automatic restart supervision."""
    state = SupervisedTaskState(name=name, status="running")
    _SUPERVISED[name] = state

    async def _runner() -> None:
        attempt = 0
        while not _SHUTTING_DOWN:
            started = time.monotonic()
            state.last_started_at = started
            state.status = "running"
            try:
                from app.core.telemetry import start_span

                with start_span(
                    f"worker.{name}",
                    kind="internal",
                    attributes={"worker.name": name, "worker.attempt": attempt + 1},
                ):
                    await coro_factory()
                state.status = "stopped"
                return
            except asyncio.CancelledError:
                state.status = "stopped"
                raise
            except Exception as exc:
                elapsed = time.monotonic() - started
                if elapsed >= healthy_reset_seconds:
                    attempt = 0
                attempt += 1
                state.failures += 1
                state.last_error = f"{type(exc).__name__}: {exc}"[:240]
                BACKGROUND_TASK_FAILURES_TOTAL.labels(task=name).inc()
                logger.warning(
                    "Supervised task %s crashed (attempt %d/%d): %r",
                    name,
                    attempt,
                    max_restarts,
                    exc,
                )
                if attempt > max_restarts or _SHUTTING_DOWN:
                    state.status = "failed"
                    logger.error(
                        "Supervised task %s exhausted max_restarts=%d; stopping",
                        name,
                        max_restarts,
                    )
                    return
                state.restarts += 1
                state.status = "restarting"
                BACKGROUND_TASK_RESTARTS_TOTAL.labels(task=name).inc()
                delay = min(max_backoff, base_backoff * (2 ** (attempt - 1)))
                delay += random.uniform(0.0, min(1.0, delay * 0.25))
                await sleep(delay)

    task = spawn(_runner(), name=f"supervised:{name}")
    state.task = task
    return task


def active_task_count() -> int:
    """Count currently unfinished managed background tasks."""
    return sum(1 for t in _TASKS if not t.done())


def get_background_task_status() -> dict[str, Any]:
    """Return diagnostic snapshot of managed and supervised background tasks."""
    return {
        "active_count": active_task_count(),
        "in_flight_keys": len([t for t in _IN_FLIGHT.values() if not t.done()]),
        "supervised": {
            name: {
                "status": s.status,
                "restarts": s.restarts,
                "failures": s.failures,
                "last_error": s.last_error,
            }
            for name, s in sorted(_SUPERVISED.items())
        },
    }


async def shutdown_background_tasks(timeout: float = 5.0) -> None:
    """Cancel and drain all managed background tasks within ``timeout`` seconds."""
    global _SHUTTING_DOWN
    _SHUTTING_DOWN = True
    try:
        tasks = [t for t in list(_TASKS) if not t.done()]
        if not tasks:
            return
        for task in tasks:
            task.cancel()
        done, pending = await asyncio.wait(tasks, timeout=max(0.1, timeout))
        for task in done:
            with suppress(asyncio.CancelledError, Exception):
                task.exception()
        if pending:
            logger.warning(
                "Timed out waiting for %d background tasks to drain", len(pending)
            )
    finally:
        _IN_FLIGHT.clear()
        _SHUTTING_DOWN = False
