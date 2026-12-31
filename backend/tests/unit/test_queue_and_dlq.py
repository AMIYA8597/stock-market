"""Unit tests for queue offloading, retry backoff, and dead-letter handling."""

from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.celery_app import celery_app
from app.core.dlq import (
    get_dlq_entry,
    list_dlq_entries,
    purge_dlq_entry,
    push_to_dlq,
    requeue_dlq_entry,
)
from app.database.redis_client import InMemoryCache
from app.tasks.base import RetryingDLQTask


def test_celery_includes_and_routes_all_new_queues():
    includes = set(celery_app.conf.include or [])
    for mod in (
        "app.tasks.ai_tasks",
        "app.tasks.email_tasks",
        "app.tasks.export_tasks",
        "app.tasks.media_tasks",
        "app.tasks.upstox_instrument_tasks",
        "app.tasks.webhook_tasks",
    ):
        assert mod in includes, f"Missing {mod} in celery_app include"

    routes = celery_app.conf.task_routes or {}
    assert routes["app.tasks.email_tasks.*"]["queue"] == "email"
    assert routes["app.tasks.webhook_tasks.*"]["queue"] == "webhooks"
    assert routes["app.tasks.export_tasks.*"]["queue"] == "exports"
    assert routes["app.tasks.media_tasks.*"]["queue"] == "media"
    assert routes["app.tasks.ai_tasks.*"]["queue"] == "ml"
    assert routes["market_data.sync_upstox_instruments"]["queue"] == "ingestion"

    beat = celery_app.conf.beat_schedule or {}
    assert "sweep-stuck-email-jobs-every-5-min" in beat
    assert "sweep-pending-payment-events-every-5-min" in beat


async def test_dlq_push_redact_list_and_purge():
    redis = InMemoryCache()
    record = await push_to_dlq(
        task_name="app.tasks.email_tasks.send_otp_email_task",
        queue="email",
        task_id="task-123",
        args=("user@example.com", "123456"),
        kwargs={"code": "999999", "api_secret": "shhh", "purpose": "signup"},
        error="SMTPException: boom",
        retries=5,
        redis_client=redis,
    )
    assert record["queue"] == "email"
    assert record["kwargs"]["code"] == "[REDACTED]"
    assert record["kwargs"]["api_secret"] == "[REDACTED]"
    assert record["kwargs"]["purpose"] == "signup"

    listed = await list_dlq_entries(queue="email", redis_client=redis)
    assert len(listed) == 1
    assert listed[0]["id"] == record["id"]

    fetched = await get_dlq_entry(record["id"], redis_client=redis)
    assert fetched is not None and fetched["task_id"] == "task-123"

    purged = await purge_dlq_entry(record["id"], redis_client=redis)
    assert purged is True
    assert await list_dlq_entries(queue="email", redis_client=redis) == []


async def test_dlq_requeue_dispatches_and_removes(monkeypatch):
    redis = InMemoryCache()
    record = await push_to_dlq(
        task_name="app.tasks.webhook_tasks.process_payment_webhook_event",
        queue="webhooks",
        args=("evt-1",),
        error="ConnectionError: reset",
        retries=5,
        redis_client=redis,
    )
    send_mock = MagicMock(return_value=SimpleNamespace(id="requeued-id"))
    monkeypatch.setattr(celery_app, "send_task", send_mock)

    result = await requeue_dlq_entry(record["id"], redis_client=redis)
    assert result is not None
    assert result["requeued"] is True
    assert result["new_task_id"] == "requeued-id"
    send_mock.assert_called_once_with(
        "app.tasks.webhook_tasks.process_payment_webhook_event",
        args=["evt-1"],
        kwargs={},
        queue="webhooks",
    )
    assert await get_dlq_entry(record["id"], redis_client=redis) is None


def test_retrying_dlq_task_has_backoff_jitter_and_captures_failure(monkeypatch):
    assert RetryingDLQTask.retry_backoff is True
    assert RetryingDLQTask.retry_jitter is True
    assert RetryingDLQTask.max_retries >= 3

    captured: list[dict] = []
    monkeypatch.setattr(
        "app.tasks.base.push_to_dlq_sync",
        lambda **kw: captured.append(kw) or kw,
    )

    class _DemoTask(RetryingDLQTask):
        name = "demo.failing_task"
        queue = "exports"

    t = _DemoTask()
    t.on_failure(RuntimeError("disk full"), "tid-1", ("arg1",), {"token": "abc"}, None)
    assert len(captured) == 1
    assert captured[0]["task_name"] == "demo.failing_task"
    assert captured[0]["queue"] == "exports"
    assert "RuntimeError: disk full" in captured[0]["error"]


