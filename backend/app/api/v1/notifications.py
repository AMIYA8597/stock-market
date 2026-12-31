"""Notification management endpoints router."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user, get_db
from app.core.rbac import Permission, enforce_permission
from app.core.security import RequestContext, get_current_context
from app.models.identity import User
from app.models.notification import Notification
from app.schemas.errors import ErrorCode, ErrorResponse

router = APIRouter(prefix="/notifications", tags=["notifications"])


class NotificationCreate(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64)
    title: str = Field(..., min_length=3, max_length=180)
    message: str = Field(..., min_length=3, max_length=2000)
    level: str = Field(default="info", pattern="^(info|success|warning|error)$")


@router.get("")
async def list_notifications(
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    user_id_str = str(current_user.id)
    try:
        uid = uuid.UUID(user_id_str)
    except Exception:
        return {"items": []}

    result = await db.execute(
        select(Notification)
        .where(Notification.user_id == uid)
        .order_by(Notification.created_at.desc())
        .offset(offset)
        .limit(limit)
    )
    rows = result.scalars().all()
    return {
        "items": [
            {
                "id": str(row.id),
                "title": row.title,
                "message": row.message,
                "level": row.level,
                "is_read": row.is_read,
                "created_at": row.created_at.isoformat(),
            }
            for row in rows
        ]
    }


@router.post("")
async def create_notification(
    payload: NotificationCreate,
    ctx: RequestContext = Depends(get_current_context),
    db: AsyncSession = Depends(get_db),
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> Any:
    enforce_permission(ctx, Permission.PLATFORM_NOTIFICATIONS_SEND)

    from app.core.idempotency import run_idempotent

    async def _op() -> dict[str, str]:
        try:
            uid = uuid.UUID(payload.user_id)
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid user ID format.")

        user_result = await db.execute(select(User).where(User.id == uid))
        if user_result.scalar_one_or_none() is None:
            raise HTTPException(
                status_code=404,
                detail=ErrorResponse.create(
                    code=ErrorCode.RESOURCE_NOT_FOUND,
                    message="Target user not found.",
                ).dict(),
            )

        row = Notification(
            user_id=uid,
            title=payload.title,
            message=payload.message,
            level=payload.level,
            is_read=False,
        )
        db.add(row)
        await db.commit()
        return {"id": str(row.id)}

    return await run_idempotent(
        db,
        scope="POST:/api/v1/notifications",
        actor_key=f"user:{ctx.user_id}",
        raw_key=idempotency_key,
        payload=payload.model_dump(mode="json"),
        operation=_op,
    )


@router.post("/{notification_id}/read")
async def mark_read(
    notification_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    user_id_str = str(current_user.id)
    try:
        uid = uuid.UUID(user_id_str)
        nid = uuid.UUID(notification_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid ID format")

    result = await db.execute(
        select(Notification).where(Notification.id == nid, Notification.user_id == uid)
    )
    row = result.scalar_one_or_none()
    if row is None:
        raise HTTPException(
            status_code=404,
            detail=ErrorResponse.create(
                code=ErrorCode.RESOURCE_NOT_FOUND,
                message="Notification not found.",
            ).dict(),
        )

    row.is_read = True
    row.read_at = datetime.now(UTC)
    await db.commit()
    return {"status": "ok"}  # honesty: allow (returned after a real is_read update + commit above)
