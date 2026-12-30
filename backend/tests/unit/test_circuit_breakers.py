"""Unit tests for unified circuit breakers and graceful degradation."""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.circuit_breaker import (
    CircuitBreaker,
    CircuitOpenError,
    CircuitState,
    all_breaker_snapshots,
    async_call_with_breaker,
    call_with_breaker,
    clear_breakers,
    get_circuit_breaker,
    is_trip_worthy_http_status,
)
from app.core.circuit_breaker import (
    circuit_breakers as resilience_registry,
)
from app.core.metrics import render_metrics
from app.services.ingestion.base import DataUnavailableError


@pytest.fixture(autouse=True)
def _clean_registries():
    clear_breakers()
    resilience_registry.clear()
    yield
    clear_breakers()
    resilience_registry.clear()


def test_state_transitions_closed_open_half_open_closed() -> None:
    now = [100.0]
    cb = CircuitBreaker(
        "test:lifecycle",
        failure_threshold=2,
        recovery_timeout_seconds=10.0,
        clock=lambda: now[0],
    )
    assert cb.state is CircuitState.CLOSED
    cb.ensure_allowed()
    cb.record_failure(RuntimeError("boom 1"))
    assert cb.state is CircuitState.CLOSED
    cb.record_failure(RuntimeError("boom 2"))
    assert cb.state is CircuitState.OPEN

    with pytest.raises(CircuitOpenError) as exc_info:
        cb.ensure_allowed()
    assert exc_info.value.retry_after_seconds == pytest.approx(10.0, abs=0.1)

    now[0] = 111.0
    assert cb.state is CircuitState.HALF_OPEN
    cb.ensure_allowed()
    # Second concurrent probe rejected while HALF_OPEN probe is in flight.
    with pytest.raises(CircuitOpenError):
        cb.ensure_allowed()

    # Probe failure re-opens immediately.
    cb.record_failure(RuntimeError("probe failed"))
    assert cb.state is CircuitState.OPEN

    # Wait again and succeed -> closes.
    now[0] = 122.0
    cb.ensure_allowed()
    cb.record_success()
    assert cb.state is CircuitState.CLOSED
    snap = cb.snapshot()
    assert snap["total_failures"] == 3
    assert snap["total_rejections"] == 2
    assert snap["success_count"] == 1


def test_release_probe_allows_retry_on_client_error() -> None:
    now = [10.0]
    cb = CircuitBreaker(
        "test:probe",
        failure_threshold=1,
        recovery_timeout_seconds=5.0,
        clock=lambda: now[0],
    )
    cb.record_failure("upstream 503")
    assert cb.state is CircuitState.OPEN

    now[0] = 16.0
    cb.ensure_allowed()
    cb.release_probe()
    # Slot freed without reopening or closing.
    assert cb.state is CircuitState.HALF_OPEN
    cb.ensure_allowed()
    cb.record_success()
    assert cb.state is CircuitState.CLOSED


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (200, False),
        (400, False),
        (401, False),
        (403, False),
        (404, False),
        (409, False),
        (422, False),
        (429, True),
        (500, True),
        (502, True),
        (503, True),
        (504, True),
    ],
)
def test_is_trip_worthy_http_status(code: int, expected: bool) -> None:
    assert is_trip_worthy_http_status(code) is expected


def test_call_with_breaker_sync_fallback_and_expected_exceptions() -> None:
    calls = 0

    def _boom():
        nonlocal calls
        calls += 1
        raise TimeoutError("timed out")

    # Non-expected exception propagates and does not trip the breaker.
    with pytest.raises(ValueError):
        call_with_breaker(
            "test:sync",
            lambda: (_ for _ in ()).throw(ValueError("bad input")),
            fallback=lambda: "fallback",
            failure_threshold=1,
            expected_exceptions=(TimeoutError,),
        )
    assert get_circuit_breaker("test:sync").state is CircuitState.CLOSED

    # Expected exception trips breaker and invokes fallback; next call skips downstream.
    assert (
        call_with_breaker(
            "test:sync",
            _boom,
            fallback=lambda: "degraded",
            failure_threshold=1,
            expected_exceptions=(TimeoutError,),
        )
        == "degraded"
    )
    assert calls == 1
    assert get_circuit_breaker("test:sync").state is CircuitState.OPEN
    assert (
        call_with_breaker(
            "test:sync",
            _boom,
            fallback=lambda: "degraded",
            failure_threshold=1,
            expected_exceptions=(TimeoutError,),
        )
        == "degraded"
    )
    assert calls == 1


