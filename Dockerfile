# One image: the API also serves the built frontend. Docker is not installed on the development
# machine, so this file is reviewed but not yet built here; build and test it before relying on it.
#
# The container never migrates the database on start (several replicas would race each other):
# run migrations once per release as a separate step, for example the `migrate` service in
# docker-compose.yml:  alembic upgrade head

FROM node:22-alpine AS frontend
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
# DejaVu Sans: the health report's Unicode font (app/services/health_report.py).
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core     && rm -rf /var/lib/apt/lists/*
COPY backend/pyproject.toml backend/pyproject.toml
COPY backend/app backend/app
RUN pip install --no-cache-dir "./backend[postgres]"
COPY backend/alembic.ini backend/alembic.ini
COPY backend/alembic backend/alembic
COPY --from=frontend /build/dist frontend/dist

# An unprivileged user owns nothing but the model directory.
RUN useradd --system --uid 10001 --home-dir /app nba \
    && mkdir -p /app/data/models && chown -R nba /app/data
USER nba

WORKDIR /app/backend
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status == 200 else 1)"
# Forwarded headers are handled by the application, and only from NBA_TRUSTED_PROXIES
# (app/core/ratelimit.py), so uvicorn's own proxy-header handling is off.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --no-proxy-headers --no-access-log"]
