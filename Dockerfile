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
    PORT=7860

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

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "7860", "--proxy-headers"]
