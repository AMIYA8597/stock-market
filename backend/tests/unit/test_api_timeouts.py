"""Unit tests enforcing explicit connect/read/statement timeouts across HTTP, DB, and SDK calls."""

from __future__ import annotations

from unittest.mock import patch

import httpx
import pytest

from app.core.http_client import (
    DEFAULT_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_POOL_TIMEOUT_SECONDS,
    DEFAULT_TIMEOUT_SECONDS,
    build_timeout,
    close_http_clients,
    get_http_client,
)
from app.database.connection import _get_engine_kwargs
from app.services.ingestion.binance_source import BinanceSource
from app.services.ingestion.nse_source import NSESource
from app.services.ingestion.stooq_source import StooqProvider
from app.services.ingestion.upstox_source import UpstoxSource
from app.services.market_data_service import MarketDataService
from app.tasks import prediction_tasks


def test_build_timeout_sets_all_explicit_bounds() -> None:
    t = build_timeout(12.0, connect_seconds=4.0, pool_seconds=3.0)
    assert isinstance(t, httpx.Timeout)
    assert t.connect == 4.0
    assert t.read == 12.0
    assert t.write == 12.0
    assert t.pool == 3.0

    # Clamps connect/pool down when total timeout is smaller
    short = build_timeout(2.0, connect_seconds=5.0, pool_seconds=5.0)
    assert short.connect == 2.0
    assert short.read == 2.0
    assert short.pool == 2.0


@pytest.mark.asyncio
async def test_shared_http_client_has_explicit_timeouts() -> None:
    await close_http_clients()
    client = get_http_client()
    try:
        assert client.timeout.connect == DEFAULT_CONNECT_TIMEOUT_SECONDS
        assert client.timeout.read == DEFAULT_TIMEOUT_SECONDS
        assert client.timeout.write == DEFAULT_TIMEOUT_SECONDS
        assert client.timeout.pool == DEFAULT_POOL_TIMEOUT_SECONDS
    finally:
        await close_http_clients()


def test_provider_sources_set_explicit_aiohttp_connect_and_read_timeouts() -> None:
    for provider in (
        BinanceSource(timeout=15),
        NSESource(timeout=30),
        UpstoxSource(token="dummy", timeout=15),
    ):
        assert provider.timeout.total is not None and provider.timeout.total > 0
        assert provider.timeout.connect is not None and provider.timeout.connect <= 5.0
        assert provider.timeout.sock_read is not None and provider.timeout.sock_read <= 15.0

    stooq = StooqProvider(timeout=15)
    assert stooq.timeout.connect is not None and stooq.timeout.connect <= 5.0
    assert stooq.timeout.read is not None and stooq.timeout.read <= 15.0


def test_market_data_service_session_enforces_default_connect_read_timeout() -> None:
    MarketDataService._session = None
    session = MarketDataService.get_session()
    adapter = session.get_adapter("https://example.com")
    assert adapter._default_timeout == (5.0, 10.0)  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_download_raw_enforces_timeout() -> None:
    captured_timeouts: list[float | None] = []

    async def _fake_wait_for(coro, timeout=None):
        captured_timeouts.append(timeout)
        coro.close()
        raise TimeoutError("timed out")

    with patch("app.services.market_data_service.asyncio.wait_for", side_effect=_fake_wait_for):
        with pytest.raises(TimeoutError):
            await MarketDataService.download_raw("RELIANCE.NS", "2026-01-01", "2026-01-10", "1d")
    assert captured_timeouts == [20.0]


def test_async_postgres_engine_kwargs_set_timeouts() -> None:
    kwargs = _get_engine_kwargs("postgresql+asyncpg://user:pass@localhost:5432/testdb")
    connect_args = kwargs["connect_args"]
    assert connect_args["timeout"] == 10.0
    assert connect_args["command_timeout"] >= 1.0
    assert int(connect_args["server_settings"]["statement_timeout"]) >= 1000
    assert connect_args["server_settings"]["lock_timeout"] == "5000"


def test_sync_prediction_engine_sets_postgres_timeouts() -> None:
    from types import SimpleNamespace

    captured: dict = {}

    def _fake_create_engine(url: str, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return object()

    fake_settings = SimpleNamespace(
        DATABASE_URL="postgresql+asyncpg://user:pass@localhost:5432/testdb",
        DB_STATEMENT_TIMEOUT_MS=15000,
        DB_POOL_TIMEOUT=10,
    )
    prediction_tasks._SYNC_ENGINE = None
    with (
        patch("sqlalchemy.create_engine", side_effect=_fake_create_engine),
        patch("app.core.config.get_settings", return_value=fake_settings),
    ):
        prediction_tasks._get_sync_engine()
    prediction_tasks._SYNC_ENGINE = None

    assert captured["url"].startswith("postgresql+psycopg2://")
    assert captured["kwargs"]["pool_timeout"] == 10
    connect_args = captured["kwargs"]["connect_args"]
    assert connect_args["connect_timeout"] == 10
    assert connect_args["options"] == "-c statement_timeout=15000"