@pytest.mark.asyncio
async def test_async_call_with_breaker_fallback() -> None:
    calls = 0

    async def _fail():
        nonlocal calls
        calls += 1
        raise ConnectionError("down")

    async def _fallback():
        return {"degraded": True}

    out1 = await async_call_with_breaker(
        "test:async", _fail, fallback=_fallback, failure_threshold=1
    )
    out2 = await async_call_with_breaker(
        "test:async", _fail, fallback=_fallback, failure_threshold=1
    )
    assert out1 == {"degraded": True}
    assert out2 == {"degraded": True}
    assert calls == 1


def test_all_breaker_snapshots_merges_both_registries() -> None:
    b_sync = get_circuit_breaker("provider:shared", failure_threshold=1, recovery_timeout_seconds=30.0)
    b_sync.record_failure("503")
    resilience_registry.get_or_create("provider:shared", failure_threshold=5)
    resilience_registry.get_or_create("provider:only_resilience")
    get_circuit_breaker("email:smtp")

    snaps = all_breaker_snapshots()
    assert set(snaps) == {"email:smtp", "provider:only_resilience", "provider:shared"}
    # Most severe state wins on shared name.
    assert snaps["provider:shared"]["state"] == "open"
    assert snaps["provider:shared"]["total_failures"] == 1


def test_get_circuit_breaker_uses_settings_defaults() -> None:
    fake_settings = SimpleNamespace(
        CIRCUIT_BREAKER_FAILURE_THRESHOLD=7, CIRCUIT_BREAKER_RECOVERY_SECONDS=45.0
    )
    with patch("app.core.config.get_settings", return_value=fake_settings):
        breaker = get_circuit_breaker("test:defaults")
    assert breaker.failure_threshold == 7
    assert breaker.recovery_timeout_seconds == 45.0


def test_metrics_expose_breaker_state_transitions_and_rejections() -> None:
    cb = get_circuit_breaker("test:metrics", failure_threshold=1, recovery_timeout_seconds=30.0)
    cb.record_failure("down")
    with pytest.raises(CircuitOpenError):
        cb.ensure_allowed()
    payload = render_metrics().decode("utf-8")
    assert 'nq_circuit_breaker_state{name="test:metrics"} 1.0' in payload
    assert 'nq_circuit_breaker_transitions_total{name="test:metrics",to_state="open"}' in payload
    assert 'nq_circuit_breaker_rejections_total{name="test:metrics"} 1.0' in payload


def test_indian_stock_api_short_circuits_when_open() -> None:
    from app.services.indian_stock_api import IndianStockAPI

    breaker = get_circuit_breaker(
        "provider:indian_stock_api", failure_threshold=1, recovery_timeout_seconds=30.0
    )
    breaker.record_failure("503")
    with patch.object(IndianStockAPI, "_get_session") as mock_session:
        assert IndianStockAPI.fetch_quote("RELIANCE") is None
        mock_session.assert_not_called()


