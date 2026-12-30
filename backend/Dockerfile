FROM python:3.12-slim

WORKDIR /app

# System dependencies for TA-Lib and scientific computing
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt requirements-core.txt ./
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

COPY . .

RUN useradd --create-home --uid 1000 appuser && \
    chown -R appuser:appuser /app

USER appuser

EXPOSE 7860

ENV NUMBA_DISABLE_JIT=1 \
    ENVIRONMENT=production \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=7860 \
    WEB_CONCURRENCY=2 \
    UVICORN_TIMEOUT_KEEP_ALIVE=30 \
    UVICORN_LIMIT_CONCURRENCY=200 \
    UVICORN_BACKLOG=2048

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://127.0.0.1:7860/healthz || exit 1

CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-7860} --workers ${WEB_CONCURRENCY:-2} --proxy-headers --forwarded-allow-ips=\"${FORWARDED_ALLOW_IPS:-127.0.0.1,169.254.0.0/16,10.0.0.0/8}\" --backlog ${UVICORN_BACKLOG:-2048} --timeout-keep-alive ${UVICORN_TIMEOUT_KEEP_ALIVE:-30} --timeout-graceful-shutdown 30 --limit-concurrency ${UVICORN_LIMIT_CONCURRENCY:-200} --no-access-log"]
