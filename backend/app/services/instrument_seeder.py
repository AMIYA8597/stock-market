"""Instrument seeder — populates Instrument + InstrumentAlias tables.

Downloads the Upstox NSE/BSE instrument master CSV (publicly accessible,
no auth required) and upserts every EQ/INDEX row into the canonical DB.
Run once on startup if the tables are empty; subsequent runs are idempotent
(ON CONFLICT DO NOTHING for both instruments and aliases).

CSV source: https://assets.upstox.com/market-quote/instruments/exchange/NSE.csv.gz
Columns: instrument_key, exchange_token, tradingsymbol, name, last_price,
         expiry, strike, tick_size, lot_size, instrument_type, option_type, exchange
"""

from __future__ import annotations

import asyncio
import csv
import gzip
import io
import logging
import uuid
from datetime import UTC, datetime

import aiohttp

logger = logging.getLogger(__name__)

# Upstox public instrument master CSVs — no auth required
_UPSTOX_INSTRUMENT_CSV_URLS = {
    "NSE": "https://assets.upstox.com/market-quote/instruments/exchange/NSE.csv.gz",
    "BSE": "https://assets.upstox.com/market-quote/instruments/exchange/BSE.csv.gz",
}

# Exchange metadata
_EXCHANGE_META = {
    "NSE": {"name": "National Stock Exchange of India", "country": "IN", "timezone": "Asia/Kolkata"},
    "BSE": {"name": "Bombay Stock Exchange", "country": "IN", "timezone": "Asia/Kolkata"},
}

# Only seed these instrument types (skip futures, options, etc.)
_WANTED_TYPES = {"EQ", "INDEX", "SM", "MF"}

_seed_lock = asyncio.Lock()
_seeded: set[str] = set()  # tracks which exchanges have been seeded this session


async def _download_csv(url: str) -> list[dict]:
    """Download and parse a gzipped CSV from Upstox using csv.reader."""
    timeout = aiohttp.ClientTimeout(total=60, connect=10, sock_read=30)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(url) as resp:
            if resp.status != 200:
                raise RuntimeError(f"Failed to download {url}: HTTP {resp.status}")
            raw = await resp.read()

    # Decompress gzip and parse with csv.reader to handle quoted fields with commas.
    with gzip.open(io.BytesIO(raw), "rt", encoding="utf-8", errors="replace", newline="") as f:
        reader = csv.reader(f)
        try:
            header = [h.strip() for h in next(reader)]
        except StopIteration:
            return []
        rows: list[dict] = []
        for parts in reader:
            if len(parts) < len(header):
                continue
            rows.append({key: parts[i].strip() for i, key in enumerate(header)})
    return rows


async def seed_instruments_from_upstox(exchange_code: str = "NSE", force: bool = False) -> dict:
    """Download Upstox instrument master and seed Instrument + InstrumentAlias tables.

    Acquires a cluster-wide Redis lease covering both CSV download and DB upsert
    so simultaneously booting replicas never race.
    """
    from app.core.distributed_lock import distributed_lock

    async with distributed_lock(f"nq:lock:seed:{exchange_code}", ttl_seconds=300) as acquired:
        if not acquired:
            logger.info(
                "Instrument seeding for %s already in progress on another replica; skipping.",
                exchange_code,
            )
            return {"status": "locked_by_other_replica", "exchange": exchange_code}
        return await _seed_instruments_from_upstox_locked(exchange_code, force=force)


