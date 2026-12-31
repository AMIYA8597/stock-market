"""Stock screener endpoints router (POST/GET /screener/*)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import CacheKey, CacheTTL, get_or_set
from app.core.dependencies import get_db, get_rate_limiter
from app.core.numeric import wilder_rsi
from app.schemas.errors import ErrorCode, ErrorResponse
from app.schemas.screener import (
    ScreenerPreset,
    ScreenerPresetsResponse,
    ScreenerResult,
    ScreenerRunRequest,
    ScreenerRunResponse,
)

router = APIRouter(prefix="/screener", tags=["screener"])


@router.post("/run", response_model=ScreenerRunResponse)
async def post_screener_run(
    request: ScreenerRunRequest,
    db: AsyncSession = Depends(get_db),
    _rate_limit: None = Depends(get_rate_limiter(requests=30, window=60)),
) -> ScreenerRunResponse:
    async def _load() -> dict:
        res_model = await _run_screener_uncached(request, db)
        return dict(res_model.model_dump(mode="json"))

    data = await get_or_set(
        CacheKey.screener(request.model_dump(mode="json")),
        _load,
        CacheTTL.SCREENER,
        should_cache=lambda payload: bool(payload.get("results")),
    )
    return ScreenerRunResponse.model_validate(data)


async def _run_screener_uncached(
    request: ScreenerRunRequest,
    db: AsyncSession,
) -> ScreenerRunResponse:
    try:
        # 1. Fetch active symbols matching request exchange list
        # We apply a limit here to prevent N+1 exploding with 25k records
        # In a real system, filtering is pushed down to SQL/Elasticsearch
        # Instrument only stores exchange_id (a FK) - the exchange code
        # ("NSE" etc.) lives on the related Exchange row, so it must be
        # joined in rather than read directly off Instrument.
        from collections import defaultdict
        from datetime import timedelta

        import numpy as np
        from sqlalchemy import select

        from app.core.numeric import safe_round
        from app.models.instrument import Instrument
        from app.models.market import Exchange
        from app.models.ohlcv import OHLCV
        from app.models.signal import EnsembleSignal

        stmt = (
            select(Instrument, Exchange.code)
            .join(Exchange, Instrument.exchange_id == Exchange.id)
            .where(Instrument.is_active)
        )
        if request.exchange:
            stmt = stmt.where(Exchange.code.in_([ex.upper() for ex in request.exchange]))
        stmt = stmt.limit(250)  # Fetch up to 250 liquid candidates for screening
        res = await db.execute(stmt)
        symbols = res.all()

        results = []
        if symbols:
            inst_ids = [s.id for s, _ in symbols]
            cutoff_dt = datetime.now(UTC) - timedelta(days=60)

            from sqlalchemy import func  # noqa: PLC0415

            ohlcv_stmt = (
                select(OHLCV.instrument_id, OHLCV.close, OHLCV.volume)
                .where(
                    OHLCV.instrument_id.in_(inst_ids),
                    OHLCV.interval == "1d",
                    OHLCV.timestamp >= cutoff_dt,
                )
                .order_by(OHLCV.instrument_id, OHLCV.timestamp.asc())
            )
            ohlcv_res = await db.execute(ohlcv_stmt)
            bars_by_inst: dict = defaultdict(list)
            for row in ohlcv_res.all():
                bars_by_inst[row.instrument_id].append(row)

            # Portable window query: fetch only the latest EnsembleSignal per instrument
            # instead of loading full signal history into Python.
            ranked_sig = (
                select(
                    EnsembleSignal.id,
                    func.row_number()
                    .over(
                        partition_by=EnsembleSignal.symbol_id,
                        order_by=EnsembleSignal.time.desc(),
                    )
                    .label("_rn"),
                )
                .where(EnsembleSignal.symbol_id.in_(inst_ids))
                .subquery()
            )
            sig_stmt = select(EnsembleSignal).join(
                ranked_sig,
                (EnsembleSignal.id == ranked_sig.c.id) & (ranked_sig.c._rn == 1),
            )
            sig_res = await db.execute(sig_stmt)
            latest_sig_by_inst: dict = {
                sig.symbol_id: sig for sig in sig_res.scalars().all()
            }

            for s, exchange_code in symbols:
                records = bars_by_inst.get(s.id, [])[-30:]
                if len(records) < 2:
                    continue

                closes = [float(r.close) for r in records]
                volumes = [float(r.volume) for r in records]

                latest_price = closes[-1]
                prev_price = closes[-2] if len(closes) > 1 else latest_price
                change_pct = (
                    ((latest_price - prev_price) / prev_price * 100.0) if prev_price > 0 else 0.0
                )

                # Compute RSI-14 (Wilder, matching charting RSI)
                rsi_val = wilder_rsi(closes, 14)

                # Compute momentum_21d
                momentum_21d = (closes[-1] / closes[-22] - 1.0) if len(closes) >= 22 else 0.0

                # Compute volume_ratio
                volume_ratio = (
                    volumes[-1] / np.mean(volumes[-21:])
                    if (len(volumes) >= 21 and np.mean(volumes[-21:]) > 0)
                    else 1.0
                )

                latest_sig = latest_sig_by_inst.get(s.id)
                pe_ratio = None
                mcap = None

                if latest_sig:
                    from app.core.regime import regime_label_from_index

                    sig_dir = latest_sig.direction
                    sig_conf = float(latest_sig.confidence)
                    regime_state = regime_label_from_index(latest_sig.regime_state)
                else:
                    sig_dir = "NEUTRAL"
                    sig_conf = 0.0
                    regime_state = "sideways"

                results.append(
                    {
                        "ticker": s.canonical_symbol,
                        "name": s.display_name,
                        "exchange": exchange_code,
                        "asset_type": "EQUITY",
                        "price": latest_price,
                        "change_pct": change_pct,
                        "pe_ratio": pe_ratio,
                        "rsi": rsi_val,
                        "signal_direction": sig_dir,
                        "signal_confidence": sig_conf,
                        "regime_state": regime_state,
                        "momentum_21d": momentum_21d,
                        "volume_ratio": volume_ratio,
                        "market_cap": mcap,
                    }
                )

        # Fallback: if DB has no recent OHLCV rows, screen Nifty 50 universe via MarketDataService
        if not results:
            import asyncio

            from app.services.market_data_service import MarketDataService

            fallback_sem = asyncio.Semaphore(8)

            async def _screen_symbol(sym: str):
                try:
                    async with fallback_sem:
                        history = await asyncio.wait_for(
                            MarketDataService.get_history(sym, "1d", "60d"),
                            timeout=5.0,
                        )
                    if not history or len(history) < 15:
                        return None
                    closes = [float(b.get("close", 0)) for b in history]
                    volumes = [float(b.get("volume", 0)) for b in history]
                    latest_price = closes[-1]
                    prev_price = closes[-2] if len(closes) > 1 else latest_price
                    change_pct = (
                        ((latest_price - prev_price) / prev_price * 100.0)
                        if prev_price > 0
                        else 0.0
                    )

                    rsi_val = wilder_rsi(closes, 14)

                    momentum_21d = (closes[-1] / closes[-22] - 1.0) if len(closes) >= 22 else 0.0
                    volume_ratio = (
                        (volumes[-1] / np.mean(volumes[-21:]))
                        if len(volumes) >= 21 and np.mean(volumes[-21:]) > 0
                        else 1.0
                    )
                    sig_dir = (
                        "BUY"
                        if (rsi_val > 55 and momentum_21d > 0.02)
                        else ("SELL" if (rsi_val < 45 and momentum_21d < -0.02) else "NEUTRAL")
                    )
                    sig_conf = (
                        0.0
                        if sig_dir == "NEUTRAL"
                        else min(0.9, max(0.0, abs(momentum_21d) * 2.5))
                    )
                    regime_st = (
                        "bull"
                        if momentum_21d > 0.01
                        else ("bear" if momentum_21d < -0.01 else "sideways")
                    )

                    return {
                        "ticker": sym,
                        "name": sym,
                        "exchange": "NSE",
                        "asset_type": "EQUITY",
                        "price": latest_price,
                        "change_pct": change_pct,
                        "pe_ratio": None,
                        "rsi": rsi_val,
                        "signal_direction": sig_dir,
                        "signal_confidence": sig_conf,
                        "regime_state": regime_st,
                        "momentum_21d": momentum_21d,
                        "volume_ratio": volume_ratio,
                        "market_cap": None,
                    }
                except Exception:
                    return None

            all_symbols = list(MarketDataService.NSE_NIFTY50)
            batch_results = await asyncio.gather(
                *[_screen_symbol(s) for s in all_symbols], return_exceptions=True
            )
            for r in batch_results:
                if isinstance(r, dict):
                    results.append(r)

        # Apply Filters
        filtered = []
        filters = request.filters
        for item in results:
            if filters.asset_class and item["asset_type"] != filters.asset_class.upper():
                continue

            if item["market_cap"] is not None:
                mcap_base = item["market_cap"] * 1000000.0
                if filters.market_cap_min is not None and mcap_base < float(filters.market_cap_min):
                    continue
                if filters.market_cap_max is not None and mcap_base > float(filters.market_cap_max):
                    continue
            elif filters.market_cap_min is not None or filters.market_cap_max is not None:
                # No fundamentals provider is wired in, so market_cap is
                # always None today - can't honestly evaluate a cap filter
                # without data, so exclude rather than guess (this used to
                # crash unconditionally with None * 1000000.0 regardless of
                # whether a cap filter was even requested).
                continue

            if filters.pe_ratio_max is not None:
                if item["pe_ratio"] is None or item["pe_ratio"] > float(filters.pe_ratio_max):
                    continue

            if filters.rsi_min is not None and item["rsi"] < float(filters.rsi_min):
                continue
            if filters.rsi_max is not None and item["rsi"] > float(filters.rsi_max):
                continue

            if filters.momentum_21d_min is not None and item["momentum_21d"] < float(
                filters.momentum_21d_min
            ):
                continue

            if filters.volume_ratio_min is not None and item["volume_ratio"] < float(
                filters.volume_ratio_min
            ):
                continue

            if filters.signal_direction:
                if item["signal_direction"] not in [sd.upper() for sd in filters.signal_direction]:
                    continue

            if filters.regime_compatible:
                is_bull_regime = item["regime_state"] == "bull"
                is_bear_regime = item["regime_state"] in {"bear", "crisis"}
                is_buy_signal = item["signal_direction"] in {"BUY", "STRONG_BUY"}
                is_sell_signal = item["signal_direction"] in {"SELL", "STRONG_SELL"}

                compatible = False
                if is_buy_signal and is_bull_regime:
                    compatible = True
                elif is_sell_signal and is_bear_regime:
                    compatible = True
                elif item["signal_direction"] == "NEUTRAL":
                    compatible = True

                if not compatible:
                    continue

            filtered.append(item)

        # Sorting
        sort_by = request.sort_by.lower()

        def get_sort_key(item_dict):
            if sort_by == "rsi":
                return item_dict["rsi"]
            elif sort_by == "momentum_21d":
                return item_dict["momentum_21d"]
            elif sort_by == "volume_ratio":
                return item_dict["volume_ratio"]
            elif sort_by == "pe_ratio":
                return item_dict["pe_ratio"] if item_dict["pe_ratio"] is not None else 999.0
            else:
                return item_dict["signal_confidence"]

        reverse = True
        if sort_by == "pe_ratio":
            reverse = False

        filtered.sort(key=get_sort_key, reverse=reverse)

        final_results = []
        for item in filtered[: request.limit]:
            final_results.append(
                ScreenerResult(
                    ticker=item["ticker"],
                    name=item["name"],
                    exchange=item["exchange"],
                    asset_type=item["asset_type"],
                    price=Decimal(str(safe_round(item["price"], 8))),
                    change_pct=Decimal(str(safe_round(item["change_pct"], 4))),
                    pe_ratio=Decimal(str(safe_round(item["pe_ratio"], 4)))
                    if item["pe_ratio"] is not None
                    else None,
                    rsi=Decimal(str(safe_round(item["rsi"], 4)))
                    if item["rsi"] is not None
                    else None,
                    signal_direction=item["signal_direction"],
                    signal_confidence=Decimal(str(safe_round(item["signal_confidence"], 4))),
                    regime_state=item["regime_state"],
                    momentum_21d=Decimal(str(safe_round(item["momentum_21d"], 4))),
                    volume_ratio=Decimal(str(safe_round(item["volume_ratio"], 4))),
                )
            )

        return ScreenerRunResponse(
            results=final_results,
            total_matched=len(filtered),
            filters_applied=request.model_dump(),
            generated_at=datetime.now(UTC),
        )
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=ErrorResponse.create(
                code=ErrorCode.INTERNAL_SERVER_ERROR,
                message=f"Screener run failed: {str(exc)}",
            ).dict(),
        ) from exc


@router.get("/presets", response_model=ScreenerPresetsResponse)
async def get_screener_presets() -> ScreenerPresetsResponse:
    now = datetime.now(UTC)
    presets = [
        ScreenerPreset(
            name="value_stocks",
            description="Low PE and stable trend",
            filters_json={"pe_ratio_max": 20, "rsi_min": 35},
            created_at=now,
        ),
        ScreenerPreset(
            name="momentum",
            description="Strong 21d momentum with volume support",
            filters_json={"momentum_21d_min": 0.05, "volume_ratio_min": 1.3},
            created_at=now,
        ),
        ScreenerPreset(
            name="regime_aligned_buys",
            description="BUY signals aligned with bull regime",
            filters_json={"signal_direction": ["BUY", "STRONG_BUY"], "regime_compatible": True},
            created_at=now,
        ),
    ]
    return ScreenerPresetsResponse(presets=presets)
