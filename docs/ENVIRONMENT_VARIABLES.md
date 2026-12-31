# NeuroQuant Environment Variables Inventory

This inventory documents the environment variables actually read by the NeuroQuant codebase (`backend/app/core/config.py`, `apps/web`, Dockerfiles, and GitHub Actions).
**Security Rule**: Never commit secret values or print them in diagnostic logs or build artifacts. Store secret values in Vercel Project Settings, Google Cloud Secret Manager, or GitHub Actions Secrets.

---

## 1. Web Application (`apps/web` — Vercel)

| Variable | Scope | Type | Required | Description & Default |
|---|---|---|---|---|
| `NEXT_PUBLIC_API_URL` | Public / Client | URL | Yes | Canonical origin for the backend API (e.g. `https://neuroquant-api-6g57r5groa-el.a.run.app`). |
| `NEXT_PUBLIC_WS_URL` | Public / Client | URL | Yes | WebSocket endpoint (e.g. `wss://neuroquant-api-6g57r5groa-el.a.run.app/ws`). |
| `NEXT_PUBLIC_SUPABASE_URL` | Public / Client | URL | Yes | Public Supabase API URL. |
| `NEXT_PUBLIC_SUPABASE_ANON_KEY` | Public / Client | Token | Yes | Public anon/publishable key for client-side Supabase authentication. |
| `NEXT_PUBLIC_RAZORPAY_KEY_ID` | Public / Client | Key ID | Yes (billing) | Public Razorpay Checkout key ID (`rzp_test_...` / `rzp_live_...`). |
| `NEXT_PUBLIC_LOG_LEVEL` | Public / Client | Config | No | Frontend structured logger level. |
| `SUPABASE_JWT_SECRET` | Server-only (Edge/Node) | Secret | No | Optional HS256 fallback used only in server-side `src/lib/auth-session.ts` middleware. |
| `NEXT_DISABLE_STANDALONE` | Build-only | Config | No | Set to `1` only on Windows hosts without Developer Mode symlink privileges (`output: 'standalone'` is enabled everywhere else). |

---

## 2. Backend Application (`backend` — Google Cloud Run / K8s)

### Core Runtime & Database
| Variable | Scope | Sensitivity | Required | Description |
|---|---|---|---|---|
| `ENVIRONMENT` | Server | Config | Yes | `production`, `staging`, `development`, or `test`. Defaults to `production` in Docker images. |
| `DATABASE_URL` | Server | Secret | Yes | Async SQLAlchemy URL using least-privilege role `nq_api` (never `postgres` superuser in production). |
| `READ_DATABASE_URL` | Server | Secret | Optional | Read-replica SQLAlchemy URL (falls back to primary when unset). |
| `MIGRATIONS_DATABASE_URL` | Server | Secret | Yes (migrations) | Sync session-mode DB URL for Alembic (`nq_migrator`, port `5432`). |
| `INGEST_DATABASE_URL` | Server | Secret | Optional | DB URL for market data ingestion role `nq_ingest`. |
| `DB_POOL_MODE` | Server | Config | No | `session` (default) or `transaction` (Cloud Run/Supavisor `:6543`). |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | Server | Config | No | Defaults `10` / `10`. |
| `DB_POOL_TIMEOUT` | Server | Config | No | Pool checkout wait timeout in seconds (default `10`). |
| `DB_STATEMENT_TIMEOUT_MS` | Server | Config | No | Postgres query timeout in milliseconds (default `15000`; also drives `command_timeout`). |
| `REDIS_URL` | Server | Secret | Optional (Cloud Run) / Managed in K8s | Redis URL (`rediss://...`). Process-local `localhost` Redis is rejected in production. |
| `REDIS_CONNECT_TIMEOUT` / `REDIS_SOCKET_TIMEOUT` | Server | Config | No | Defaults `1.0`s / `2.0`s. |
| `PORT` | Server | Config | Auto | Container listening port (`7860` in Docker/Cloud Run/K8s). |
| `WEB_CONCURRENCY` | Server | Config | No | Uvicorn worker count (default `2`). |
| `ALLOWED_HOSTS` | Server | Config | Yes (Prod) | Explicit comma-separated host allowlist (wildcards rejected in production). |
| `PUBLIC_API_BASE_URL` | Server | URL | No | Explicit public API origin used by `/api/v1/websocket_url/ws_url`. |
| `REQUEST_TIMEOUT_SECONDS` | Server | Config | No | Global HTTP request timeout in seconds (default `60.0`). |

