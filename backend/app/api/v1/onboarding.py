import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.core.security import RequestContext, get_current_context
from app.database.connection import get_db
from app.models.identity import Organization, User

logger = get_logger(__name__)

router = APIRouter(prefix="/onboarding", tags=["onboarding"])


class OnboardingRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    profile: dict
    organization: dict
    # The frontend sends this key as camelCase JSON (matches its own JS/TS
    # naming convention); alias it on the wire while keeping the Python
    # attribute name snake_case.
    market_prefs: dict = Field(alias="marketPrefs")
    workspace: dict


@router.post("")
async def complete_onboarding(
    payload: OnboardingRequest,
    ctx: RequestContext = Depends(get_current_context),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    uid = uuid.UUID(ctx.user_id)
    result = await db.execute(select(User).where(User.id == uid))
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    profile_name = payload.profile.get("full_name") or payload.profile.get("name")
    if profile_name and isinstance(profile_name, str):
        clean_name = profile_name.strip()
        if clean_name:
            user.full_name = clean_name[:120]

    # Persist market preferences & workspace settings directly on users.preferences
    prefs = dict(user.preferences or {})
    if payload.market_prefs:
        prefs["market_prefs"] = payload.market_prefs
    if payload.workspace:
        prefs["workspace"] = payload.workspace
    user.preferences = prefs
    user.onboarding_completed = True

    if ctx.organization_id and payload.organization:
        try:
            org_uuid = uuid.UUID(ctx.organization_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid organization ID",
            ) from exc

        try:
            org_res = await db.execute(select(Organization).where(Organization.id == org_uuid))
            org = org_res.scalar_one_or_none()
            if org is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Organization not found",
                )
            org_name = payload.organization.get("name")
            if org_name and isinstance(org_name, str) and org_name.strip():
                org.name = org_name.strip()[:120]
        except HTTPException:
            raise
        except Exception as exc:
            await db.rollback()
            logger.exception("onboarding_org_update_failed", org_id=ctx.organization_id, error=str(exc))
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to update organization during onboarding",
            ) from exc

    await db.commit()
    return {
        "success": True,
        "message": "Onboarding completed",
        "organization_id": ctx.organization_id,
        "onboarding_completed": user.onboarding_completed,
        "preferences": user.preferences,
        "market_prefs": payload.market_prefs,
        "workspace": payload.workspace,
    }
