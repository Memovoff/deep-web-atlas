# syntax=docker/dockerfile:1

# ---------- Stage 1: frontend build (React + Vite -> static dist) ----------
FROM node:22-alpine AS frontend-build
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---------- Stage 2: backend runtime (FastAPI + crawler worker) ------------
FROM python:3.13-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app/backend

# Keep the build toolchain current (audited pip has known CVEs).
RUN python -m pip install --no-cache-dir --upgrade "pip>=26.2"

COPY backend/requirements.txt ./requirements.txt
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY backend/app ./app
COPY backend/alembic ./alembic
COPY backend/alembic.ini ./alembic.ini

# Built SPA is served by FastAPI from PROJECT_ROOT/frontend/dist.
COPY --from=frontend-build /build/frontend/dist /app/frontend/dist

COPY docker/entrypoint.sh /usr/local/bin/atlas-entrypoint
RUN sed -i 's/\r$//' /usr/local/bin/atlas-entrypoint \
    && chmod +x /usr/local/bin/atlas-entrypoint \
    && useradd --create-home --uid 10001 atlas \
    && mkdir -p /app/backend/data \
    && chown -R atlas:atlas /app

USER atlas
EXPOSE 8000

ENTRYPOINT ["atlas-entrypoint"]
# API + built UI. The crawler worker service overrides this with `python -m app.worker`.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