async def _seed_instruments_from_upstox_locked(exchange_code: str = "NSE", force: bool = False) -> dict:
    async with _seed_lock:
        if exchange_code in _seeded and not force:
            return {"status": "already_seeded", "exchange": exchange_code}

        url = _UPSTOX_INSTRUMENT_CSV_URLS.get(exchange_code)
        if not url:
            raise ValueError(f"Unknown exchange: {exchange_code}")

        logger.info(f"Downloading Upstox instrument master for {exchange_code}…")
        try:
            rows = await _download_csv(url)
        except Exception as e:
            logger.warning(f"Failed to download instrument master for {exchange_code}: {e}")
            return {"status": "download_failed", "error": str(e)}

        logger.info(f"Downloaded {len(rows)} rows for {exchange_code}, seeding DB…")

        from sqlalchemy import select

        from app.database.connection import async_session_factory
        from app.models.market import Exchange, Instrument, InstrumentAlias

        inserted_instruments = 0
        inserted_aliases = 0
        skipped = 0

        async with async_session_factory() as db:
            # Ensure Exchange row exists
            exch_res = await db.execute(select(Exchange).where(Exchange.code == exchange_code))
            exchange = exch_res.scalars().first()
            if not exchange:
                meta = _EXCHANGE_META.get(exchange_code, {"name": exchange_code, "country": "IN", "timezone": "Asia/Kolkata"})
                exchange = Exchange(
                    id=uuid.uuid4(),
                    code=exchange_code,
                    name=meta["name"],
                    country=meta["country"],
                    timezone=meta["timezone"],
                    is_active=True,
                )
                db.add(exchange)
                await db.flush()
                logger.info(f"Created Exchange row: {exchange_code}")

            exchange_id = exchange.id
            now = datetime.now(UTC)
            batch_size = 500

            # Deduplicate and filter rows before batched upserts (no N+1 queries).
            inst_by_symbol: dict[str, dict] = {}
            alias_rows: list[dict] = []
            seen_keys: set[str] = set()

            for row in rows:
                instrument_type = row.get("instrument_type", "").upper()
                if instrument_type not in _WANTED_TYPES:
                    skipped += 1
                    continue

                trading_symbol = row.get("tradingsymbol", "").strip()
                instrument_key = row.get("instrument_key", "").strip()
                name = row.get("name", "").strip() or trading_symbol

                if not trading_symbol or not instrument_key:
                    skipped += 1
                    continue

                canonical = trading_symbol.upper()
                asset_class = "INDEX" if instrument_type == "INDEX" else "EQUITY"

                if canonical not in inst_by_symbol:
                    inst_by_symbol[canonical] = {
                        "id": uuid.uuid4(),
                        "canonical_symbol": canonical,
                        "display_name": name,
                        "exchange_id": exchange_id,
                        "market_segment": instrument_type,
                        "asset_class": asset_class,
                        "currency": "INR",
                        "isin": None,
                        "is_active": True,
                        "is_tradable": instrument_type == "EQ",
                        "source_metadata": {"upstox_key": instrument_key},
                        "created_at": now,
                        "updated_at": now,
                    }

                if instrument_key not in seen_keys:
                    seen_keys.add(instrument_key)
                    alias_rows.append(
                        {
                            "canonical_symbol": canonical,
                            "provider": "upstox",
                            "alias_type": "instrument_key",
                            "provider_symbol": instrument_key,
                            "is_primary": True,
                            "created_at": now,
                        }
                    )

            dialect_name = db.bind.dialect.name if db.bind is not None else "postgresql"
            inst_values = list(inst_by_symbol.values())

            if dialect_name == "postgresql":
                from sqlalchemy.dialects.postgresql import insert as pg_insert

                for i in range(0, len(inst_values), batch_size):
                    chunk = inst_values[i : i + batch_size]
                    stmt = pg_insert(Instrument).values(chunk)
                    stmt = stmt.on_conflict_do_update(
                        constraint="uq_exchange_symbol",
                        set_={
                            "display_name": stmt.excluded.display_name,
                            "market_segment": stmt.excluded.market_segment,
                            "asset_class": stmt.excluded.asset_class,
                            "is_active": True,
                            "is_tradable": stmt.excluded.is_tradable,
                            "source_metadata": stmt.excluded.source_metadata,
                            "updated_at": now,
                        },
                    )
                    await db.execute(stmt)
                inserted_instruments = len(inst_values)

                # Resolve canonical_symbol -> Instrument.id in one query.
                id_res = await db.execute(
                    select(Instrument.canonical_symbol, Instrument.id).where(
                        Instrument.exchange_id == exchange_id
                    )
                )
                symbol_to_id = {sym: inst_id for sym, inst_id in id_res.all()}

                alias_values = []
                for a in alias_rows:
                    inst_id = symbol_to_id.get(a["canonical_symbol"])
                    if inst_id is None:
                        continue
                    alias_values.append(
                        {
                            "id": uuid.uuid4(),
                            "instrument_id": inst_id,
                            "provider": a["provider"],
                            "alias_type": a["alias_type"],
                            "provider_symbol": a["provider_symbol"],
                            "is_primary": a["is_primary"],
                            "created_at": a["created_at"],
                        }
                    )

                for i in range(0, len(alias_values), batch_size):
                    chunk = alias_values[i : i + batch_size]
                    stmt = pg_insert(InstrumentAlias).values(chunk)
                    stmt = stmt.on_conflict_do_update(
                        constraint="uq_provider_symbol",
                        set_={
                            "instrument_id": stmt.excluded.instrument_id,
                            "alias_type": stmt.excluded.alias_type,
                            "is_primary": stmt.excluded.is_primary,
                        },
                    )
                    await db.execute(stmt)
                inserted_aliases = len(alias_values)
            else:
                # Dialect-neutral fallback (e.g. SQLite unit tests) without N+1 queries.
                existing_inst_res = await db.execute(
                    select(Instrument).where(Instrument.exchange_id == exchange_id)
                )
                symbol_to_inst = {
                    inst.canonical_symbol: inst for inst in existing_inst_res.scalars().all()
                }
                for item in inst_values:
                    canonical = item["canonical_symbol"]
                    if canonical not in symbol_to_inst:
                        obj = Instrument(**item)
                        db.add(obj)
                        symbol_to_inst[canonical] = obj
                        inserted_instruments += 1
                await db.flush()

                existing_alias_res = await db.execute(
                    select(InstrumentAlias.provider_symbol).where(
                        InstrumentAlias.provider == "upstox"
                    )
                )
                existing_keys = set(existing_alias_res.scalars().all())
                new_aliases = []
                for a in alias_rows:
                    if a["provider_symbol"] in existing_keys:
                        continue
                    inst_obj = symbol_to_inst.get(a["canonical_symbol"])
                    if inst_obj is None:
                        continue
                    new_aliases.append(
                        InstrumentAlias(
                            id=uuid.uuid4(),
                            instrument_id=inst_obj.id,
                            provider=a["provider"],
                            alias_type=a["alias_type"],
                            provider_symbol=a["provider_symbol"],
                            is_primary=a["is_primary"],
                            created_at=a["created_at"],
                        )
                    )
                    inserted_aliases += 1
                if new_aliases:
                    db.add_all(new_aliases)

            await db.commit()

        _seeded.add(exchange_code)
        logger.info(
            f"Instrument seeding complete for {exchange_code}: "
            f"{inserted_instruments} instruments, {inserted_aliases} aliases, {skipped} skipped"
        )
        return {
            "status": "ok",  # honesty: allow
            "exchange": exchange_code,
            "inserted_instruments": inserted_instruments,
            "inserted_aliases": inserted_aliases,
            "skipped": skipped,
        }


