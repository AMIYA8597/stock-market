"""Unit tests for Sentry scrubbing, DLQ/idempotency metrics, and scheduled recovery."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.celery_app import celery_app
from app.core.dlq import purge_dlq_entry, push_to_dlq
from app.core.idempotency import (
    _record_outcome,
)
from app.core.metrics import render_metrics
from app.main import _scrub_sentry_event


def test_scrub_sentry_event_redacts_headers_and_sensitive_body_fields() -> None:
    event = {
        "message": "Failed with Bearer eyJhbGciOiJIUzI1NiJ9.abc.def",
        "request": {
            "headers": {
                "Authorization": "Bearer secret-jwt",
                "Proxy-Authorization": "Basic abc",
                "Cookie": "session=xyz",
                "X-API-Key": "nk_live_123",
                "X-Metrics-Token": "mt_secret",
                "X-Razorpay-Signature": "sig_hex",
                "X-CSRF-Token": "csrf_abc",
                "Content-Type": "application/json",
            },
            "data": {
                "email": "user@example.com",
                "password": "my-secret-password",
                "otp": "123456",
                "api_key": "sk_123",
                "razorpay_signature": "sig",
                "symbol": "RELIANCE",
            },
        },
    }
    scrubbed = _scrub_sentry_event(event, {})
    headers = scrubbed["request"]["headers"]
    assert headers["Authorization"] == "[REDACTED]"
    assert headers["Proxy-Authorization"] == "[REDACTED]"
    assert headers["Cookie"] == "[REDACTED]"
    assert headers["X-API-Key"] == "[REDACTED]"
    assert headers["X-Metrics-Token"] == "[REDACTED]"
    assert headers["X-Razorpay-Signature"] == "[REDACTED]"
    assert headers["X-CSRF-Token"] == "[REDACTED]"
    assert headers["Content-Type"] == "application/json"

    data = scrubbed["request"]["data"]
    assert data["email"] == "user@example.com"
    assert data["symbol"] == "RELIANCE"
    assert data["password"] == "[REDACTED]"
    assert data["otp"] == "[REDACTED]"
    assert data["api_key"] == "[REDACTED]"
    assert data["razorpay_signature"] == "[REDACTED]"
    assert "eyJhbGciOiJIUzI1NiJ9" not in scrubbed["message"]


@pytest.mark.asyncio
async def test_dlq_push_and_purge_update_prometheus_metrics() -> None:
    fake_redis = MagicMock()
    fake_redis.setex = AsyncMock()
    fake_redis.lpush = AsyncMock()
    fake_redis.ltrim = AsyncMock()
    fake_redis.llen = AsyncMock(side_effect=[1, 0])
    fake_redis.get = AsyncMock(return_value='{"id":"e1","queue":"email"}')
    fake_redis.delete = AsyncMock()
    fake_redis.lrem = AsyncMock()

    await push_to_dlq(
        task_name="send_otp_email",
        queue="email",
        task_id=str(uuid.uuid4()),
        kwargs={"password": "secret", "email": "a@b.com"},
        error="SMTP down",
        retries=3,
        redis_client=fake_redis,
    )
    payload_after_push = render_metrics().decode("utf-8")
    assert 'nq_dlq_pushes_total{queue="email",task="send_otp_email"}' in payload_after_push
    assert "nq_dlq_depth 1.0" in payload_after_push

    await purge_dlq_entry("e1", redis_client=fake_redis)
    payload_after_purge = render_metrics().decode("utf-8")
    assert "nq_dlq_depth 0.0" in payload_after_purge


def test_idempotency_metrics_emitted_in_prometheus_scrape() -> None:
    for outcome in ("claimed", "replay", "conflict_409", "mismatch_422", "aborted"):
        _record_outcome(outcome)
    payload = render_metrics().decode("utf-8")
    for outcome in ("claimed", "replay", "conflict_409", "mismatch_422", "aborted"):
        assert f'nq_idempotency_events_total{{outcome="{outcome}"}}' in payload


def test_celery_schedules_idempotency_maintenance_task() -> None:
    assert "app.tasks.maintenance_tasks" in celery_app.conf.include
    assert "purge-expired-idempotency-keys-hourly" in celery_app.conf.beat_schedule
    entry = celery_app.conf.beat_schedule["purge-expired-idempotency-keys-hourly"]
    assert entry["task"] == "purge_expired_idempotency_keys"
    assert entry["schedule"] == 3600.0
    assert celery_app.conf.task_routes["purge_expired_idempotency_keys"] == {"queue": "default"}


@pytest.mark.asyncio
async def test_maintenance_task_calls_purge_helper() -> None:
    from app.tasks import maintenance_tasks

    mock_session = AsyncMock()
    mock_cm = MagicMock()
    mock_cm.__aenter__ = AsyncMock(return_value=mock_session)
    mock_cm.__aexit__ = AsyncMock(return_value=None)

    with (
        patch.object(maintenance_tasks, "async_session_factory", return_value=mock_cm),
        patch.object(
            maintenance_tasks, "purge_expired_idempotency_keys", AsyncMock(return_value=42)
        ) as mock_purge,
    ):
        deleted = await maintenance_tasks._purge_expired_idempotency_keys_async(batch_size=500)

    assert deleted == 42
    mock_purge.assert_awaited_once_with(mock_session, batch_size=500)


def test_metrics_endpoint_fails_closed_in_production() -> None:
    from starlette.requests import Request

    from app.core.metrics import metrics_response, verify_metrics_token

    def _make_req(headers: list[tuple[bytes, bytes]]) -> Request:
        return Request({"type": "http", "method": "GET", "path": "/metrics", "headers": headers})

    # Unset token in production -> 503 fail closed
    resp_missing = metrics_response(_make_req([]), enabled=True, token="", fail_closed=True)
    assert resp_missing.status_code == 503
    assert verify_metrics_token(_make_req([]), "", fail_closed=True) is False

    # Wrong/missing header -> 401
    resp_unauth = metrics_response(_make_req([]), enabled=True, token="secret-tok", fail_closed=True)
    assert resp_unauth.status_code == 401
    resp_bad = metrics_response(
        _make_req([(b"authorization", b"Bearer wrong-tok")]),
        enabled=True,
        token="secret-tok",
        fail_closed=True,
    )
    assert resp_bad.status_code == 401

    # Valid Bearer token -> 200
    resp_ok = metrics_response(
        _make_req([(b"authorization", b"Bearer secret-tok")]),
        enabled=True,
        token="secret-tok",
        fail_closed=True,
    )
    assert resp_ok.status_code == 200
    assert b"nq_http_requests_total" in resp_ok.body
