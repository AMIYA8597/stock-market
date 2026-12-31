"""Redis-backed Dead-Letter Queue (DLQ) for failed background jobs.

Captures terminal task failures (after retries are exhausted) with structured
metadata so platform admins can inspect, replay, or purge poison messages
without losing work or blocking active worker queues.

Sensitive payload keys (passwords, OTPs, tokens, secrets) are redacted before
persistence so credentials never sit in the DLQ.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any, Final

from app.core.logging import get_logger
from app.database.redis_client import get_redis_client

logger = get_logger(__name__)

DLQ_KEY_PREFIX: Final[str] = "nq:dlq"
DLQ_ALL_KEY: Final[str] = f"{DLQ_KEY_PREFIX}:all"
DLQ_MAX_ENTRIES: Final[int] = 1_000
DLQ_ENTRY_TTL_SECONDS: Final[int] = 14 * 86400  # 14 days

_SENSITIVE_KEY_PARTS: Final[tuple[str, ...]] = (
    "password",
    "secret",
    "token",
    "otp",
    "otp_code",
    "code",
    "api_key",
    "authorization",
    "signature",
)

_SENSITIVE_TASK_SUBSTRINGS: Final[tuple[str, ...]] = (
    "otp",
    "password",
    "reset_password",
    "login",
    "token",
    "secret",
)


def _is_sensitive_task(task_name: str) -> bool:
    lower = (task_name or "").lower()
    return any(part in lower for part in _SENSITIVE_TASK_SUBSTRINGS)


def _redact(value: Any, *, key_name: str = "", redact_all_scalars: bool = False) -> Any:
    """Recursively redact sensitive fields and positional args before storing payloads in DLQ."""
    lower_key = key_name.lower()
    if any(part in lower_key for part in _SENSITIVE_KEY_PARTS):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {
            str(k): _redact(v, key_name=str(k), redact_all_scalars=redact_all_scalars)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [
            _redact(item, key_name=key_name, redact_all_scalars=redact_all_scalars)
            for item in value
        ]
    if redact_all_scalars and value is not None:
        return "[REDACTED]"
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)[:500]


def _entry_key(entry_id: str) -> str:
    return f"{DLQ_KEY_PREFIX}:entry:{entry_id}"


def _queue_key(queue: str) -> str:
    safe_queue = (queue or "default").strip().lower()
    return f"{DLQ_KEY_PREFIX}:queue:{safe_queue}"


def _parse_entry(raw: Any) -> dict[str, Any] | None:
    if not raw:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except (TypeError, ValueError):
        return None


async def push_to_dlq(
    *,
    task_name: str,
    queue: str = "default",
    task_id: str | None = None,
    args: tuple[Any, ...] | list[Any] = (),
    kwargs: dict[str, Any] | None = None,
    error: str = "",
    traceback_text: str | None = None,
    retries: int = 0,
    redis_client: Any | None = None,
) -> dict[str, Any]:
    """Persist a dead-lettered job record in Redis (bounded, redacted)."""
    entry_id = uuid.uuid4().hex
    safe_queue = (queue or "default").strip().lower()
    sensitive_task = _is_sensitive_task(task_name)
    record: dict[str, Any] = {
        "id": entry_id,
        "task_id": task_id,
        "task_name": task_name,
        "queue": safe_queue,
        "args": _redact(list(args), redact_all_scalars=True if sensitive_task else False),
        "kwargs": _redact(kwargs or {}),
        "error": str(error)[:2000],
        "traceback": (traceback_text or "")[:4000] or None,
        "retries": int(retries),
        "status": "dead_letter",
        "failed_at": datetime.now(UTC).isoformat(),
    }

    try:
        redis = redis_client if redis_client is not None else await get_redis_client()
        serialized = json.dumps(record, default=str)
        await redis.setex(_entry_key(entry_id), DLQ_ENTRY_TTL_SECONDS, serialized)
        await redis.lpush(_queue_key(safe_queue), entry_id)
        await redis.ltrim(_queue_key(safe_queue), 0, DLQ_MAX_ENTRIES - 1)
        await redis.lpush(DLQ_ALL_KEY, entry_id)
        await redis.ltrim(DLQ_ALL_KEY, 0, DLQ_MAX_ENTRIES - 1)
        try:
            from app.core.metrics import record_dlq_push, set_dlq_depth

            record_dlq_push(safe_queue, task_name)
            if hasattr(redis, "llen"):
                set_dlq_depth(int(await redis.llen(DLQ_ALL_KEY)))
        except Exception:
            pass
    except Exception as exc:
        logger.error("dlq_push_failed task=%s queue=%s error=%s", task_name, safe_queue, str(exc))

    logger.error(
        "task_moved_to_dlq",
        entry_id=entry_id,
        task_name=task_name,
        queue=safe_queue,
        retries=retries,
        error=record["error"],
    )
    return record


async def list_dlq_entries(
    *,
    queue: str | None = None,
    limit: int = 50,
    redis_client: Any | None = None,
) -> list[dict[str, Any]]:
    """Return newest DLQ records (optionally filtered by queue name)."""
    safe_limit = min(max(1, limit), 200)
    index_key = _queue_key(queue) if queue else DLQ_ALL_KEY
    redis = redis_client if redis_client is not None else await get_redis_client()
    entry_ids = await redis.lrange(index_key, 0, safe_limit - 1)
    results: list[dict[str, Any]] = []
    for raw_id in entry_ids or []:
        eid = raw_id.decode("utf-8") if isinstance(raw_id, bytes) else str(raw_id)
        raw = await redis.get(_entry_key(eid))
        parsed = _parse_entry(raw)
        if parsed is not None:
            results.append(parsed)
    return results


async def get_dlq_entry(
    entry_id: str,
    *,
    redis_client: Any | None = None,
) -> dict[str, Any] | None:
    redis = redis_client if redis_client is not None else await get_redis_client()
    return _parse_entry(await redis.get(_entry_key(entry_id)))


async def purge_dlq_entry(
    entry_id: str,
    *,
    redis_client: Any | None = None,
) -> bool:
    """Remove a single record from the DLQ store and index lists."""
    redis = redis_client if redis_client is not None else await get_redis_client()
    entry = await get_dlq_entry(entry_id, redis_client=redis)
    await redis.delete(_entry_key(entry_id))
    await redis.lrem(DLQ_ALL_KEY, 0, entry_id)
    if entry and entry.get("queue"):
        await redis.lrem(_queue_key(str(entry["queue"])), 0, entry_id)
    try:
        from app.core.metrics import set_dlq_depth

        if hasattr(redis, "llen"):
            set_dlq_depth(int(await redis.llen(DLQ_ALL_KEY)))
    except Exception:
        pass
    return entry is not None


async def requeue_dlq_entry(
    entry_id: str,
    *,
    redis_client: Any | None = None,
) -> dict[str, Any] | None:
    """Re-dispatch a dead-lettered Celery task and remove it from the DLQ."""
    from app.core.celery_app import celery_app

    redis = redis_client if redis_client is not None else await get_redis_client()
    entry = await get_dlq_entry(entry_id, redis_client=redis)
    if entry is None:
        return None

    # Block replay of sensitive / OTP tasks whose payloads are redacted or expired.
    if _is_sensitive_task(str(entry.get("task_name", ""))):
        raise ValueError(
            f"Refusing to replay sensitive/expired task '{entry.get('task_name')}' from DLQ."
        )

    async_result = celery_app.send_task(
        entry["task_name"],
        args=entry.get("args") or [],
        kwargs=entry.get("kwargs") or {},
        queue=entry.get("queue") or "default",
    )
    await purge_dlq_entry(entry_id, redis_client=redis)
    logger.info(
        "dlq_entry_requeued",
        entry_id=entry_id,
        task_name=entry["task_name"],
        queue=entry.get("queue"),
        new_task_id=getattr(async_result, "id", None),
    )
    return {
        "requeued": True,
        "entry_id": entry_id,
        "task_name": entry["task_name"],
        "queue": entry.get("queue"),
        "new_task_id": getattr(async_result, "id", None),
    }


_SYNC_REDIS_CLIENT: Any | None = None


def _get_sync_redis_client() -> Any | None:
    """Return a dedicated synchronous Redis client for Celery hooks (never shares async loops)."""
    global _SYNC_REDIS_CLIENT
    from app.core.config import get_settings

    settings = get_settings()
    if not settings.REDIS_URL:
        return None
    if _SYNC_REDIS_CLIENT is None:
        import redis as sync_redis

        _SYNC_REDIS_CLIENT = sync_redis.Redis.from_url(
            settings.REDIS_URL,
            decode_responses=True,
            socket_connect_timeout=float(getattr(settings, "REDIS_CONNECT_TIMEOUT", 1.0)),
            socket_timeout=float(getattr(settings, "REDIS_SOCKET_TIMEOUT", 2.0)),
        )
    return _SYNC_REDIS_CLIENT


def push_to_dlq_sync(
    *,
    task_name: str,
    queue: str = "default",
    task_id: str | None = None,
    args: tuple[Any, ...] | list[Any] = (),
    kwargs: dict[str, Any] | None = None,
    error: str = "",
    traceback_text: str | None = None,
    retries: int = 0,
) -> dict[str, Any]:
    """Synchronous wrapper for Celery ``on_failure`` / signal hooks.

    Uses a dedicated synchronous Redis client when ``REDIS_URL`` is configured
    so signal hooks never collide with an active asyncio event loop or its
    async Redis connection pool.
    """
    entry_id = uuid.uuid4().hex
    safe_queue = (queue or "default").strip().lower()
    sensitive_task = _is_sensitive_task(task_name)
    record: dict[str, Any] = {
        "id": entry_id,
        "task_id": task_id,
        "task_name": task_name,
        "queue": safe_queue,
        "args": _redact(list(args), redact_all_scalars=True if sensitive_task else False),
        "kwargs": _redact(kwargs or {}),
        "error": str(error)[:2000],
        "traceback": (traceback_text or "")[:4000] or None,
        "retries": int(retries),
        "status": "dead_letter",
        "failed_at": datetime.now(UTC).isoformat(),
    }

    sync_client = None
    try:
        sync_client = _get_sync_redis_client()
    except Exception as exc:
        logger.warning("dlq_sync_redis_init_failed error=%s", str(exc))

    if sync_client is not None:
        try:
            serialized = json.dumps(record, default=str)
            pipe = sync_client.pipeline()
            pipe.setex(_entry_key(entry_id), DLQ_ENTRY_TTL_SECONDS, serialized)
            pipe.lpush(_queue_key(safe_queue), entry_id)
            pipe.ltrim(_queue_key(safe_queue), 0, DLQ_MAX_ENTRIES - 1)
            pipe.lpush(DLQ_ALL_KEY, entry_id)
            pipe.ltrim(DLQ_ALL_KEY, 0, DLQ_MAX_ENTRIES - 1)
            pipe.execute()
            try:
                from app.core.metrics import record_dlq_push, set_dlq_depth

                record_dlq_push(safe_queue, task_name)
                set_dlq_depth(int(sync_client.llen(DLQ_ALL_KEY)))
            except Exception:
                pass
            logger.error(
                "task_moved_to_dlq",
                entry_id=entry_id,
                task_name=task_name,
                queue=safe_queue,
                retries=retries,
                error=record["error"],
            )
            return record
        except Exception as exc:
            logger.error("dlq_sync_push_failed task=%s queue=%s error=%s", task_name, safe_queue, str(exc))

    import asyncio

    coro = push_to_dlq(
        task_name=task_name,
        queue=queue,
        task_id=task_id,
        args=args,
        kwargs=kwargs,
        error=error,
        traceback_text=traceback_text,
        retries=retries,
    )
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result(timeout=5.0)
