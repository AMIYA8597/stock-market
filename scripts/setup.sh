#!/usr/bin/env bash
# Local development setup script for NeuroQuant (monorepo).
# Sets up Python backend venv, Node/pnpm workspace, local env template, and
# runs Alembic migrations against the configured local database.

set -euo pipefail

echo "════════════════════════════════════════════════════════════════"
echo "NeuroQuant — Local Environment Setup"
echo "════════════════════════════════════════════════════════════════"

echo "✓ Checking prerequisites..."
command -v node >/dev/null || { echo "ERROR: Node.js 22 LTS required"; exit 1; }
command -v python3 >/dev/null || { echo "ERROR: Python 3.12+ required"; exit 1; }
command -v pnpm >/dev/null || { echo "ERROR: pnpm required (corepack enable && corepack prepare pnpm@8 --activate)"; exit 1; }

if ! command -v docker >/dev/null 2>&1; then
  echo "⚠ Docker not found — skipping local compose startup (ensure Postgres 17 & Redis 7 are running externally)."
  HAS_DOCKER=0
else
  HAS_DOCKER=1
fi

if [ ! -f .env ] && [ -f .env.example ]; then
  echo "📋 Creating .env from .env.example (fill in real local secrets before running)..."
  cp .env.example .env
fi

if [ ! -f backend/.env ] && [ -f backend/.env.example ]; then
  echo "📋 Creating backend/.env from backend/.env.example..."
  cp backend/.env.example backend/.env
fi

echo "🐍 Installing Python backend dependencies..."
if command -v uv >/dev/null 2>&1; then
  (cd backend && uv sync --frozen --all-extras)
else
  python3 -m venv backend/.venv
  # shellcheck disable=SC1091
  source backend/.venv/bin/activate
  pip install --upgrade pip setuptools wheel
  pip install -r backend/requirements-core.txt
fi

echo "📦 Installing Node workspace dependencies..."
pnpm install --frozen-lockfile

if [ "$HAS_DOCKER" -eq 1 ] && [ -f docker-compose.dev.yml ]; then
  echo "🐳 Starting local dev services (docker-compose.dev.yml)..."
  docker compose -f docker-compose.dev.yml up -d
fi

if [ -n "${MIGRATIONS_DATABASE_URL:-}" ] || [ -n "${DATABASE_URL:-}" ]; then
  echo "🗄️  Running Alembic migrations..."
  if command -v uv >/dev/null 2>&1; then
    (cd backend && uv run alembic upgrade head)
  else
    (cd backend && alembic upgrade head)
  fi
else
  echo "ℹ Skipping alembic upgrade head (set MIGRATIONS_DATABASE_URL or DATABASE_URL to run migrations)."
fi

echo ""
echo "════════════════════════════════════════════════════════════════"
echo "✅ NeuroQuant local setup complete!"
echo "  Frontend: pnpm --filter @neuroquant/web dev   (http://localhost:3000)"
echo "  Backend : cd backend && uvicorn app.main:app --reload --port 8000"
echo "════════════════════════════════════════════════════════════════"
