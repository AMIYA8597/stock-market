"""Tests for /healthz, /readyz probes and K8s load-balancing invariants."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import yaml
from fastapi.testclient import TestClient

from app import main as main_mod
from app.database.redis_client import InMemoryCache

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_healthz_and_liveness_return_200():
    client = TestClient(main_mod._inner_app)
    for path in ("/healthz", "/liveness"):
        resp = client.get(path)
        assert resp.status_code == 200
        assert resp.json() == {"status": "running"}


def test_readyz_returns_200_when_db_ok(monkeypatch):
    session = AsyncMock()
    session.execute = AsyncMock()
    ctx = AsyncMock()
    ctx.__aenter__.return_value = session
    ctx.__aexit__.return_value = None

    monkeypatch.setattr(main_mod, "async_session_factory", lambda: ctx)
    monkeypatch.setattr(
        main_mod,
        "get_settings",
        lambda: SimpleNamespace(REDIS_URL="", is_production=False),
    )

    client = TestClient(main_mod._inner_app)
    resp = client.get("/readyz")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ready"
    assert resp.json()["database"] == "ok"


def test_readyz_returns_503_when_db_fails(monkeypatch):
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=RuntimeError("db down"))
    ctx = AsyncMock()
    ctx.__aenter__.return_value = session
    ctx.__aexit__.return_value = None

    monkeypatch.setattr(main_mod, "async_session_factory", lambda: ctx)
    client = TestClient(main_mod._inner_app)
    resp = client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json()["status"] == "not_ready"
    assert resp.json()["database"] == "unavailable"


def test_readyz_returns_503_in_prod_when_configured_redis_falls_back(monkeypatch):
    session = AsyncMock()
    session.execute = AsyncMock()
    ctx = AsyncMock()
    ctx.__aenter__.return_value = session
    ctx.__aexit__.return_value = None

    monkeypatch.setattr(main_mod, "async_session_factory", lambda: ctx)
    monkeypatch.setattr(
        main_mod,
        "get_settings",
        lambda: SimpleNamespace(REDIS_URL="redis://redis:6379/0", is_production=True),
    )
    monkeypatch.setattr(main_mod, "get_redis_client", AsyncMock(return_value=InMemoryCache()))

    client = TestClient(main_mod._inner_app)
    resp = client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json()["redis"] == "unavailable"


def test_k8s_load_balancing_and_probes_valid():
    deployments = list(
        yaml.safe_load_all((REPO_ROOT / "infrastructure/k8s/deployments.yaml").read_text("utf-8"))
    )
    backend = next(d for d in deployments if d["metadata"]["name"] == "quantedge-backend")
    assert backend["spec"]["strategy"]["rollingUpdate"]["maxUnavailable"] == 0
    container = backend["spec"]["template"]["spec"]["containers"][0]
    assert container["livenessProbe"]["httpGet"]["path"] == "/healthz"
    assert container["readinessProbe"]["httpGet"]["path"] == "/readyz"
    assert container["startupProbe"]["httpGet"]["path"] == "/healthz"
    assert "preStop" in container["lifecycle"]

    services = list(
        yaml.safe_load_all((REPO_ROOT / "infrastructure/k8s/services.yaml").read_text("utf-8"))
    )
    backend_svc = next(s for s in services if s["metadata"]["name"] == "backend-service")
    assert backend_svc["spec"]["sessionAffinity"] == "None"
    assert backend_svc["spec"]["publishNotReadyAddresses"] is False

    ingresses = list(
        yaml.safe_load_all((REPO_ROOT / "infrastructure/k8s/ingress.yaml").read_text("utf-8"))
    )
    api_ing = next(i for i in ingresses if i["metadata"]["name"] == "quantedge-api-ingress")
    anns = api_ing["metadata"]["annotations"]
    assert anns["nginx.ingress.kubernetes.io/load-balance"] == "ewma"
    paths = [p["path"] for p in api_ing["spec"]["rules"][0]["http"]["paths"]]
    assert "/healthz" in paths and "/readyz" in paths and "/api" in paths
    # Deprecated configuration-snippet was removed; /metrics must never be exposed via Ingress.
    assert "nginx.ingress.kubernetes.io/configuration-snippet" not in anns
    assert "/metrics" not in paths
