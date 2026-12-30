"""Unit tests for Brotli + GZip ASGI response compression middleware."""

from __future__ import annotations

import gzip

import brotli
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from httpx import ASGITransport, AsyncClient

from app.core import compression as comp
from app.core.compression import CompressionMiddleware, parse_accept_encoding


def _build_test_app() -> FastAPI:
    test_app = FastAPI()
    test_app.add_middleware(CompressionMiddleware, minimum_size=512, brotli_quality=4, gzip_level=6)

    @test_app.get("/large-json")
    async def large_json() -> JSONResponse:
        return JSONResponse({"items": [{"symbol": f"SYM{i}", "name": "Reliance Industries"} for i in range(60)]})

    @test_app.get("/tiny-json")
    async def tiny_json() -> JSONResponse:
        return JSONResponse({"ok": True})

    @test_app.get("/already-encoded")
    async def already_encoded() -> PlainTextResponse:
        return PlainTextResponse("x" * 2048, headers={"Content-Encoding": "identity"})

    @test_app.get("/sse")
    async def sse() -> StreamingResponse:
        async def _gen():
            yield ("data: " + "hello " * 200 + "\n\n").encode("utf-8")

        return StreamingResponse(_gen(), media_type="text/event-stream")

    @test_app.get("/binary")
    async def binary() -> StreamingResponse:
        return StreamingResponse(iter([b"\x00" * 2048]), media_type="application/octet-stream")

    return test_app


def test_parse_accept_encoding_negotiates_quality_and_preference() -> None:
    assert parse_accept_encoding("gzip, deflate, br", brotli_available=True) == "br"
    assert parse_accept_encoding("gzip, deflate, br", brotli_available=False) == "gzip"
    assert parse_accept_encoding("br;q=0.4, gzip;q=0.9", brotli_available=True) == "gzip"
    assert parse_accept_encoding("br;q=0, gzip;q=1.0", brotli_available=True) == "gzip"
    assert parse_accept_encoding("br;q=0, gzip;q=0", brotli_available=True) is None
    assert parse_accept_encoding("", brotli_available=True) is None
    assert parse_accept_encoding("*", brotli_available=True) == "br"


@pytest.mark.asyncio
async def test_serves_brotli_and_shrinks_payload() -> None:
    transport = ASGITransport(app=_build_test_app())
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        plain = await client.get("/large-json", headers={"Accept-Encoding": "identity"})
        br = await client.get("/large-json", headers={"Accept-Encoding": "gzip, br"})

    assert plain.headers.get("content-encoding") is None
    assert br.headers.get("content-encoding") == "br"
    assert "accept-encoding" in br.headers.get("vary", "").lower()
    raw_br_size = int(br.headers["content-length"])
    assert raw_br_size < len(plain.content)
    # httpx automatically decompresses br only if brotli is installed; verify decoded content matches
    assert br.json() == plain.json()


@pytest.mark.asyncio
async def test_falls_back_to_gzip_when_br_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    transport = ASGITransport(app=_build_test_app())
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Explicit gzip-only client
        gz = await client.get("/large-json", headers={"Accept-Encoding": "gzip"})
        assert gz.headers.get("content-encoding") == "gzip"
        assert "accept-encoding" in gz.headers.get("vary", "").lower()

        # Server without brotli installed
        monkeypatch.setattr(comp, "brotli", None)
        fb = await client.get("/large-json", headers={"Accept-Encoding": "br, gzip"})
        assert fb.headers.get("content-encoding") == "gzip"
        assert fb.json() == gz.json()


@pytest.mark.asyncio
async def test_skips_tiny_encoded_sse_and_binary_responses() -> None:
    transport = ASGITransport(app=_build_test_app())
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        tiny = await client.get("/tiny-json", headers={"Accept-Encoding": "br, gzip"})
        enc = await client.get("/already-encoded", headers={"Accept-Encoding": "br, gzip"})
        sse = await client.get("/sse", headers={"Accept-Encoding": "br, gzip"})
        binary = await client.get("/binary", headers={"Accept-Encoding": "br, gzip"})

    assert tiny.headers.get("content-encoding") is None
    assert enc.headers.get("content-encoding") == "identity"
    assert sse.headers.get("content-encoding") is None
    assert binary.headers.get("content-encoding") is None


def test_brotli_and_gzip_ratio_sanity() -> None:
    sample = (b'{"symbol":"RELIANCE","price":1340.5,"volume":1234567},' * 50)
    br_bytes = brotli.compress(sample, quality=4)
    gz_bytes = gzip.compress(sample, compresslevel=6)
    assert len(br_bytes) < len(sample)
    assert len(gz_bytes) < len(sample)


@pytest.mark.asyncio
async def test_gateway_compression_middleware_prefers_brotli_over_gzip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import importlib.util
    from pathlib import Path

    gw_path = Path(__file__).resolve().parents[3] / "services" / "gateway" / "app" / "main.py"
    spec = importlib.util.spec_from_file_location("nq_gateway_main_test", gw_path)
    assert spec is not None and spec.loader is not None
    gw = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gw)

    test_app = FastAPI()
    test_app.add_middleware(gw.GatewayCompressionMiddleware, minimum_size=512, quality=4, gzip_level=6)

    @test_app.get("/payload")
    async def payload() -> JSONResponse:
        return JSONResponse(
            {"rows": [{"id": i, "ticker": "RELIANCE.NS"} for i in range(60)]},
            headers={"Vary": "Origin"},
        )

    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://gateway") as client:
        # Real browser header with gzip + br MUST get Brotli, not GZip.
        br_resp = await client.get("/payload", headers={"Accept-Encoding": "gzip, deflate, br"})
        assert br_resp.headers.get("content-encoding") == "br"
        assert "origin" in br_resp.headers.get("vary", "").lower()
        assert "accept-encoding" in br_resp.headers.get("vary", "").lower()

        # br;q=0.5 must NOT be misread as br;q=0.
        br_q_resp = await client.get("/payload", headers={"Accept-Encoding": "br;q=0.5, gzip;q=0.2"})
        assert br_q_resp.headers.get("content-encoding") == "br"

        # Explicit gzip preference wins.
        gz_q_resp = await client.get("/payload", headers={"Accept-Encoding": "br;q=0.2, gzip;q=0.9"})
        assert gz_q_resp.headers.get("content-encoding") == "gzip"

        # Fallback to gzip when brotli is unavailable.
        monkeypatch.setattr(gw, "brotli", None)
        fb_resp = await client.get("/payload", headers={"Accept-Encoding": "br, gzip"})
        assert fb_resp.headers.get("content-encoding") == "gzip"
        assert fb_resp.json() == br_resp.json()
