# NeuroQuant Operations Runbook

## 1. Incident Severity & Response Flow

```text
[Incident Detected] -> [1. Check Health & Metrics] -> [2. Identify Affected Layer] -> [3. Execute Runbook SOP]
```

### Fast Health & Observability Commands
```bash
# Liveness (fast process check)
curl -s https://neuroquant-api-6g57r5groa-el.a.run.app/liveness | jq .

# Readiness (DB + configured Redis check; returns 503 when unavailable)
curl -s https://neuroquant-api-6g57r5groa-el.a.run.app/readiness | jq .
curl -s https://neuroquant-api-6g57r5groa-el.a.run.app/api/v1/ready | jq .

# Full public health status (internal breakers/tasks/telemetry redacted)
curl -s https://neuroquant-api-6g57r5groa-el.a.run.app/health | jq .

# Detailed diagnostics (requires platform-admin Bearer token)
curl -s -H "Authorization: Bearer $ADMIN_TOKEN" https://neuroquant-api-6g57r5groa-el.a.run.app/health/detailed | jq .

# Live Data Provider Feed Status
curl -s https://neuroquant-api-6g57r5groa-el.a.run.app/api/v1/health/live-data | jq .

# Prometheus Metrics (METRICS_TOKEN is REQUIRED in production; fails closed 503/401)
curl -s -H "Authorization: Bearer $METRICS_TOKEN" https://neuroquant-api-6g57r5groa-el.a.run.app/metrics | grep -E "^nq_" | head -n 40
```

---

## 2. Standard Operating Procedures (SOP)

### SOP-01: HTTP 500 / 502 / 503 Internal Server Error
1. **Diagnosis**:
   - Capture the `Reference: <request_id>` shown in the UI error fallback or `X-Request-ID` response header.
   - Search Google Cloud Run logs by `request_id`:
     ```bash
     gcloud logging read "resource.type=cloud_run_revision AND (severity>=ERROR OR jsonPayload.request_id=REQ_ID)" --project=tradebit-396406 --limit=50
     ```
   - Check if database connection pool is exhausted or pgBouncer is rejecting connections.
2. **Mitigation**:
   - Verify `DATABASE_URL` uses the transaction pooler (`aws-0-ap-northeast-1.pooler.supabase.com:6543`) rather than the session direct port (`5432`).
   - If a new revision deployed with broken migrations, rollback using Cloud Run revision traffic split:
     ```bash
     gcloud run services update-traffic neuroquant-api --to-revisions=PREVIOUS_REVISION=100 --region=asia-south1 --project=tradebit-396406
     ```

### SOP-02: HTTP 429 Too Many Requests
1. **Diagnosis**:
   - Inspect `nq_rate_limit_exceeded_total{scope=...}` on `/metrics` and check `Retry-After` headers.
   - Ensure clients are using the batch endpoint: `GET /api/v1/market/quotes?symbols=...`.
2. **Mitigation**:
   - Auth endpoints enforce `AUTH_RATE_LIMIT` (default `10/minute`); general routes enforce `DEFAULT_RATE_LIMIT`.
   - If Upstox returns 429, check upstream quota consumption and verify the provider circuit breaker is protecting fallback calls.

### SOP-03: Upstox Token Expiration & Re-authentication
Upstox access tokens expire daily.
1. **Automated Refresh**:
   - A scheduled task or broker login flow exchanges the authorization code for a new bearer token.
2. **Manual Token Injection**:
   - Generate a valid token via Upstox Developer Portal.
   - Update Google Cloud Secret Manager:
     ```bash
     echo -n "NEW_UPSTOX_TOKEN" | gcloud secrets versions add UPSTOX_ANALYTICS_TOKEN --data-file=- --project=tradebit-396406
     ```
   - Redeploy or restart Cloud Run instances to pick up the updated secret.

### SOP-04: WebSocket Connection Failures & Reconnection Storms
1. **Diagnosis**:
   - Check client console for `WebSocket connection to 'wss://...' failed`.
   - Verify the client requests a ticket via `POST /api/v1/websocket_url/ticket` before connecting.
   - Inspect `nq_ws_active_connections` on `/metrics`.
