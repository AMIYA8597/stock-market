"""Core utility contract tests for request ID sanitization and rate-limit parsing."""

from __future__ import annotations

from app.core.middleware import parse_rate_limit
from app.core.request_id_middleware import sanitize_request_id


def test_request_id_and_rate_limit_contracts() -> None:
    assert sanitize_request_id("req-valid_123.abc") == "req-valid_123.abc"
    generated = sanitize_request_id("bad value with spaces;\r\n")
    assert generated.startswith("req_")
    assert len(generated) == 16

    per_min = parse_rate_limit("120/minute")
    assert per_min.max_requests == 120
    assert per_min.window_seconds == 60

    per_sec = parse_rate_limit("5/second")
    assert per_sec.max_requests == 5
    assert per_sec.window_seconds == 1

    default = parse_rate_limit("invalid")
    assert default.max_requests == 600
    assert default.window_seconds == 60
