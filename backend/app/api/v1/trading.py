"""Trading mode, emergency kill switch, and persistent audit log endpoints."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_db
from app.core.rbac import Permission, enforce_permission, require_permission
from app.core.safety import (
    engage_kill_switch,
    get_kill_switch_status,
    reset_kill_switch,
)
from app.core.security import RequestContext, get_current_context
from app.models.operational import AuditLog

router = APIRouter(prefix="/trading", tags=["trading"])


class ModeResponse(BaseModel):
    mode: str
    is_live: bool
    kill_switch_active: bool = False


class KillSwitchRequest(BaseModel):
    reason: str = Field(default="manual_emergency_stop", max_length=256)


class KillSwitchResponse(BaseModel):
    active: bool
    env_override: bool
    reason: str | None = None
    triggered_by: str | None = None
    triggered_at: str | None = None


def _require_org_admin(ctx: RequestContext) -> None:
    enforce_permission(ctx, Permission.TRADING_KILL_SWITCH, require_org=True)


@router.get("/mode", response_model=ModeResponse)
async def get_mode(
    ctx: RequestContext = Depends(require_permission(Permission.TRADING_READ)),
) -> ModeResponse:
    _ = ctx
    status = await get_kill_switch_status()
    return ModeResponse(
        mode="PAPER",
        is_live=False,
        kill_switch_active=bool(status["active"]),
    )


@router.get("/kill-switch", response_model=KillSwitchResponse)
async def get_kill_switch(
    ctx: RequestContext = Depends(require_permission(Permission.TRADING_READ)),
) -> KillSwitchResponse:
    _ = ctx
    status = await get_kill_switch_status()
    return KillSwitchResponse(**status)


@router.post("/kill-switch", response_model=KillSwitchResponse)
async def trigger_kill_switch(
    request: KillSwitchRequest | None = None,
    ctx: RequestContext = Depends(get_current_context),
    db: AsyncSession = Depends(get_db),
) -> KillSwitchResponse:
    _require_org_admin(ctx)
    reason = request.reason if request else "manual_emergency_stop"
    status = await engage_kill_switch(
        reason=reason,
        triggered_by=ctx.user_id,
        organization_id=ctx.organization_id,
        db=db,
    )
    return KillSwitchResponse(**status)


@router.post("/kill-switch/reset", response_model=KillSwitchResponse)
async def clear_kill_switch(
    request: KillSwitchRequest | None = None,
    ctx: RequestContext = Depends(get_current_context),
    db: AsyncSession = Depends(get_db),
) -> KillSwitchResponse:
    _require_org_admin(ctx)
    reason = request.reason if request else "manual_reset"
    status = await reset_kill_switch(
        reason=reason,
        triggered_by=ctx.user_id,
        organization_id=ctx.organization_id,
        db=db,
    )
    return KillSwitchResponse(**status)


@router.get("/audit-log")
async def get_audit_log(
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    ctx: RequestContext = Depends(require_permission(Permission.ORG_AUDIT_READ, require_org=True)),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    stmt = select(AuditLog)
    count_stmt = select(func.count(AuditLog.id))
    if ctx.organization_id:
        try:
            org_uuid = uuid.UUID(str(ctx.organization_id))
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid organization_id UUID.",
            ) from exc
        stmt = stmt.where(AuditLog.organization_id == org_uuid)
        count_stmt = count_stmt.where(AuditLog.organization_id == org_uuid)
    elif ctx.user_id:
        try:
            user_uuid = uuid.UUID(str(ctx.user_id))
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid user_id UUID.",
            ) from exc
        stmt = stmt.where(AuditLog.actor_user_id == user_uuid)
        count_stmt = count_stmt.where(AuditLog.actor_user_id == user_uuid)

    total = int((await db.execute(count_stmt)).scalar() or 0)
    rows = (
        await db.execute(
            stmt.order_by(AuditLog.timestamp.desc()).offset(offset).limit(limit)
        )
    ).scalars().all()
    entries = [
        {
            "id": str(r.id),
            "action": r.action,
            "resource_type": r.resource_type,
            "resource_id": r.resource_id,
            "actor_user_id": str(r.actor_user_id) if r.actor_user_id else None,
            "status": r.status,
            "timestamp": r.timestamp.isoformat() if r.timestamp else None,
            "metadata": r.metadata_json or {},
        }
        for r in rows
    ]
    return {"entries": entries, "total": total, "limit": limit, "offset": offset}
