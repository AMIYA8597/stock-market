from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_db, get_rate_limiter
from app.core.security import RequestContext, get_current_context
from app.services.ai_service import ServiceUnavailableError, predict, train_model

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ai", tags=["ai"])


def _require_org_admin(ctx: RequestContext) -> None:
    # Training rewrites shared model artifacts for every user, so it is an
    # organization-admin action. Previously it was reachable anonymously.
    if ctx.organization_role not in ("OWNER", "ADMIN"):
        raise HTTPException(status_code=403, detail="Organization admin access is required.")


@router.post("/train", status_code=status.HTTP_200_OK)
async def train_endpoint(
    ctx: RequestContext = Depends(get_current_context),
    db: AsyncSession = Depends(get_db),
    _rate_limit: None = Depends(get_rate_limiter(requests=5, window=60)),
) -> dict[str, object]:
    """Run ensemble training synchronously and report what actually trained.

    Returns 503 if the engine is unavailable. The response counts are measured
    during this request; nothing is reported as started that did not run.
    """
    _require_org_admin(ctx)
    try:
        summary = await train_model(db)
    except ServiceUnavailableError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except Exception:
        logger.exception("ai_train_failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Model training failed."
        ) from None
    return {
        "status": "completed" if summary["trained"] > 0 else "no_models_trained",
        "attempted": summary["attempted"],
        "trained": summary["trained"],
    }


class PredictRequest(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=15, description="Stock ticker symbol")


@router.post("/predict", response_model=dict)
async def predict_endpoint(
    payload: PredictRequest,
    db: AsyncSession = Depends(get_db),
    _rate_limit: None = Depends(get_rate_limiter(requests=5, window=60)),
) -> dict:
    """Run inference. Returns 503 if model not trained."""
    try:
        return await predict(db, payload.model_dump())
    except ServiceUnavailableError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except Exception:
        logger.exception("ai_predict_failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Prediction failed."
        ) from None
