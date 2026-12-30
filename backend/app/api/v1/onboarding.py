import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import RequestContext, get_current_context
from app.database.connection import get_db
from app.models.identity import User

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
    db: AsyncSession = Depends(get_db)
):
    from app.models.identity import Organization

    uid = uuid.UUID(ctx.user_id)
    result = await db.execute(select(User).where(User.id == uid))
    user = result.scalar_one_or_none()
    if user:
        profile_name = payload.profile.get("full_name") or payload.profile.get("name")
        if profile_name and isinstance(profile_name, str):
            clean_name = profile_name.strip()
            if clean_name:
                user.full_name = clean_name[:120]

        # Persist market preferences & workspace settings if supported on user record
        prefs = dict(getattr(user, "preferences", None) or {})
        if payload.market_prefs:
            prefs["market_prefs"] = payload.market_prefs
        if payload.workspace:
            prefs["workspace"] = payload.workspace
        if hasattr(user, "preferences"):
            user.preferences = prefs
        if hasattr(user, "onboarding_completed"):
            user.onboarding_completed = True

    if ctx.organization_id and payload.organization:
        try:
            org_uuid = uuid.UUID(ctx.organization_id)
            org_res = await db.execute(select(Organization).where(Organization.id == org_uuid))
            org = org_res.scalar_one_or_none()
            if org:
                org_name = payload.organization.get("name")
                if org_name and isinstance(org_name, str) and org_name.strip():
                    org.name = org_name.strip()[:120]
        except Exception:
            pass

    await db.commit()
    return {
        "success": True,
        "message": "Onboarding completed",
        "organization_id": ctx.organization_id,
        "market_prefs": payload.market_prefs,
        "workspace": payload.workspace,
    }