async def seed_all_exchanges(force: bool = False) -> dict:
    """Seed NSE + BSE instrument masters concurrently."""
    nse, bse = await asyncio.gather(
        seed_instruments_from_upstox("NSE", force=force),
        seed_instruments_from_upstox("BSE", force=force),
        return_exceptions=True,
    )
    return {"NSE": nse if not isinstance(nse, Exception) else str(nse),
            "BSE": bse if not isinstance(bse, Exception) else str(bse)}


async def upsert_instruments_from_rows(
    session,
    *,
    exchange_code: str = "NSE",
    items: list[dict],
    create_missing: bool = True,
) -> dict:
    """Canonical batched upsert for Upstox instrument/alias rows (shared by Celery & seeder)."""
    from sqlalchemy import select

    from app.models.market import Exchange, Instrument, InstrumentAlias

    result = await session.execute(select(Exchange).where(Exchange.code == exchange_code))
    exchange = result.scalar_one_or_none()
    if not exchange:
        meta = _EXCHANGE_META.get(
            exchange_code, {"name": exchange_code, "country": "IN", "timezone": "Asia/Kolkata"}
        )
        exchange = Exchange(
            code=exchange_code,
            name=meta["name"],
            country=meta["country"],
            timezone=meta["timezone"],
            is_active=True,
        )
        session.add(exchange)
        await session.flush()

    symbols = {
        (item.get("trading_symbol") or item.get("tradingsymbol") or "").strip()
        for item in items
        if (item.get("trading_symbol") or item.get("tradingsymbol") or "").strip()
    }
    keys = {
        (item.get("instrument_key") or "").strip()
        for item in items
        if (item.get("instrument_key") or "").strip()
    }

    existing_instruments: dict[str, Instrument] = {}
    if symbols:
        inst_rows = await session.execute(
            select(Instrument).where(Instrument.canonical_symbol.in_(symbols))
        )
        existing_instruments = {inst.canonical_symbol: inst for inst in inst_rows.scalars().all()}

    existing_alias_keys: set[str] = set()
    if keys:
        alias_rows = await session.execute(
            select(InstrumentAlias.provider_symbol).where(
                InstrumentAlias.provider == "upstox",
                InstrumentAlias.provider_symbol.in_(keys),
            )
        )
        existing_alias_keys = set(alias_rows.scalars().all())

    matched = 0
    already_aliased = 0
    created_instruments = 0
    skipped_no_instrument = 0

    for item in items:
        trading_symbol = (item.get("trading_symbol") or item.get("tradingsymbol") or "").strip()
        instrument_key = (item.get("instrument_key") or "").strip()
        if not trading_symbol or not instrument_key:
            continue

        instrument = existing_instruments.get(trading_symbol)
        if not instrument:
            if not create_missing:
                skipped_no_instrument += 1
                continue
            instrument = Instrument(
                canonical_symbol=trading_symbol,
                display_name=item.get("name") or trading_symbol,
                exchange_id=exchange.id,
                market_segment="EQ",
                asset_class="equity",
                isin=item.get("isin"),
                is_active=True,
            )
            session.add(instrument)
            await session.flush()
            existing_instruments[trading_symbol] = instrument
            created_instruments += 1

        if instrument_key in existing_alias_keys:
            already_aliased += 1
            continue

        session.add(
            InstrumentAlias(
                instrument_id=instrument.id,
                provider="upstox",
                alias_type="instrument_key",
                provider_symbol=instrument_key,
                is_primary=True,
            )
        )
        existing_alias_keys.add(instrument_key)
        matched += 1

    return {
        "total_upstox_equities": len(items),
        "new_aliases_created": matched,
        "already_aliased": already_aliased,
        "new_instruments_created": created_instruments,
        "skipped_no_instrument": skipped_no_instrument,
    }


async def ensure_seeded() -> None:
    """Run once at startup: seed if the instruments table is nearly empty."""
    try:
        from sqlalchemy import func, select

        from app.database.connection import async_session_factory
        from app.models.market import Instrument

        async with async_session_factory() as db:
            count = (await db.execute(select(func.count()).select_from(Instrument))).scalar_one()

        if count < 100:
            logger.info(f"Instruments table has only {count} rows — triggering full seed…")
            await seed_all_exchanges()
        else:
            logger.info(f"Instruments table has {count} rows — skipping seed.")
    except Exception as e:
        logger.warning(f"ensure_seeded failed (non-fatal): {e}")
