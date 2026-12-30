"""Regression guards ensuring API keys and server secrets stay isolated server-side."""

from __future__ import annotations

import pathlib
import re
import types

import pytest
from fastapi import HTTPException

from app.api.v1 import auth

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]

ALLOWED_NEXT_PUBLIC_VARS = frozenset(
    {
        "NEXT_PUBLIC_SUPABASE_URL",
        "NEXT_PUBLIC_SUPABASE_ANON_KEY",
        "NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY",
        "NEXT_PUBLIC_SUPABASE_PROJECT_ID",
        "NEXT_PUBLIC_SUPABASE_REGION",
        "NEXT_PUBLIC_API_URL",
        "NEXT_PUBLIC_WS_URL",
        "NEXT_PUBLIC_RAZORPAY_KEY_ID",
        "NEXT_PUBLIC_LOG_LEVEL",
    }
)

SERVER_ONLY_ENV_NAMES = (
    "SUPABASE_SECRET_KEY",
    "SUPABASE_SERVICE_ROLE_KEY",
    "SUPABASE_JWT_SECRET",
    "DATABASE_URL",
    "DIRECT_URL",
    "MIGRATIONS_DATABASE_URL",
    "INGEST_DATABASE_URL",
    "RAZORPAY_KEY_SECRET",
    "RAZORPAY_WEBHOOK_SECRET",
    "UPSTOX_API_SECRET",
    "UPSTOX_ANALYTICS_TOKEN",
    "ANGEL_ONE_CLIENT_SECRET",
    "ANGEL_ONE_TOTP_SECRET",
    "GEMINI_API_KEY",
    "GROQ_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "DEEPSEEK_API_KEY",
    "RESEND_API_KEY",
    "SENDGRID_API_KEY",
    "SMTP_PASSWORD",
    "WS_TICKET_SECRET",
    "FIELD_ENCRYPTION_KEY",
    "ALPHA_VANTAGE_API_KEY",
    "NEWSAPI_KEY",
    "FRED_API_KEY",
    "COINGECKO_API_KEY",
    "FINNHUB_API_KEY",
)

THIRD_PARTY_API_HOST_RE = re.compile(
    r"alphavantage\.co|newsapi\.org|stlouisfed\.org|coingecko\.com|finnhub\.io|"
    r"api\.groq\.com|generativelanguage\.googleapis\.com|api\.openai\.com|"
    r"api\.anthropic\.com|api\.deepseek\.com|api\.resend\.com|api\.sendgrid\.com|"
    r"api\.razorpay\.com|api\.upstox\.com|smartapi\.angelone\.in|apiconnect\.angelbroking\.com"
)

NEXT_PUBLIC_RE = re.compile(r"\bNEXT_PUBLIC_[A-Z0-9_]+\b")
SERVER_SECRET_RE = re.compile(r"\b(?:" + "|".join(SERVER_ONLY_ENV_NAMES) + r")\b")


def _iter_client_files() -> list[pathlib.Path]:
    targets: list[pathlib.Path] = []
    for base in (REPO_ROOT / "apps" / "web" / "src", REPO_ROOT / "packages"):
        if not base.exists():
            continue
        for p in base.rglob("*"):
            if p.is_file() and p.suffix in {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}:
                if "node_modules" not in p.parts and ".next" not in p.parts:
                    targets.append(p)
    next_cfg = REPO_ROOT / "apps" / "web" / "next.config.js"
    if next_cfg.is_file():
        targets.append(next_cfg)
    return targets


def test_only_allowlisted_next_public_vars_exist_in_frontend():
    disallowed: list[tuple[str, str]] = []
    for p in _iter_client_files():
        txt = p.read_text(encoding="utf-8", errors="ignore")
        for match in NEXT_PUBLIC_RE.findall(txt):
            if match not in ALLOWED_NEXT_PUBLIC_VARS:
                disallowed.append((str(p.relative_to(REPO_ROOT)), match))
    assert disallowed == [], f"Disallowed NEXT_PUBLIC_ env vars found: {disallowed}"


def test_no_server_only_secret_names_referenced_in_frontend():
    # Edge/Node middleware helper reads optional HS256 secret server-side only.
    server_only_allowlist = {"apps/web/src/lib/auth-session.ts"}
    leaks: list[tuple[str, str]] = []
    for p in _iter_client_files():
        rel = str(p.relative_to(REPO_ROOT)).replace("\\", "/")
        if rel in server_only_allowlist:
            continue
        txt = p.read_text(encoding="utf-8", errors="ignore")
        for match in SERVER_SECRET_RE.findall(txt):
            leaks.append((rel, match))
    assert leaks == [], f"Server-only secret env names referenced in client code: {leaks}"


def test_no_direct_third_party_api_calls_in_frontend():
    # next.config.js only declares Razorpay Checkout origins in CSP connect-src/frame-src headers.
    csp_allowlist = {"apps/web/next.config.js"}
    direct: list[tuple[str, str]] = []
    for p in _iter_client_files():
        rel = str(p.relative_to(REPO_ROOT)).replace("\\", "/")
        if rel in csp_allowlist:
            continue
        txt = p.read_text(encoding="utf-8", errors="ignore")
        m = THIRD_PARTY_API_HOST_RE.search(txt)
        if m:
            direct.append((rel, m.group(0)))
    assert direct == [], f"Direct third-party API hosts found in client code: {direct}"


def test_public_supabase_apikey_never_falls_back_to_service_role_key(monkeypatch):
    monkeypatch.setattr(
        auth,
        "settings",
        types.SimpleNamespace(
            SUPABASE_ANON_KEY="",
            SUPABASE_PUBLISHABLE_KEY="",
            SUPABASE_SECRET_KEY="sb_secret_should_never_be_returned",
            is_production=True,
        ),
    )
    with pytest.raises(HTTPException) as exc:
        auth._public_supabase_apikey()
    assert exc.value.status_code == 503

    monkeypatch.setattr(
        auth,
        "settings",
        types.SimpleNamespace(
            SUPABASE_ANON_KEY="",
            SUPABASE_PUBLISHABLE_KEY="",
            SUPABASE_SECRET_KEY="sb_secret_should_never_be_returned",
            is_production=False,
        ),
    )
    assert auth._public_supabase_apikey() == ""

    monkeypatch.setattr(
        auth,
        "settings",
        types.SimpleNamespace(
            SUPABASE_ANON_KEY="anon_public_key",
            SUPABASE_PUBLISHABLE_KEY="",
            SUPABASE_SECRET_KEY="sb_secret_should_never_be_returned",
            is_production=True,
        ),
    )
    assert auth._public_supabase_apikey() == "anon_public_key"
