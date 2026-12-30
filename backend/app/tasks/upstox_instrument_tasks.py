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

import gzip
import json
import logging
from typing import Any

from celery import shared_task

from app.core.http_client import build_timeout, get_http_client
from app.database.connection import async_session_factory
from app.tasks.base import RetryingDLQTask, run_async_in_worker

logger = logging.getLogger(__name__)

_INSTRUMENTS_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"


async def _fetch_upstox_nse_instruments() -> list[dict]:
    client = get_http_client(timeout_seconds=60.0)
    resp = await client.get(
        _INSTRUMENTS_URL,
        timeout=build_timeout(60.0, connect_seconds=10.0, pool_seconds=5.0),
    )
    resp.raise_for_status()
    raw = gzip.decompress(resp.content)
    parsed: list[dict[str, Any]] = json.loads(raw)
    return parsed


def _is_nse_equity(item: dict) -> bool:
    exchange = (item.get("exchange") or item.get("segment") or "").upper()
    instrument_type = (item.get("instrument_type") or "").upper()
    return exchange in ("NSE_EQ", "NSE") and instrument_type in ("EQ", "")


async def _sync_upstox_instruments_async(create_missing: bool = True) -> dict:
    from app.services.instrument_seeder import upsert_instruments_from_rows

    instruments = await _fetch_upstox_nse_instruments()
    equities = [item for item in instruments if _is_nse_equity(item)]

    async with async_session_factory() as session:
        summary = await upsert_instruments_from_rows(
            session,
            exchange_code="NSE",
            items=equities,
            create_missing=create_missing,
        )
        await session.commit()

    logger.info(f"upstox_instrument_sync_complete {summary}")
    return dict(summary)


@shared_task(
    name="market_data.sync_upstox_instruments",
    base=RetryingDLQTask,
    bind=True,
    max_retries=3,
)
def sync_upstox_instruments(self: Any, create_missing: bool = True) -> dict[str, Any]:
    return dict(run_async_in_worker(_sync_upstox_instruments_async(create_missing=create_missing)))
