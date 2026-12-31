# backend/app/services/market_data_service.py
"""Market Data Service — Single point of contact for all yfinance data."""

from __future__ import annotations

import asyncio
import json
import math
from datetime import UTC, datetime, timedelta

import yfinance as yf

from app.core.background import spawn
from app.core.logging import get_logger
from app.services.stock_universe import (
    ALL_STOCKS as _ALL_STOCKS,
)
from app.services.stock_universe import (
    INDICES as _INDICES,
)
from app.services.stock_universe import (
    NIFTY_50 as _NIFTY_50,
)
from app.services.stock_universe import (
    NIFTY_NEXT50 as _NIFTY_NEXT50,
)
from app.services.stock_universe import (
    TOP100 as _TOP100,
)

logger = get_logger(__name__)


class HistoryList(list):
    """Subclass of list that carries data source metadata."""

    def __init__(self, items, source: str = "yfinance"):
        super().__init__(items)
        self.source = source


def safe_float(val, fallback=0.0) -> float:
    try:
        import pandas as pd

        if isinstance(val, pd.Series):
            val = val.iloc[0] if len(val) > 0 else fallback
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return fallback
        return f
    except Exception:
        return fallback


import time


class TokenBucket:
    def __init__(self, rate: float, capacity: float):
        self.rate = rate
        self.capacity = capacity
        self.tokens = capacity
        self.last_update = time.monotonic()

    async def consume(self, tokens: float = 1.0):
        while True:
            now = time.monotonic()
            elapsed = now - self.last_update
            self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
            self.last_update = now
            if self.tokens >= tokens:
                self.tokens -= tokens
                return
            await asyncio.sleep(0.01)


from collections import OrderedDict


class _BoundedLRUDict(OrderedDict):
    """Size-bounded dict with LRU eviction so in-process caches never OOM pods."""

    def __init__(self, max_size: int):
        super().__init__()
        self._max_size = max_size

    def __getitem__(self, key):
        val = super().__getitem__(key)
        self.move_to_end(key)
        return val

    def __setitem__(self, key, value):
        if key in self:
            self.move_to_end(key)
        super().__setitem__(key, value)
        while len(self) > self._max_size:
            self.popitem(last=False)


