"""Sync Upstox's published NSE equity instrument master into InstrumentAlias rows.

Upstox publishes a free, unauthenticated instrument master file per exchange
(no Analytics Token needed for this specific file) at
https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz -
a gzipped JSON array of every tradable NSE instrument, each carrying the
instrument_key (e.g. "NSE_EQ|INE002A01018") that UpstoxSource needs to
resolve a canonical_symbol into an actual API call (see
app/services/ingestion/upstox_source.py's _resolve_instrument_key).

NOTE ON FIELD NAMES: like upstox_source.py, the exact field names below
follow Upstox's documented instrument file schema but have not been
verified against a live download - this environment's egress proxy blocks
assets.upstox.com the same way it blocks api.upstox.com. The first real run
(from Cloud Run, which has real internet access) should be checked against
actual field names and this comment removed once confirmed.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import logging

import httpx
from celery import shared_task

from app.database.connection import get_db

logger = logging.getLogger(__name__)

_INSTRUMENTS_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"


async def _fetch_upstox_nse_instruments() -> list[dict]:
    from app.core.telemetry import httpx_inject_trace_headers

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(60.0, connect=10.0, read=30.0, pool=5.0),
        event_hooks={"request": [httpx_inject_trace_headers]},
    ) as client:
        resp = await client.get(_INSTRUMENTS_URL)
        resp.raise_for_status()
        raw = gzip.decompress(resp.content)
        return json.loads(raw)


def _is_nse_equity(item: dict) -> bool:
    exchange = (item.get("exchange") or item.get("segment") or "").upper()
    instrument_type = (item.get("instrument_type") or "").upper()
    return exchange in ("NSE_EQ", "NSE") and instrument_type in ("EQ", "")


async def _sync_upstox_instruments_async(create_missing: bool = True) -> dict:
    from app.services.instrument_seeder import upsert_instruments_from_rows

    instruments = await _fetch_upstox_nse_instruments()
    equities = [item for item in instruments if _is_nse_equity(item)]

    async for session in get_db():
        summary = await upsert_instruments_from_rows(
            session,
            exchange_code="NSE",
            items=equities,
            create_missing=create_missing,
        )
        await session.commit()

    logger.info(f"upstox_instrument_sync_complete {summary}")
    return summary


@shared_task(name="market_data.sync_upstox_instruments")
def sync_upstox_instruments(create_missing: bool = True):
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
    return loop.run_until_complete(_sync_upstox_instruments_async(create_missing=create_missing))
