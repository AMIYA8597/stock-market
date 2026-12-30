"""FastAPI Router for Paper Trading endpoints."""

from __future__ import annotations

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user, get_db, get_rate_limiter
from app.core.idempotency import run_idempotent
from app.schemas.errors import ErrorCode, ErrorResponse
from app.services.paper_trading import PaperTradingService

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/paper-trade", tags=["paper-trading"])


class OrderRequest(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=32, description="Ticker symbol (e.g. RELIANCE.NS, BTC-USD)")
    side: Literal["BUY", "SELL"] = Field(..., description="Order side")
    quantity: float = Field(..., gt=0, le=1_000_000, allow_inf_nan=False, description="Order quantity")
    order_type: Literal["MARKET", "LIMIT"] = Field(..., description="Order type")
    limit_price: float | None = Field(None, gt=0, le=100_000_000, allow_inf_nan=False, description="Limit price, required for LIMIT orders")
    signal_relation: Literal["AGREEMENT", "AGAINST", "INDEPENDENT", "AUTO"] | None = Field(
        "AUTO", description="Relationship of order to active signal. Auto-detected by default."
    )


@router.post("/order", summary="Submit a paper trading order")
async def submit_order(
    request: OrderRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict | None = Depends(get_current_user),
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    _rate_limit: None = Depends(get_rate_limiter(requests=30, window=60)),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Unauthorized")
    user_id = str(current_user.id)

    async def _op() -> dict:
        try:
            order = await PaperTradingService.place_order(
                db=db,
                user_id=user_id,
                symbol=request.symbol,
                side=request.side,
                quantity=request.quantity,
                order_type=request.order_type,
                limit_price=request.limit_price,
                signal_relation=request.signal_relation,
            )
            return {
                "success": True,
                "order": {
                    "id": str(order.id),
                    "symbol": order.symbol,
                    "side": order.side,
                    "quantity": float(order.quantity),
                    "price": float(order.price),
                    "order_type": order.order_type,
                    "status": order.status,
                    "net_amount": float(order.net_amount),
                    "signal_relation": order.signal_relation,
                    "timestamp": order.timestamp.isoformat(),
                },
            }
        except ValueError as val_err:
            raise HTTPException(
                status_code=400,
                detail=ErrorResponse.create(
                    code=ErrorCode.VALIDATION_ERROR,
                    message=str(val_err),
                ).dict(),
            )
        except Exception:
            logger.exception("paper_trade_order_failed user_id=%s", user_id)
            raise HTTPException(
                status_code=500,
                detail=ErrorResponse.create(
                    code=ErrorCode.INTERNAL_SERVER_ERROR,
                    message="Order execution failed.",
                ).dict(),
            ) from None

    return await run_idempotent(
        db,
        scope="POST:/api/v1/paper-trade/order",
        actor_key=f"user:{user_id}",
        raw_key=idempotency_key,
        payload=request.model_dump(mode="json"),
        operation=_op,
    )


@router.get("/positions", summary="Get open paper trading positions")
async def get_positions(
    db: AsyncSession = Depends(get_db),
    current_user: dict | None = Depends(get_current_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Unauthorized")
    user_id = str(current_user.id)
    try:
        positions = await PaperTradingService.get_positions(db, user_id)
        return positions
    except Exception:
        logger.exception("paper_trade_positions_failed user_id=%s", user_id)
        raise HTTPException(
            status_code=500,
            detail=ErrorResponse.create(
                code=ErrorCode.INTERNAL_SERVER_ERROR,
                message="Failed to fetch positions.",
            ).dict(),
        ) from None


@router.get("/history", summary="Get paper trading order log")
async def get_history(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    current_user: dict | None = Depends(get_current_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Unauthorized")
    user_id = str(current_user.id)
    try:
        history = await PaperTradingService.get_history(db, user_id, limit=limit, offset=offset)
        return history
    except Exception:
        logger.exception("paper_trade_history_failed user_id=%s", user_id)
        raise HTTPException(
            status_code=500,
            detail=ErrorResponse.create(
                code=ErrorCode.INTERNAL_SERVER_ERROR,
                message="Failed to fetch order history.",
            ).dict(),
        ) from None


@router.get("/pnl", summary="Get paper trading wallet stats and P&L")
async def get_pnl(
    db: AsyncSession = Depends(get_db),
    current_user: dict | None = Depends(get_current_user),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Unauthorized")
    user_id = str(current_user.id)
    try:
        pnl_stats = await PaperTradingService.get_pnl(db, user_id)
        return pnl_stats
    except Exception:
        logger.exception("paper_trade_pnl_failed user_id=%s", user_id)
        raise HTTPException(
            status_code=500,
            detail=ErrorResponse.create(
                code=ErrorCode.INTERNAL_SERVER_ERROR,
                message="Failed to fetch P&L stats.",
            ).dict(),
        ) from None


@router.post("/reset", summary="Reset paper trading wallet")
async def reset_wallet(
    db: AsyncSession = Depends(get_db),
    current_user: dict | None = Depends(get_current_user),
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    _rate_limit: None = Depends(get_rate_limiter(requests=5, window=60)),
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Unauthorized")
    user_id = str(current_user.id)

    async def _op() -> dict:
        try:
            pnl_stats = await PaperTradingService.reset_wallet(db, user_id)
            return {
                "success": True,
                "message": "Paper trading wallet and positions reset successfully.",
                "pnl": pnl_stats,
            }
        except Exception:
            logger.exception("paper_trade_reset_failed user_id=%s", user_id)
            raise HTTPException(
                status_code=503,
                detail=ErrorResponse.create(
                    code=ErrorCode.INTERNAL_SERVER_ERROR,
                    message="Failed to reset wallet.",
                ).dict(),
            ) from None

    return await run_idempotent(
        db,
        scope="POST:/api/v1/paper-trade/reset",
        actor_key=f"user:{user_id}",
        raw_key=idempotency_key,
        payload={},
        operation=_op,
    )


@router.post("/cancel/{order_id}", summary="Cancel a pending limit order")
async def cancel_order(
    order_id: str,
    symbol: str = Query(..., description="Ticker symbol (e.g. RELIANCE.NS)"),
    db: AsyncSession = Depends(get_db),
    current_user: dict | None = Depends(get_current_user),
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
):
    if not current_user:
        raise HTTPException(status_code=401, detail="Unauthorized")
    user_id = str(current_user.id)

    async def _op() -> dict:
        try:
            from app.services.broker_adapter import BrokerAdapter

            res = await BrokerAdapter.cancel_order(order_id, symbol, user_id=user_id)
            return {"success": True, "message": "Order cancelled successfully.", "result": res}
        except ValueError as exc:
            # Not found, not the caller's, or no longer PENDING: a client error, and the
            # message is our own (no internal detail).
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception:
            raise HTTPException(
                status_code=500,
                detail=ErrorResponse.create(
                    code=ErrorCode.INTERNAL_SERVER_ERROR,
                    message="Failed to cancel order.",
                ).dict(),
            ) from None

    return await run_idempotent(
        db,
        scope="POST:/api/v1/paper-trade/cancel",
        actor_key=f"user:{user_id}",
        raw_key=idempotency_key,
        payload={"order_id": order_id, "symbol": symbol},
        operation=_op,
    )