def test_sentiment_analyzer_degrades_to_stale_cache_when_open() -> None:
    from app.services.sentiment_analyzer import FinBERTSentimentAnalyzer

    analyzer = FinBERTSentimentAnalyzer()
    stale = [{"text": "Cached headline", "date": "", "url": "", "source": "Google News"}]
    analyzer._news_cache["RELIANCE"] = (time.monotonic() - 10_000.0, stale)

    breaker = get_circuit_breaker("news:google_rss", failure_threshold=1, recovery_timeout_seconds=60.0)
    breaker.record_failure("timeout")
    with patch("urllib.request.urlopen") as mock_urlopen:
        assert analyzer.scrape_google_news("RELIANCE") == stale
        mock_urlopen.assert_not_called()

    rss_breaker = get_circuit_breaker("news:rss", failure_threshold=1, recovery_timeout_seconds=60.0)
    rss_breaker.record_failure("timeout")
    with patch("urllib.request.urlopen") as mock_urlopen:
        assert analyzer.scrape_market_news() == []
        mock_urlopen.assert_not_called()


@pytest.mark.asyncio
async def test_binance_and_nse_fail_fast_when_open() -> None:
    from app.services.ingestion.binance_source import BinanceSource
    from app.services.ingestion.nse_source import NSESource

    get_circuit_breaker("provider:binance", failure_threshold=1).record_failure("503")
    with patch("aiohttp.ClientSession") as mock_session:
        with pytest.raises(DataUnavailableError, match="open"):
            await BinanceSource()._get_json("/api/v3/ping")
        mock_session.assert_not_called()

    get_circuit_breaker("provider:nse", failure_threshold=1).record_failure("503")
    with patch("aiohttp.ClientSession") as mock_session:
        with pytest.raises(DataUnavailableError, match="open"):
            await NSESource()._fetch("https://www.nseindia.com/api/quote-equity")
        mock_session.assert_not_called()


@pytest.mark.asyncio
async def test_upstox_profile_degrades_gracefully_when_open() -> None:
    from app.services.upstox_service import UpstoxService

    get_circuit_breaker("upstox:profile", failure_threshold=1).record_failure("503")
    with patch("httpx.AsyncClient") as mock_client:
        assert await UpstoxService.fetch_profile() == {}
        mock_client.assert_not_called()


@pytest.mark.asyncio
async def test_fetch_jwks_serves_stale_keys_when_open() -> None:
    from app.core import security

    stale_jwks = {"keys": [{"kid": "k1", "kty": "EC"}]}
    old_cache = dict(security._jwks_cache)
    old_fetched = security._jwks_fetched_at
    old_last_failure = security._jwks_last_failure
    old_url = security.settings.SUPABASE_URL
    try:
        security._jwks_cache.clear()
        security._jwks_cache.update(stale_jwks)
        security._jwks_fetched_at = 0.0
        security._jwks_last_failure = 0.0
        security.settings.SUPABASE_URL = "https://example.supabase.co"
        get_circuit_breaker("auth:supabase_jwks", failure_threshold=1).record_failure("503")
        with patch("httpx.AsyncClient") as mock_client:
            assert await security._fetch_jwks_async() == stale_jwks
            mock_client.assert_not_called()
    finally:
        security._jwks_cache.clear()
        security._jwks_cache.update(old_cache)
        security._jwks_fetched_at = old_fetched
        security._jwks_last_failure = old_last_failure
        security.settings.SUPABASE_URL = old_url


@pytest.mark.asyncio
async def test_supabase_request_does_not_trip_on_400_but_trips_on_503() -> None:
    from app.api.v1.auth import _supabase_request

    fake_client = MagicMock()
    resp_400 = SimpleNamespace(status_code=400)
    resp_503 = SimpleNamespace(status_code=503)
    fake_client.request = AsyncMock(side_effect=[resp_400, resp_503, resp_503, resp_503, resp_503, resp_503])

    with patch("app.core.http_client.get_http_client", return_value=fake_client):
        await _supabase_request("POST", "https://example.supabase.co/auth/v1/token")
        assert get_circuit_breaker("auth:supabase").state is CircuitState.CLOSED
        for _ in range(5):
            await _supabase_request("POST", "https://example.supabase.co/auth/v1/token")
        assert get_circuit_breaker("auth:supabase").state is CircuitState.OPEN
        with pytest.raises(CircuitOpenError):
            await _supabase_request("POST", "https://example.supabase.co/auth/v1/token")