async def test_webhook_processor_updates_subscription_and_invalidates_cache(monkeypatch):
    from app.tasks import webhook_tasks

    event_id = uuid.uuid4()
    org_id = uuid.uuid4()
    audit = SimpleNamespace(
        id=event_id,
        event_type="subscription.activated",
        payload={"payload": {"subscription": {"entity": {"id": "sub_123"}}}},
        processing_status="pending",
        error_message=None,
        processed_at=None,
    )
    sub = SimpleNamespace(organization_id=org_id, status="pending")

    res_audit = MagicMock()
    res_audit.scalar_one_or_none.return_value = audit
    res_sub = MagicMock()
    res_sub.scalar_one_or_none.return_value = sub

    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[res_audit, res_sub])
    session.commit = AsyncMock()

    ctx = AsyncMock()
    ctx.__aenter__.return_value = session
    ctx.__aexit__.return_value = None

    monkeypatch.setattr(webhook_tasks, "async_session_factory", lambda: ctx)
    inv_mock = AsyncMock()
    monkeypatch.setattr(webhook_tasks, "invalidate_subscription", inv_mock)

    out = await webhook_tasks.process_payment_event_by_id(str(event_id))
    assert out["status"] == "processed"
    assert sub.status == "active"
    assert audit.processing_status == "processed"
    inv_mock.assert_awaited_once_with(str(org_id))


async def test_export_serialization_csv_and_json():
    from app.tasks.export_tasks import _serialize_rows

    rows = [{"symbol": "RELIANCE.NS", "qty": "10"}, {"symbol": "TCS.NS", "qty": "5"}]
    csv_bytes, ctype, ext = _serialize_rows(rows, "csv")
    assert ext == ".csv" and "text/csv" in ctype
    assert b"symbol,qty" in csv_bytes and b"RELIANCE.NS,10" in csv_bytes

    json_bytes, jtype, jext = _serialize_rows(rows, "json")
    assert jext == ".json" and jtype == "application/json"
    assert json.loads(json_bytes.decode("utf-8")) == rows


async def test_media_task_reads_and_writes_via_artifact_store(monkeypatch, tmp_path):
    from app.core.artifact_store import ArtifactStore
    from app.core.image_optimizer import OptimizedImage
    from app.tasks import media_tasks

    store = ArtifactStore(local_root=tmp_path)
    src = await store.put_bytes("media/raw/sample.png", b"fake-png-bytes", content_type="image/png")

    monkeypatch.setattr(media_tasks, "get_artifact_store", lambda _kind="artifacts": store)
    monkeypatch.setattr(media_tasks, "_set_media_status", AsyncMock())
    monkeypatch.setattr(
        media_tasks,
        "convert_image_to_webp",
        lambda data, **_kw: OptimizedImage(
            data=b"webp-out",
            content_type="image/webp",
            extension=".webp",
            original_format="PNG",
            original_bytes=len(data),
            output_bytes=8,
            converted=True,
        ),
    )

    # Ensure source lookup uses same root
    monkeypatch.setattr("app.core.artifact_store.CANONICAL_DATA_DIR", tmp_path)
    result = await media_tasks._process_media_job(
        "job-1",
        source_uri=src["uri"],
        dest_key="media/out/sample.webp",
        quality=80,
        max_dimension=512,
    )
    assert result["status"] == "completed"
    assert result["converted"] is True
    assert result["content_type"] == "image/webp"
    assert await store.get_bytes(result["output_uri"]) == b"webp-out"


async def test_in_memory_cache_list_ops():
    cache = InMemoryCache()
    assert await cache.lpush("q", "a", "b") == 2
    assert await cache.lrange("q", 0, -1) == ["b", "a"]
    assert await cache.ltrim("q", 0, 0) is True
    assert await cache.lrange("q", 0, -1) == ["b"]
    assert await cache.lrem("q", 0, "b") == 1
    assert await cache.lrange("q", 0, -1) == []
    _ = asyncio.sleep
    _ = pytest.mark
