# NeuroQuant Database Backup, Retention & Restoration Runbook

This document defines NeuroQuant's database backup architecture, point-in-time recovery (PITR) policy, retention schedule, verification status, and tested restoration procedures.

---

## 1. Backup Tiers, Schedules & Retention Policies

| Tier | Mechanism | Schedule (UTC / IST) | Storage Location | Encryption & Integrity | Retention Policy | Target RPO | Target RTO |
|------|-----------|----------------------|------------------|------------------------|------------------|------------|------------|
| **Tier 1: Managed Physical Backups** | Supabase automated daily snapshots *(plan-dependent)* | Daily (managed by Supabase) | Supabase managed storage (`ap-northeast-1`) | Provider-managed AES-256 at rest | 7 days (Pro) / 14 days (Team) *(verify in dashboard)* | 24 h | ~15–60 min |
| **Tier 2: Managed PITR (WAL Archiving)** | Supabase Point-in-Time Recovery add-on *(Pro/Team + add-on)* | Continuous WAL shipping (~every 2 min) | Supabase managed WAL archive | Provider-managed AES-256 at rest | 7–28 days selectable *(verify in dashboard)* | ~2 min | ~10–45 min |
| **Tier 3: Off-Site Logical Backup** | [db-backup.yml](file:///d:/work/stock-market/.github/workflows/db-backup.yml) (`scripts/db_backup_restore.py backup`) | Daily `20:30 UTC` (**02:00 IST**, off-market) + manual `workflow_dispatch` | GitHub Actions artifacts + optional private GCS bucket (`BACKUP_GCS_BUCKET`) | GPG AES-256 symmetric (`BACKUP_ENCRYPTION_PASSPHRASE`), fail-closed before upload; SHA-256 manifest + `pg_restore --list` TOC check + metadata JSON | GitHub artifacts: **30 days**; GCS lifecycle: **30 d Standard → 90 d Nearline → 365 d Coldline → Delete at 365 d** | 24 h | < 15 min *(small/medium DB)* |
| **Tier 4: Logical GFS Pruning** | `scripts/db_backup_restore.py prune` | Run after local/VM backup pulls or retention jobs | Local/bucket mirror | Deletes companion `.sha256` and `.meta.json` atomically | **7 daily / 4 weekly (Sunday) / 12 monthly (1st)** | — | — |
| **Tier 5: Automated Restore Drill** | [db-restore-drill.yml](file:///d:/work/stock-market/.github/workflows/db-restore-drill.yml) | Weekly Sunday `21:30 UTC` (**Mon 03:00 IST**) + manual `workflow_dispatch` | Ephemeral GitHub Actions `postgres:17` service container (never production) | Downloads latest AES-256 `.dump.gpg` from GCS when configured (or executes an encrypted round-trip from a seeded `drill_source` DB), decrypts via GPG, checks SHA-256 + `pg_restore --list` + `--exit-on-error` + per-table row-count/Alembic parity | Step summary retained by GitHub | — | Measured each run |

GCS retention rules are checked into version control at [gcs-backup-lifecycle.json](file:///d:/work/stock-market/infrastructure/backup/gcs-backup-lifecycle.json).

---

## 2. Current Verification Matrix (Honest Status)

| Control | Status | Evidence / Owner Action |
|---------|--------|-------------------------|
| `scripts/db_backup_restore.py` (`backup`, `verify`, `prune`, `freshness`, `restore`) | **VERIFIED** (2026-12-30) | Passes `PGPASSWORD` via env var (never CLI argv); unit tests + isolated drill passed (Section 5). |
| Scheduled off-site backup workflow (`.github/workflows/db-backup.yml`) | **CONFIGURED** | Uses existing `CLOUDRUN_MIGRATIONS_DATABASE_URL` secret; fail-closed encryption guard skips upload until `BACKUP_ENCRYPTION_PASSPHRASE` is added. |
| Weekly automated restore drill (`.github/workflows/db-restore-drill.yml`) | **CONFIGURED** | Decrypts actual `.dump.gpg` encrypted archives (from GCS when configured, or ephemeral AES-256 round-trip in CI) and verifies schema + Alembic revision + per-table row counts against `postgres:17`. |
| GCS versioning, retention & lifecycle policy (`gcs-backup-lifecycle.json`) | **PENDING OWNER** | Create a private GCS bucket and apply versioning + 30-day retentionPolicy + lifecycle JSON: `gcloud storage buckets update gs://<BUCKET> --versioning --retention-period=30d --lifecycle-file=infrastructure/backup/gcs-backup-lifecycle.json`, then add `BACKUP_GCS_BUCKET` secret. |
| Encrypted upload passphrase (`BACKUP_ENCRYPTION_PASSPHRASE`) | **PENDING OWNER** | Generate a strong passphrase and save it in **GitHub Secrets** AND a separate password manager (never commit or lose it). |
| Supabase managed daily backup & PITR toggle | **UNVERIFIED (PENDING OWNER)** | Cannot be inspected from the repo or CLI. Verify in **Supabase Dashboard → Project Settings → Backups / Add-ons**: confirm plan tier (Pro/Team), daily backups enabled, PITR enabled if RPO < 24 h is required, and record actual retention days here. |
| Freshness / RPO alerting | **READY** | `python scripts/db_backup_restore.py freshness --dir backups --max-age-hours 26` exits non-zero if the newest backup is stale. |

---

## 3. Required Secrets & One-Time Setup Checklist (Owner)

### A. Verify Supabase Managed PITR
1. Open **Supabase Dashboard → Database → Backups**.
2. Confirm whether **Scheduled Backups** are active (note retention window).
3. For point-in-time recovery (RPO ~2 min), confirm **Point-in-Time Recovery (PITR)** add-on is enabled and check its retention window (7, 14, or 28 days).
4. Record the project reference, billing plan, and retention days in this doc (do **not** record passwords).

### B. Enable Encrypted Off-Site Backups in GitHub Actions
Already present in GitHub Secrets (verified via `gh secret list`):
- `CLOUDRUN_MIGRATIONS_DATABASE_URL` (session pooler port 5432, used for `pg_dump`)
- `GCP_SA_KEY` (used for Cloud Run; grant Storage Object Admin on the backup bucket only if archiving to GCS)

Add in **GitHub Repository → Settings → Secrets and variables → Actions**:
1. `BACKUP_ENCRYPTION_PASSPHRASE`: long random passphrase (store an offline copy in a password manager).
2. *(Optional, recommended)* `BACKUP_GCS_BUCKET`: private GCS bucket name (e.g. `neuroquant-db-backups`), with uniform bucket-level access and public access prevention enabled. Apply lifecycle retention:
   ```bash
   gcloud storage buckets update gs://YOUR_BACKUP_BUCKET \
     --lifecycle-file=infrastructure/backup/gcs-backup-lifecycle.json
   ```

---

## 4. Restoration Runbook

> **Safety Rule:** Always restore into a **separate recovery/staging database first**, verify parity, and only cut over or run destructive operations against production after explicit owner sign-off. `scripts/db_backup_restore.py restore` refuses any non-local host unless `--confirm-remote-restore` is passed explicitly.

### Scenario A: Point-in-Time Recovery (Accidental Delete / Bad Write) — Supabase PITR
1. **Freeze automated writes:** Engage the emergency kill switch (`POST /api/v1/trading/kill-switch` with org ADMIN token) and note the exact UTC timestamp **before** the bad change.
2. **Open Supabase Dashboard → Database → Backups → Point in Time.**
3. Choose the target UTC timestamp (at least 1–2 minutes before the incident).
4. Restore to a **new branch/staging project** (preferred for inspection) or follow Supabase's in-place restore wizard after confirming downtime tolerance.
5. Run the **Post-Restore Verification Checklist** (Section 4.E).
6. If restored to a new project, update `DATABASE_URL` / `MIGRATIONS_DATABASE_URL` in Cloud Run & GitHub Secrets, redeploy, verify `/readiness` and `/health`, and reset the kill switch only after checks pass.

### Scenario B: Restore Latest Daily Physical Backup — Supabase Dashboard
1. Engage the kill switch if the app is live and writing.
2. Open **Supabase Dashboard → Database → Backups → Scheduled backups**.
3. Select the latest healthy daily snapshot and trigger restore.
4. Run the **Post-Restore Verification Checklist** (Section 4.E).

### Scenario C: Off-Site Logical Restore (`scripts/db_backup_restore.py`)
Use this when recovering from an encrypted GitHub Actions artifact or GCS archive (`neuroquant-<TS>-<label>.dump.gpg`).

1. **Download artifact + checksums + metadata** from GitHub Actions (`db-backup-*`) or GCS:
   ```bash
   gcloud storage cp "gs://YOUR_BACKUP_BUCKET/postgres/daily/YYYY/MM/DD/neuroquant-*" ./restore/
   ```
2. **Verify encrypted archive checksum:**
   ```bash
   cd restore
   sha256sum -c neuroquant-YYYYMMDDTHHMMSSZ-scheduled.dump.gpg.sha256
   ```
3. **Decrypt archive (requires `BACKUP_ENCRYPTION_PASSPHRASE`):**
   ```bash
   gpg --decrypt \
     --output neuroquant-YYYYMMDDTHHMMSSZ-scheduled.dump \
     neuroquant-YYYYMMDDTHHMMSSZ-scheduled.dump.gpg
   ```
4. **Verify plaintext dump SHA-256 and archive TOC:**
   ```bash
   python scripts/db_backup_restore.py verify \
     --backup restore/neuroquant-YYYYMMDDTHHMMSSZ-scheduled.dump \
     --check-toc
   ```
5. **Restore into a clean local/staging database:**
   ```bash
   python scripts/db_backup_restore.py restore \
     --backup restore/neuroquant-YYYYMMDDTHHMMSSZ-scheduled.dump \
     --url "postgresql://postgres:password@127.0.0.1:5432/neuroquant_restore_check" \
     --check-toc
   ```
   *(For a non-local recovery target, add `--confirm-remote-restore` ONLY after verifying the target host twice.)*
6. **Run the Post-Restore Verification Checklist** (Section 4.E).
7. **Scrub temporary plaintext dumps** after verification:
   ```bash
   rm -f restore/*.dump
   ```

### Scenario D: Failed Schema Migration Rollback
1. Roll back Cloud Run traffic to the previous healthy revision:
   ```bash
   gcloud run services update-traffic neuroquant-api \
     --to-revisions=PREVIOUS_REVISION=100 --region=asia-south1 --project=tradebit-396406
   ```
2. Inspect `alembic_version` and compare against the failed migration.
3. If the migration was non-reversible or corrupted data, restore the pre-migration backup (`label=pre-migration`) using Scenario A or Scenario C.

### E. Post-Restore Verification Checklist
Run against the restored database before pointing traffic at it:
```sql
SELECT version_num FROM alembic_version;
SELECT count(*) AS public_tables FROM information_schema.tables WHERE table_schema = 'public';
SELECT 'users' AS tbl, count(*) FROM users
UNION ALL SELECT 'organizations', count(*) FROM organizations
UNION ALL SELECT 'paper_orders', count(*) FROM paper_orders
UNION ALL SELECT 'paper_positions', count(*) FROM paper_positions
UNION ALL SELECT 'alerts', count(*) FROM alerts
UNION ALL SELECT 'audit_log', count(*) FROM audit_log;
```
Also verify via API:
- `GET /readiness` returns `200` with `{"status": "ready", "database": "ok"}`
- `GET /health` reports `schema: "ok"` (matches code Alembic head) and `db: "ok"`
- `GET /metrics` responds `200` (with Bearer `$METRICS_TOKEN` if set)

---

## 5. Measured Restore Drill Record (2026-12-29)

Executed locally against an isolated, throwaway **PostgreSQL 18.0** cluster on `127.0.0.1:55439` (never touching production or any existing database), using [db_backup_restore.py](file:///d:/work/stock-market/scripts/db_backup_restore.py). The cluster was stopped and deleted immediately afterward.

| Metric | Measured Result |
|--------|-----------------|
| Tooling | `pg_dump (PostgreSQL) 18.0`, `pg_restore`, `--format=custom --compress=9 --no-owner --no-privileges --exit-on-error` |
| Source schema | `alembic_version` (`f8a2c4e1b903`), `organizations` (1), `users` (2), `paper_orders` (250, notional sum `2813750.0000`), `audit_log` (1) |
| Backup duration | **0.426 s** |
| Backup size | **8,451 bytes** |
| SHA-256 | `acfc6c68d23a216487fd9df7c793e1175296421784e9c808af51a068cb897c76` |
| Archive TOC check | **Passed** (`toc_entries=18`) |
| Freshness check (26 h RPO) | **Passed** (`0.1h old`) |
| Restore duration (RTO) | **0.151 s** into clean `neuroquant_drill_restore` |
| Parity check | **100% match**: `tables=5 \| alembic=f8a2c4e1b903 \| orders=250,notional=2813750.0000 \| orgs=1 \| users=2 \| audit=1` |
| Remote-host safety guard | **Refused** `prod.supabase.com:5432` without `--confirm-remote-restore` (exit code `2`) |
| Production Supabase drill | **Not executed** (requires owner approval and staging/branch DB) |

---

## 6. Routine Maintenance Cadence
- **Daily:** `db-backup.yml` runs at `02:00 IST`; monitor GitHub Actions failures.
- **Weekly:** `db-restore-drill.yml` runs Monday `03:00 IST`; confirm green parity summary.
- **Monthly:** Run `scripts/db_backup_restore.py prune --dry-run` on any local/VM backup mirrors and review GCS storage class transitions.
- **Quarterly:** Perform a manual restore drill from an **actual encrypted production backup** into an isolated Supabase branch or local Postgres instance, record actual RTO in Section 5, and confirm `BACKUP_ENCRYPTION_PASSPHRASE` recovery works.
