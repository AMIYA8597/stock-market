import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_db, require_platform_admin
from app.core.rbac import (
    Permission,
    can_manage_role_transition,
    enforce_permission,
)
from app.core.security import RequestContext, get_current_context
from app.models.identity import OrgMember, User
from app.schemas.errors import ErrorCode, ErrorResponse

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/admin", tags=["admin"])

VALID_ORG_ROLES = {"OWNER", "ADMIN", "BILLING_ADMIN", "RESEARCHER", "ANALYST", "TRADER", "VIEWER", "API_USER"}
# The admin dashboard only exposes a simple USER/ADMIN toggle; "USER" is
# accepted as an alias for the org role "VIEWER" (base non-admin access).
FRONTEND_ROLE_ALIASES = {"USER": "VIEWER"}


def _require_org_admin(ctx: RequestContext) -> None:
    """Gate access to this organization's admin console (members/roles)."""
    enforce_permission(ctx, Permission.ORG_MEMBERS_READ, require_org=True)


def _require_org_context(ctx: RequestContext) -> uuid.UUID:
    if not ctx.organization_id:
        raise HTTPException(status_code=400, detail="No organization context on this session.")
    try:
        return uuid.UUID(str(ctx.organization_id))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid organization id.") from exc


class UpdateRoleRequest(BaseModel):
    role: str = Field(..., description="New organization role for this member")


@router.get("/users")
async def list_users(
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    ctx: RequestContext = Depends(get_current_context),
    db: AsyncSession = Depends(get_db),
):
    _require_org_admin(ctx)
    org_id = _require_org_context(ctx)

    stmt = (
        select(User.id, User.email, User.full_name, User.status, OrgMember.role)
        .join(OrgMember, OrgMember.user_id == User.id)
        .where(OrgMember.organization_id == org_id)
        .order_by(User.email)
        .offset(offset)
        .limit(limit)
    )
    res = await db.execute(stmt)
    rows = res.all()
    return [
        {
            "id": str(row.id),
            "email": row.email,
            "full_name": row.full_name,
            "is_active": row.status == "active",
            "role": "ADMIN" if row.role in ("OWNER", "ADMIN") else "USER",
        }
        for row in rows
    ]


@router.patch("/users/{user_id}/role")
async def update_user_role(
    user_id: str,
    request: UpdateRoleRequest,
    ctx: RequestContext = Depends(get_current_context),
    db: AsyncSession = Depends(get_db),
):
    enforce_permission(ctx, Permission.ORG_ROLES_MANAGE, require_org=True)
    org_id = _require_org_context(ctx)

    requested_role = request.role.upper().strip()
    new_role = FRONTEND_ROLE_ALIASES.get(requested_role, requested_role)
    if new_role not in VALID_ORG_ROLES:
        raise HTTPException(
            status_code=400,
            detail=ErrorResponse.create(
                code=ErrorCode.VALIDATION_ERROR,
                message=f"role must be one of {sorted(VALID_ORG_ROLES | set(FRONTEND_ROLE_ALIASES))}",
            ).dict(),
        )

    try:
        target_user_id = uuid.UUID(user_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid user_id.") from exc

    member_res = await db.execute(
        select(OrgMember, User).join(User, User.id == OrgMember.user_id).where(
            OrgMember.organization_id == org_id, OrgMember.user_id == target_user_id
        )
    )
    row = member_res.first()
    if row is None:
        raise HTTPException(
            status_code=404,
            detail=ErrorResponse.create(
                code=ErrorCode.RESOURCE_NOT_FOUND,
                message="This user is not a member of your organization.",
            ).dict(),
        )

    membership, target_user = row
    allowed, reason = can_manage_role_transition(ctx.organization_role, membership.role, new_role)
    if not allowed:
        raise HTTPException(status_code=403, detail=reason)
    if str(target_user_id) == str(ctx.user_id):
        raise HTTPException(status_code=400, detail="You cannot change your own role.")
    membership.role = new_role
    await db.commit()
    from app.core.security import invalidate_auth_context_cache_distributed

    auth_id = getattr(target_user, "auth_id", None)
    await invalidate_auth_context_cache_distributed(str(auth_id) if auth_id else None)
    return {
        "id": str(target_user.id),
        "email": target_user.email,
        "full_name": target_user.full_name,
        "is_active": target_user.status == "active",
        "role": "ADMIN" if new_role in ("OWNER", "ADMIN") else "USER",
    }


@router.get("/content")
async def content_control(
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    ctx: RequestContext = Depends(get_current_context),
    db: AsyncSession = Depends(get_db),
):
    enforce_permission(ctx, Permission.PLATFORM_CONTENT_MANAGE)
    from app.models.blog import BlogPost

    stmt = select(BlogPost).order_by(BlogPost.created_at.desc()).offset(offset).limit(limit)
    res = await db.execute(stmt)
    posts = res.scalars().all()
    return {
        "posts": [
            {
                "id": str(p.id),
                "slug": p.slug,
                "title": p.title,
                "status": p.status,
                "created_at": p.created_at.isoformat() if p.created_at else None,
            }
            for p in posts
        ]
    }


@router.post("/ingest")
async def trigger_ingestion(ctx: RequestContext = Depends(get_current_context)):
    enforce_permission(ctx, Permission.PLATFORM_INGEST_TRIGGER)
    # app.jobs.ingestion.IngestionPipeline imported a module
    # (app.services.data_ingestion.provider_manager) that never existed in
    # this codebase - every call here raised ModuleNotFoundError. Route to
    # the real, working ingestion pipeline (app.tasks.market_data_tasks)
    # instead of a duplicate pipeline that could never actually run.
    from app.tasks.market_data_tasks import backfill_historical_data

    task = backfill_historical_data.delay()
    return {"message": "Ingestion triggered", "task_id": task.id}


@router.get("/dlq")
async def list_dead_letter_jobs(
    queue: Annotated[str | None, Query(max_length=64)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ctx: RequestContext = Depends(get_current_context),
):
    """List dead-lettered background jobs (platform administrators only)."""
    require_platform_admin(ctx)
    from app.core.dlq import list_dlq_entries

    entries = await list_dlq_entries(queue=queue, limit=limit)
    return {"count": len(entries), "entries": entries}


@router.post("/dlq/{entry_id}/replay")
async def replay_dead_letter_job(
    entry_id: str,
    ctx: RequestContext = Depends(get_current_context),
):
    """Re-enqueue a dead-lettered job onto its original Celery queue."""
    require_platform_admin(ctx)
    from app.core.dlq import requeue_dlq_entry

    result = await requeue_dlq_entry(entry_id)
    if result is None:
        raise HTTPException(status_code=404, detail="DLQ entry not found.")
    return result


@router.delete("/dlq/{entry_id}")
async def delete_dead_letter_job(
    entry_id: str,
    ctx: RequestContext = Depends(get_current_context),
):
    """Purge a dead-lettered job from the DLQ."""
    require_platform_admin(ctx)
    from app.core.dlq import purge_dlq_entry

    deleted = await purge_dlq_entry(entry_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="DLQ entry not found.")
    return {"deleted": True, "entry_id": entry_id}
