import logging
import time

import pandas as pd
from app.core.resilience import CircuitOpenError, circuit_breakers

from app.core.config import get_settings
from app.core.metrics import record_provider_call
from app.data_platform.providers.base import BaseProvider, ProviderError

logger = logging.getLogger(__name__)


class ProviderChain:
    """Manages fallback logic and circuit breakers across multiple providers."""

    def __init__(self, providers: list[BaseProvider]):
        self.providers = providers

    async def fetch_eod_with_fallback(
        self, canonical_symbol: str, exchange: str, start_date: str, end_date: str
    ) -> pd.DataFrame:
        settings = get_settings()
        last_error = None
        for i, provider in enumerate(self.providers):
            if "eod" not in provider.capabilities():
                continue

            breaker = circuit_breakers.get_or_create(
                f"provider:{provider.name}",
                failure_threshold=settings.CIRCUIT_BREAKER_FAILURE_THRESHOLD,
                recovery_timeout=settings.CIRCUIT_BREAKER_RECOVERY_SECONDS,
            )
            start = time.perf_counter()
            try:
                df = await breaker.call(
                    lambda p=provider: p.fetch_eod(
                        canonical_symbol, exchange, start_date, end_date
                    )
                )
                duration = time.perf_counter() - start
                if not df.empty:
                    record_provider_call(provider.name, "eod", "success", duration)
                    df["provider"] = provider.name
                    df["substituted"] = i > 0  # True if fallback was used
                    return df
                record_provider_call(provider.name, "eod", "empty", duration)
            except CircuitOpenError as e:
                record_provider_call(provider.name, "eod", "circuit_open", 0.0)
                logger.warning(f"{provider.name} circuit open for {canonical_symbol}: {e}")
                last_error = e
                continue
            except ProviderError as e:
                record_provider_call(provider.name, "eod", "error", time.perf_counter() - start)
                logger.warning(f"{provider.name} failed to fetch EOD for {canonical_symbol}: {e}")
                last_error = e
                continue

        raise ProviderError(f"All providers failed for {canonical_symbol}. Last error: {last_error}")
