from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_db, get_rate_limiter, require_platform_admin
from app.core.security import RequestContext, get_current_context
from app.services.ai_service import ServiceUnavailableError, predict

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ai", tags=["ai"])


def _require_org_admin(ctx: RequestContext) -> None:
    from app.core.rbac import Permission, enforce_permission

    enforce_permission(ctx, Permission.ORG_MEMBERS_READ, require_org=True)


@router.post("/train", status_code=status.HTTP_202_ACCEPTED)
async def train_endpoint(
    ctx: RequestContext = Depends(get_current_context),
    db: AsyncSession = Depends(get_db),
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    _rate_limit: None = Depends(get_rate_limiter(requests=5, window=60)),
) -> Any:
    """Queue ensemble training on the ``ml`` background worker queue.

    Returns ``202 Accepted`` with a ``job_id`` immediately instead of blocking
    the HTTP worker across multi-symbol model training. Supports
    ``Idempotency-Key`` so retries return the original queued job.
    """
    require_platform_admin(ctx)
    from app.core.idempotency import run_idempotent

    async def _op() -> dict[str, object]:
        job_id = str(uuid.uuid4())
        try:
            from app.tasks.ai_tasks import train_ensemble_task

            task = train_ensemble_task.delay(job_id)
        except Exception as exc:
            logger.exception("ai_train_enqueue_failed")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Training queue is currently unavailable.",
            ) from exc

        return {
            "status": "queued",
            "job_id": job_id,
            "task_id": getattr(task, "id", None),
            "queue": "ml",
        }

    return await run_idempotent(
        db,
        scope="POST:/api/v1/ai/train",
        actor_key=f"user:{ctx.user_id}",
        raw_key=idempotency_key,
        payload={},
        operation=_op,
        status_code=status.HTTP_202_ACCEPTED,
    )


@router.get("/train/{job_id}")
async def train_job_status(
    job_id: str,
    ctx: RequestContext = Depends(get_current_context),
) -> dict[str, object]:
    """Return status of a queued AI ensemble training job from Redis."""
    require_platform_admin(ctx)
    import json

    from app.database.redis_client import get_redis_client

    redis = await get_redis_client()
    raw = await redis.get(f"nq:ai:train:{job_id}")
    if not raw:
        raise HTTPException(status_code=404, detail="Training job not found.")
    return json.loads(raw) if isinstance(raw, (str, bytes)) else raw


class PredictRequest(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=15, description="Stock ticker symbol")


@router.post("/predict", response_model=dict)
async def predict_endpoint(
    payload: PredictRequest,
    db: AsyncSession = Depends(get_db),
    _rate_limit: None = Depends(get_rate_limiter(requests=5, window=60)),
) -> dict:
    """Run inference with a strict timeout. Returns 503 if unavailable."""
    try:
        return await asyncio.wait_for(predict(db, payload.model_dump()), timeout=15.0)
    except TimeoutError:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Prediction timed out; please retry shortly.",
        ) from None
    except ServiceUnavailableError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except Exception:
        logger.exception("ai_predict_failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Prediction failed."
        ) from None
