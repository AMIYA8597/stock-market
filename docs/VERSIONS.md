# NeuroQuant Pinned Versions

Verified directly against repository manifests, Dockerfiles, and CI workflows.

| Component | Version | Source |
|-----------|---------|--------|
| **Python** | `3.12` (Docker: `python:3.12.9-slim`, CI: `3.12`) | `Dockerfile`, `backend/Dockerfile`, `.github/workflows/ci.yml` |
| **Node.js** | `22` (Docker: `node:22.14-slim`, CI: `22`) | `Dockerfile.web`, `.github/workflows/ci.yml` |
| **pnpm** | `8.15.6` | `package.json` (`packageManager`) |
| **Next.js** | `14.2.35` *(includes CVE-2025-29927 fix from `14.2.25+`)* | `apps/web/package.json` |
| **PostgreSQL** | `17` (K8s: `postgres:17.4`, CI: `postgres:17`) | `infrastructure/k8s/deployments.yaml`, `.github/workflows/ci.yml` |
| **Redis** | `7` (K8s: `redis:7.2.7-alpine`, CI: `redis:7`) | `infrastructure/k8s/deployments.yaml`, `.github/workflows/ci.yml` |
| **Uvicorn** | `>=0.27.0` (`uvicorn[standard]`, port `7860`, `--workers 2`) | `backend/requirements-core.txt`, `backend/Dockerfile` |
| **Structlog** | `>=23.3.0` *(unified backend JSON logger; `loguru` removed from runtime code)* | `backend/requirements-core.txt`, `backend/app/core/logging.py` |
| **Prometheus Client** | `>=0.19.0` *(multiprocess mode via `PROMETHEUS_MULTIPROC_DIR`)* | `backend/requirements-core.txt`, `backend/app/core/metrics.py` |
| **Playwright** | `^1.63.0` | `apps/web/package.json` |
| **Vitest** | `^5.0.1` | `apps/web/package.json` |
| **TypeScript** | `^5.4.5` | `apps/web/package.json` |
