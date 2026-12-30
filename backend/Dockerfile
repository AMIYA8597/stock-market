# Multi-stage lean production build for NeuroQuant backend API
# Build arg REQUIREMENTS_FILE defaults to requirements-core.txt (lean API + classical ML).
# Pass --build-arg REQUIREMENTS_FILE=requirements.txt for full deep-learning extras.
FROM python:3.12.9-slim AS builder

ARG REQUIREMENTS_FILE=requirements-core.txt

WORKDIR /build

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt requirements-core.txt ./
RUN pip install --no-cache-dir --upgrade pip setuptools wheel && \
    pip install --no-cache-dir -r "${REQUIREMENTS_FILE}"

FROM python:3.12.9-slim AS runtime

WORKDIR /app

# Runtime-only shared libraries (no build-essential, no libpq-dev headers).
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /opt/venv /opt/venv

RUN useradd --create-home --uid 1000 appuser && \
    mkdir -p /tmp/prometheus_multiproc && \
    chown -R appuser:appuser /app /tmp/prometheus_multiproc

COPY --chown=appuser:appuser . .

USER appuser

EXPOSE 7860

ENV PATH="/opt/venv/bin:$PATH" \
    NUMBA_DISABLE_JIT=1 \
    ENVIRONMENT=production \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=7860 \
    WEB_CONCURRENCY=2 \
    PROMETHEUS_MULTIPROC_DIR=/tmp/prometheus_multiproc \
    UVICORN_TIMEOUT_KEEP_ALIVE=30 \
    UVICORN_LIMIT_CONCURRENCY=200 \
    UVICORN_BACKLOG=2048

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://127.0.0.1:7860/healthz || exit 1

CMD ["sh", "-c", "mkdir -p \"${PROMETHEUS_MULTIPROC_DIR}\" && rm -f \"${PROMETHEUS_MULTIPROC_DIR}\"/*.db && exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-7860} --workers ${WEB_CONCURRENCY:-2} --proxy-headers --forwarded-allow-ips=\"${FORWARDED_ALLOW_IPS:-127.0.0.1,169.254.0.0/16,10.0.0.0/8}\" --backlog ${UVICORN_BACKLOG:-2048} --timeout-keep-alive ${UVICORN_TIMEOUT_KEEP_ALIVE:-30} --timeout-graceful-shutdown 30 --limit-concurrency ${UVICORN_LIMIT_CONCURRENCY:-200} --no-access-log"]
