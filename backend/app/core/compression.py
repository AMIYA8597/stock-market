"""Pure ASGI Brotli + GZip response compression middleware.

Negotiates ``Accept-Encoding`` per RFC 9110:
- Prefers Brotli (``br``) when ``brotli`` is installed and accepted.
- Falls back to ``gzip`` when ``br`` is unsupported/excluded/unavailable.
- Leaves responses untouched when below ``minimum_size``, non-compressible
  (binary, SSE streams, WebSockets), already encoded, or when compression does
  not shrink the payload.
- Always adds ``Accept-Encoding`` to the ``Vary`` header on compressible
  responses so shared caches never mix encodings.
"""

from __future__ import annotations

import asyncio
import gzip
from collections.abc import MutableMapping
from typing import Any, Final

DEFAULT_MAX_BUFFER_BYTES: Final[int] = 2 * 1024 * 1024  # 2 MiB cap per response
ASYNC_COMPRESS_THRESHOLD_BYTES: Final[int] = 16_384  # offload large payloads off event loop

try:
    import brotli  # type: ignore[import-untyped]
except ImportError:  # pragma: no cover - exercised via monkeypatch in tests
    brotli = None

ASGIApp = Any
Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]

_COMPRESSIBLE_EXACT: Final[frozenset[str]] = frozenset(
    {
        "application/json",
        "application/javascript",
        "application/ecmascript",
        "application/xml",
        "application/ld+json",
        "application/manifest+json",
        "image/svg+xml",
    }
)


def _is_compressible_content_type(content_type: str | None) -> bool:
    if not content_type:
        return False
    mime = content_type.split(";", 1)[0].strip().lower()
    if mime == "text/event-stream":
        return False
    if mime in _COMPRESSIBLE_EXACT:
        return True
    if mime.startswith("text/"):
        return True
    return mime.endswith("+json") or mime.endswith("+xml")


def parse_accept_encoding(header_value: str | None, *, brotli_available: bool) -> str | None:
    """Return ``"br"``, ``"gzip"``, or ``None`` according to ``Accept-Encoding``."""
    if not header_value:
        return None

    qualities: dict[str, float] = {}
    for raw_part in header_value.split(","):
        part = raw_part.strip()
        if not part:
            continue
        tokens = [t.strip() for t in part.split(";")]
        encoding = tokens[0].lower()
        q = 1.0
        for param in tokens[1:]:
            if param.lower().startswith("q="):
                try:
                    q = float(param[2:].strip())
                except ValueError:
                    q = 0.0
                break
        qualities[encoding] = max(0.0, min(1.0, q))

    br_q = qualities.get("br", qualities.get("*", 0.0))
    gz_q = qualities.get("gzip", qualities.get("*", 0.0))

    candidates: list[tuple[float, int, str]] = []
    if brotli_available and br_q > 0.0:
        # Tie-breaker 2 prefers br over gzip when quality weights match.
        candidates.append((br_q, 2, "br"))
    if gz_q > 0.0:
        candidates.append((gz_q, 1, "gzip"))

    if not candidates:
        return None
    candidates.sort(reverse=True)
    return candidates[0][2]


def _append_vary(headers: list[tuple[bytes, bytes]], value: str) -> list[tuple[bytes, bytes]]:
    target = value.lower()
    existing_values: list[str] = []
    out: list[tuple[bytes, bytes]] = []
    for k, v in headers:
        if k.lower() == b"vary":
            existing_values.extend(
                item.strip() for item in v.decode("latin-1").split(",") if item.strip()
            )
        else:
            out.append((k, v))
    if target not in {item.lower() for item in existing_values}:
        existing_values.append(value)
    out.append((b"vary", ", ".join(existing_values).encode("latin-1")))
    return out


def _compress_bytes(body: bytes, encoding: str, *, br_quality: int, gzip_level: int) -> bytes:
    if encoding == "br" and brotli is not None:
        return bytes(brotli.compress(body, quality=br_quality))
    return gzip.compress(body, compresslevel=gzip_level)


