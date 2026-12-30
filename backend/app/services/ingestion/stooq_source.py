"""Stooq market data provider."""

import asyncio
import csv
import io
import logging
from datetime import UTC, datetime

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from app.core.circuit_breaker import (
    CircuitOpenError,
    get_circuit_breaker,
    is_trip_worthy_http_status,
)
from app.core.http_client import build_timeout, get_http_client
from app.services.ingestion.base import (
    DataUnavailableError,
    Interval,
    MarketDataProvider,
    OHLCVBar,
    Quote,
    RateLimitExceededError,
)

logger = logging.getLogger(__name__)


class StooqProvider(MarketDataProvider):
    """Stooq provider implementation."""

    name = "stooq"

    def __init__(self, timeout: int = 15):
        total = max(1.0, float(timeout))
        self.timeout_seconds = total
        self.timeout = httpx.Timeout(
            total,
            connect=min(5.0, total),
            read=min(10.0, total),
            pool=min(5.0, total),
        )

    @retry(
        retry=retry_if_exception_type((httpx.HTTPError, asyncio.TimeoutError)),
        stop=stop_after_attempt(3),
        wait=wait_exponential_jitter(initial=1, max=10, jitter=2),
        reraise=True,
    )
    async def _fetch_csv(self, url: str) -> str:
        breaker = get_circuit_breaker("provider:stooq")
        try:
            breaker.ensure_allowed()
        except CircuitOpenError as exc:
            raise DataUnavailableError(str(exc)) from exc
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
        client = get_http_client()
        try:
            response = await client.get(
                url,
                headers=headers,
                timeout=build_timeout(self.timeout_seconds, connect_seconds=5.0),
            )
            if response.status_code == 429:
                breaker.record_failure(f"HTTP 429 from {self.name}")
                raise RateLimitExceededError(f"{self.name} rate limit exceeded.")
            if response.status_code >= 400:
                if is_trip_worthy_http_status(response.status_code):
                    breaker.record_failure(f"HTTP {response.status_code} from {self.name}")
                else:
                    breaker.release_probe()
                raise DataUnavailableError(f"{self.name} returned {response.status_code}")
            breaker.record_success()
            return response.text
        except (RateLimitExceededError, DataUnavailableError):
            raise
        except (TimeoutError, httpx.HTTPError) as exc:
            breaker.record_failure(exc)
            raise
        except Exception as exc:
            breaker.record_failure(exc)
            raise DataUnavailableError(f"{self.name} request failed: {exc}") from exc

    def _map_symbol(self, symbol: str) -> str:
        from app.data_platform.symbols import normalize_symbol
        from app.services.stock_universe import ALL_STOCKS

        raw = symbol.upper().strip()
        if raw in ("^NSEI", "^BSESN"):
            return raw

        canonical, exchange = normalize_symbol(raw)
        if exchange in ("XNSE", "XBOM"):
            stem = raw.rsplit(".", 1)[0] if canonical.isdigit() and "." in raw else canonical
            return f"{stem}.IN"

        if "." not in raw:
            if raw in ALL_STOCKS:
                return f"{raw}.IN"
            return f"{raw}.US"
        return raw

    async def get_quote(self, symbol: str) -> Quote:
        # Stooq doesn't provide a direct JSON quote API. We parse the latest daily bar.
        from urllib.parse import quote

        stooq_symbol = self._map_symbol(symbol)
        url = f"https://stooq.com/q/d/l/?s={quote(stooq_symbol, safe='.')}&f=sd2t2ohlcv&a=dn"
        try:
            csv_data = await self._fetch_csv(url)
            f = io.StringIO(csv_data)
            reader = list(csv.DictReader(f))
            if not reader or "Date" not in reader[0]:
                raise DataUnavailableError(f"No quote data for {symbol}")

            row = reader[0]
            price = float(row["Close"])
            # We don't have previous close easily without looking at row[1], assuming reader has at least 2
            prev_price = float(reader[1]["Close"]) if len(reader) > 1 else price

            return Quote(
                symbol=symbol,
                price=price,
                change=price - prev_price,
                change_pct=((price / prev_price) - 1) * 100 if prev_price else 0.0,
                volume=float(row.get("Volume", 0.0) or 0.0),
                timestamp=datetime.now(UTC),
            )
        except Exception as e:
            raise DataUnavailableError(f"{self.name} quote failed: {e}") from e

    async def get_ohlcv(
        self, symbol: str, interval: Interval, start: datetime, end: datetime
    ) -> list[OHLCVBar]:
        if interval != "1d":
            # Stooq free CSV endpoint only supports daily data
            return []

        from urllib.parse import quote

        stooq_symbol = self._map_symbol(symbol)
        url = f"https://stooq.com/q/d/l/?s={quote(stooq_symbol, safe='.')}&f=sd2t2ohlcv&a=dn"

        try:
            csv_data = await self._fetch_csv(url)
            f = io.StringIO(csv_data)
            reader = csv.DictReader(f)

            if not reader.fieldnames or "Date" not in reader.fieldnames:
                return []

            bars: list[OHLCVBar] = []
            for row in reader:
                try:
                    dt = datetime.strptime(row["Date"], "%Y-%m-%d").replace(tzinfo=UTC)
                    start_tz = (
                        start.replace(tzinfo=UTC) if start.tzinfo is None else start.astimezone(UTC)
                    )
                    end_tz = end.replace(tzinfo=UTC) if end.tzinfo is None else end.astimezone(UTC)

                    if not (start_tz <= dt <= end_tz):
                        continue

                    bars.append(
                        OHLCVBar(
                            time=dt,
                            open=float(row["Open"]),
                            high=float(row["High"]),
                            low=float(row["Low"]),
                            close=float(row["Close"]),
                            volume=float(row.get("Volume", 0.0) or 0.0),
                            adjusted_close=None,
                            interval=interval,
                        )
                    )
                except Exception:
                    continue
            bars.reverse()
            return bars
        except Exception as e:
            raise DataUnavailableError(f"{self.name} ohlcv failed for {symbol}: {e}") from e

    async def get_universe(self) -> list[dict]:
        return []

    async def health(self) -> dict:
        try:
            await self.get_quote("^NSEI")
            return {"status": "ok", "provider": self.name}  # honesty: allow (only reached after a real successful probe above)
        except Exception as e:
            return {"status": "down", "provider": self.name, "error": str(e)}
