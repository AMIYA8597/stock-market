import asyncio
import logging
from datetime import UTC, datetime

import pandas as pd
import yfinance as yf

from app.core.circuit_breaker import CircuitOpenError, get_circuit_breaker
from app.services.ingestion.base import (
    DataUnavailableError,
    Interval,
    MarketDataProvider,
    OHLCVBar,
    Quote,
)

logger = logging.getLogger(__name__)

_YF_INTERVAL_MAP: dict[Interval, str] = {
    "1m": "1m",
    "5m": "5m",
    "15m": "15m",
    "1h": "60m",
    "1d": "1d",
}


def _to_yfinance_symbol(symbol: str) -> str:
    """Map a canonical/raw symbol to its Yahoo Finance ticker.

    This pipeline's own universe ingestion (NSESource.get_universe())
    already establishes the convention: a bare NSE equity canonical
    symbol (e.g. "RELIANCE") maps to "{symbol}.NS" on Yahoo Finance.
    Indices (^NSEI), FX pairs (USDINR=X), and any symbol that already
    carries an explicit suffix (e.g. "RELIANCE.NS", "RELIANCE.BO") are
    passed through unchanged.

    Previously this normalization was dead code: the condition guarding
    it was `not symbol.endswith("")`, which is always False (every
    string ends with the empty string), so the bare canonical symbol
    was always sent to Yahoo Finance as-is - which does not resolve for
    NSE equities without the .NS suffix.
    """
    if "^" in symbol or "=" in symbol or "." in symbol:
        return symbol
    return f"{symbol}.NS"


class YFinanceProvider(MarketDataProvider):
    """Yahoo Finance provider implementation."""

    name = "yfinance"

    def __init__(self, timeout: int = 15):
        self.timeout = timeout

    async def get_quote(self, symbol: str) -> Quote:
        breaker = get_circuit_breaker("provider:yfinance")
        try:
            breaker.ensure_allowed()
        except CircuitOpenError as exc:
            raise DataUnavailableError(str(exc)) from exc
        yf_symbol = _to_yfinance_symbol(symbol)
        try:
            def _fetch():
                ticker = yf.Ticker(yf_symbol)
                return ticker.info

            info = await asyncio.wait_for(asyncio.to_thread(_fetch), timeout=float(self.timeout))
            if not info or 'regularMarketPrice' not in info and 'currentPrice' not in info:
                # Try getting last day data
                def _fetch_hist():
                    return yf.download(
                        yf_symbol,
                        period="1d",
                        progress=False,
                        timeout=float(self.timeout),
                    )
                df = await asyncio.wait_for(
                    asyncio.to_thread(_fetch_hist), timeout=float(self.timeout)
                )
                if df.empty:
                    breaker.release_probe()
                    raise DataUnavailableError(f"No quote data for {symbol}")
                price = float(df['Close'].iloc[-1].item() if hasattr(df['Close'].iloc[-1], 'item') else df['Close'].iloc[-1])
                prev_price = float(df['Open'].iloc[-1].item() if hasattr(df['Open'].iloc[-1], 'item') else df['Open'].iloc[-1])
                breaker.record_success()
                return Quote(
                    symbol=symbol,
                    price=price,
                    change=price - prev_price,
                    change_pct=((price / prev_price) - 1) * 100 if prev_price else 0.0,
                    volume=float(df['Volume'].iloc[-1].item() if hasattr(df['Volume'].iloc[-1], 'item') else df['Volume'].iloc[-1]),
                    timestamp=datetime.now(UTC),
                )

            price = float(info.get('currentPrice') or info.get('regularMarketPrice') or 0.0)
            prev_price = float(info.get('previousClose') or price)
            breaker.record_success()

            return Quote(
                symbol=symbol,
                price=price,
                change=price - prev_price,
                change_pct=((price / prev_price) - 1) * 100 if prev_price else 0.0,
                volume=float(info.get('regularMarketVolume') or info.get('volume') or 0.0),
                timestamp=datetime.now(UTC),
            )
        except DataUnavailableError:
            raise
        except Exception as e:
            breaker.record_failure(e)
            raise DataUnavailableError(f"{self.name} quote failed: {e}") from e

    async def get_ohlcv(
        self, symbol: str, interval: Interval, start: datetime, end: datetime
    ) -> list[OHLCVBar]:
        breaker = get_circuit_breaker("provider:yfinance")
        try:
            breaker.ensure_allowed()
        except CircuitOpenError as exc:
            raise DataUnavailableError(str(exc)) from exc
        yf_symbol = _to_yfinance_symbol(symbol)
        y_interval = _YF_INTERVAL_MAP[interval]

        try:
            def _fetch():
                # yfinance expects naive strings or specific date formats
                s_str = start.strftime("%Y-%m-%d")
                e_str = end.strftime("%Y-%m-%d")
                return yf.download(
                    yf_symbol,
                    start=s_str,
                    end=e_str,
                    interval=y_interval,
                    progress=False,
                    timeout=float(self.timeout),
                )

            df = await asyncio.wait_for(asyncio.to_thread(_fetch), timeout=float(self.timeout))
            breaker.record_success()
            if df.empty:
                return []

            def _get_val(row, col):
                # Extract a scalar value from a (possibly multi-index) column.
                if col in row:
                    val = row[col]
                    if hasattr(val, 'item'):
                        val = val.item()  # Handle numpy types or Series
                    # If it's a pandas Series (because of MultiIndex), take the first value
                    if hasattr(val, 'iloc'):
                        val = val.iloc[0]
                    return float(val) if not pd.isna(val) else 0.0
                return 0.0

            bars = []
            # yfinance returns multi-index columns if downloading multiple, but we only request one.
            # However, in newer yfinance versions, it sometimes still returns multi-index columns.
            for idx, row in df.iterrows():
                dt = idx.to_pydatetime()
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=UTC)

                open_p = _get_val(row, 'Open')
                close_p = _get_val(row, 'Close')
                if open_p == 0.0 or close_p == 0.0:
                    continue

                bars.append(
                    OHLCVBar(
                        time=dt,
                        open=open_p,
                        high=_get_val(row, 'High'),
                        low=_get_val(row, 'Low'),
                        close=close_p,
                        volume=_get_val(row, 'Volume'),
                        adjusted_close=_get_val(row, 'Adj Close') if 'Adj Close' in row else close_p,
                        interval=interval,
                    )
                )
            return bars
        except Exception as e:
            breaker.record_failure(e)
            raise DataUnavailableError(f"{self.name} ohlcv failed for {symbol}: {e}") from e

    async def get_universe(self) -> list[dict]:
        return []

    async def health(self) -> dict:
        try:
            await self.get_quote("^NSEI")
            return {"status": "ok", "provider": self.name}  # honesty: allow (only reached after a real successful probe above)
        except Exception as e:
            return {"status": "down", "provider": self.name, "error": str(e)}
