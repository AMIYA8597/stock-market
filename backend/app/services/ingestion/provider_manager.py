"""Provider manager orchestrating failover and caching for market data."""

import asyncio
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.background import spawn_once
from app.core.config import get_settings
from app.core.metrics import record_provider_call
from app.core.circuit_breaker import CircuitOpenError, circuit_breakers
from app.database.redis_client import cache_get, cache_set, get_redis_client
from app.services.ingestion.base import (
    DataUnavailableError,
    Interval,
    OHLCVBar,
    ProviderError,
    Quote,
)
from app.services.ingestion.binance_source import BinanceSource
from app.services.ingestion.nse_source import NSESource
from app.services.ingestion.stooq_source import StooqProvider
from app.services.ingestion.upstox_source import UpstoxSource
from app.services.ingestion.yfinance_source import YFinanceProvider

logger = logging.getLogger(__name__)


def _default_equity_providers() -> list:
    # Upstox first when configured: it's the official exchange-fed source
    # for this app's NSE universe, with yfinance/NSE/stooq as fallback for
    # any instrument Upstox hasn't been mapped for yet (see
    # app/tasks/upstox_instrument_tasks.py) or if it errors/rate-limits.
    settings = get_settings()
    providers: list = []
    if settings.UPSTOX_ENABLED:
        providers.append(UpstoxSource())
    providers.extend([YFinanceProvider(), NSESource(), StooqProvider()])
    return providers


