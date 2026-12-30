import logging
from collections.abc import Callable
from datetime import UTC, datetime

from fastapi import Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import RequestContext, get_current_context
from app.database.connection import get_db
from app.models.billing import OrganizationSubscription, Plan, PlanEntitlement
from app.models.identity import UsageCounter

logger = logging.getLogger(__name__)


def require_feature(feature_key: str) -> Callable:
    """Dependency that ensures the current organization's plan includes `feature_key`."""
    async def _dependency(
        ctx: RequestContext = Depends(get_current_context),
        db: AsyncSession = Depends(get_db),
    ) -> RequestContext:
        if not ctx.organization_id:
            raise HTTPException(status_code=403, detail="Organization context required")

        result = await db.execute(
            select(PlanEntitlement)
            .join(Plan, PlanEntitlement.plan_id == Plan.id)
            .join(OrganizationSubscription, OrganizationSubscription.plan_id == Plan.id)
            .where(
                OrganizationSubscription.organization_id == ctx.organization_id,
                OrganizationSubscription.status == "active",
                PlanEntitlement.feature_key == feature_key,
                PlanEntitlement.is_enabled.is_(True),
            )
        )
        entitlement = result.scalars().first()
        if not entitlement:
            raise HTTPException(
                status_code=403,
                detail=f"Feature '{feature_key}' requires a premium plan or is not enabled for your organization."
            )
        return ctx
    return _dependency


def require_quota(feature_key: str, increment: int = 1) -> Callable:
    """Dependency that enforces both feature enablement and `UsageCounter` limits."""
    async def _dependency(
        ctx: RequestContext = Depends(get_current_context),
        db: AsyncSession = Depends(get_db),
    ) -> RequestContext:
        if not ctx.organization_id:
            raise HTTPException(status_code=403, detail="Organization context required")
        if increment < 0:
            raise HTTPException(status_code=400, detail="Quota increment must be non-negative.")

        result = await db.execute(
            select(PlanEntitlement)
            .join(Plan, PlanEntitlement.plan_id == Plan.id)
            .join(OrganizationSubscription, OrganizationSubscription.plan_id == Plan.id)
            .where(
                OrganizationSubscription.organization_id == ctx.organization_id,
                OrganizationSubscription.status == "active",
                PlanEntitlement.feature_key == feature_key,
                PlanEntitlement.is_enabled.is_(True),
            )
        )
        entitlement = result.scalars().first()
        if not entitlement:
            raise HTTPException(
                status_code=403,
                detail=f"Feature '{feature_key}' is not enabled or available for your organization.",
            )

        if entitlement.quota_limit is not None:
            now = datetime.now(UTC)
            counter_res = await db.execute(
                select(UsageCounter)
                .where(
                    UsageCounter.organization_id == ctx.organization_id,
                    UsageCounter.metric == feature_key,
                    UsageCounter.period_start <= now,
                    UsageCounter.period_end >= now,
                )
                .order_by(UsageCounter.period_end.desc())
                .limit(1)
                .with_for_update()
            )
            counter = counter_res.scalars().first()
            current_used = int(counter.current_count or 0) if counter else 0
            effective_limit = (
                min(int(entitlement.quota_limit), int(counter.limit_count))
                if counter and counter.limit_count is not None
                else int(entitlement.quota_limit)
            )
            if current_used + increment > effective_limit:
                raise HTTPException(
                    status_code=403,
                    detail=f"Quota exceeded for '{feature_key}' ({current_used}/{effective_limit}).",
                )

        return ctx
    return _dependency
