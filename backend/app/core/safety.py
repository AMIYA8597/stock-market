"""Emergency trading kill switch and persistent audit trail helpers.

Fail-closed guarantees:
- Setting ``AUTOTRADE_ENABLED=false`` in the environment always engages the
  automated-order kill switch, even if Redis or DB state is cleared.
- Runtime engagement via ``POST /api/v1/trading/kill-switch`` persists in
  Redis (when configured) and updates an in-process cache so order paths reject
  immediately without extra latency or single-point failures.
- Every engage/reset decision writes an ``AuditLog`` record when a DB session
  is provided.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.core.metrics import KILL_SWITCH_ACTIVE
from app.database.redis_client import get_redis_client
from app.models.operational import AuditLog

logger = get_logger(__name__)

KILL_SWITCH_REDIS_KEY = "system:safety:kill_switch"
KILL_SWITCH_CHANNEL = "system:safety:kill_switch"

_local_state: dict[str, Any] = {
    "active": False,
    "reason": None,
    "triggered_by": None,
    "triggered_at": None,
}


def apply_kill_switch_broadcast(parsed: dict[str, Any]) -> None:
    """Update process-local kill-switch mirror from a Redis pub/sub broadcast."""
    _local_state.update(
        {
            "active": bool(parsed.get("active", False)),
            "reason": parsed.get("reason"),
            "triggered_by": parsed.get("triggered_by"),
            "triggered_at": parsed.get("triggered_at"),
        }
    )
    _sync_metric(_env_force_disabled() or bool(_local_state["active"]))


def _env_force_disabled() -> bool:
    from app.core.config import get_settings

    raw = os.getenv("AUTOTRADE_ENABLED")
    if raw is not None:
        return raw.strip().lower() in {"0", "false", "no", "off"}
    return not bool(get_settings().AUTOTRADE_ENABLED)


def is_kill_switch_active_cached() -> bool:
    """Fast synchronous check using env override + local cached state."""
    return _env_force_disabled() or bool(_local_state["active"])


def _sync_metric(active: bool) -> None:
    KILL_SWITCH_ACTIVE.set(1.0 if active else 0.0)


async def get_kill_switch_status() -> dict[str, Any]:
    """Read current kill-switch state (checking Redis when available)."""
    env_disabled = _env_force_disabled()
    state = dict(_local_state)
    try:
        redis = await get_redis_client()
        raw = await redis.get(KILL_SWITCH_REDIS_KEY)
        if raw:
            parsed = json.loads(raw) if isinstance(raw, (str, bytes, bytearray)) else raw
            if isinstance(parsed, dict):
                state = {
                    "active": bool(parsed.get("active", False)),
                    "reason": parsed.get("reason"),
                    "triggered_by": parsed.get("triggered_by"),
                    "triggered_at": parsed.get("triggered_at"),
                }
                _local_state.update(state)
        else:
            # Fail-safe: NEVER auto-disengage the kill switch on Redis key miss.
            # Disengaging requires an explicit call to reset_kill_switch().
            if _local_state.get("active"):
                logger.warning("kill_switch_redis_key_missing_keeping_engaged")
            state = dict(_local_state)
    except Exception as exc:
        logger.warning("kill_switch_redis_read_failed", error=str(exc))
        from app.core.config import get_settings

        if get_settings().is_production:
            state = {
                "active": True,
                "reason": "redis_unavailable_fail_closed",
                "triggered_by": "system",
                "triggered_at": datetime.now(UTC).isoformat(),
            }

    effective_active = env_disabled or bool(state["active"])
    _sync_metric(effective_active)
    return {
        "active": effective_active,
        "env_override": env_disabled,
        "reason": "AUTOTRADE_ENABLED=false" if env_disabled and not state["active"] else state["reason"],
        "triggered_by": state["triggered_by"],
        "triggered_at": state["triggered_at"],
    }


async def record_audit_event(
    db: AsyncSession | None,
    *,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    actor_user_id: str | uuid.UUID | None = None,
    organization_id: str | uuid.UUID | None = None,
    status: str = "success",
    metadata: dict[str, Any] | None = None,
) -> None:
    """Persist an audit event best-effort without masking safety actions."""
    if db is None:
        return
    try:
        actor_uuid = (
            actor_user_id
            if isinstance(actor_user_id, uuid.UUID)
            else uuid.UUID(str(actor_user_id))
            if actor_user_id
            else None
        )
    except ValueError:
        actor_uuid = None

    try:
        org_uuid = (
            organization_id
            if isinstance(organization_id, uuid.UUID)
            else uuid.UUID(str(organization_id))
            if organization_id
            else None
        )
    except ValueError:
        org_uuid = None

    try:
        entry = AuditLog(
            actor_user_id=actor_uuid,
            organization_id=org_uuid,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            status=status,
            metadata_json=metadata or {},
            timestamp=datetime.now(UTC),
        )
        db.add(entry)
        await db.commit()
    except Exception as exc:
        logger.warning("audit_log_write_failed", action=action, error=str(exc))
        try:
            await db.rollback()
        except Exception:
            pass


async def engage_kill_switch(
    *,
    reason: str = "manual_emergency_stop",
    triggered_by: str | None = None,
    organization_id: str | None = None,
    db: AsyncSession | None = None,
) -> dict[str, Any]:
    """Engage the emergency kill switch across local cache and Redis."""
    now_iso = datetime.now(UTC).isoformat()
    payload = {
        "active": True,
        "reason": reason[:256] if reason else "manual_emergency_stop",
        "triggered_by": triggered_by,
        "triggered_at": now_iso,
    }
    _local_state.update(payload)
    _sync_metric(True)

    try:
        redis = await get_redis_client()
        encoded = json.dumps(payload)
        await redis.set(KILL_SWITCH_REDIS_KEY, encoded)
        if hasattr(redis, "publish"):
            await redis.publish(KILL_SWITCH_CHANNEL, encoded)
    except Exception as exc:
        logger.warning("kill_switch_redis_write_failed", error=str(exc))

    logger.critical(
        "trading_kill_switch_engaged",
        reason=payload["reason"],
        triggered_by=triggered_by,
        organization_id=organization_id,
    )
    await record_audit_event(
        db,
        action="KILL_SWITCH_ENGAGED",
        resource_type="trading_safety",
        resource_id="global",
        actor_user_id=triggered_by,
        organization_id=organization_id,
        status="active",
        metadata=payload,
    )
    return {**payload, "env_override": _env_force_disabled()}


async def reset_kill_switch(
    *,
    reason: str = "manual_reset",
    triggered_by: str | None = None,
    organization_id: str | None = None,
    db: AsyncSession | None = None,
) -> dict[str, Any]:
    """Disengage the runtime kill switch (env override still wins if set)."""
    now_iso = datetime.now(UTC).isoformat()
    payload = {
        "active": False,
        "reason": None,
        "triggered_by": triggered_by,
        "triggered_at": now_iso,
    }
    _local_state.update(payload)

    try:
        redis = await get_redis_client()
        await redis.delete(KILL_SWITCH_REDIS_KEY)
        if hasattr(redis, "publish"):
            await redis.publish(KILL_SWITCH_CHANNEL, json.dumps(payload))
    except Exception as exc:
        logger.warning("kill_switch_redis_delete_failed", error=str(exc))

    env_disabled = _env_force_disabled()
    _sync_metric(env_disabled)

    logger.warning(
        "trading_kill_switch_reset",
        reason=reason[:256] if reason else "manual_reset",
        triggered_by=triggered_by,
        organization_id=organization_id,
        env_override=env_disabled,
    )
    await record_audit_event(
        db,
        action="KILL_SWITCH_RESET",
        resource_type="trading_safety",
        resource_id="global",
        actor_user_id=triggered_by,
        organization_id=organization_id,
        status="reset",
        metadata={"reason": reason[:256], "env_override": env_disabled, "reset_at": now_iso},
    )
    return {
        "active": env_disabled,
        "env_override": env_disabled,
        "reason": "AUTOTRADE_ENABLED=false" if env_disabled else None,
        "triggered_by": triggered_by,
        "triggered_at": now_iso,
    }


def reset_local_kill_switch_for_tests() -> None:
    """Clear in-process kill-switch state between unit tests."""
    _local_state.update(
        {"active": False, "reason": None, "triggered_by": None, "triggered_at": None}
    )
    _sync_metric(_env_force_disabled())
