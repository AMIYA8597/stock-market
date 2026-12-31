import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

from fastapi import Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import RequestContext, get_current_context
from app.database.connection import get_db
from app.models.billing import OrganizationSubscription, Plan, PlanEntitlement
from app.models.identity import UsageCounter

logger = logging.getLogger(__name__)


def _utc_month_bounds(now: datetime) -> tuple[datetime, datetime]:
    """Return ``(period_start, period_end)`` for the current UTC calendar month."""
    start = now.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if start.month == 12:
        end = start.replace(year=start.year + 1, month=1)
    else:
        end = start.replace(month=start.month + 1)
    return start, end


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
    """Dependency that enforces feature enablement and atomically increments `UsageCounter`."""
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
            quota_limit = int(entitlement.quota_limit)
            org_uuid = (
                ctx.organization_id
                if isinstance(ctx.organization_id, uuid.UUID)
                else uuid.UUID(str(ctx.organization_id))
            )
            user_uuid = (
                (ctx.user_id if isinstance(ctx.user_id, uuid.UUID) else uuid.UUID(str(ctx.user_id)))
                if ctx.user_id
                else None
            )

            counter_res = await db.execute(
                select(UsageCounter)
                .where(
                    UsageCounter.organization_id == org_uuid,
                    UsageCounter.metric == feature_key,
                    UsageCounter.period_start <= now,
                    UsageCounter.period_end >= now,
                )
                .order_by(UsageCounter.period_end.desc())
                .limit(1)
                .with_for_update()
            )
            counter = counter_res.scalars().first()

            if counter is not None:
                current_used = int(counter.current_count or 0)
                effective_limit = (
                    min(quota_limit, int(counter.limit_count))
                    if counter.limit_count is not None
                    else quota_limit
                )
                if current_used + increment > effective_limit:
                    raise HTTPException(
                        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                        detail=f"Quota exceeded for '{feature_key}' ({current_used}/{effective_limit}).",
                    )
                if increment > 0:
                    counter.current_count = current_used + increment
                    counter.updated_at = now
                    await db.flush()
            else:
                if increment > quota_limit:
                    raise HTTPException(
                        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                        detail=f"Quota exceeded for '{feature_key}' (0/{quota_limit}).",
                    )
                period_start, period_end = _utc_month_bounds(now)
                bind = db.get_bind()
                dialect_name = bind.dialect.name if bind is not None else ""
                if dialect_name == "postgresql":
                    # Atomic PostgreSQL upsert guarded by effective quota ceiling.
                    upsert_stmt = (
                        pg_insert(UsageCounter)
                        .values(
                            id=uuid.uuid4(),
                            organization_id=org_uuid,
                            user_id=user_uuid,
                            metric=feature_key,
                            period_start=period_start,
                            period_end=period_end,
                            current_count=increment,
                            limit_count=quota_limit,
                            updated_at=now,
                        )
                        .on_conflict_do_update(
                            index_elements=[
                                UsageCounter.organization_id,
                                UsageCounter.metric,
                                UsageCounter.period_start,
                                UsageCounter.period_end,
                            ],
                            index_where=UsageCounter.organization_id.is_not(None),
                            set_={
                                "current_count": UsageCounter.current_count + increment,
                                "updated_at": now,
                            },
                            where=(
                                UsageCounter.current_count + increment
                                <= func.least(
                                    quota_limit,
                                    func.coalesce(UsageCounter.limit_count, quota_limit),
                                )
                            ),
                        )
                        .returning(UsageCounter.current_count, UsageCounter.limit_count)
                    )
                    row = (await db.execute(upsert_stmt)).first()
                    if row is None:
                        raise HTTPException(
                            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                            detail=f"Quota exceeded for '{feature_key}' (limit {quota_limit}).",
                        )
                    # Mark session dirty so get_session() commits this Core SQL upsert
                    # even on endpoints that do not mutate any ORM objects.
                    if isinstance(getattr(db, "info", None), dict):
                        db.info["dirty_core_write"] = True
                    await db.flush()
                else:
                    counter = UsageCounter(
                        organization_id=org_uuid,
                        user_id=user_uuid,
                        metric=feature_key,
                        period_start=period_start,
                        period_end=period_end,
                        current_count=increment,
                        limit_count=quota_limit,
                        updated_at=now,
                    )
                    db.add(counter)
                    await db.flush()

        return ctx
    return _dependency