class CompressionMiddleware:
    """ASGI middleware serving Brotli (preferred) or GZip fallback compression."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        minimum_size: int = 512,
        brotli_quality: int = 4,
        gzip_level: int = 6,
        max_buffer_bytes: int = DEFAULT_MAX_BUFFER_BYTES,
    ) -> None:
        self.app = app
        self.minimum_size = minimum_size
        self.brotli_quality = brotli_quality
        self.gzip_level = gzip_level
        self.max_buffer_bytes = max_buffer_bytes

    async def __call__(self, scope: Scope, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope.get("method") == "HEAD":
            await self.app(scope, receive, send)
            return

        accept_parts = [
            v.decode("latin-1")
            for k, v in scope.get("headers", [])
            if k.lower() == b"accept-encoding"
        ]
        accept_encoding = ", ".join(accept_parts)
        chosen = parse_accept_encoding(accept_encoding, brotli_available=brotli is not None)
        if chosen is None:
            await self.app(scope, receive, send)
            return

        start_message: Message | None = None
        body_chunks: list[bytes] = []
        buffered_bytes = 0
        passthrough = False

        async def _send_wrapper(message: Message) -> None:
            nonlocal start_message, passthrough, buffered_bytes

            if message["type"] == "http.response.start":
                status = int(message.get("status", 200))
                headers: list[tuple[bytes, bytes]] = list(message.get("headers", []))
                header_map = {
                    k.lower().decode("latin-1"): v.decode("latin-1") for k, v in headers
                }

                already_encoded = "content-encoding" in header_map
                compressible = _is_compressible_content_type(header_map.get("content-type"))
                no_body_status = status < 200 or status in (204, 304)
                try:
                    content_length = (
                        int(header_map["content-length"]) if "content-length" in header_map else None
                    )
                except ValueError:
                    content_length = None
                too_large = content_length is not None and content_length > self.max_buffer_bytes

                if already_encoded or not compressible or no_body_status or too_large:
                    passthrough = True
                    await send(message)
                    return

                start_message = {"type": "http.response.start", "status": status, "headers": headers}
                return

            if message["type"] == "http.response.body":
                if passthrough:
                    await send(message)
                    return

                chunk = message.get("body", b"")
                if chunk:
                    buffered_bytes += len(chunk)
                    if buffered_bytes > self.max_buffer_bytes:
                        # Spill over to uncompressed streaming to prevent unbounded RAM usage
                        passthrough = True
                        assert start_message is not None
                        await send(start_message)
                        for prev in body_chunks:
                            await send({"type": "http.response.body", "body": prev, "more_body": True})
                        body_chunks.clear()
                        await send(message)
                        return
                    body_chunks.append(chunk)

                if message.get("more_body", False):
                    return

                assert start_message is not None
                raw_body = b"".join(body_chunks)
                headers = list(start_message["headers"])
                headers = _append_vary(headers, "Accept-Encoding")

                final_body = raw_body
                if len(raw_body) >= self.minimum_size:
                    if len(raw_body) >= ASYNC_COMPRESS_THRESHOLD_BYTES:
                        compressed = await asyncio.to_thread(
                            _compress_bytes,
                            raw_body,
                            chosen,
                            br_quality=self.brotli_quality,
                            gzip_level=self.gzip_level,
                        )
                    else:
                        compressed = _compress_bytes(
                            raw_body,
                            chosen,
                            br_quality=self.brotli_quality,
                            gzip_level=self.gzip_level,
                        )
                    if len(compressed) < len(raw_body):
                        final_body = compressed
                        headers = [
                            (k, v)
                            for k, v in headers
                            if k.lower() not in (b"content-length", b"content-encoding")
                        ]
                        headers.append((b"content-encoding", chosen.encode("latin-1")))
                        headers.append((b"content-length", str(len(final_body)).encode("latin-1")))

                start_message["headers"] = headers
                await send(start_message)
                await send({"type": "http.response.body", "body": final_body, "more_body": False})
                return

            await send(message)

        await self.app(scope, receive, _send_wrapper)
