# backend/app/services/upstox_service.py
"""Upstox Integration Service.

Coordinates Upstox OAuth, instrument search, WebSocket market tick streaming,
caching live prices, enriching ticks with indicators, and auditing logs.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
import pandas as pd

from app.core.background import spawn_once

try:
    import upstox_client
except ImportError:
    upstox_client = None

logger = logging.getLogger(__name__)

# Cache for ticks: symbol (e.g. "RELIANCE") -> tick dict
UPSTOX_TICK_CACHE: dict[str, dict] = {}
# Throttled indicator overlay cache: symbol -> (monotonic timestamp, indicators dict)
_INDICATOR_OVERLAY_CACHE: dict[str, tuple[float, dict[str, float | None]]] = {}
_INDICATOR_REFRESH_INTERVAL_SECONDS: float = 60.0
# Instrument mappings
SYMBOL_TO_KEY: dict[str, str] = {}
KEY_TO_SYMBOL: dict[str, str] = {}


class UpstoxService:
    ACCESS_TOKEN: str | None = None
    STREAMER: Any | None = None
    CONNECTION_STATUS: str = (
        "disconnected"  # disconnected, connecting, connected, reconnecting, error
    )
    USER_PROFILE: dict | None = None
    LOOP: asyncio.AbstractEventLoop | None = None
    _STREAMER_LOCK: Any | None = None

    @classmethod
    def log_audit(cls, message: str):
        """Logs trading actions to logger with UTC timestamps."""
        try:
            timestamp = datetime.now(UTC).isoformat()
            logger.info(f"AUDIT [{timestamp}]: {message}")
        except Exception as e:
            logger.error(f"Failed to write to audit log: {e}")

    @classmethod
    def get_cached_quote(cls, symbol: str) -> dict | None:
        """Looks up a symbol (base or suffix) in our memory cache."""
        sym = symbol.upper().strip()
        base_sym = sym.split(".")[0]
        return UPSTOX_TICK_CACHE.get(base_sym) or UPSTOX_TICK_CACHE.get(sym)

    @classmethod
    async def persist_shared_session(
        cls,
        *,
        authenticated: bool,
        profile: dict | None = None,
        connection_status: str = "disconnected",
        access_token: str | None = None,
    ) -> None:
        """Mirror broker session state into shared Redis so all replicas agree."""
        try:
            from app.database.redis_client import get_redis_client

            redis = await get_redis_client()
            status_payload = {
                "authenticated": bool(authenticated),
                "profile": profile,
                "connection_status": connection_status,
            }
            await redis.setex("nq:v1:upstox:session_status", 86400, json.dumps(status_payload, default=str))
            if access_token:
                from app.core.security import encrypt_field

                await redis.setex("nq:v1:upstox:access_token", 86400, encrypt_field(access_token))
        except Exception as exc:
            logger.debug("upstox_shared_session_persist_failed: %s", exc)

    @classmethod
    async def get_shared_status(cls) -> dict[str, Any]:
        """Return broker session status from shared Redis (with local fallback)."""
        try:
            from app.database.redis_client import get_redis_client

            redis = await get_redis_client()
            raw = await redis.get("nq:v1:upstox:session_status")
            if raw:
                parsed = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
                if isinstance(parsed, dict):
                    return parsed
        except Exception:
            pass
        return {
            "authenticated": cls.ACCESS_TOKEN is not None,
            "profile": cls.USER_PROFILE,
            "connection_status": cls.CONNECTION_STATUS,
        }

    @classmethod
    def get_login_url(cls, state: str | None = None) -> str:
        """Generates Upstox login dialog URL (with an OAuth ``state`` when given)."""
        from urllib.parse import quote

        from app.core.config import get_settings

        settings = get_settings()

        if not settings.UPSTOX_API_KEY:
            raise ValueError("UPSTOX_API_KEY is not configured in environment/.env file.")

        url = (
            f"https://api.upstox.com/v2/login/authorization/dialog"
            f"?response_type=code"
            f"&client_id={quote(settings.UPSTOX_API_KEY, safe='')}"
            f"&redirect_uri={quote(settings.UPSTOX_REDIRECT_URI, safe='')}"
        )
        if state:
            # sign_upstox_state output is [0-9a-f.-] plus the user id: URL-safe.
            url += f"&state={quote(state, safe='.-')}"
        return url

    @classmethod
    async def exchange_code_for_token(cls, code: str) -> dict:
        """Exchanges authorization code for access token and caches it."""
        from app.core.config import get_settings

        settings = get_settings()

        url = "https://api.upstox.com/v2/login/authorization/token"
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        data = {
            "code": code,
            "client_id": settings.UPSTOX_API_KEY,
            "client_secret": settings.UPSTOX_API_SECRET,
            "redirect_uri": settings.UPSTOX_REDIRECT_URI,
            "grant_type": "authorization_code",
        }

        from app.core.circuit_breaker import (
            CircuitOpenError,
            get_circuit_breaker,
            is_trip_worthy_http_status,
        )

        breaker = get_circuit_breaker("upstox:oauth")
        try:
            breaker.ensure_allowed()
        except CircuitOpenError as exc:
            raise ValueError(f"Upstox authentication temporarily unavailable: {exc}") from exc

        from app.core.telemetry import httpx_inject_trace_headers

        async with httpx.AsyncClient(
            timeout=httpx.Timeout(15.0, connect=5.0, read=10.0, pool=5.0),
            event_hooks={"request": [httpx_inject_trace_headers]},
        ) as client:
            try:
                r = await client.post(url, headers=headers, data=data)
            except Exception as exc:
                breaker.record_failure(exc)
                raise
            if r.status_code != 200:
                if is_trip_worthy_http_status(r.status_code):
                    breaker.record_failure(f"HTTP {r.status_code} from Upstox OAuth")
                else:
                    breaker.release_probe()
                logger.error("Upstox token exchange failed: status=%s", r.status_code)
                raise ValueError(f"Upstox token exchange failed (status={r.status_code}).")
            breaker.record_success()

            res = r.json()
            token = res.get("access_token")
            if not token:
                raise ValueError("Access token missing in Upstox authorization response.")

            cls.ACCESS_TOKEN = token
            # Fetch profile details
            profile = await cls.fetch_profile()
            cls.USER_PROFILE = profile
            await cls.persist_shared_session(
                authenticated=True,
                profile=profile,
                connection_status=cls.CONNECTION_STATUS,
                access_token=token,
            )
            cls.log_audit(
                f"Successfully authenticated Upstox user: {profile.get('user_name', 'Unknown')}"
            )

            # Start streamer feed
            cls.LOOP = asyncio.get_running_loop()
            spawn_once("upstox:websocket_feed", cls.start_websocket_feed())

            return res

    @classmethod
    async def fetch_profile(cls) -> dict:
        """Fetches profile details of the authenticated user."""
        from app.core.circuit_breaker import (
            CircuitOpenError,
            get_circuit_breaker,
            is_trip_worthy_http_status,
        )

        breaker = get_circuit_breaker("upstox:profile")
        try:
            breaker.ensure_allowed()
        except CircuitOpenError as exc:
            logger.warning("Upstox profile fetch skipped (circuit open): %s", exc)
            return {}

        url = "https://api.upstox.com/v2/user/profile"
        headers = {"Accept": "application/json", "Authorization": f"Bearer {cls.ACCESS_TOKEN}"}
        from app.core.telemetry import httpx_inject_trace_headers

        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(10.0, connect=5.0, read=8.0, pool=5.0),
                event_hooks={"request": [httpx_inject_trace_headers]},
            ) as client:
                r = await client.get(url, headers=headers)
                if r.status_code == 200:
                    breaker.record_success()
                    res = r.json()
                    return res.get("data", {})
                if is_trip_worthy_http_status(r.status_code):
                    breaker.record_failure(f"HTTP {r.status_code} from Upstox profile")
                else:
                    breaker.release_probe()
                return {}
        except Exception as exc:
            breaker.record_failure(exc)
            logger.warning("Upstox profile fetch failed: %s", exc)
            return {}



    @classmethod
    async def resolve_symbol(cls, symbol: str) -> str | None:
        """Resolves NSE trading symbol to Upstox instrument_key."""
        sym = symbol.upper().strip()

        # Check cache
        if sym in SYMBOL_TO_KEY:
            return SYMBOL_TO_KEY[sym]

        # Overrides for common index feeds
        if sym in ("NIFTY 50", "NIFTY_50", "NIFTY"):
            key = "NSE_INDEX|Nifty 50"
            SYMBOL_TO_KEY[sym] = key
            KEY_TO_SYMBOL[key] = sym
            return key
        if sym in ("NIFTY BANK", "BANKNIFTY", "NIFTY_BANK"):
            key = "NSE_INDEX|Nifty Bank"
            SYMBOL_TO_KEY[sym] = key
            KEY_TO_SYMBOL[key] = sym
            return key

        from app.core.config import get_settings

        settings = get_settings()
        token = cls.ACCESS_TOKEN or getattr(settings, "UPSTOX_ANALYTICS_TOKEN", None)

        # Resolve via _resolve_instrument_key (in-memory -> hardcoded top 100 -> DB 2678 -> API search)
        try:
            from app.services.ingestion.upstox_source import _resolve_instrument_key

            key = await _resolve_instrument_key(sym, token=token)
            if key:
                SYMBOL_TO_KEY[sym] = key
                KEY_TO_SYMBOL[key] = sym
                return key
        except Exception as e:
            logger.debug(f"Could not resolve Upstox key for {sym} via source resolver: {e}")

        if not token:
            return None

        # Search using instruments API (URL-encoded via params)
        url = "https://api.upstox.com/v2/instruments/search"
        headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
        from app.core.telemetry import httpx_inject_trace_headers

        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(10.0, connect=5.0, read=8.0, pool=5.0),
                event_hooks={"request": [httpx_inject_trace_headers]},
            ) as client:
                r = await client.get(url, headers=headers, params={"query": sym})
                if r.status_code == 200:
                    res = r.json()
                    data = res.get("data", [])

                    # 1st pass: exact trading symbol match for NSE EQ or Index
                    for item in data:
                        t_sym = item.get("trading_symbol", "").upper()
                        seg = item.get("segment", "")
                        if t_sym == sym and seg in ("NSE_EQ", "NSE_INDEX"):
                            key = item.get("instrument_key")
                            SYMBOL_TO_KEY[sym] = key
                            KEY_TO_SYMBOL[key] = sym
                            return key

                    # 2nd pass: prefix/partial match under NSE EQ
                    for item in data:
                        t_sym = item.get("trading_symbol", "").upper()
                        seg = item.get("segment", "")
                        if t_sym.startswith(sym) and seg == "NSE_EQ":
                            key = item.get("instrument_key")
                            SYMBOL_TO_KEY[sym] = key
                            KEY_TO_SYMBOL[key] = sym
                            return key
        except Exception as e:
            logger.error(f"Error resolving Upstox symbol {sym}: {e}")

        return None

    @classmethod
    async def subscribe_symbol(cls, symbol: str):
        """Dynamically subscribes the active Upstox streamer to a new symbol."""
        if not cls.STREAMER or cls.CONNECTION_STATUS != "connected":
            return
        key = await cls.resolve_symbol(symbol)
        if key:
            try:
                cls.STREAMER.subscribe([key], mode="full")
                cls.log_audit(f"Dynamically subscribed Upstox feed to {symbol} ({key})")
            except Exception as e:
                logger.error(f"Failed to subscribe Upstox streamer to {symbol}: {e}")

    @classmethod
    async def start_websocket_feed(cls):
        """Starts background thread Upstox V3 Market Data Streamer."""
        from app.core.config import get_settings

        settings = get_settings()
        token = cls.ACCESS_TOKEN or getattr(settings, "UPSTOX_ANALYTICS_TOKEN", None)
        if not token:
            try:
                from app.database.redis_client import get_redis_client

                redis = await get_redis_client()
                cached_tok = await redis.get("nq:v1:upstox:access_token")
                if cached_tok:
                    raw_tok = cached_tok.decode("utf-8") if isinstance(cached_tok, bytes) else str(cached_tok)
                    try:
                        from app.core.security import decrypt_field

                        token = decrypt_field(raw_tok)
                    except ValueError:
                        # Legacy unencrypted token in Redis during rollout
                        token = raw_tok
                    cls.ACCESS_TOKEN = token
            except Exception:
                pass
        if not token:
            logger.warning("Attempted to start Upstox WebSocket feed without access or analytics token.")
            return

        # Distributed lease prevents N replicas from opening duplicate competing
        # Upstox WebSocket streams when multiple admins or restarts occur.
        from app.core.distributed_lock import RedisDistributedLock

        streamer_lock = RedisDistributedLock("nq:lock:upstox_streamer", ttl_seconds=60)
        if not await streamer_lock.acquire():
            logger.info("Upstox streamer already owned by another replica; skipping duplicate feed.")
            return
        cls._STREAMER_LOCK = streamer_lock

        # Close any previous local streamer without releasing the lock we just acquired.
        await cls.stop_websocket_feed(release_lock=False)

        default_symbols = [
            "RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK",
            "HINDUNILVR", "ITC", "SBIN", "BHARTIARTL", "KOTAKBANK",
            "AXISBANK", "LT", "WIPRO", "HCLTECH", "ASIANPAINT",
            "MARUTI", "SUNPHARMA", "TITAN", "ULTRACEMCO", "BAJFINANCE",
            "NESTLEIND", "M&M", "TATASTEEL", "NTPC", "POWERGRID",
            "ONGC", "COALINDIA", "JSWSTEEL", "GRASIM", "ADANIENT",
            "ADANIPORTS", "BAJAJFINSV", "TECHM", "DRREDDY", "CIPLA",
            "DIVISLAB", "BRITANNIA", "APOLLOHOSP", "TATACONSUM", "HEROMOTOCO",
            "EICHERMOT", "BPCL", "SHREECEM", "INDUSINDBK", "HINDALCO",
            "SBILIFE", "HDFCLIFE", "TATAMOTORS", "BAJAJ-AUTO", "TRENT",
            "NIFTY 50", "NIFTY BANK",
        ]

        keys_to_subscribe = []
        for sym in default_symbols:
            key = await cls.resolve_symbol(sym)
            if key and key not in keys_to_subscribe:
                keys_to_subscribe.append(key)

        if not keys_to_subscribe:
            logger.warning("No instruments resolved for Upstox subscription.")
            await cls._release_streamer_lock()
            return

        cls.CONNECTION_STATUS = "connecting"
        cls.log_audit(f"Connecting Upstox WebSocket feed for {len(keys_to_subscribe)} keys")

        try:
            cfg = upstox_client.Configuration()
            cfg.access_token = token
            api_client = upstox_client.ApiClient(cfg)

            # Instantiate MarketDataStreamerV3
            cls.STREAMER = upstox_client.MarketDataStreamerV3(
                api_client, keys_to_subscribe, mode="full"
            )

            # Wire up callbacks
            cls.STREAMER.on("open", cls.on_open)
            cls.STREAMER.on("close", cls.on_close)
            cls.STREAMER.on("message", cls.on_message)
            cls.STREAMER.on("error", cls.on_error)
            cls.STREAMER.on("reconnecting", cls.on_reconnecting)

            # Non-blocking connect (SDK spawns standard background daemon thread)
            cls.STREAMER.connect()

        except Exception as e:
            cls.CONNECTION_STATUS = "error"
            await cls._release_streamer_lock()
            cls.log_audit(f"Failed to start Upstox WebSocket feed: {e}")
            logger.error(f"Failed to start Upstox WebSocket feed: {e}", exc_info=True)

    @classmethod
    async def _release_streamer_lock(cls) -> None:
        lock = cls._STREAMER_LOCK
        cls._STREAMER_LOCK = None
        if lock is not None:
            try:
                await lock.release()
            except Exception as e:
                logger.debug(f"Streamer lock release error: {e}")

    @classmethod
    async def stop_websocket_feed(cls, *, release_lock: bool = True):
        """Disconnects the active Upstox WebSocket streamer."""
        if cls.STREAMER:
            try:
                cls.STREAMER.disconnect()
            except Exception as e:
                logger.debug(f"Disconnect error: {e}")
            cls.STREAMER = None
        cls.CONNECTION_STATUS = "disconnected"
        if release_lock:
            await cls._release_streamer_lock()

    # ─── Streamer callbacks (Executed on SDK background daemon thread) ────

    @classmethod
    def on_open(cls):
        cls.CONNECTION_STATUS = "connected"
        cls.log_audit("Upstox WebSocket Feed connected successfully.")
        logger.info("Upstox WebSocket Feed connected successfully.")

    @classmethod
    def on_close(cls, close_status_code, close_msg):
        cls.CONNECTION_STATUS = "disconnected"
        cls.log_audit(f"Upstox WebSocket Feed closed: {close_status_code} - {close_msg}")
        logger.info(f"Upstox WebSocket Feed closed: {close_status_code} - {close_msg}")

    @classmethod
    def on_error(cls, error):
        cls.CONNECTION_STATUS = "error"
        cls.log_audit(f"Upstox WebSocket Feed error: {error}")
        logger.error(f"Upstox WebSocket Feed error: {error}")

    @classmethod
    def on_reconnecting(cls, message):
        cls.CONNECTION_STATUS = "reconnecting"
        cls.log_audit(f"Upstox WebSocket Feed reconnecting: {message}")
        logger.info(f"Upstox WebSocket Feed reconnecting: {message}")

    @classmethod
    def on_message(cls, message: dict):
        """Parses decoded Protobuf dict, updates cache, and publishes tick to Redis."""
        try:
            feeds = message.get("feeds", {})
            if not feeds:
                return

            for inst_key, feed in feeds.items():
                symbol = KEY_TO_SYMBOL.get(inst_key)
                if not symbol:
                    continue

                price = None
                prev_close = 0.0
                open_p, high, low, volume = 0.0, 0.0, 0.0, 0

                # Check union fields
                if "ltpc" in feed:
                    ltpc = feed["ltpc"]
                    price = ltpc.get("ltp")
                    prev_close = ltpc.get("cp", 0.0)
                elif "ff" in feed:
                    mff = feed["ff"].get("marketFF", {})
                    if "ltpc" in mff:
                        price = mff["ltpc"].get("ltp")
                        prev_close = mff["ltpc"].get("cp", 0.0)
                    if "marketOHLC" in mff:
                        ohlc_list = mff["marketOHLC"].get("ohlc", [])
                        for ohlc in ohlc_list:
                            if ohlc.get("interval") == "1d":
                                open_p = ohlc.get("open", 0.0)
                                high = ohlc.get("high", 0.0)
                                low = ohlc.get("low", 0.0)
                                # Never overwrite previous close with the running 1d bar close,
                                # which would zero out daily change and change_pct.
                                if not prev_close or float(prev_close) <= 0.0:
                                    prev_close = ohlc.get("close", 0.0)
                                volume = ohlc.get("volume", 0)

                if price is not None:
                    change = price - prev_close
                    change_pct = (change / prev_close * 100.0) if prev_close > 0 else 0.0

                    tick = {
                        "symbol": symbol.upper(),
                        "price": float(price),
                        "change": float(change),
                        "change_pct": float(change_pct),
                        "open": float(open_p),
                        "high": float(high),
                        "low": float(low),
                        "volume": int(volume),
                        "previous_close": float(prev_close),
                        "source": "upstox",
                        "live": True,
                        "timestamp": datetime.now(UTC).isoformat(),
                    }

                    # Store both basic symbol and suffix versions
                    base_sym = symbol.split(".")[0].upper()
                    UPSTOX_TICK_CACHE[base_sym] = tick
                    UPSTOX_TICK_CACHE[f"{base_sym}.NS"] = tick

                    # Schedule Redis publish in main loop
                    if cls.LOOP and cls.LOOP.is_running():
                        asyncio.run_coroutine_threadsafe(cls.publish_tick_to_redis(tick), cls.LOOP)
        except Exception as e:
            logger.error(f"Error in Upstox message handler: {e}")

    @classmethod
    async def publish_tick_to_redis(cls, tick: dict):
        """Attaches cached indicator overlay, schedules throttled recompute, and publishes tick."""
        try:
            from app.database.redis_client import get_redis_client

            redis_client = await get_redis_client()
            sym_norm = str(tick["symbol"]).upper().strip()

            # Attach latest cached indicators immediately (never block tick fan-out).
            cached_entry = _INDICATOR_OVERLAY_CACHE.get(sym_norm)
            indicator_keys = (
                "ema9",
                "ema21",
                "ema50",
                "ema200",
                "rsi",
                "macd",
                "macd_signal",
                "macd_hist",
                "vwap",
                "supertrend",
                "bb_basis",
                "bb_upper",
                "bb_lower",
            )
            enriched_tick = dict(tick)
            if cached_entry is not None:
                cached_at, overlay = cached_entry
                enriched_tick.update(overlay)
            else:
                cached_at = 0.0
                for k in indicator_keys:
                    enriched_tick.setdefault(k, None)

            # Debounce/throttle expensive FeaturePipeline + pandas_ta recomputation
            # to a background task on a bounded cadence per symbol.
            now_mono = time.monotonic()
            if now_mono - cached_at >= _INDICATOR_REFRESH_INTERVAL_SECONDS:
                spawn_once(
                    f"upstox:indicators:{sym_norm}",
                    cls._refresh_indicator_overlay(dict(tick)),
                )

            # Publish to Redis channel
            await redis_client.publish("prices.ticks", json.dumps(enriched_tick))

            # Trigger limit order check only when pending orders exist (fast EXISTS check)
            try:
                from sqlalchemy import select as _select

                from app.database.connection import async_session_factory
                from app.models.paper_trading import PaperOrder
                from app.services.paper_trading import PaperTradingService

                sym_norm = str(tick["symbol"]).upper().strip()
                async with async_session_factory() as session:
                    has_pending = (
                        await session.execute(
                            _select(PaperOrder.id)
                            .where(PaperOrder.symbol == sym_norm, PaperOrder.status == "PENDING")
                            .limit(1)
                        )
                    ).scalar_one_or_none()
                    if has_pending is not None:
                        await PaperTradingService.check_and_execute_limit_orders(
                            session, sym_norm, Decimal(str(tick["price"]))
                        )
            except Exception as err:
                logger.error(f"Limit order validation error for {tick['symbol']}: {err}")

        except Exception as e:
            logger.debug(f"Redis publish fail for {tick['symbol']}: {e}")

    @classmethod
    async def _refresh_indicator_overlay(cls, tick: dict) -> None:
        """Background throttled indicator recomputation cached per symbol."""
        sym_norm = str(tick.get("symbol", "")).upper().strip()
        if not sym_norm:
            return
        # Mark attempt timestamp first to avoid hammering upstream on transient failures.
        prev = _INDICATOR_OVERLAY_CACHE.get(sym_norm)
        _INDICATOR_OVERLAY_CACHE[sym_norm] = (
            time.monotonic(),
            prev[1] if prev is not None else {},
        )
        enriched = await cls.enrich_tick_with_indicators(tick)
        overlay = {
            k: enriched.get(k)
            for k in (
                "ema9",
                "ema21",
                "ema50",
                "ema200",
                "rsi",
                "macd",
                "macd_signal",
                "macd_hist",
                "vwap",
                "supertrend",
                "bb_basis",
                "bb_upper",
                "bb_lower",
            )
        }
        _INDICATOR_OVERLAY_CACHE[sym_norm] = (time.monotonic(), overlay)

    @classmethod
    async def enrich_tick_with_indicators(cls, tick: dict) -> dict:
        """Helper to compute technical indicators on-the-fly via pandas_ta for streaming."""
        from app.services.market_data_service import MarketDataService

        symbol = tick["symbol"]
        price = tick["price"]

        # Set baseline keys
        keys = [
            "ema9",
            "ema21",
            "ema50",
            "ema200",
            "rsi",
            "macd",
            "macd_signal",
            "macd_hist",
            "vwap",
            "supertrend",
            "bb_basis",
            "bb_upper",
            "bb_lower",
        ]
        for k in keys:
            tick[k] = None

        try:
            # yfinance NS suffix mapping check
            lookup_sym = symbol if "." in symbol else f"{symbol}.NS"
            hist = await MarketDataService.get_history(lookup_sym, interval="1d", period="3mo")

            if hist and len(hist) >= 10:
                closes = [float(h["close"]) for h in hist] + [float(price)]
                highs = [float(h["high"]) for h in hist] + [float(tick.get("high", price))]
                lows = [float(h["low"]) for h in hist] + [float(tick.get("low", price))]
                opens = [float(h["open"]) for h in hist] + [float(tick.get("open", price))]
                volumes = [int(h["volume"]) for h in hist] + [int(tick.get("volume", 0))]

                df = pd.DataFrame(
                    {"open": opens, "high": highs, "low": lows, "close": closes, "volume": volumes}
                )

                # Ensure backend root is on sys.path once (never insert duplicates per tick)
                import sys
                from pathlib import Path

                backend_root = str(Path(__file__).resolve().parent.parent.parent)
                if backend_root not in sys.path:
                    sys.path.insert(0, backend_root)

                def _compute_features_sync(frame: pd.DataFrame) -> pd.DataFrame:
                    from research.feature_engineering.pipeline import FeaturePipeline

                    enriched = FeaturePipeline().run(frame)
                    enriched.ta.ema(length=9, append=True)
                    enriched.ta.ema(length=21, append=True)
                    enriched.ta.ema(length=50, append=True)
                    enriched.ta.ema(length=200, append=True)
                    enriched.ta.rsi(length=14, append=True)
                    enriched.ta.macd(fast=12, slow=26, signal=9, append=True)
                    enriched.ta.bbands(length=20, std=2, append=True)
                    enriched.ta.vwap(append=True)
                    enriched.ta.supertrend(length=10, multiplier=3.0, append=True)
                    return enriched

                df = await asyncio.to_thread(_compute_features_sync, df)

                last_row = df.iloc[-1]

                for col in df.columns:
                    col_lower = col.lower()
                    if col_lower.startswith("ema_9") or col_lower == "ema_9":
                        tick["ema9"] = float(last_row[col]) if not pd.isna(last_row[col]) else None
                    elif col_lower.startswith("ema_21") or col_lower == "ema_21":
                        tick["ema21"] = float(last_row[col]) if not pd.isna(last_row[col]) else None
                    elif col_lower.startswith("ema_50") or col_lower == "ema_50":
                        tick["ema50"] = float(last_row[col]) if not pd.isna(last_row[col]) else None
                    elif col_lower.startswith("ema_200") or col_lower == "ema_200":
                        tick["ema200"] = (
                            float(last_row[col]) if not pd.isna(last_row[col]) else None
                        )
                    elif "rsi_14" in col_lower:
                        tick["rsi"] = float(last_row[col]) if not pd.isna(last_row[col]) else None
                    elif (
                        col_lower.startswith("macd_12")
                        and not col_lower.startswith("macdh")
                        and not col_lower.startswith("macds")
                    ):
                        tick["macd"] = float(last_row[col]) if not pd.isna(last_row[col]) else None
                    elif col_lower.startswith("macdh_12"):
                        tick["macd_hist"] = (
                            float(last_row[col]) if not pd.isna(last_row[col]) else None
                        )
                    elif col_lower.startswith("macds_12"):
                        tick["macd_signal"] = (
                            float(last_row[col]) if not pd.isna(last_row[col]) else None
                        )
                    elif "vwap" in col_lower:
                        tick["vwap"] = float(last_row[col]) if not pd.isna(last_row[col]) else None
                    elif col_lower.startswith("supert_10_3.0"):
                        tick["supertrend"] = (
                            float(last_row[col]) if not pd.isna(last_row[col]) else None
                        )
                    elif "bbm_20_2" in col_lower:
                        tick["bb_basis"] = (
                            float(last_row[col]) if not pd.isna(last_row[col]) else None
                        )
                    elif "bbu_20_2" in col_lower:
                        tick["bb_upper"] = (
                            float(last_row[col]) if not pd.isna(last_row[col]) else None
                        )
                    elif "bbl_20_2" in col_lower:
                        tick["bb_lower"] = (
                            float(last_row[col]) if not pd.isna(last_row[col]) else None
                        )
        except Exception as e:
            logger.debug(f"Error enriching tick for {symbol}: {e}")

        return tick
