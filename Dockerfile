# --- 1. The React app ------------------------------------------------------------------------------
FROM node:24-slim AS frontend
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-fund --no-audit
COPY frontend/ ./
RUN npm run build

# --- 2. The API, which also serves the React app -----------------------------------------------------
FROM python:3.14-slim
# setup.sh deletes old images by this label, and never those of the other app on the instance.
LABEL app=whatsapp-assistant

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MODELS_DIR=/app/models

WORKDIR /app/backend
COPY backend/requirements.txt .
RUN pip install -r requirements.txt

COPY backend/app ./app
COPY backend/knowledge_base ./knowledge_base
COPY --from=frontend /frontend/dist /app/frontend/dist

# The embedding model goes into the image: the container starts without downloading anything.
RUN python -c "from app.knowledge.embeddings import E5Embedder; E5Embedder()"
ENV HF_HUB_OFFLINE=1

# Unprivileged user; data/ (SQLite) is the only place it writes, mounted as a volume.
RUN useradd --create-home --uid 1000 app && mkdir -p /app/backend/data && chown app:app /app/backend/data
USER app

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/api/health')"

# One process on purpose: the worker, the rate limits and the queue assume it.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
