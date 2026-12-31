"""
Application configuration using Pydantic Settings v2.

All settings are loaded from environment variables (or .env file).
Secrets must never be embedded — they are injected via the environment.

Production deployment uses 12-factor app methodology:
https://12factor.net/
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    """Global application settings loaded from environment variables.

    All configuration is read from the environment or .env file.
    Environment variables take precedence over .env values.

    Args:
        None: Settings are automatically loaded from environment.

    Returns:
        Settings: Singleton instance with all validated settings.

    Raises:
        ValidationError: If required environment variables are missing or invalid.
    """

    model_config = SettingsConfigDict(
        env_file=str(Path(__file__).resolve().parents[2] / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ─── Application ──────────────────────────────────────────────────────
    ENVIRONMENT: str = Field(
        default="development",
        description="Deployment environment: development, staging, production",
    )
    DEBUG: bool = Field(
        default=False, description="Enable debug mode (SQLAlchemy echo, verbose logging)"
    )
    LOG_LEVEL: str = Field(
        default="INFO", description="Logging level: DEBUG, INFO, WARNING, ERROR, CRITICAL"
    )
    PROJECT_NAME: str = Field(
        default="NeuroQuant", description="Application name for logs and metrics"
    )
    API_V1_PREFIX: str = Field(default="/api/v1", description="Base path for all API v1 endpoints")
    PAPER_TRADING_ONLY: bool = Field(
        default=True,
        description="Execution mode constraint. Production currently supports paper trading only.",
    )
    LIVE_ORDER_EXECUTION_ENABLED: bool = Field(
        default=False,
        description="Reserved live-order gate. Must remain false until explicitly approved.",
    )

    # ─── Database ─────────────────────────────────────────────────
    DATABASE_URL: str = Field(
        default="",
        description="Runtime DB URL for API (role nq_api)",
    )
    READ_DATABASE_URL: str = Field(
        default="",
        description="Optional read-replica DB URL for read-heavy analytics/query endpoints",
    )
    DIRECT_URL: str = Field(
        default="",
        description="Direct or session-mode DB URL for migrations and ORM tooling",
    )
    MIGRATIONS_DATABASE_URL: str = Field(
        default="", description="DB URL for Alembic migrations (role nq_migrator)"
    )
    INGEST_DATABASE_URL: str = Field(
        default="", description="DB URL for market data jobs (role nq_ingest)"
    )
    DB_POOL_MODE: str = Field(
        default="session", description="Connection pool mode: 'session' or 'transaction'"
    )
    DB_POOL_SIZE: int = Field(default=10, description="SQLAlchemy connection pool size")
    DB_MAX_OVERFLOW: int = Field(default=10, description="Maximum connections to overflow")
    DB_POOL_TIMEOUT: int = Field(
        default=10, description="Seconds to wait for a connection from the pool before failing"
    )
    DB_POOL_RECYCLE: int = Field(default=1800, description="Recycle connections after N seconds")
    DB_SSL_REQUIRED: bool = Field(default=True, description="Require SSL for DB connection")
    DB_STATEMENT_TIMEOUT_MS: int = Field(
        default=15000, description="Postgres statement timeout in milliseconds"
    )

    # ─── Redis ────────────────────────────────────────────────────────────
    REDIS_URL: str = Field(
        default="redis://localhost:6379/0",
        description="Redis connection URL for caching and session storage",
    )
    REDIS_MAX_CONNECTIONS: int = Field(default=100, description="Maximum Redis connection pool size")
    REDIS_CONNECT_TIMEOUT: float = Field(
        default=1.0, description="Redis TCP connect timeout in seconds"
    )
    REDIS_SOCKET_TIMEOUT: float = Field(
        default=2.0, description="Redis command socket timeout in seconds"
    )
    REDIS_FALLBACK_RETRY_SECONDS: float = Field(
        default=15.0,
        description="Seconds to wait before retrying real Redis after falling back to InMemoryCache",
    )

    # ─── Supabase / Authentication ────────────────────────────────────────
    SUPABASE_URL: str = Field(default="", description="Supabase project URL")
    SUPABASE_JWT_SECRET: str = Field(
        default="", description="Supabase JWT secret for token verification"
    )
    SUPABASE_SECRET_KEY: str = Field(
        default="", description="Supabase service role secret key (use with caution)"
    )
    SUPABASE_SERVICE_ROLE_KEY: str = Field(default="", description="Supabase service role JWT key")
    SUPABASE_ANON_KEY: str = Field(
        default="", description="Supabase anon/publishable key for public auth endpoints"
    )
    SUPABASE_PUBLISHABLE_KEY: str = Field(default="", description="Supabase publishable key")
    SUPABASE_JWKS_URL: str = Field(default="", description="Supabase JWKS endpoint URL")
    SUPABASE_PROJECT_ID: str = Field(default="", description="Supabase project reference ID")
    SUPABASE_REGION: str = Field(default="", description="Supabase project region")
    # Note: local RSA JWT keys have been deprecated in favor of Supabase JWTs
    TOKEN_BLACKLIST_ENABLED: bool = Field(
        default=True, description="Enable JWT token blacklist on logout"
    )
    COOKIE_DOMAIN: str = Field(
        default="",
        description="Cookie domain (empty = host-only cookie, recommended).",
    )
    COOKIE_SECURE: bool | None = Field(
        default=None,
        description="Force Secure flag on auth cookies. None = auto (True in production and on HTTPS).",
    )
    COOKIE_SAMESITE: Literal["lax", "strict"] = Field(
        default="lax",
        description="SameSite policy for auth cookies ('lax' or 'strict'; 'none' is disallowed).",
    )
    ACCESS_TOKEN_COOKIE_NAME: str = Field(
        default="nq_access_token",
        description="HttpOnly cookie name for access tokens.",
    )
    REFRESH_TOKEN_COOKIE_NAME: str = Field(
        default="nq_refresh_token",
        description="HttpOnly cookie name for refresh tokens.",
    )
    ACCESS_COOKIE_MAX_AGE_SECONDS: int = Field(
        default=3600,
        ge=60,
        le=86400,
        description="Maximum lifetime of the access-token cookie in seconds (default 1h, cap 24h).",
    )
    REFRESH_COOKIE_MAX_AGE_SECONDS: int = Field(
        default=604800,
        ge=300,
        le=2592000,
        description="Maximum lifetime of the refresh-token cookie in seconds (default 7d, cap 30d).",
    )

    @field_validator("COOKIE_SAMESITE", mode="before")
    @classmethod
    def validate_cookie_samesite(cls, v: Any) -> str:
        if isinstance(v, str):
            normalized = v.strip().lower()
            if normalized in {"lax", "strict"}:
                return normalized
        raise ValueError("COOKIE_SAMESITE must be 'lax' or 'strict'.")

    # ─── Password Security ─────────────────────────────────────────────────
    PASSWORD_MIN_LENGTH: int = Field(default=12, description="Minimum password length")
    PASSWORD_REQUIRE_UPPERCASE: bool = Field(
        default=True, description="Require at least one uppercase letter"
    )
    PASSWORD_REQUIRE_NUMBERS: bool = Field(default=True, description="Require at least one number")
    PASSWORD_REQUIRE_SPECIAL: bool = Field(
        default=True, description="Require at least one special character"
    )
    PASSWORD_HASH_ALGORITHM: str = Field(
        default="argon2id",
        description="Password hashing algorithm (must be argon2 or argon2id).",
    )
    ARGON2_MEMORY_COST_KIB: int = Field(
        default=65536,
        ge=19456,
        description="Argon2id memory cost in KiB (default 64 MiB; OWASP floor 19 MiB).",
    )
    ARGON2_TIME_COST: int = Field(
        default=3,
        ge=2,
        description="Argon2id iteration count (default 3; OWASP floor 2).",
    )
    ARGON2_PARALLELISM: int = Field(
        default=4,
        ge=1,
        description="Argon2id parallelism/lanes (default 4).",
    )
    ARGON2_HASH_LEN: int = Field(
        default=32,
        ge=32,
        description="Argon2id derived hash length in bytes (default 32).",
    )
    ARGON2_SALT_LEN: int = Field(
        default=16,
        ge=16,
        description="Argon2id random salt length in bytes (default 16).",
    )

    @field_validator("PASSWORD_HASH_ALGORITHM", mode="after")
    @classmethod
    def validate_password_hash_algorithm(cls, v: str) -> str:
        normalized = v.strip().lower()
        if normalized not in {"argon2", "argon2id"}:
            raise ValueError(
                "PASSWORD_HASH_ALGORITHM must be 'argon2' or 'argon2id'; weak or legacy algorithms are disallowed."
            )
        return "argon2id"

    # ─── Field Encryption (Fernet) ────────────────────────────────────────
    FIELD_ENCRYPTION_KEY: str = Field(
        default="", description="Fernet encryption key (base64 encoded) for sensitive fields"
    )
    ENCRYPTION_ENABLED: bool = Field(
        default=False, description="Enable field-level encryption for sensitive data"
    )

    # ─── CORS ─────────────────────────────────────────────────────────────
    # NoDecode: these accept a plain comma-separated string (see the
    # "before" validators below) as well as a JSON array. Without NoDecode,
    # pydantic-settings tries to json.loads() any list[str] field's raw env
    # value *before* our validator runs, which raises SettingsError for any
    # non-JSON comma-separated value -- exactly the format .env.example
    # documents and real deployments use (e.g. ALLOWED_HOSTS=a.com,b.com).
    BACKEND_CORS_ORIGINS: Annotated[list[str], NoDecode] = Field(
        default=[
            "http://localhost:3000",
            "http://localhost:3001",
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "https://neuroquant-sm.vercel.app",
        ],
        description="List of allowed CORS origins (comma-separated or JSON array)",
    )
    CORS_ALLOW_METHODS: Annotated[list[str], NoDecode] = Field(
        default=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        description="Allowed CORS HTTP methods",
    )
    CORS_ALLOW_HEADERS: Annotated[list[str], NoDecode] = Field(
        default=[
            "Authorization",
            "Content-Type",
            "X-Request-ID",
            "X-Organization-ID",
            "X-API-Key",
            "Idempotency-Key",
            "X-Razorpay-Signature",
            "X-Correlation-ID",
            "traceparent",
            "tracestate",
        ],
        description="Allowed CORS headers",
    )
    ALLOWED_HOSTS: Annotated[list[str], NoDecode] = Field(
        default=[], description="Trusted hosts for Host header validation"
    )
    PLATFORM_ADMIN_EMAILS: Annotated[list[str], NoDecode] = Field(
        default=[],
        description="Explicit allowlist of verified user emails granted platform-wide admin access (SUPERADMIN).",
    )
    PLATFORM_ADMIN_USER_IDS: Annotated[list[str], NoDecode] = Field(
        default=[],
        description="Explicit allowlist of internal user UUIDs granted platform-wide admin access (SUPERADMIN).",
    )
    SECURITY_CSP_POLICY: str = Field(
        default="default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: https:; connect-src 'self' https: wss:; font-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
        description="Content-Security-Policy header value",
    )

    @field_validator("BACKEND_CORS_ORIGINS", mode="before")
    @classmethod
    def assemble_cors_origins(cls, v: str | list[str]) -> list[str]:
        """Convert comma-separated string or JSON array to list."""
        if isinstance(v, str):
            if v.startswith("["):
                return [str(x) for x in json.loads(v)]
            return [origin.strip() for origin in v.split(",")]
        return v

    @field_validator(
        "CORS_ALLOW_METHODS",
        "CORS_ALLOW_HEADERS",
        "ALLOWED_HOSTS",
        "PLATFORM_ADMIN_EMAILS",
        "PLATFORM_ADMIN_USER_IDS",
        mode="before",
    )
    @classmethod
    def assemble_string_list(cls, v: str | list[str]) -> list[str]:
        """Convert comma-separated string or JSON array to list."""
        if isinstance(v, str):
            if v.startswith("["):
                return [str(x) for x in json.loads(v)]
            return [item.strip() for item in v.split(",") if item.strip()]
        return v

    @field_validator("PLATFORM_ADMIN_EMAILS", mode="after")
    @classmethod
    def normalize_platform_admin_emails(cls, v: list[str]) -> list[str]:
        return [item.strip().lower() for item in v if item.strip()]

    @field_validator("ENVIRONMENT", mode="before")
    @classmethod
    def normalize_environment(cls, v: Any) -> Any:
        """Normalize ENVIRONMENT so "Production" or " production " still count.

        Every production-only guard compares against the lowercase literal
        "production"; an un-normalized value would silently disable them.
        """
        if isinstance(v, str):
            return v.strip().lower()
        return v

    @field_validator("DEBUG", mode="before")
    @classmethod
    def coerce_debug_flag(cls, v: Any) -> bool:
        """Accept common boolean-ish env values and degrade safely to False."""
        if isinstance(v, bool):
            return v
        if isinstance(v, str):
            normalized = v.strip().lower()
            if normalized in {"1", "true", "yes", "on", "debug"}:
                return True
            if normalized in {
                "0",
                "false",
                "no",
                "off",
                "warn",
                "warning",
                "info",
                "error",
                "critical",
            }:
                return False
        return False

    # ─── Data Source API Keys ─────────────────────────────────────────────
    ALPHA_VANTAGE_API_KEY: str = Field(
        default="", description="Alpha Vantage API key for stock data"
    )
    NEWSAPI_KEY: str = Field(default="", description="NewsAPI key for financial news data")
    FRED_API_KEY: str = Field(default="", description="FRED API key for macroeconomic data")
    COINGECKO_API_KEY: str = Field(
        default="", description="CoinGecko API key for cryptocurrency data"
    )
    FINNHUB_API_KEY: str = Field(
        default="", description="Finnhub API key for intraday and company data"
    )
    # Angel One SmartAPI credentials (free tier)
    ANGEL_ONE_CLIENT_ID: str = Field(default="", description="Angel One SmartAPI client ID")
    ANGEL_ONE_CLIENT_SECRET: str = Field(default="", description="Angel One SmartAPI client secret")
    ANGEL_ONE_TOTP_SECRET: str = Field(
        default="", description="Base32 TOTP secret for Angel One login"
    )

    # ─── Upstox Integration (OAuth / trading) ──────────────────────────────
    UPSTOX_API_KEY: str = Field(
        default="",
        validation_alias=AliasChoices("UPSTOX_API_KEY", "UPSTOX_CLIENT_ID"),
        description="Upstox API Client ID (API Key)",
    )
    UPSTOX_API_SECRET: str = Field(
        default="",
        validation_alias=AliasChoices("UPSTOX_API_SECRET", "UPSTOX_CLIENT_SECRET"),
        description="Upstox API Client Secret",
    )
    UPSTOX_REDIRECT_URI: str = Field(
        default="http://localhost:8000/api/v1/auth/upstox/callback",
        description="Upstox Redirect URI for OAuth login",
    )
    UPSTOX_MAX_ORDER_VALUE: float = Field(
        default=10000.0,
        description="Hard server-side risk cap limit on per-order value in INR (e.g. ₹10,000)",
    )

    # ─── Upstox Integration (free read-only Analytics Token, market data) ──
    # A separate credential from UPSTOX_API_KEY/SECRET above: the Analytics
    # Token (Upstox Developer -> Analytics) is free, read-only, valid one
    # year, and covers Market Quote / Historical Data / WebSocket - it
    # cannot place or modify orders, unlike the OAuth flow above which is
    # for the (currently unused, paper-trading-only) broker integration.
    UPSTOX_ANALYTICS_TOKEN: str = Field(
        default="", description="Upstox free read-only Analytics Token for market data"
    )
    UPSTOX_ENABLED: bool = Field(
        default=False, description="Enable the Upstox market data provider"
    )
    UPSTOX_BASE_URL: str = Field(
        default="https://api.upstox.com", description="Upstox REST API base URL"
    )
    UPSTOX_WS_ENABLED: bool = Field(
        default=False, description="Enable the Upstox real-time WebSocket feed"
    )
    UPSTOX_WS_MODE: str = Field(
        default="full",
        description="Upstox WebSocket feed mode: ltpc | full | option_greeks | full_d30",
    )

    # ─── Email / Notifications ────────────────────────────────────────────
    SENDGRID_API_KEY: str = Field(
        default="", description="SendGrid API key for email notifications"
    )
    SENDGRID_FROM_EMAIL: str = Field(
        default="",
        description="Legacy sender address; used when EMAIL_FROM is unset. Must be a "
        "sender verified with the email provider - there is deliberately no default.",
    )
    RESEND_API_KEY: str = Field(
        default="", description="Resend API key; primary transactional email provider"
    )
    SMTP_HOST: str = Field(default="smtp.gmail.com", description="SMTP server for OTP email")
    SMTP_PORT: int = Field(default=587, description="SMTP port (STARTTLS)")
    SMTP_USERNAME: str = Field(
        default="", description="SMTP login; also the sender address (e.g. a Gmail account)"
    )
    SMTP_PASSWORD: str = Field(
        default="", description="SMTP password; for Gmail, a 16-character App Password"
    )
    EMAIL_FROM: str = Field(
        default="",
        description="Verified sender address for transactional email (Resend/SendGrid)",
    )
    ALERT_EMAIL_ENABLED: bool = Field(default=False, description="Enable email alerts")

    # ─── Auth security (OTP + brute-force lockout) ────────────────────────
    OTP_LENGTH: int = Field(default=6, description="Number of digits in email OTP codes")
    OTP_EXPIRE_MINUTES: int = Field(
        default=10, description="Minutes an email OTP remains valid before expiring"
    )
    OTP_MAX_ATTEMPTS: int = Field(
        default=5, description="Max wrong-OTP attempts before the code is invalidated"
    )
    OTP_RESEND_COOLDOWN_SECONDS: int = Field(
        default=60, description="Minimum seconds between OTP resend requests for the same email"
    )
    LOGIN_MAX_FAILED_ATTEMPTS: int = Field(
        default=5, description="Failed password attempts before an account is temporarily locked"
    )
    LOGIN_LOCKOUT_MINUTES: int = Field(
        default=15, description="Minutes an account stays locked after too many failed logins"
    )

    # ─── ML & Model Settings ──────────────────────────────────────────────
    MODEL_DIR: str = Field(
        default="",
        description="Optional override for the canonical model directory (defaults to backend/data/models)",
    )
    MODEL_CHECKPOINT_DIR: str = Field(
        default="./data/models", description="Legacy alias for MODEL_DIR"
    )
    ENABLE_GPU: bool = Field(default=True, description="Enable GPU acceleration for PyTorch models")
    INFERENCE_BATCH_SIZE: int = Field(default=32, description="Batch size for model inference")
    TRAINING_BATCH_SIZE: int = Field(default=64, description="Batch size for model training")
    SEQUENCE_LENGTH: int = Field(
        default=60, description="Number of historical timesteps for feature vectors"
    )
    FORECAST_HORIZON: int = Field(default=5, description="Number of days ahead to forecast")

    # ─── Live Data ────────────────────────────────────────────────────────
    LIVE_DATA_PROVIDER: str = Field(default="yfinance", description="Default live data provider")
    LIVE_DATA_YFINANCE_RATE_LIMIT: int = Field(
        default=5, description="Requests per minute for yfinance (if applicable)"
    )
    LIVE_DATA_ALPHA_VANTAGE_RATE_LIMIT: int = Field(
        default=5, description="Requests per minute for Alpha Vantage"
    )
    AUTOTRADE_MAX_QUOTE_AGE_SECONDS: int = Field(
        default=120,
        ge=1,
        description="Maximum quote age allowed before an automatic paper order is rejected",
    )

    # ─── Feature Engineering ──────────────────────────────────────────────
    FEATURE_NORMALIZATION_METHOD: str = Field(
        default="robust", description="Feature scaling method: robust, standard, minmax"
    )
    FEATURE_CACHE_TTL_HOURS: int = Field(
        default=24, description="Time-to-live for cached feature vectors in hours"
    )

    # ─── Online Learning & Drift Detection ────────────────────────────────
    ONLINE_LEARNING_ENABLED: bool = Field(
        default=True, description="Enable online learning for concept drift adaptation"
    )
    DRIFT_DETECTION_ENABLED: bool = Field(
        default=True, description="Enable concept drift detection (ADWIN algorithm)"
    )
    DRIFT_DETECTION_ALPHA: float = Field(
        default=0.002, description="ADWIN drift detection sensitivity (0.001-0.1)"
    )
    RETRAIN_MIN_INTERVAL_HOURS: int = Field(
        default=24, description="Minimum hours between scheduled model retrains"
    )
    RETRAIN_SAMPLE_SIZE: int = Field(
        default=500, description="Number of recent samples for online fine-tuning"
    )

    # ─── Backtesting ──────────────────────────────────────────────────────
    BACKTEST_CACHE_DIR: str = Field(
        default="./data/backtest_cache", description="Directory for caching backtest results"
    )
    BACKTEST_MAX_WORKERS: int = Field(default=4, description="Maximum parallel backtest workers")

    # ─── Celery Task Queue ────────────────────────────────────────────────
    CELERY_BROKER_URL: str = Field(
        default="redis://localhost:6379/1", description="Celery message broker URL (Redis)"
    )
    CELERY_RESULT_BACKEND: str = Field(
        default="redis://localhost:6379/2", description="Celery result backend URL (Redis)"
    )
    CELERY_TASK_SOFT_TIME_LIMIT: int = Field(
        default=600, description="Soft time limit for Celery tasks in seconds"
    )
    CELERY_TASK_HARD_TIME_LIMIT: int = Field(
        default=900, description="Hard time limit for Celery tasks in seconds"
    )

    # ─── Monitoring & MLflow ──────────────────────────────────────────────
    MLFLOW_TRACKING_URI: str = Field(
        default="http://localhost:5000", description="MLflow tracking server URI"
    )
    MLFLOW_EXPERIMENT_NAME: str = Field(
        default="neuroquant-prod", description="MLflow experiment name for model tracking"
    )
    ENABLE_PROMETHEUS_METRICS: bool = Field(
        default=True, description="Enable Prometheus metrics collection"
    )
    METRICS_TOKEN: str = Field(
        default="",
        description="Optional bearer/header token protecting /metrics when set",
    )
    SENTRY_TRACES_SAMPLE_RATE: float = Field(
        default=0.1,
        ge=0.0,
        le=1.0,
        description="Sentry performance tracing sample rate (0.0 to 1.0)",
    )
    METRICS_COLLECTION_INTERVAL_SECONDS: int = Field(
        default=60, description="Interval for collecting performance metrics"
    )
    OTEL_ENABLED: bool = Field(
        default=False,
        description="Enable OpenTelemetry SDK span export (optional extra neuroquant-backend[otel])",
    )
    OTEL_SERVICE_NAME: str = Field(
        default="neuroquant-api",
        description="OpenTelemetry resource service.name",
    )
    OTEL_EXPORTER_OTLP_ENDPOINT: str = Field(
        default="",
        description="OTLP gRPC collector endpoint (e.g. http://localhost:4317)",
    )
    OTEL_TRACES_SAMPLER_ARG: float = Field(
        default=0.1,
        ge=0.0,
        le=1.0,
        description="TraceIdRatioBased sampling fraction (0.0 to 1.0)",
    )
    CIRCUIT_BREAKER_FAILURE_THRESHOLD: int = Field(
        default=5,
        ge=1,
        description="Consecutive upstream failures before opening a circuit breaker",
    )
    CIRCUIT_BREAKER_RECOVERY_SECONDS: float = Field(
        default=30.0,
        ge=1.0,
        description="Cooldown seconds before an open circuit breaker allows a probe",
    )
    REDIS_RECONNECT_INTERVAL_SECONDS: float = Field(
        default=30.0,
        ge=1.0,
        description="Seconds between Redis reconnection probes while on in-memory fallback",
    )
    AUTOTRADE_ENABLED: bool = Field(
        default=True,
        description="Global env kill switch for automated paper-trade scans",
    )

    # ─── Frontend URLs ────────────────────────────────────────────────────
    FRONTEND_URL: str = Field(
        default="http://localhost:3000",
        description="Frontend application URL for redirects and CORS",
    )
    FRONTEND_STAGING_URL: str = Field(
        default="https://staging.neuroquant.dev", description="Staging frontend URL"
    )
    FRONTEND_PRODUCTION_URL: str = Field(
        default="https://app.neuroquant.com", description="Production frontend URL"
    )

    # ─── Billing & Email Security ───────────────────────────────────────
    SENTRY_DSN: str = Field(default="", description="Sentry DSN for production error tracking")
    PASSWORD_RESET_TOKEN_EXPIRE_MINUTES: int = Field(
        default=30, description="Password reset token validity window in minutes"
    )
    # Must NOT match the shape of a real Razorpay key id (rzp_live_.../rzp_test_...)
    # so it can never be mistaken for one, but must still contain "replace_me"
    # so app/api/v1/payments.py::_is_placeholder() keeps detecting it as unset.
    RAZORPAY_KEY_ID: str = Field(
        default="replace_me_razorpay_key_id", description="Razorpay API Key ID"
    )
    RAZORPAY_KEY_SECRET: str = Field(
        default="replace_me_razorpay_key_secret", description="Razorpay API Key Secret"
    )
    # This was previously missing from Settings entirely: app/api/v1/payments.py's
    # webhook handler read it via getattr(settings, "RAZORPAY_WEBHOOK_SECRET", ...),
    # which always fell through to the hardcoded default because pydantic-settings
    # only loads fields declared on the model - so no operator-configured env value
    # could ever reach it, regardless of what RAZORPAY_WEBHOOK_SECRET was set to.
    # (There was also a separate, unused PAYMENT_WEBHOOK_SECRET/
    # PAYMENT_WEBHOOK_TOLERANCE_SECONDS pair here from an earlier generic-webhook
    # design that no code ever read; removed rather than kept alongside this.)
    RAZORPAY_WEBHOOK_SECRET: str = Field(
        default="replace_me_razorpay_webhook_secret",
        description="Razorpay webhook signature verification secret",
    )

    # ─── WebSocket ────────────────────────────────────────────────────────
    WEBSOCKET_HEARTBEAT_INTERVAL: int = Field(
        default=30, description="WebSocket heartbeat interval in seconds"
    )
    WEBSOCKET_MAX_CONNECTIONS_PER_USER: int = Field(
        default=5,
        description="Maximum concurrent WebSocket connections per user",
    )

    # Dedicated HMAC key for signing short-lived WebSocket tickets. Never a
    # public constant: if unset, tickets fall back to SUPABASE_JWT_SECRET and,
    # failing that, tickets are refused in production (see websocket_url.py).
    WS_TICKET_SECRET: str = Field(
        default="",
        description="HMAC secret for WebSocket ticket signing (min 32 chars recommended)",
    )

    # ─── WebSocket URL ────────────────────────────────────────────────────────
    PUBLIC_API_BASE_URL: str = Field(
        default="",
        description="Explicit public API base URL used to derive WebSocket endpoints without trusting forwarded headers.",
    )
    WEBSOCKET_URL: str = Field(
        default="ws://localhost:8000/ws",
        description="WebSocket URL for clients (can be overridden via env var)",
    )

    # ─── Rate Limiting ────────────────────────────────────────────────────
    RATE_LIMIT_ENABLED: bool = Field(
        default=True, description="Enable rate limiting on API endpoints"
    )
    DEFAULT_RATE_LIMIT: str = Field(
        default="600/minute", description="Default rate limit (requests/time_window)"
    )
    AUTH_RATE_LIMIT: str = Field(
        default="10/minute", description="Rate limit specifically for authentication endpoints"
    )
    SEARCH_RATE_LIMIT: str = Field(
        default="60/minute", description="Rate limit for search and screener endpoints"
    )
    WRITE_RATE_LIMIT: str = Field(
        default="60/minute", description="Rate limit for mutating HTTP write endpoints"
    )
    PREMIUM_RATE_LIMIT: str = Field(
        default="1000/minute", description="Rate limit for premium tier users"
    )
    TRUSTED_PROXY_COUNT: int = Field(
        default=0,
        ge=0,
        description="Number of trusted reverse proxies in front of the app for X-Forwarded-For extraction",
    )
    ENABLE_BACKGROUND_WORKERS: bool = Field(
        default=True,
        description="Run in-process alert_evaluator/price_ticker inside API pods. Set false when using dedicated workers.",
    )
    REQUEST_TIMEOUT_SECONDS: float = Field(
        default=60.0,
        gt=0,
        description="Global HTTP request timeout in seconds (0 disables).",
    )

    MAX_TRACKED_SYMBOLS: int = Field(
        default=100, description="Maximum number of symbols to track in free tier (adjustable)."
    )
    BATCH_SIZE: int = Field(
        default=20, description="Number of symbols per batch request to yfinance."
    )

    @field_validator(
        "UPSTOX_ENABLED",
        "UPSTOX_WS_ENABLED",
        "ALERT_EMAIL_ENABLED",
        "PAPER_TRADING_ONLY",
        "DEBUG",
        mode="before",
    )
    @classmethod
    def parse_optional_bool(cls, v: Any) -> Any:
        if v is None or v == "":
            return False
        if isinstance(v, str):
            v_lower = v.strip().lower()
            if v_lower in ("false", "0", "no", "f", "off", ""):
                return False
            if v_lower in ("true", "1", "yes", "t", "on"):
                return True
        return v

    @model_validator(mode="after")
    def validate_database_user(self) -> Settings:
        import re

        if self.ENVIRONMENT != "test":
            if re.search(r"://postgres(?:[.:@])", self.DATABASE_URL.lower()):
                if self.ENVIRONMENT == "production":
                    raise ValueError(
                        "Cannot run as postgres superuser in production. Use nq_api role."
                    )
        return self

    @model_validator(mode="after")
    def validate_execution_guard(self) -> Settings:
        if not self.PAPER_TRADING_ONLY:
            raise ValueError("Only paper trading is supported; PAPER_TRADING_ONLY must be true.")
        if self.LIVE_ORDER_EXECUTION_ENABLED:
            raise ValueError(
                "Live order execution is disabled. LIVE_ORDER_EXECUTION_ENABLED must remain false."
            )
        return self

    @model_validator(mode="after")
    def populate_supabase_keys(self) -> Settings:
        if not self.SUPABASE_SECRET_KEY and self.SUPABASE_SERVICE_ROLE_KEY:
            self.SUPABASE_SECRET_KEY = self.SUPABASE_SERVICE_ROLE_KEY
        if not self.SUPABASE_ANON_KEY and self.SUPABASE_PUBLISHABLE_KEY:
            self.SUPABASE_ANON_KEY = self.SUPABASE_PUBLISHABLE_KEY
        if self.SUPABASE_URL and not self.SUPABASE_JWKS_URL:
            self.SUPABASE_JWKS_URL = (
                self.SUPABASE_URL.rstrip("/") + "/auth/v1/.well-known/jwks.json"
            )
        # A ".local" sender can never be verified by a real provider; treat it as
        # unset rather than substituting some other address that we don't own.
        if self.SENDGRID_FROM_EMAIL.endswith(".local"):
            self.SENDGRID_FROM_EMAIL = ""
        if self.EMAIL_FROM.endswith(".local"):
            self.EMAIL_FROM = ""
        return self

    @property
    def email_delivery_configured(self) -> bool:
        return bool(
            (self.SMTP_USERNAME and self.SMTP_PASSWORD)
            or self.RESEND_API_KEY
            or self.SENDGRID_API_KEY
        )

    @model_validator(mode="after")
    def validate_argon2_minimums(self) -> Settings:
        if self.ARGON2_TIME_COST < 2:
            raise ValueError("ARGON2_TIME_COST must be >= 2 (OWASP minimum).")
        if self.ARGON2_MEMORY_COST_KIB < 19456:
            raise ValueError("ARGON2_MEMORY_COST_KIB must be >= 19456 KiB (OWASP minimum).")
        if self.ARGON2_PARALLELISM < 1:
            raise ValueError("ARGON2_PARALLELISM must be >= 1.")
        return self

    @model_validator(mode="after")
    def validate_production_keys(self) -> Settings:
        if self.ENVIRONMENT == "production":
            # Never silently copy runtime DATABASE_URL into MIGRATIONS_DATABASE_URL.
            # Migrations must explicitly supply the nq_migrator URL.

            def _is_placeholder(val: str) -> bool:
                v = str(val).strip().lower()
                return (
                    not v
                    or "changeme" in v
                    or "your_" in v
                    or "replace_me" in v
                )

            required_keys = {
                "DATABASE_URL": self.DATABASE_URL,
                "WS_TICKET_SECRET": self.WS_TICKET_SECRET,
                "METRICS_TOKEN": self.METRICS_TOKEN,
            }
            for key, val in required_keys.items():
                if _is_placeholder(val):
                    raise ValueError(
                        f"Missing or insecure value for required production key: {key}"
                    )

            if not self.ALLOWED_HOSTS or any(h.strip() == "*" for h in self.ALLOWED_HOSTS):
                raise ValueError(
                    "ALLOWED_HOSTS must be explicitly configured without wildcards ('*') in production."
                )

            for rzp_key_name, rzp_val in (
                ("RAZORPAY_KEY_ID", self.RAZORPAY_KEY_ID),
                ("RAZORPAY_KEY_SECRET", self.RAZORPAY_KEY_SECRET),
                ("RAZORPAY_WEBHOOK_SECRET", self.RAZORPAY_WEBHOOK_SECRET),
            ):
                if rzp_val and _is_placeholder(rzp_val):
                    raise ValueError(
                        f"Placeholder value is not allowed in production for {rzp_key_name}. "
                        "Configure real credentials or leave unset."
                    )

            if self.REDIS_URL:
                val_lower = str(self.REDIS_URL).lower()
                if (
                    "changeme" in val_lower
                    or "your_" in val_lower
                    or "replace_me" in val_lower
                    or val_lower.startswith("redis://localhost")
                    or val_lower.startswith("redis://127.0.0.1")
                ):
                    raise ValueError(
                        "Missing or insecure value for required production key: REDIS_URL"
                    )

            if self.COOKIE_SECURE is False:
                raise ValueError("COOKIE_SECURE cannot be set to False in production.")
        return self

    @property
    def is_production(self) -> bool:
        """Check if running in production environment."""
        return self.ENVIRONMENT == "production"

    @property
    def is_development(self) -> bool:
        """Check if running in development environment."""
        return self.ENVIRONMENT == "development"

    @property
    def model_checkpoint_path(self) -> Path:
        """Get Path object for model checkpoint directory."""
        return Path(self.MODEL_CHECKPOINT_DIR)


# ─── Singleton Getter ──────────────────────────────────────────────────────
@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Get singleton Settings instance.

    Settings are loaded from environment variables or backend/.env file.
    The root .env file is no longer used for the backend.
    """
    return Settings()
