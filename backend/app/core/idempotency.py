"""Idempotency key validation, persistent storage, and replay helpers.

Protects critical mutating endpoints (payments, orders, state-changing webhooks,
and resource creation) against double-charges and duplicate records across
multi-replica deployments.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.idempotency import IdempotencyKey

logger = logging.getLogger(__name__)


def _record_outcome(outcome: str) -> None:
    try:
        from app.core.metrics import record_idempotency_event

        record_idempotency_event(outcome)
    except Exception:
        pass

# Valid keys: 8..128 URL/header-safe ASCII characters (UUIDs, ULIDs, prefixed keys).
_IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9._:/-]{8,128}$")

IDEMPOTENCY_HEADER = "Idempotency-Key"
IDEMPOTENCY_REPLAY_HEADER = "X-Idempotency-Replayed"
DEFAULT_TTL_HOURS = 24
STALE_PROCESSING_TTL_SECONDS = 120


def validate_idempotency_key(raw_key: str | None) -> str | None:
    """Validate and normalize an ``Idempotency-Key`` header value.

    Returns ``None`` when no header was provided. Raises HTTP ``400`` when the
    header is present but blank, too short/long, or contains unsafe characters.
    """
    if raw_key is None:
        return None
    if not isinstance(raw_key, str):
        return None
    key = raw_key.strip()
    if not key:
        raise HTTPException(
            status_code=400,
            detail="Idempotency-Key header cannot be empty.",
        )
    if not _IDEMPOTENCY_KEY_RE.match(key):
        raise HTTPException(
            status_code=400,
            detail=(
                "Invalid Idempotency-Key header. Must be 8-128 characters matching "
                "[A-Za-z0-9._:/-]."
            ),
        )
    return key


def compute_request_hash(payload: Any) -> str:
    """Compute a deterministic SHA-256 hex digest of a request payload."""
    encoded = jsonable_encoder(payload)
    canonical = json.dumps(encoded, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _as_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(UTC)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


@dataclass(slots=True)
class IdempotencyClaim:
    """Outcome of claiming an idempotency key before executing a mutation."""

    key: str
    record_id: uuid.UUID | None = None
    is_replay: bool = False
    status_code: int = 200
    response_body: Any = None


def build_replay_response(claim: IdempotencyClaim) -> JSONResponse:
    """Build a JSONResponse replaying a previously completed idempotent request."""
    return JSONResponse(
        status_code=claim.status_code,
        content=claim.response_body,
        headers={
            IDEMPOTENCY_HEADER: claim.key,
            IDEMPOTENCY_REPLAY_HEADER: "true",
        },
    )


def _evaluate_existing(existing: IdempotencyKey, *, key: str, request_hash: str) -> IdempotencyClaim:
    if existing.request_hash != request_hash:
        _record_outcome("mismatch_422")
        raise HTTPException(
            status_code=422,
            detail="Idempotency-Key was already used with a different request payload.",
        )
    if existing.status == "completed":
        _record_outcome("replay")
        return IdempotencyClaim(
            key=key,
            record_id=existing.id,
            is_replay=True,
            status_code=int(existing.response_status_code or 200),
            response_body=existing.response_body,
        )
    _record_outcome("conflict_409")
    raise HTTPException(
        status_code=409,
        detail="A request with this Idempotency-Key is currently in progress.",
        headers={"Retry-After": "1"},
    )


async def claim_idempotency_key(
    db: AsyncSession,
    *,
    scope: str,
    actor_key: str,
    key: str,
    request_hash: str,
    ttl_hours: int = DEFAULT_TTL_HOURS,
) -> IdempotencyClaim:
    """Atomically claim ``(scope, actor_key, key)`` or return a replay / 409 / 422."""
    now = datetime.now(UTC)
    stmt = select(IdempotencyKey).where(
        IdempotencyKey.scope == scope,
        IdempotencyKey.actor_key == actor_key,
        IdempotencyKey.idempotency_key == key,
    )
    res = await db.execute(stmt)
    existing = res.scalar_one_or_none()
    if existing is not None:
        updated_at = _as_utc(getattr(existing, "updated_at", None) or getattr(existing, "created_at", None))
        is_stale_processing = (
            existing.status == "processing"
            and (now - updated_at).total_seconds() >= STALE_PROCESSING_TTL_SECONDS
        )
        if _as_utc(existing.expires_at) <= now or is_stale_processing:
            if is_stale_processing:
                logger.warning(
                    "idempotency_stale_lock_recovered scope=%s key=%s age_s=%.1f",
                    scope,
                    key,
                    (now - updated_at).total_seconds(),
                )
            await db.delete(existing)
            await db.commit()
        else:
            return _evaluate_existing(existing, key=key, request_hash=request_hash)

    record = IdempotencyKey(
        id=uuid.uuid4(),
        scope=scope,
        actor_key=actor_key,
        idempotency_key=key,
        request_hash=request_hash,
        status="processing",
        expires_at=now + timedelta(hours=max(1, ttl_hours)),
    )
    db.add(record)
    try:
        await db.commit()
    except IntegrityError:
        # Another replica won the race to claim this key. Re-read and return
        # either the completed replay, 409 in-progress, or 422 mismatch.
        await db.rollback()
        res_retry = await db.execute(stmt)
        winner = res_retry.scalar_one_or_none()
        if winner is not None:
            return _evaluate_existing(winner, key=key, request_hash=request_hash)
        raise HTTPException(
            status_code=409,
            detail="A request with this Idempotency-Key is currently in progress.",
            headers={"Retry-After": "1"},
        ) from None

    _record_outcome("claimed")
    return IdempotencyClaim(key=key, record_id=record.id, is_replay=False)


async def complete_idempotency_key(
    db: AsyncSession,
    *,
    record_id: uuid.UUID,
    status_code: int,
    response_body: Any,
) -> None:
    """Persist the completed JSON response for an idempotency record."""
    res = await db.execute(select(IdempotencyKey).where(IdempotencyKey.id == record_id))
    record = res.scalar_one_or_none()
    if record is None:
        return
    record.status = "completed"
    record.response_status_code = int(status_code)
    record.response_body = jsonable_encoder(response_body)
    record.updated_at = datetime.now(UTC)
    await db.commit()


async def abort_idempotency_key(db: AsyncSession, *, record_id: uuid.UUID) -> None:
    """Delete an in-flight idempotency record after failure so retries can proceed."""
    _record_outcome("aborted")
    try:
        await db.rollback()
    except Exception:
        pass
    try:
        await db.execute(delete(IdempotencyKey).where(IdempotencyKey.id == record_id))
        await db.commit()
    except Exception as exc:
        logger.warning("idempotency_abort_failed record_id=%s err=%s", record_id, exc)


async def run_idempotent(
    db: AsyncSession,
    *,
    scope: str,
    actor_key: str,
    raw_key: str | None,
    payload: Any,
    operation: Callable[[], Awaitable[Any]],
    status_code: int = 200,
    ttl_hours: int = DEFAULT_TTL_HOURS,
) -> Any:
    """Execute ``operation()`` with optional ``Idempotency-Key`` deduplication.

    When ``raw_key`` is ``None``, executes ``operation()`` directly.
    When ``raw_key`` is supplied:
    - Validates format (400 on invalid header).
    - Replays stored response with ``X-Idempotency-Replayed: true`` on retry.
    - Returns 422 if reused with a different request payload.
    - Returns 409 if an identical request is still in progress.
    - Releases the lock if ``operation()`` raises so the caller can retry safely.
    """
    key = validate_idempotency_key(raw_key)
    if key is None:
        return await operation()

    request_hash = compute_request_hash(payload)
    claim = await claim_idempotency_key(
        db,
        scope=scope,
        actor_key=actor_key,
        key=key,
        request_hash=request_hash,
        ttl_hours=ttl_hours,
    )
    if claim.is_replay:
        return build_replay_response(claim)

    assert claim.record_id is not None
    try:
        result = await operation()
    except BaseException:
        await abort_idempotency_key(db, record_id=claim.record_id)
        raise

    body = result.body if hasattr(result, "body") and isinstance(result, JSONResponse) else result
    if isinstance(result, JSONResponse):
        decoded_body: Any = json.loads(result.body.decode("utf-8")) if body else None
        resp_status = int(result.status_code)
    else:
        decoded_body = jsonable_encoder(result)
        resp_status = status_code

    if resp_status >= 500:
        # Never cache transient 5xx responses as permanent idempotent replays.
        await abort_idempotency_key(db, record_id=claim.record_id)
        return result

    await complete_idempotency_key(
        db,
        record_id=claim.record_id,
        status_code=resp_status,
        response_body=decoded_body,
    )
    return result


async def purge_expired_idempotency_keys(db: AsyncSession, *, batch_size: int = 1000) -> int:
    """Delete expired idempotency key rows in bounded batches."""
    now = datetime.now(UTC)
    subq = (
        select(IdempotencyKey.id)
        .where(IdempotencyKey.expires_at <= now)
        .limit(max(1, batch_size))
    )
    res = await db.execute(delete(IdempotencyKey).where(IdempotencyKey.id.in_(subq)))
    await db.commit()
    return int(res.rowcount or 0)
