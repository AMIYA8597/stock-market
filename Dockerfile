FROM python:3.12-slim

WORKDIR /app/backend

# ENVIRONMENT defaults to production. The app's default is "development", and
# development turns off every payment guard (webhooks accepted without a
# signature, test-mode payments), so an image that forgot to set it would be
# unsafe to expose. Production validation does not require broker keys
# (paper trading needs none), so this boots as long as DATABASE_URL is set.
ENV ENVIRONMENT=production \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=7860 \
    WEB_CONCURRENCY=2 \
    UVICORN_TIMEOUT_KEEP_ALIVE=30 \
    UVICORN_LIMIT_CONCURRENCY=200 \
    UVICORN_BACKLOG=2048

# System deps needed to build a couple of the scientific-computing wheels.
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    curl \
    && rm -rf /var/lib/apt/lists/*

# requirements-core.txt (API + classical ML, no deep learning) keeps the
# image small and the build fast -- the right default for a free-tier
# host. Swap in requirements.txt (adds torch/transformers/torch-geometric)
# if you need the deep-learning models and have the resources for it.
COPY backend/requirements-core.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements-core.txt

COPY backend/ /app/backend/

RUN useradd --create-home --uid 1000 appuser && \
    chown -R appuser:appuser /app
USER appuser

EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://127.0.0.1:7860/healthz || exit 1

CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-7860} --workers ${WEB_CONCURRENCY:-2} --proxy-headers --forwarded-allow-ips=\"${FORWARDED_ALLOW_IPS:-127.0.0.1,169.254.0.0/16,10.0.0.0/8}\" --backlog ${UVICORN_BACKLOG:-2048} --timeout-keep-alive ${UVICORN_TIMEOUT_KEEP_ALIVE:-30} --timeout-graceful-shutdown 30 --limit-concurrency ${UVICORN_LIMIT_CONCURRENCY:-200} --no-access-log"]