class MarketDataService:
    # Class-level session and caches for sockets, rate-limiting, and performance optimization
    _session = None
    _semaphore = asyncio.Semaphore(
        20
    )  # limit concurrency to avoid descriptor exhaustion under select()

    _yfinance_bucket = TokenBucket(rate=5.0, capacity=5.0)
    _nse_bucket = TokenBucket(rate=5.0, capacity=10.0)

    _in_memory_ticker_history_df_cache: dict = _BoundedLRUDict(256)
    _quote_cache: dict[str, tuple[float, dict]] = _BoundedLRUDict(2000)
    _history_cache: dict[str, tuple[float, list[dict]]] = _BoundedLRUDict(500)

    @classmethod
    async def _throttle_yfinance(cls, symbol: str) -> None:
        await cls._yfinance_bucket.consume(1.0)

    @classmethod
    async def _throttle_nse(cls) -> None:
        await cls._nse_bucket.consume(1.0)

    # Stock universe from centralized module (1000+ symbols)
    NSE_NIFTY50 = _NIFTY_50
    NSE_NIFTY_NEXT50 = _NIFTY_NEXT50
    NSE_TOP100 = _TOP100
    NSE_ALL_STOCKS = _ALL_STOCKS
    NSE_INDICES = _INDICES

    @classmethod
    def get_session(cls):
        if cls._session is None:
            import requests
            from requests.adapters import HTTPAdapter

            cls._session = requests.Session()
            cls._session.headers.update(
                {
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                }
            )
            class _TimeoutHTTPAdapter(HTTPAdapter):
                def __init__(self, timeout: tuple[float, float] = (5.0, 10.0), **kwargs):
                    self._default_timeout = timeout
                    super().__init__(**kwargs)

                def send(self, request, **kwargs):
                    kwargs.setdefault("timeout", self._default_timeout)
                    return super().send(request, **kwargs)

            adapter = _TimeoutHTTPAdapter(
                timeout=(5.0, 10.0), pool_connections=50, pool_maxsize=50
            )
            cls._session.mount("https://", adapter)
            cls._session.mount("http://", adapter)
        return cls._session

    _health_cache: dict | None = None
    _health_cache_at: float = 0.0

    @classmethod
    async def health(cls) -> dict:
        """Lightweight, cached check that the upstream market data provider is reachable."""
        now = datetime.now(UTC).timestamp()
        if cls._health_cache is not None and (now - cls._health_cache_at) < 60:
            return cls._health_cache

        ok = False
        try:
            from app.core.config import get_settings
            from app.core.test_state import is_test_mode

            if not is_test_mode():
                settings = get_settings()
                if getattr(settings, "UPSTOX_ENABLED", False) and getattr(
                    settings, "UPSTOX_ANALYTICS_TOKEN", None
                ):
                    q = await asyncio.wait_for(cls._upstox_quote("RELIANCE"), timeout=5.0)
                    if q and q.get("price", 0) > 0:
                        ok = True
        except Exception:
            ok = False

        if not ok:

            def _probe() -> bool:
                try:
                    session = cls.get_session()
                    df = yf.download(
                        "^NSEI",
                        period="1d",
                        interval="1d",
                        progress=False,
                        threads=False,
                        session=session,
                        timeout=5.0,
                    )
                    return not df.empty
                except Exception:
                    return False

            try:
                ok = await asyncio.wait_for(asyncio.to_thread(_probe), timeout=5.0)
            except Exception:
                ok = False

        result = {
            "status": "ok" if ok else "unhealthy",  # honesty: allow (conditional on a real probe above)
        }
        cls._health_cache = result
        cls._health_cache_at = now
        return result

    @staticmethod
    def _normalize_symbol(symbol: str) -> str:
        """Normalize a user-supplied symbol to its canonical (bare, no
        provider suffix) form used as Instrument.canonical_symbol in the
        canonical DB — e.g. "reliance" -> "RELIANCE", not "RELIANCE.NS".

        Also maps well-known index aliases (NIFTY50, BANKNIFTY, SENSEX) to
        their canonical index tickers.
        """
        s = symbol.upper().strip()

        # Map indices to their correct yfinance tickers
        mappings = {
            "NIFTY50": "^NSEI",
            "NIFTY 50": "^NSEI",
            "NIFTY_50": "^NSEI",
            "BANKNIFTY": "^NSEBANK",
            "BANK NIFTY": "^NSEBANK",
            "BANK_NIFTY": "^NSEBANK",
            "NSEBANK": "^NSEBANK",
            "SENSEX": "^BSESN",
        }
        if s in mappings:
            return mappings[s]

        # Bypass common US stock tickers to prevent appending
        us_tickers = {
            "AAPL",
            "MSFT",
            "GOOG",
            "GOOGL",
            "TSLA",
            "AMZN",
            "NVDA",
            "META",
            "NFLX",
            "AMD",
            "INTC",
            "QCOM",
            "AVGO",
            "CSCO",
            "PEP",
            "KO",
            "DIS",
        }
        if s in us_tickers:
            return s

        return s

    @staticmethod
    async def get_batch_quotes(symbols: list[str]) -> dict[str, dict]:
        """Fetch quotes for multiple symbols concurrently (using Upstox batch API when enabled)."""
        try:
            from app.core.config import get_settings
            from app.core.test_state import is_test_mode

            if not is_test_mode() and len(symbols) > 1:
                settings = get_settings()
                from app.services.upstox_service import UpstoxService

                token = UpstoxService.ACCESS_TOKEN or getattr(
                    settings, "UPSTOX_ANALYTICS_TOKEN", None
                )
                if getattr(settings, "UPSTOX_ENABLED", False) and token:
                    now_mono = time.monotonic()
                    uncached = [
                        s
                        for s in symbols
                        if MarketDataService._normalize_symbol(s)
                        not in MarketDataService._quote_cache
                        or (
                            now_mono
                            - MarketDataService._quote_cache[
                                MarketDataService._normalize_symbol(s)
                            ][0]
                        )
                        >= 10.0
                    ]
                    if uncached:
                        from app.services.ingestion.upstox_source import UpstoxSource

                        source = UpstoxSource(token=token)
                        upstox_quotes = await source.get_batch_quotes(uncached)
                        for sym, quote in upstox_quotes.items():
                            norm_sym = MarketDataService._normalize_symbol(sym)
                            q_dict = {
                                "symbol": norm_sym,
                                "price": quote.price,
                                "open": quote.price,
                                "high": quote.price,
                                "low": quote.price,
                                "volume": int(quote.volume or 0),
                                "previous_close": quote.price - quote.change
                                if quote.change
                                else quote.price,
                                "change": round(quote.change, 2),
                                "change_pct": round(quote.change_pct, 2),
                                "market_cap": 0.0,
                                "week_52_high": quote.price,
                                "week_52_low": quote.price,
                                "source": "upstox",
                                "timestamp": quote.timestamp.isoformat()
                                if quote.timestamp
                                else datetime.now(UTC).isoformat(),
                            }
                            MarketDataService._quote_cache[norm_sym] = (now_mono, q_dict)
        except Exception as e:
            logger.debug(f"Batch Upstox pre-warm failed: {e}")

        if len(symbols) > 1:
            from app.core.test_state import is_test_mode as _is_test_mode

            if not _is_test_mode():
                await MarketDataService._yfinance_batch_prewarm(symbols)

        tasks = [MarketDataService.get_quote(sym) for sym in symbols]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        batch_res = {}
        for sym, res in zip(symbols, results, strict=False):
            if isinstance(res, Exception):
                batch_res[sym] = None
            else:
                batch_res[sym] = res

        from app.core.test_state import is_test_mode

        if not is_test_mode():
            valid_quotes = {k: v for k, v in batch_res.items() if v and isinstance(v, dict)}
            if valid_quotes:
                try:
                    spawn(MarketDataService.persist_quote_snapshots_batch(valid_quotes))
                except Exception:
                    pass

        return batch_res

    @classmethod
    async def persist_quote_snapshots_batch(cls, quotes: dict[str, dict]) -> None:
        """Persist canonical QuoteSnapshot records to the database asynchronously."""
        from datetime import UTC, datetime

        from sqlalchemy import select

        from app.database.connection import async_session_factory
        from app.models.market import Instrument, QuoteSnapshot
        from app.websocket.price_ticker import is_market_hours

        if not quotes:
            return

        try:
            clean_syms = [cls._normalize_symbol(s) for s in quotes.keys()]
            async with async_session_factory() as session:
                stmt = select(Instrument).where(Instrument.canonical_symbol.in_(clean_syms))
                res = await session.execute(stmt)
                instruments = {inst.canonical_symbol: inst.id for inst in res.scalars().all()}

                now = datetime.now(UTC)
                snapshots_to_add = []
                for s, q in quotes.items():
                    if not q or not isinstance(q, dict) or q.get("price") is None:
                        continue
                    norm_s = cls._normalize_symbol(s)
                    inst_id = instruments.get(norm_s)
                    if not inst_id:
                        continue

                    ts_raw = q.get("timestamp")
                    prov_ts = None
                    if ts_raw:
                        try:
                            prov_ts = datetime.fromisoformat(str(ts_raw))
                        except Exception:
                            prov_ts = now

                    price_val = float(q["price"])
                    prev_close = float(q.get("previous_close", price_val))
                    age_seconds = (now - (prov_ts or now)).total_seconds()
                    freshness = "verified_live" if age_seconds < 120 else "delayed"

                    snapshot = QuoteSnapshot(
                        instrument_id=inst_id,
                        observed_at=now,
                        price=price_val,
                        previous_close=prev_close,
                        change=float(q.get("change", 0.0)),
                        change_pct=float(q.get("change_pct", 0.0)),
                        volume=int(q.get("volume", 0)),
                        bid=float(q.get("bid", price_val)),
                        ask=float(q.get("ask", price_val)),
                        market_state="open" if is_market_hours() else "closed",
                        provider=str(q.get("source", "unknown")),
                        provider_timestamp=prov_ts,
                        freshness_status=freshness,
                    )
                    snapshots_to_add.append(snapshot)

                if snapshots_to_add:
                    session.add_all(snapshots_to_add)
                    await session.commit()
        except Exception as e:
            logger.debug(f"Failed to persist quote snapshots: {e}")

    @classmethod
    async def _yfinance_quote(cls, symbol: str) -> dict:
        """Fetch a live quote directly from yfinance (breaker-protected)."""
        from app.core.circuit_breaker import CircuitOpenError, get_circuit_breaker

        breaker = get_circuit_breaker("provider:yfinance")
        breaker.ensure_allowed()  # raises CircuitOpenError fast if yfinance is down

        sym = cls._normalize_symbol(symbol)
        yf_sym = sym if sym.startswith("^") or "." in sym else f"{sym}.NS"

        await cls._throttle_yfinance(yf_sym)

        def _fetch():
            session = cls.get_session()
            ticker = yf.Ticker(yf_sym, session=session)
            info = ticker.info or {}
            price = safe_float(
                info.get("currentPrice")
                or info.get("regularMarketPrice")
                or info.get("previousClose"),
                0.0,
            )
            prev_close = safe_float(
                info.get("previousClose") or info.get("regularMarketPreviousClose"), price
            )
            change = price - prev_close if prev_close else 0.0
            change_pct = (change / prev_close * 100) if prev_close else 0.0
            return {
                "symbol": sym,
                "price": price,
                "open": safe_float(info.get("open") or info.get("regularMarketOpen"), price),
                "high": safe_float(info.get("dayHigh") or info.get("regularMarketDayHigh"), price),
                "low": safe_float(info.get("dayLow") or info.get("regularMarketDayLow"), price),
                "volume": int(safe_float(info.get("volume") or info.get("regularMarketVolume"), 0)),
                "previous_close": prev_close,
                "change": round(change, 2),
                "change_pct": round(change_pct, 2),
                "market_cap": safe_float(info.get("marketCap"), 0.0),
                "week_52_high": safe_float(info.get("fiftyTwoWeekHigh"), price),
                "week_52_low": safe_float(info.get("fiftyTwoWeekLow"), price),
                "source": "yfinance",
                "timestamp": datetime.now(UTC).isoformat(),
            }

        try:
            async with cls._semaphore:
                result = await asyncio.wait_for(asyncio.to_thread(_fetch), timeout=10.0)
            if result.get("price", 0) > 0:
                breaker.record_success()
            else:
                breaker.release_probe()
            return result
        except CircuitOpenError:
            raise
        except Exception as exc:
            breaker.record_failure(exc)
            raise

    @classmethod
    async def _yfinance_batch_prewarm(cls, symbols: list[str]) -> int:
        """Fill the quote cache for many symbols with ONE yfinance request.

        Per-symbol yfinance lookups are throttled to ~5/s, so a 50-symbol
        watchlist took ~40s - longer than the frontend's 15s request timeout,
        which left every price blank. One batched daily download is a single
        HTTP round trip. Symbols it can't price simply stay uncached and fall
        through to the normal per-symbol path. Returns how many were cached.
        """
        now_mono = time.monotonic()
        wanted: dict[str, str] = {}
        for s in symbols:
            sym = cls._normalize_symbol(s)
            cached = cls._quote_cache.get(sym)
            if cached is not None and (now_mono - cached[0]) < 10.0:
                continue
            wanted[sym if sym.startswith("^") or "." in sym else f"{sym}.NS"] = sym
        if len(wanted) < 2:
            return 0

        def _download():
            return yf.download(
                tickers=list(wanted),
                period="5d",
                interval="1d",
                group_by="ticker",
                auto_adjust=False,
                threads=True,
                progress=False,
                timeout=15.0,
            )

        from app.core.circuit_breaker import CircuitOpenError, get_circuit_breaker

        yf_breaker = get_circuit_breaker("provider:yfinance")
        try:
            yf_breaker.ensure_allowed()
            data = await asyncio.wait_for(asyncio.to_thread(_download), timeout=20.0)
            yf_breaker.record_success()
        except CircuitOpenError:
            return 0
        except Exception as exc:
            yf_breaker.record_failure(exc)
            logger.debug(f"yfinance batch prewarm failed: {exc}")
            return 0
        if data is None or getattr(data, "empty", True):
            return 0

        cached_count = 0
        stamp = datetime.now(UTC).isoformat()
        for yf_sym, sym in wanted.items():
            try:
                frame = data[yf_sym] if yf_sym in data.columns.get_level_values(0) else None
                if frame is None:
                    continue
                frame = frame.dropna(subset=["Close"])
                if frame.empty:
                    continue
                last = frame.iloc[-1]
                price = safe_float(last["Close"], 0.0)
                if price <= 0:
                    continue
                prev_close = safe_float(frame.iloc[-2]["Close"], price) if len(frame) > 1 else price
                change = price - prev_close
                change_pct = (change / prev_close * 100) if prev_close else 0.0
                cls._quote_cache[sym] = (
                    now_mono,
                    {
                        "symbol": sym,
                        "price": price,
                        "open": safe_float(last.get("Open"), price),
                        "high": safe_float(last.get("High"), price),
                        "low": safe_float(last.get("Low"), price),
                        "volume": int(safe_float(last.get("Volume"), 0)),
                        "previous_close": prev_close,
                        "change": round(change, 2),
                        "change_pct": round(change_pct, 2),
                        "market_cap": 0.0,
                        "week_52_high": price,
                        "week_52_low": price,
                        "source": "yfinance",
                        "timestamp": stamp,
                    },
                )
                cached_count += 1
            except Exception as exc:
                logger.debug(f"yfinance batch prewarm parse failed for {yf_sym}: {exc}")
        return cached_count

    # Daily OHLCV for the prediction pipeline, filled by one batched download.
    # sym -> (monotonic time, DataFrame[time, open, high, low, close, volume])
    _daily_history_frames: dict = _BoundedLRUDict(256)
    _DAILY_HISTORY_TTL = 900.0

    @classmethod
    def prewarmed_daily_history(cls, symbol: str):
        """Return a fresh prewarmed daily OHLCV DataFrame for *symbol*, or None."""
        entry = cls._daily_history_frames.get(cls._normalize_symbol(symbol))
        if entry is None or (time.monotonic() - entry[0]) > cls._DAILY_HISTORY_TTL:
            return None
        return entry[1].copy()

    @classmethod
    async def prewarm_daily_history(cls, symbols: list[str], period: str = "2y") -> int:
        """Fetch daily OHLCV for many symbols in ONE yfinance request.

        The signals pipeline needs ~2y of daily bars per symbol; fetching them
        one by one (DB -> Upstox -> Stooq -> throttled yfinance) is what made a
        50-symbol /signals/bulk take 21-25 s in production. Symbols the batch
        can't fill fall through to the normal per-symbol path. Returns how
        many symbols were cached.
        """
        import pandas as pd

        from app.core.test_state import is_test_mode

        if is_test_mode():
            return 0

        now_mono = time.monotonic()
        wanted: dict[str, str] = {}
        for s in symbols:
            sym = cls._normalize_symbol(s)
            entry = cls._daily_history_frames.get(sym)
            if entry is not None and (now_mono - entry[0]) <= cls._DAILY_HISTORY_TTL:
                continue
            wanted[sym if sym.startswith("^") or "." in sym else f"{sym}.NS"] = sym
        if not wanted:
            return 0

        def _download():
            return yf.download(
                tickers=list(wanted),
                period=period,
                interval="1d",
                group_by="ticker",
                auto_adjust=False,
                threads=True,
                progress=False,
                timeout=15.0,
            )

        from app.core.circuit_breaker import CircuitOpenError, get_circuit_breaker

        yf_breaker = get_circuit_breaker("provider:yfinance")
        try:
            yf_breaker.ensure_allowed()
            data = await asyncio.wait_for(asyncio.to_thread(_download), timeout=20.0)
            yf_breaker.record_success()
        except CircuitOpenError:
            return 0
        except Exception as exc:
            yf_breaker.record_failure(exc)
            logger.debug(f"yfinance daily history prewarm failed: {exc}")
            return 0
        if data is None or getattr(data, "empty", True):
            return 0

        level0 = set(data.columns.get_level_values(0))
        cached_count = 0
        for yf_sym, sym in wanted.items():
            try:
                if yf_sym not in level0:
                    continue
                frame = data[yf_sym].dropna(subset=["Close"])
                if len(frame) < 60:
                    continue
                idx = pd.to_datetime(frame.index)
                if getattr(idx, "tz", None) is not None:
                    idx = idx.tz_localize(None)
                out = pd.DataFrame(
                    {
                        "time": idx,
                        "open": frame["Open"].astype(float).to_numpy(),
                        "high": frame["High"].astype(float).to_numpy(),
                        "low": frame["Low"].astype(float).to_numpy(),
                        "close": frame["Close"].astype(float).to_numpy(),
                        "volume": frame["Volume"].fillna(0).astype(float).to_numpy(),
                    }
                ).reset_index(drop=True)
                cls._daily_history_frames[sym] = (now_mono, out)
                cached_count += 1
            except Exception as exc:
                logger.debug(f"daily history prewarm parse failed for {yf_sym}: {exc}")
        return cached_count

    @classmethod
    async def _upstox_quote(cls, symbol: str) -> dict | None:
        """Try Upstox Analytics Token for a live quote. Returns None if unavailable."""
        try:
            from app.core.config import get_settings
            from app.services.upstox_service import UpstoxService

            settings = get_settings()
            token = UpstoxService.ACCESS_TOKEN or getattr(
                settings, "UPSTOX_ANALYTICS_TOKEN", None
            )
            if not getattr(settings, "UPSTOX_ENABLED", False) or not token:
                return None
            from app.services.ingestion.upstox_source import UpstoxSource

            source = UpstoxSource(token=token)
            quote = await source.get_quote(symbol)
            return {
                "symbol": cls._normalize_symbol(symbol),
                "price": quote.price,
                "open": quote.price,
                "high": quote.price,
                "low": quote.price,
                "volume": int(quote.volume or 0),
                "previous_close": quote.price - quote.change if quote.change else quote.price,
                "change": round(quote.change, 2),
                "change_pct": round(quote.change_pct, 2),
                "market_cap": 0.0,
                "week_52_high": quote.price,
                "week_52_low": quote.price,
                "source": "upstox",
                "timestamp": quote.timestamp.isoformat()
                if quote.timestamp
                else datetime.now(UTC).isoformat(),
            }
        except Exception as e:
            logger.debug(f"Upstox quote failed for {symbol}: {e}")
            return None

    @classmethod
    async def _upstox_history(cls, symbol: str, interval: str, period: str) -> list[dict] | None:
        """Try Upstox for historical bars. Returns None if unavailable."""
        try:
            from app.core.config import get_settings
            from app.services.upstox_service import UpstoxService

            settings = get_settings()
            token = UpstoxService.ACCESS_TOKEN or getattr(
                settings, "UPSTOX_ANALYTICS_TOKEN", None
            )
            if not getattr(settings, "UPSTOX_ENABLED", False) or not token:
                return None
            from app.services.ingestion.upstox_source import UpstoxSource

            source = UpstoxSource(token=token)
            period_days = {
                "1d": 30,
                "5d": 150,
                "1w": 180,
                "1mo": 730,
                "3mo": 90,
                "6mo": 180,
                "1y": 365,
                "2y": 730,
                "5y": 1825,
                "max": 3650,
            }
            days = period_days.get(period, 30)
            if period.endswith("d") and period[:-1].isdigit():
                days = int(period[:-1])
            elif period.endswith("y") and period[:-1].isdigit():
                days = int(period[:-1]) * 365
            start = datetime.now(UTC) - timedelta(days=days)
            end = datetime.now(UTC)
            bars = await source.get_ohlcv(symbol, interval, start, end)  # type: ignore[arg-type]
            if not bars:
                return None
            return HistoryList(
                [
                    {
                        "time": b.time.isoformat(),
                        "timestamp": b.time.isoformat(),
                        "open": b.open,
                        "high": b.high,
                        "low": b.low,
                        "close": b.close,
                        "volume": b.volume,
                        "source": "upstox",
                    }
                    for b in bars
                ],
                source="upstox",
            )
        except Exception as e:
            logger.debug(f"Upstox history failed for {symbol}: {e}")
            return None

    @staticmethod
    async def get_quote(symbol: str) -> dict:
        """Fetch live quote — tries cache → DB → Upstox → yfinance → IndianStockAPI."""
        from sqlalchemy import select

        from app.core.test_state import is_test_mode
        from app.database.connection import async_session_factory
        from app.models.market import Instrument, QuoteSnapshot

        sym = MarketDataService._normalize_symbol(symbol)
        test_mode = is_test_mode()

        if not test_mode:
            from app.services.upstox_service import UpstoxService

            upstox_live = UpstoxService.get_cached_quote(sym)
            if upstox_live and safe_float(upstox_live.get("price")) > 0:
                return upstox_live

            cached_entry = MarketDataService._quote_cache.get(sym)
            if cached_entry is not None and (time.monotonic() - cached_entry[0]) < 10.0:
                return cached_entry[1]

            # Cross-worker Redis quote cache (mds:quote:{sym}, TTL 15s)
            try:
                from app.database.redis_client import get_redis_client

                redis = await get_redis_client()
                raw_cached = await redis.get(f"mds:quote:{sym}")
                if raw_cached:
                    parsed = (
                        json.loads(raw_cached)
                        if isinstance(raw_cached, (str, bytes))
                        else raw_cached
                    )
                    if isinstance(parsed, dict) and safe_float(parsed.get("price")) > 0:
                        MarketDataService._quote_cache[sym] = (time.monotonic(), parsed)
                        return parsed
            except Exception:
                pass

        stale_db_quote: dict | None = None
        try:
            async with async_session_factory() as db:
                result = await db.execute(
                    select(Instrument).where(Instrument.canonical_symbol == sym)
                )
                instrument = result.scalars().first()
                if instrument:
                    result = await db.execute(
                        select(QuoteSnapshot)
                        .where(QuoteSnapshot.instrument_id == instrument.id)
                        .order_by(QuoteSnapshot.observed_at.desc())
                        .limit(1)
                    )
                    quote = result.scalars().first()
                    if quote and safe_float(quote.price) > 0:
                        db_q = {
                            "symbol": sym,
                            "price": float(quote.price),
                            "open": float(quote.price),
                            "high": float(quote.price),
                            "low": float(quote.price),
                            "volume": int(quote.volume or 0),
                            "previous_close": float(quote.price),
                            "change": float(quote.change or 0.0),
                            "change_pct": float(quote.change_pct or 0.0),
                            "market_cap": 0.0,
                            "week_52_high": float(quote.price),
                            "week_52_low": float(quote.price),
                            "source": "canonical_db",
                            "timestamp": quote.observed_at.isoformat(),
                        }
                        is_fresh = test_mode or (
                            quote.observed_at is not None
                            and (datetime.now(UTC) - quote.observed_at) <= timedelta(minutes=15)
                        )
                        if is_fresh:
                            if not test_mode:
                                await MarketDataService._cache_quote(sym, db_q)
                            return db_q
                        stale_db_quote = db_q
        except Exception as db_err:
            logger.debug(f"DB quote lookup failed for {sym}: {db_err}")

        upstox_result = await MarketDataService._upstox_quote(symbol)
        if upstox_result:
            if not test_mode:
                await MarketDataService._cache_quote(sym, upstox_result)
            return upstox_result

        # Try yfinance (may fail on cloud IPs but worth trying)
        try:
            yf_result = await MarketDataService._yfinance_quote(symbol)
            if yf_result and yf_result.get("price", 0) > 0:
                if not test_mode:
                    await MarketDataService._cache_quote(sym, yf_result)
                return yf_result
        except Exception as yf_err:
            logger.debug(f"yfinance quote failed for {symbol}: {yf_err}")

        # Final fallback: IndianStockAPI (free, no auth)
        try:
            from app.services.indian_stock_api import IndianStockAPI

            india_result = await asyncio.to_thread(IndianStockAPI.fetch_quote, symbol)
            if india_result and india_result.get("price", 0) > 0:
                sym = MarketDataService._normalize_symbol(symbol)
                ind_q = {
                    "symbol": sym,
                    "price": float(india_result["price"]),
                    "open": float(india_result.get("open", india_result["price"])),
                    "high": float(india_result.get("high", india_result["price"])),
                    "low": float(india_result.get("low", india_result["price"])),
                    "volume": int(india_result.get("volume", 0)),
                    "previous_close": float(
                        india_result.get("previous_close", india_result["price"])
                    ),
                    "change": float(india_result.get("change", 0)),
                    "change_pct": float(india_result.get("change_pct", 0)),
                    "market_cap": 0.0,
                    "week_52_high": float(india_result.get("high", india_result["price"])),
                    "week_52_low": float(india_result.get("low", india_result["price"])),
                    "source": "indian_stock_api",
                    "timestamp": datetime.now(UTC).isoformat(),
                }
                if not test_mode:
                    await MarketDataService._cache_quote(sym, ind_q)
                return ind_q
        except Exception as e:
            logger.debug(f"IndianStockAPI fallback failed for {symbol}: {e}")

        if stale_db_quote is not None:
            return stale_db_quote

        raise RuntimeError(f"All data sources failed for {symbol}: no quote available")

    @classmethod
    async def _yfinance_history(cls, symbol: str, interval: str, period: str) -> list[dict]:
        """Fetch historical bars directly from yfinance."""
        sym = cls._normalize_symbol(symbol)
        yf_sym = sym if sym.startswith("^") or "." in sym else f"{sym}.NS"

        await cls._throttle_yfinance(yf_sym)

        # Map non-native intervals or configure resampling
        resample_rule: str | None = None
        fetch_interval = interval
        if interval == "1w":
            fetch_interval = "1wk"
        elif interval == "3m":
            fetch_interval = "1m"
            resample_rule = "3min"
        elif interval == "10m":
            fetch_interval = "5m"
            resample_rule = "10min"
        elif interval == "45m":
            fetch_interval = "15m"
            resample_rule = "45min"
        elif interval == "2h":
            fetch_interval = "1h"
            resample_rule = "2h"

        def _fetch():
            session = cls.get_session()
            df = yf.download(
                yf_sym,
                period=period,
                interval=fetch_interval,
                progress=False,
                threads=False,
                session=session,
                timeout=15.0,
            )
            if df.empty:
                return []
            # yfinance ≥0.2.x returns MultiIndex columns like ("Open", "RELIANCE.NS")
            # Flatten to single level so row["Open"] works
            if isinstance(df.columns, __import__("pandas").MultiIndex):
                df.columns = df.columns.get_level_values(0)

            if resample_rule:
                df = df.resample(resample_rule).agg(
                    {
                        "Open": "first",
                        "High": "max",
                        "Low": "min",
                        "Close": "last",
                        "Volume": "sum",
                    }
                ).dropna()

            bars = []
            for ts, row in df.iterrows():
                bars.append(
                    {
                        "time": ts.isoformat() if hasattr(ts, "isoformat") else str(ts),
                        "timestamp": ts.isoformat() if hasattr(ts, "isoformat") else str(ts),
                        "open": safe_float(row.get("Open")),
                        "high": safe_float(row.get("High")),
                        "low": safe_float(row.get("Low")),
                        "close": safe_float(row.get("Close")),
                        "volume": safe_float(row.get("Volume")),
                    }
                )
            return bars

        async with cls._semaphore:
            bars = await asyncio.wait_for(asyncio.to_thread(_fetch), timeout=15.0)
            return HistoryList(bars, source="yfinance")

    @staticmethod
    async def _cache_quote(sym: str, quote: dict, ttl_seconds: int = 15) -> None:
        """Write a quote to both the in-process LRU cache and shared Redis."""
        MarketDataService._quote_cache[sym] = (time.monotonic(), quote)
        try:
            from app.database.redis_client import get_redis_client

            redis = await get_redis_client()
            await redis.setex(f"mds:quote:{sym}", ttl_seconds, json.dumps(quote, default=str))
        except Exception:
            pass

    @staticmethod
    async def fetch_live_yfinance_quote(symbol: str) -> dict:
        """Fetch a live quote directly from yfinance (no DB involved)."""
        sym = MarketDataService._normalize_symbol(symbol)
        await MarketDataService._throttle_yfinance(sym)
        session = MarketDataService.get_session()
        loop = asyncio.get_running_loop()

        def _sync_fetch():
            ticker = yf.Ticker(sym, session=session)
            info = ticker.info or {}
            fast = ticker.fast_info or {}
            price = (
                info.get("currentPrice")
                or info.get("regularMarketPrice")
                or getattr(fast, "last_price", None)
                or 0.0
            )
            prev_close = (
                info.get("previousClose")
                or info.get("regularMarketPreviousClose")
                or getattr(fast, "previous_close", None)
                or price
            )
            change = float(price) - float(prev_close) if prev_close else 0.0
            change_pct = (change / float(prev_close) * 100.0) if prev_close else 0.0
            volume = (
                info.get("volume")
                or info.get("regularMarketVolume")
                or getattr(fast, "three_month_average_volume", None)
                or 0
            )
            return {
                "price": float(price),
                "change": round(change, 4),
                "change_pct": round(change_pct, 4),
                "volume": int(volume or 0),
                "name": info.get("shortName") or info.get("longName") or sym,
                "source": "yfinance",
            }

        return await loop.run_in_executor(None, _sync_fetch)

    @staticmethod
    async def get_history(symbol: str, interval: str, period: str) -> list[dict]:
        """Fetch historical bars — tries cache → canonical DB → Upstox → Stooq → yfinance."""
        from datetime import UTC, datetime, timedelta

        from sqlalchemy import select

        from app.core.test_state import is_test_mode
        from app.database.connection import async_session_factory
        from app.models.market import OHLCV, Instrument

        sym = MarketDataService._normalize_symbol(symbol)
        test_mode = is_test_mode()
        cache_key = f"{sym}:{interval}:{period}"

        if not test_mode:
            cached_hist = MarketDataService._history_cache.get(cache_key)
            if cached_hist is not None and (time.monotonic() - cached_hist[0]) < 60.0:
                return cached_hist[1]

        period_days = {
            "1m": 1,
            "5m": 5,
            "15m": 5,
            "1h": 30,
            "1d": 1,
            "5d": 5,
            "1wk": 7,
            "1w": 7,
            "1mo": 30,
            "3mo": 90,
            "6mo": 180,
            "1y": 365,
            "2y": 730,
            "5y": 1825,
            "max": 3650,
        }

        days = period_days.get(period, 30)
        if period.endswith("d") and period[:-1].isdigit():
            days = int(period[:-1])
        elif period.endswith("y") and period[:-1].isdigit():
            days = int(period[:-1]) * 365

        start_time = datetime.now(UTC) - timedelta(days=days)

        try:
            async with async_session_factory() as db:
                result = await db.execute(
                    select(Instrument).where(Instrument.canonical_symbol == sym)
                )
                instrument = result.scalars().first()
                if instrument:
                    result = await db.execute(
                        select(OHLCV)
                        .where(
                            (OHLCV.instrument_id == instrument.id)
                            & (OHLCV.interval == interval)
                            & (OHLCV.timestamp >= start_time)
                        )
                        .order_by(OHLCV.timestamp.asc())
                    )
                    bars_data = result.scalars().all()

                    if bars_data:
                        bars = []
                        for b in bars_data:
                            bars.append(
                                {
                                    "time": b.timestamp.isoformat(),
                                    "timestamp": b.timestamp.isoformat(),
                                    "open": float(b.open),
                                    "high": float(b.high),
                                    "low": float(b.low),
                                    "close": float(b.close),
                                    "volume": float(b.volume),
                                }
                            )
                        hist_res = HistoryList(bars, source="canonical_db")
                        if not test_mode:
                            MarketDataService._history_cache[cache_key] = (
                                time.monotonic(),
                                hist_res,
                            )
                        return hist_res
        except Exception as db_err:
            logger.debug(f"DB history lookup failed for {sym}: {db_err}")

        upstox_bars = await MarketDataService._upstox_history(symbol, interval, period)
        if upstox_bars:
            if not test_mode:
                MarketDataService._history_cache[cache_key] = (time.monotonic(), upstox_bars)
            return upstox_bars

        # Try Stooq for daily data — works on cloud IPs unlike yfinance
        if interval in ("1d",):
            try:
                from datetime import UTC, timedelta

                from app.services.ingestion.stooq_source import StooqProvider

                stooq = StooqProvider()
                days = {
                    "1d": 1,
                    "5d": 5,
                    "1mo": 30,
                    "3mo": 90,
                    "6mo": 180,
                    "1y": 365,
                    "2y": 730,
                    "5y": 1825,
                    "max": 3650,
                }.get(period, 365)
                start = datetime.now(UTC) - timedelta(days=days)
                end = datetime.now(UTC)
                stooq_bars = await stooq.get_ohlcv(symbol, "1d", start, end)
                if stooq_bars:
                    stooq_res = HistoryList(
                        [
                            {
                                "time": b.time.isoformat(),
                                "timestamp": b.time.isoformat(),
                                "open": b.open,
                                "high": b.high,
                                "low": b.low,
                                "close": b.close,
                                "volume": b.volume,
                            }
                            for b in stooq_bars
                        ],
                        source="stooq",
                    )
                    if not test_mode:
                        MarketDataService._history_cache[cache_key] = (time.monotonic(), stooq_res)
                    return stooq_res
            except Exception as _stooq_err:
                logger.debug(f"Stooq history failed for {symbol}: {_stooq_err}")

        try:
            yf_res = await MarketDataService._yfinance_history(symbol, interval, period)
            if yf_res and not test_mode:
                MarketDataService._history_cache[cache_key] = (time.monotonic(), yf_res)
            return yf_res
        except Exception as _yf_err:
            logger.debug(f"yfinance history failed for {symbol}: {_yf_err}")
            return []

    @classmethod
    async def get_intraday_candles(cls, symbol: str, interval: str) -> list[dict]:
        """Fetch intraday candles for a symbol, mapping interval to a sensible period.

        Falls back to empty or NSE fallback if yfinance fails.
        """
        period_map = {"1m": "5d", "5m": "30d", "15m": "30d", "1h": "60d", "1d": "1y"}
        period = period_map.get(interval, "30d")

        try:
            bars = await cls.get_history(symbol, interval=interval, period=period)
            if bars:
                return bars
        except Exception as e:
            logger.warning(
                f"Failed to fetch intraday candles for {symbol} ({interval}) via yfinance: {e}"
            )

        # If empty or fails, attempt a fallback. If it is an NSE symbol, we can try to append a live quote as a single candle
        try:
            logger.info(f"Falling back to NSE service/quote for {symbol}")
            q = await cls.get_quote(symbol)
            if q and q.get("price") is not None:
                return [
                    {
                        "time": datetime.now(UTC).isoformat(),
                        "open": q["price"],
                        "high": q["price"],
                        "low": q["price"],
                        "close": q["price"],
                        "volume": q.get("volume", 0.0),
                    }
                ]
        except Exception as fe:
            logger.warning(f"NSE fallback/quote fetch also failed for {symbol}: {fe}")

        return []

    # get_movers/get_nifty50_movers/_fetch_movers_sync were removed: they were
    # dead code (zero production callers), referenced the deprecated hardcoded
    # NSE_NIFTY50_DEPRECATED universe, and _fetch_movers_sync called
    # yf.download directly from a business-service method rather than through
    # ingestion, violating the DB-first architecture. GET /api/v1/market/movers
    # (app/api/v1/market.py) is the canonical, DB-first replacement.

    @staticmethod
    async def get_indices() -> list[dict]:
        """Fetch quotes for all major NSE/BSE indices concurrently."""
        index_pairs = MarketDataService.NSE_INDICES
        index_symbols = [sym for sym, _ in index_pairs]
        names_map = {sym: name for sym, name in index_pairs}

        tasks = [MarketDataService.get_quote(sym) for sym in index_symbols]
        res = await asyncio.gather(*tasks, return_exceptions=True)

        indices = []
        for sym, q in zip(index_symbols, res, strict=False):
            if isinstance(q, Exception):
                logger.debug(f"Index quote failed for symbol={sym}: {q}")
                continue
            if not q or q.get("price") is None:
                continue
            indices.append(
                {
                    "name": names_map.get(sym, sym),
                    "ticker": sym,
                    "value": q["price"],
                    "change": q["change"],
                    "change_pct": q["change_pct"],
                }
            )
        return indices

    @staticmethod
    async def get_ticker_info(symbol: str) -> dict:
        """Fetch general info for symbol (PE, Market Cap, etc.)."""
        sym = MarketDataService._normalize_symbol(symbol)

        def _fetch_info():
            session = MarketDataService.get_session()
            ticker = yf.Ticker(sym, session=session)
            try:
                info = ticker.info or {}
                return {
                    "trailingPE": info.get("trailingPE"),
                    "forwardPE": info.get("forwardPE"),
                    "marketCap": info.get("marketCap"),
                    "shortName": info.get("shortName"),
                }
            except Exception:
                return {}

        async with MarketDataService._semaphore:
            return await asyncio.to_thread(_fetch_info)

    @staticmethod
    async def get_ticker_history_df(symbol: str, period: str, interval: str):
        """Fetch history dataframe directly from yfinance Ticker."""
        sym = MarketDataService._normalize_symbol(symbol)

        # Check in-memory cache
        cache_key = f"mds:df:{sym}:{interval}:{period}"
        now = datetime.now(UTC).timestamp()
        if cache_key in MarketDataService._in_memory_ticker_history_df_cache:
            cached, ts = MarketDataService._in_memory_ticker_history_df_cache[cache_key]
            if now - ts < 300:
                return cached

        def _fetch():
            session = MarketDataService.get_session()
            ticker = yf.Ticker(sym, session=session)
            return ticker.history(period=period, interval=interval)

        async with MarketDataService._semaphore:
            result = await asyncio.to_thread(_fetch)

        if not result.empty:
            MarketDataService._in_memory_ticker_history_df_cache[cache_key] = (result, now)
            return result

    @staticmethod
    async def download_raw(
        tickers: str,
        start: datetime | str,
        end: datetime | str,
        interval: str,
        auto_adjust: bool = False,
        progress: bool = False,
        threads: bool = False,
    ):
        """Wrapper for yfinance.download to allow ingestion pipeline usage."""

        def _download():
            session = MarketDataService.get_session()
            return yf.download(
                tickers=tickers,
                start=start,
                end=end,
                interval=interval,
                auto_adjust=auto_adjust,
                progress=progress,
                threads=threads,
                session=session,
                timeout=15.0,
            )

        async with MarketDataService._semaphore:
            return await asyncio.wait_for(asyncio.to_thread(_download), timeout=20.0)

    @staticmethod
    async def get_live_quote(symbol: str) -> dict:
        """Fetch live quote using yfinance — 100% free with throttling and fallback."""
        sym = MarketDataService._normalize_symbol(symbol)
        try:
            await MarketDataService._throttle_yfinance(sym)
            quote = await MarketDataService.get_quote(sym)
            if quote:
                return quote
        except Exception as e:
            logger.warning(f"get_live_quote: yfinance failed for {sym}: {e}. Trying cache...")

        # Fallback to cached
        cache_key = f"mds:quote:{sym}"
        try:
            from app.database.redis_client import get_redis_client

            redis = await get_redis_client()
            cached = await redis.get(cache_key)
            if cached:
                return json.loads(cached)
        except Exception:
            pass

        # If cache fails too, raise a 503 since we have no real data
        from fastapi import HTTPException

        raise HTTPException(
            status_code=503,
            detail={
                "code": "MARKET_DATA_UNAVAILABLE",
                "message": f"Live quote unavailable for {sym}",
            },
        )

    @staticmethod
    async def get_ohlcv(symbol: str, period: str = "1y", interval: str = "1d") -> list:
        """
        period options: 1d, 5d, 1mo, 3mo, 6mo, 1y, 2y, 5y, 10y, ytd, max
        interval options: 1m, 2m, 5m, 15m, 30m, 60m, 90m, 1h, 1d, 5d, 1wk, 1mo, 3mo
        Note: 1m data only available for last 7 days
              5m data only available for last 60 days
        """
        sym = MarketDataService._normalize_symbol(symbol)
        try:
            await MarketDataService._throttle_yfinance(sym)
            loop = asyncio.get_running_loop()
            bars = await loop.run_in_executor(
                None, MarketDataService._fetch_ohlcv_sync, sym, period, interval
            )
            if bars:
                return bars
        except Exception as e:
            logger.warning(f"get_ohlcv: yfinance failed for {sym}: {e}. Trying history fallback...")

        # Fallback to get_history and map it
        try:
            bars_iso = await MarketDataService.get_history(sym, interval, period)
            if bars_iso:
                import pandas as pd

                mapped_bars = []
                for b in bars_iso:
                    unix_ts = int(pd.Timestamp(b["time"]).timestamp())
                    mapped_bars.append(
                        {
                            "time": unix_ts,
                            "open": float(b["open"]),
                            "high": float(b["high"]),
                            "low": float(b["low"]),
                            "close": float(b["close"]),
                            "volume": int(b["volume"]),
                        }
                    )
                return mapped_bars
        except Exception as ex:
            logger.error(f"get_ohlcv: history fallback failed for {sym}: {ex}")

        return []

    @staticmethod
    def _fetch_ohlcv_sync(symbol: str, period: str, interval: str) -> list:
        import pandas as pd

        ticker = yf.Ticker(symbol)
        df = ticker.history(period=period, interval=interval)
        if df.empty:
            return []
        df.reset_index(inplace=True)

        bars = []
        for _, row in df.iterrows():
            ts = row["Datetime"] if "Datetime" in row else row["Date"]
            if hasattr(ts, "timestamp"):
                unix_ts = int(ts.timestamp())
            else:
                unix_ts = int(pd.Timestamp(ts).timestamp())

            bars.append(
                {
                    "time": unix_ts,
                    "open": round(float(row["Open"]), 2),
                    "high": round(float(row["High"]), 2),
                    "low": round(float(row["Low"]), 2),
                    "close": round(float(row["Close"]), 2),
                    "volume": int(row["Volume"]),
                }
            )
        return bars