2. **Mitigation**:
   - Verify `NEXT_PUBLIC_WS_URL` is set to `wss://neuroquant-api-6g57r5groa-el.a.run.app/ws`.
   - Cloud Run deploys with `--port 7860 --no-session-affinity --timeout 300s`; cross-instance WebSocket fan-out uses shared Redis Pub/Sub (avoiding sticky-session imbalance).

### SOP-05: Paper Trading & Emergency Kill Switch
1. **Verification**:
   - Verify `PAPER_TRADING_ONLY=true` and `LIVE_ORDER_EXECUTION_ENABLED=false` are set.
   - Check live kill-switch status:
     ```bash
     curl -s -H "Authorization: Bearer $ADMIN_TOKEN" https://neuroquant-api-6g57r5groa-el.a.run.app/api/v1/trading/kill-switch | jq .
     ```
2. **Emergency Kill Switch**:
   - To immediately stop all automated scans and broker-routed paper orders:
     - Call `POST /api/v1/trading/kill-switch` with an org `ADMIN`/`OWNER` bearer token and JSON body `{"reason": "incident description"}`.
     - For a hard environment-level override that persists across restarts, set `AUTOTRADE_ENABLED=false`.
   - Confirm `nq_kill_switch_active 1` on `/metrics` and verify `KILL_SWITCH_ENGAGED` appears in `GET /api/v1/trading/audit-log`.
3. **Recovery / Reset**:
   - After root-cause mitigation, call `POST /api/v1/trading/kill-switch/reset` with an org `ADMIN`/`OWNER` bearer token (if `AUTOTRADE_ENABLED=false` is set, env override keeps the switch active until cleared).

### SOP-06: Open Market Data Circuit Breakers
1. **Diagnosis**:
   - Check `circuit_breakers` in `GET /health` or `nq_circuit_breaker_state` on `/metrics` (`0=closed`, `1=open`, `2=half_open`).
   - Alert `CircuitBreakerOpen` fires after a provider remains open for 2 minutes.
2. **Mitigation**:
   - Verify requests are failing over to secondary providers (`yfinance` / `nse` / `stooq`).
   - Once the upstream recovers, the breaker automatically probes after `CIRCUIT_BREAKER_RECOVERY_SECONDS` (default 30s) and closes on success.

### SOP-07: Redis Outage & Automatic Recovery
1. **Behavior**:
   - If `REDIS_URL` is configured and Redis drops, the API logs `redis_health_ping_failed_switching_to_fallback`, serves traffic using the bounded `InMemoryCache`, and retries reconnection after cooldown.
   - If `REDIS_URL` is intentionally empty (Cloud Run default), `/health` reports `redis: "not_configured"` and `/api/v1/ready` remains 200.
2. **Verification**:
   - Check `nq_redis_reconnects_total{outcome=...}` on `/metrics` and `redis` status on `/health`.

---

## 3. Rollback Procedures

### Frontend (Vercel)
1. Open Vercel Project Dashboard (`https://vercel.com/neuroquant-sm`).
2. Navigate to **Deployments**.
3. Locate the previous stable production deployment and click **Instant Rollback**.

