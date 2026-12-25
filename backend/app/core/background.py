"""Fire-and-forget asyncio tasks that are not garbage-collected mid-run.

The event loop keeps only weak references to tasks, so a bare
``asyncio.create_task(coro)`` whose result is discarded can be collected
before it finishes. ``spawn`` holds a strong reference until the task is done
and logs any exception instead of letting it disappear silently.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any

logger = logging.getLogger(__name__)

_TASKS: set[asyncio.Task[Any]] = set()


def _on_done(task: asyncio.Task[Any]) -> None:
    _TASKS.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning("Background task %s failed: %r", task.get_name(), exc)


def spawn(coro: Coroutine[Any, Any, Any], *, name: str | None = None) -> asyncio.Task[Any]:
    task = asyncio.create_task(coro, name=name)
    _TASKS.add(task)
    task.add_done_callback(_on_done)
    return task


_IN_FLIGHT: dict[str, asyncio.Task[Any]] = {}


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