### Auth, Security & WebSockets
| Variable | Scope | Sensitivity | Required | Description |
|---|---|---|---|---|
| `SUPABASE_URL` | Server | Config | Yes | Supabase project URL. |
| `SUPABASE_ANON_KEY` | Server | Config | Yes | Public anon/publishable key. |
| `SUPABASE_SECRET_KEY` | Server | Secret | Yes | Supabase service role key. |
| `SUPABASE_JWT_SECRET` | Server | Secret | Optional | Legacy HS256 fallback (JWKS is primary). |
| `WS_TICKET_SECRET` | Server | Secret | Yes (Prod) | Dedicated HMAC key signing short-lived WebSocket tickets. |
| `TRUSTED_PROXY_COUNT` | Server | Config | No | Trusted reverse proxy hops for `X-Forwarded-For` (`1` in Cloud Run/K8s). |

### Observability (100% Free OSS)
| Variable | Scope | Sensitivity | Required | Description |
|---|---|---|---|---|
| `ENABLE_PROMETHEUS_METRICS` | Server | Config | No | Default `true`. |
| `METRICS_TOKEN` | Server | Secret | Yes (Prod) | Bearer/`X-Metrics-Token` secret protecting `/metrics`. Backend fails closed (`503` if unset, `401` if invalid) in production. Read from env only in `deploy_health_gate.py`. |
| `PROMETHEUS_MULTIPROC_DIR` | Server | Config | Docker/K8s | Directory for multi-worker Prometheus metric aggregation (`/tmp/prometheus_multiproc` in Docker/K8s; cleaned on startup). |
| `OTEL_ENABLED` | Server | Config | No | Enable OpenTelemetry SDK span export (optional extra `neuroquant-backend[otel]`). |
| `OTEL_SERVICE_NAME` | Server | Config | No | Resource `service.name` (default `neuroquant-api`). |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Server | Config | No | OTLP/gRPC collector endpoint. |
| `OTEL_TRACES_SAMPLER_ARG` | Server | Config | No | Sampling fraction (default `0.1`). |
| `OTEL_INGEST_TOKEN` / `OTEL_BACKEND_ENDPOINT` / `OTEL_TLS_CA_FILE` | Collector | Secret/Config | Collector | Required for `infrastructure/otel/otel-collector-config.yaml` (TLS + Bearer auth). |
| `SENTRY_DSN` | Server | Secret | Optional | Optional error tracking DSN (`send_default_pii=False`, header/body scrubbing enabled). |

### Market Data, Email, Billing & ML
| Variable | Scope | Sensitivity | Required | Description |
|---|---|---|---|---|
| `LIVE_DATA_PROVIDER` | Server | Config | No | Default `yfinance`. |
| `UPSTOX_ENABLED` | Server | Config | No | Default `false`. |
| `UPSTOX_ANALYTICS_TOKEN` | Server | Secret | Optional | Read-only market data Analytics Token. |
| `UPSTOX_API_KEY` / `UPSTOX_API_SECRET` | Server | Secret | Optional | Upstox OAuth credentials. |
| `MODEL_DIR` | Server | Config | No | Canonical model directory override (defaults to `backend/data/models`). |
| `RESEND_API_KEY` / `EMAIL_FROM` | Server | Secret/Config | Optional | Primary transactional email provider. |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_USERNAME` / `SMTP_PASSWORD` | Server | Secret/Config | Optional | SMTP email fallback (e.g. Gmail App Password). |
| `SENDGRID_API_KEY` / `SENDGRID_FROM_EMAIL` | Server | Secret/Config | Optional | Legacy transactional email fallback. |
| `RAZORPAY_KEY_ID` / `RAZORPAY_KEY_SECRET` / `RAZORPAY_WEBHOOK_SECRET` | Server | Secret | Yes (billing) | Placeholder `replace_me` values are rejected in production. |
| `GROQ_API_KEY` / `GEMINI_API_KEY` | Server | Secret | Optional | LLM reasoning providers. |

---

## 3. Mandatory Safety Guardrails

The following variables are validated at startup in `backend/app/core/config.py` and **must not be bypassed**:

```bash
PAPER_TRADING_ONLY=true
LIVE_ORDER_EXECUTION_ENABLED=false
AUTOTRADE_MAX_QUOTE_AGE_SECONDS=120
```

- If `PAPER_TRADING_ONLY=false` or `LIVE_ORDER_EXECUTION_ENABLED=true`, startup fails immediately.
- In `ENVIRONMENT=production`, startup also fails if `DATABASE_URL`, `WS_TICKET_SECRET`, `METRICS_TOKEN`, or non-wildcard `ALLOWED_HOSTS` are missing/insecure, if `DATABASE_URL` uses the `postgres` superuser, if `REDIS_URL` points to `localhost`/`127.0.0.1`, or if `COOKIE_SECURE=false`.