### Backend (Google Cloud Run — Automated & Manual)
Every push to `main` touching `backend/**` runs a serialized blue/green deploy in `.github/workflows/deploy-backend.yml` (`cancel-in-progress: false`):
1. Builds and tags an immutable image from `backend/Dockerfile` (multi-stage lean image, `requirements-core.txt`, `PROMETHEUS_MULTIPROC_DIR=/tmp/prometheus_multiproc`, port `7860`) as `gcr.io/tradebit-396406/neuroquant-api:<commit-sha>` (and tags `:latest` only after soak succeeds).
2. Captures the currently serving stable revision (`PREV_REVISION`) and deploys the new candidate with `--no-traffic --tag candidate` and `METRICS_TOKEN` from `CLOUDRUN_METRICS_TOKEN`.
3. Runs `scripts/deploy_health_gate.py monitor --require-metrics` against the candidate URL (20s soak, 0% probe error budget, 0% 5xx budget, rejects `"degraded"` status, fails closed if `/metrics` is unavailable, reads `METRICS_TOKEN` from env only).
4. Promotes 100% traffic only after the candidate gate passes, then runs a 60s post-shift soak & error-budget gate (`--require-metrics`, `max-error-rate 0.05`, `max-5xx-rate 0.01`, `max-p95-ms 2500`, `max-consecutive-failures 2`).
5. On any gate failure, automatically shifts 100% traffic back to `PREV_REVISION`, verifies `/liveness`, `/readiness`, and `/health`, writes a rollback summary to `$GITHUB_STEP_SUMMARY`, uploads JSON reports, and fails the workflow run.

Manual emergency rollback:
1. Preferred: trigger `.github/workflows/rollback-backend.yml` via **Actions → Rollback Backend → Run workflow** (leave `target_revision` blank to restore the previous Ready revision).
2. CLI fallback:
   ```bash
   gcloud run revisions list --service=neuroquant-api --region=asia-south1 --project=tradebit-396406
   gcloud run services update-traffic neuroquant-api --to-revisions=neuroquant-api-PREVIOUS_ID=100 --region=asia-south1 --project=tradebit-396406
   ```
3. Verify `/readiness` and `/health` on the restored revision.

---

## 4. Database Backup & Restore Drills
Full backup schedule, PITR verification matrix, GFS retention policy, GCS versioning/retention lifecycle rules, and the encrypted PostgreSQL 17 restore drill are documented in [BACKUP_AND_RESTORE_RUNBOOK.md](file:///d:/work/stock-market/docs/BACKUP_AND_RESTORE_RUNBOOK.md).

Note: `scripts/db_backup_restore.py` strips URL passwords and passes them via `PGPASSWORD` env var (never on CLI argv).
Kubernetes hardening (`infrastructure/k8s/`): Postgres `17.4` and Redis `7.2.7-alpine` run as `StatefulSet`s with PVCs, `redis.conf` + secret `auth.conf` (never `-a` on argv), `NetworkPolicy` restricting DB/Redis to backend/worker pods, `frontend-service` as `ClusterIP` behind Ingress, hardened read-only Celery workers with `PodDisruptionBudget` including ML workers, and Alertmanager OSS wired in `infrastructure/prometheus/prometheus.yml` + `alertmanager.yml`.

Automated workflows:
- Daily encrypted off-site backup (`02:00 IST`): `.github/workflows/db-backup.yml`
- Weekly ephemeral restore drill (`Mon 03:00 IST`): `.github/workflows/db-restore-drill.yml`
- GCS lifecycle retention config: `infrastructure/backup/gcs-backup-lifecycle.json`

Quick local commands (never overwrite production without explicit approval):
```bash
# Backup with SHA-256 manifest + metadata JSON
python scripts/db_backup_restore.py backup --url "$MIGRATIONS_DATABASE_URL" --output backups/nq-$(date -u +%Y%m%dT%H%M%SZ).dump

# Verify backup integrity (SHA-256 + archive TOC)
python scripts/db_backup_restore.py verify --backup backups/nq-YYYYMMDDTHHMMSSZ.dump --check-toc

# Check freshness against 26h RPO limit
python scripts/db_backup_restore.py freshness --dir backups --max-age-hours 26

# Preview GFS retention pruning (7 daily / 4 weekly / 12 monthly)
python scripts/db_backup_restore.py prune --dir backups --dry-run

# Restore to a local verification DB (non-local hosts are refused unless --confirm-remote-restore is passed)
python scripts/db_backup_restore.py restore --backup backups/nq-YYYYMMDDTHHMMSSZ.dump --url "postgresql://postgres:password@localhost:5432/restore_test" --check-toc
```

## 5. Automated Safety Checks
Run locally before pushing:
```bash
python scripts/honesty_guard.py
python scripts/guard.py
python scripts/safety_check.py
```
