import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import CacheKey, CacheTTL, get_or_set, invalidate_alerts
from app.core.dependencies import get_rate_limiter
from app.core.rbac import Permission, require_permission
from app.core.security import RequestContext
from app.database.connection import get_db
from app.models.alerts import Alert, AlertEvent
from app.services.alert_rules import SUPPORTED_ALERT_TYPES

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/alerts", tags=["alerts"])

def _clean_symbol(value: str) -> str:
    from app.services.market_data_service import MarketDataService

    sym = MarketDataService._normalize_symbol(value)
    if not sym or len(sym) > 50:
        raise ValueError("symbol must be 1-50 characters")
    return sym


def _clean_type(value: str) -> str:
    kind = value.upper().strip()
    if kind not in SUPPORTED_ALERT_TYPES:
        raise ValueError(f"alert_type must be one of {sorted(SUPPORTED_ALERT_TYPES)}")
    return kind


class AlertCreate(BaseModel):
    # Only conditions the evaluator implements are accepted; anything else used
    # to be stored and then silently never fire.
    symbol: str
    alert_type: str
    threshold: float = Field(gt=0, allow_inf_nan=False)

    _sym = field_validator("symbol")(classmethod(lambda cls, v: _clean_symbol(v)))
    _typ = field_validator("alert_type")(classmethod(lambda cls, v: _clean_type(v)))

@router.post("")
async def create_alert(
    payload: AlertCreate,
    ctx: RequestContext = Depends(require_permission(Permission.ALERTS_WRITE, require_org=True)),
    db: AsyncSession = Depends(get_db),
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    _rate_limit: None = Depends(get_rate_limiter(requests=30, window=60)),
):
    if not ctx.organization_id:
        raise HTTPException(status_code=403, detail="Organization required")

    from app.core.idempotency import run_idempotent

    async def _op() -> dict:
        alert = Alert(
            organization_id=uuid.UUID(ctx.organization_id),
            user_id=uuid.UUID(ctx.user_id),
            symbol=payload.symbol,
            alert_type=payload.alert_type,
            threshold=payload.threshold,
        )
        db.add(alert)
        await db.commit()
        await db.refresh(alert)
        await invalidate_alerts(ctx.organization_id)
        return {"success": True, "data": {"id": str(alert.id)}}

    return await run_idempotent(
        db,
        scope="POST:/api/v1/alerts",
        actor_key=f"org:{ctx.organization_id}:user:{ctx.user_id}",
        raw_key=idempotency_key,
        payload=payload.model_dump(mode="json"),
        operation=_op,
    )

