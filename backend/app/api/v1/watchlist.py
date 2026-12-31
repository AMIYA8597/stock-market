"""FastAPI Router for User Watchlist."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import CacheKey, CacheTTL, get_or_set, invalidate_watchlist
from app.core.dependencies import get_current_user, get_db
from app.models.identity import User
from app.models.watchlist import UserWatchlist

router = APIRouter(prefix="/watchlist", tags=["watchlist"])


class WatchlistAddRequest(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=32)
    list_id: int = Field(default=0, ge=0, le=20)


class WatchlistResponse(BaseModel):
    symbols: list[str]
    list_id: int = 0


@router.get("", response_model=WatchlistResponse, summary="Get user watchlist")
async def get_watchlist(
    list_id: int = Query(default=0, ge=0, le=20),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Any:
    """Retrieve the current user's watchlist for a specific tab."""

    async def _load() -> dict[str, Any]:
        result = await db.execute(
            select(UserWatchlist.symbol)
            .where(UserWatchlist.user_id == current_user.id, UserWatchlist.list_id == list_id)
            .order_by(UserWatchlist.added_at.desc())
        )
        return {"symbols": list(result.scalars().all()), "list_id": list_id}

    data = await get_or_set(
        CacheKey.watchlist(str(current_user.id), list_id),
        _load,
        CacheTTL.WATCHLIST,
    )
    return WatchlistResponse.model_validate(data)


@router.post("", response_model=WatchlistResponse, summary="Add symbol to watchlist")
async def add_to_watchlist(
    request: WatchlistAddRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Any:
    """Add a symbol to the current user's watchlist for a specific tab."""
    symbol = request.symbol.upper()
    list_id = request.list_id

    # Validate symbol format somewhat
    if not symbol:
        raise HTTPException(status_code=400, detail="Invalid symbol")

    # Check if exists
    result = await db.execute(
        select(UserWatchlist).where(
            UserWatchlist.user_id == current_user.id,
            UserWatchlist.symbol == symbol,
            UserWatchlist.list_id == list_id,
        )
    )
    existing = result.scalar_one_or_none()

    if not existing:
        new_item = UserWatchlist(user_id=current_user.id, symbol=symbol, list_id=list_id)
        db.add(new_item)
        await db.commit()
        await invalidate_watchlist(str(current_user.id), list_id)

    # Fetch updated list
    result = await db.execute(
        select(UserWatchlist.symbol)
        .where(UserWatchlist.user_id == current_user.id, UserWatchlist.list_id == list_id)
        .order_by(UserWatchlist.added_at.desc())
    )
    symbols = result.scalars().all()
    return WatchlistResponse(symbols=list(symbols), list_id=list_id)


@router.delete(
    "/{symbol}", response_model=WatchlistResponse, summary="Remove symbol from watchlist"
)
async def remove_from_watchlist(
    symbol: str,
    list_id: int = 0,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Any:
    """Remove a symbol from the current user's watchlist tab."""
    target_symbol = symbol.upper()

    await db.execute(
        delete(UserWatchlist).where(
            UserWatchlist.user_id == current_user.id,
            UserWatchlist.symbol == target_symbol,
            UserWatchlist.list_id == list_id,
        )
    )
    await db.commit()
    await invalidate_watchlist(str(current_user.id), list_id)

    # Fetch updated list
    result = await db.execute(
        select(UserWatchlist.symbol)
        .where(UserWatchlist.user_id == current_user.id, UserWatchlist.list_id == list_id)
        .order_by(UserWatchlist.added_at.desc())
    )
    symbols = result.scalars().all()
    return WatchlistResponse(symbols=list(symbols), list_id=list_id)