class ProviderManager:
    """Orchestrates market data providers with failover and cache-aside logic.

    Pass `providers` to build a manager for a different asset class (see
    `crypto_provider_manager` below) -- everything else (caching, failover,
    health checks) is asset-class-agnostic.
    """

    def __init__(self, providers: list | None = None):
        self.providers = providers if providers is not None else _default_equity_providers()
        # TTL definitions (seconds)
        self.ttls = {"quote": 10, "intraday": 60, "daily": 24 * 60 * 60, "index": 30}

    async def get_quote(self, symbol: str) -> Quote:
        """Fetch quote with cache and failover."""
        redis = await get_redis_client()
        cache_key = f"market:quote:{symbol}"

        # Check cache
        cached = await cache_get(redis, cache_key)
        if cached:
            # We enforce stale-while-revalidate pattern
            as_of = (
                datetime.fromisoformat(cached["as_of"])
                if isinstance(cached["as_of"], str)
                else cached["as_of"]
            )
            if (datetime.now(UTC) - as_of).total_seconds() > self.ttls["quote"]:
                # Stale: kick off background refresh, return stale for now
                spawn_once(f"refresh:{cache_key}", self._fetch_and_cache_quote(symbol, cache_key))
            return Quote(
                symbol=cached["symbol"],
                price=cached["price"],
                change=cached["change"],
                change_pct=cached["change_pct"],
                volume=cached["volume"],
                timestamp=as_of,
            )

        # Cache miss, fetch synchronous
        return await self._fetch_and_cache_quote(symbol, cache_key)

    async def _fetch_and_cache_quote(self, symbol: str, cache_key: str) -> Quote:
        settings = get_settings()
        redis = await get_redis_client()
        for provider in self.providers:
            breaker = circuit_breakers.get_or_create(
                f"provider:{provider.name}",
                failure_threshold=settings.CIRCUIT_BREAKER_FAILURE_THRESHOLD,
                recovery_timeout=settings.CIRCUIT_BREAKER_RECOVERY_SECONDS,
            )
            start = time.perf_counter()
            try:
                quote = await breaker.call(lambda p=provider: p.get_quote(symbol))
                record_provider_call(
                    provider.name, "quote", "success", time.perf_counter() - start
                )
                # Cache it
                await cache_set(
                    redis,
                    cache_key,
                    {
                        "symbol": quote.symbol,
                        "price": quote.price,
                        "change": quote.change,
                        "change_pct": quote.change_pct,
                        "volume": quote.volume,
                        "as_of": quote.timestamp.isoformat(),
                        "source": provider.name,
                    },
                    ttl=timedelta(days=1),
                )  # Keep physically cached for 1 day, stale after 10s
                return quote
            except CircuitOpenError as e:
                record_provider_call(provider.name, "quote", "circuit_open", 0.0)
                logger.warning(f"{provider.name} circuit open for quote {symbol}: {e}")
            except ProviderError as e:
                record_provider_call(
                    provider.name, "quote", "error", time.perf_counter() - start
                )
                logger.warning(f"{provider.name} failed quote for {symbol}: {e}")
            except Exception as e:
                record_provider_call(
                    provider.name, "quote", "unexpected_error", time.perf_counter() - start
                )
                logger.error(f"{provider.name} unexpected error on quote {symbol}: {e}")

        raise DataUnavailableError(f"All providers failed to fetch quote for {symbol}")

    async def get_ohlcv(
        self, symbol: str, interval: Interval, start: datetime, end: datetime
    ) -> list[OHLCVBar]:
        """Fetch OHLCV with cache and failover."""
        redis = await get_redis_client()
        cache_key = f"market:ohlcv:{symbol}:{interval}:{start.date()}:{end.date()}"

        cached = await cache_get(redis, cache_key)
        ttl_seconds = self.ttls["daily"] if interval == "1d" else self.ttls["intraday"]

        if cached:
            as_of = datetime.fromisoformat(cached["as_of"])
            if (datetime.now(UTC) - as_of).total_seconds() > ttl_seconds:
                spawn_once(
                    f"refresh:{cache_key}",
                    self._fetch_and_cache_ohlcv(symbol, interval, start, end, cache_key),
                )

            bars = []
            for b in cached["bars"]:
                bars.append(
                    OHLCVBar(
                        time=datetime.fromisoformat(b["time"]),
                        open=b["open"],
                        high=b["high"],
                        low=b["low"],
                        close=b["close"],
                        volume=b["volume"],
                        adjusted_close=b.get("adjusted_close"),
                        interval=interval,
                    )
                )
            return bars

        return await self._fetch_and_cache_ohlcv(symbol, interval, start, end, cache_key)

    async def _fetch_and_cache_ohlcv(
        self, symbol: str, interval: Interval, start: datetime, end: datetime, cache_key: str
    ) -> list[OHLCVBar]:
        settings = get_settings()
        redis = await get_redis_client()
        for provider in self.providers:
            breaker = circuit_breakers.get_or_create(
                f"provider:{provider.name}",
                failure_threshold=settings.CIRCUIT_BREAKER_FAILURE_THRESHOLD,
                recovery_timeout=settings.CIRCUIT_BREAKER_RECOVERY_SECONDS,
            )
            t0 = time.perf_counter()
            try:
                bars = await breaker.call(
                    lambda p=provider: p.get_ohlcv(symbol, interval, start, end)
                )
                duration = time.perf_counter() - t0
                if not bars:
                    record_provider_call(provider.name, "ohlcv", "empty", duration)
                    continue
                record_provider_call(provider.name, "ohlcv", "success", duration)
                # Cache it
                cached_bars = []
                for b in bars:
                    cached_bars.append(
                        {
                            "time": b.time.isoformat(),
                            "open": b.open,
                            "high": b.high,
                            "low": b.low,
                            "close": b.close,
                            "volume": b.volume,
                            "adjusted_close": b.adjusted_close,
                        }
                    )

                await cache_set(
                    redis,
                    cache_key,
                    {
                        "bars": cached_bars,
                        "as_of": datetime.now(UTC).isoformat(),
                        "source": provider.name,
                    },
                    ttl=timedelta(days=7),
                )  # physical ttl
                return bars
            except CircuitOpenError as e:
                record_provider_call(provider.name, "ohlcv", "circuit_open", 0.0)
                logger.warning(f"{provider.name} circuit open for ohlcv {symbol}: {e}")
            except ProviderError as e:
                record_provider_call(provider.name, "ohlcv", "error", time.perf_counter() - t0)
                logger.warning(f"{provider.name} failed ohlcv for {symbol}: {e}")
            except Exception as e:
                record_provider_call(
                    provider.name, "ohlcv", "unexpected_error", time.perf_counter() - t0
                )
                logger.error(f"{provider.name} unexpected error on ohlcv {symbol}: {e}")

        raise DataUnavailableError(f"All providers failed to fetch OHLCV for {symbol}")

    async def get_providers_health(self) -> dict[str, Any]:
        """Health check for all providers."""
        tasks = [p.health() for p in self.providers]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        health_data = {}
        for p, res in zip(self.providers, results, strict=False):
            if isinstance(res, Exception):
                health_data[p.name] = {"status": "down", "error": str(res)}
            else:
                health_data[p.name] = res
        return health_data


provider_manager = ProviderManager()
crypto_provider_manager = ProviderManager(providers=[BinanceSource()])