@router.get("")
async def list_alerts(
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    ctx: RequestContext = Depends(require_permission(Permission.ALERTS_READ, require_org=True)),
    db: AsyncSession = Depends(get_db)
):
    if not ctx.organization_id:
        raise HTTPException(status_code=403, detail="Organization required")

    org_uuid = uuid.UUID(ctx.organization_id)

    async def _load() -> dict:
        total_res = await db.execute(
            select(func.count(Alert.id)).where(Alert.organization_id == org_uuid)
        )
        total_count = int(total_res.scalar_one() or 0)
        result = await db.execute(
            select(Alert)
            .where(Alert.organization_id == org_uuid)
            .order_by(Alert.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        alerts_list = result.scalars().all()
        items = [
            {
                "id": str(a.id),
                "symbol": a.symbol,
                "alert_type": a.alert_type,
                "threshold": a.threshold,
                "is_active": a.is_active,
                "last_triggered_at": a.last_triggered_at.isoformat() if a.last_triggered_at else None,
                "created_at": a.created_at.isoformat() if a.created_at else None,
            }
            for a in alerts_list
        ]
        return {"alerts": items, "total_count": total_count, "limit": limit, "offset": offset}

    return await get_or_set(
        CacheKey.alerts_list(ctx.organization_id, limit, offset),
        _load,
        CacheTTL.ALERTS_LIST,
    )

class AlertUpdate(BaseModel):
    symbol: str | None = None
    alert_type: str | None = None
    threshold: float | None = Field(default=None, gt=0, allow_inf_nan=False)

    _sym = field_validator("symbol")(
        classmethod(lambda cls, v: None if v is None else _clean_symbol(v))
    )
    _typ = field_validator("alert_type")(
        classmethod(lambda cls, v: None if v is None else _clean_type(v))
    )
    enabled: bool | None = None
    name: str | None = None

@router.patch("/{alert_id}")
async def update_alert(
    alert_id: str,
    payload: AlertUpdate,
    ctx: RequestContext = Depends(require_permission(Permission.ALERTS_WRITE, require_org=True)),
    db: AsyncSession = Depends(get_db)
):
    if not ctx.organization_id:
        raise HTTPException(status_code=403, detail="Organization required")
    try:
        aid = uuid.UUID(alert_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid alert ID")
    result = await db.execute(
        select(Alert).where(Alert.id == aid, Alert.organization_id == uuid.UUID(ctx.organization_id))
    )
    alert = result.scalars().first()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")
    if payload.symbol is not None:
        alert.symbol = payload.symbol
    if payload.alert_type is not None:
        alert.alert_type = payload.alert_type
    if payload.threshold is not None:
        alert.threshold = payload.threshold
    if payload.enabled is not None:
        alert.is_active = payload.enabled
    await db.commit()
    await db.refresh(alert)
    await invalidate_alerts(ctx.organization_id)
    return {"success": True, "data": {"id": str(alert.id)}}

@router.delete("/{alert_id}")
async def delete_alert(
    alert_id: str,
    ctx: RequestContext = Depends(require_permission(Permission.ALERTS_WRITE, require_org=True)),
    db: AsyncSession = Depends(get_db)
):
    if not ctx.organization_id:
        raise HTTPException(status_code=403, detail="Organization required")
    try:
        aid = uuid.UUID(alert_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid alert ID")
    result = await db.execute(
        select(Alert).where(Alert.id == aid, Alert.organization_id == uuid.UUID(ctx.organization_id))
    )
    alert = result.scalars().first()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")
    await db.delete(alert)
    await db.commit()
    await invalidate_alerts(ctx.organization_id)
    return {"success": True}

@router.get("/history")
async def alert_history(
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    ctx: RequestContext = Depends(require_permission(Permission.ALERTS_READ, require_org=True)),
    db: AsyncSession = Depends(get_db)
):
    if not ctx.organization_id:
        raise HTTPException(status_code=403, detail="Organization required")

    org_uuid = uuid.UUID(ctx.organization_id)

    async def _load() -> list:
        try:
            result = await db.execute(
                select(AlertEvent, Alert)
                .join(Alert, AlertEvent.alert_id == Alert.id)
                .where(AlertEvent.organization_id == org_uuid)
                .order_by(AlertEvent.created_at.desc())
                .offset(offset)
                .limit(limit)
            )
        except Exception as exc:
            logger.warning("Alert history DB query failed: %s", exc)
            raise HTTPException(
                status_code=503,
                detail="Alert history temporarily unavailable.",
            ) from exc
        items = []
        for event, alert in result.all():
            data = event.event_data if isinstance(event.event_data, dict) else {}
            items.append({
                "id": str(event.id),
                "alert_id": str(event.alert_id),
                "alert_name": data.get("alert_name", f"{alert.symbol} {alert.alert_type}"),
                "symbol": alert.symbol,
                "alert_type": alert.alert_type.lower(),
                "severity": data.get("severity", 2),
                "message": data.get("message", "Alert triggered."),
                "payload": data,
                "triggered_at": event.created_at.isoformat(),
            })
        return items

    return await get_or_set(
        CacheKey.alerts_history(ctx.organization_id, limit, offset),
        _load,
        CacheTTL.ALERTS_HISTORY,
        should_cache=lambda payload: isinstance(payload, list),
    )
