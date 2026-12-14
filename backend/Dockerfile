# syntax=docker/dockerfile:1.7
#
# API and worker image. The Compose stack runs this image as four processes:
# the HTTP API, the Alembic migration job, and two workers.
#
# Build context: repository root (see docker-compose.yml).

FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/home/appuser

WORKDIR /app

RUN groupadd --gid 10001 appuser \
    && useradd --uid 10001 --gid appuser --create-home --home-dir /home/appuser appuser

# Install the application and its pinned dependency ranges. The package code is
# copied first because setuptools needs it to build the wheel.
COPY backend/pyproject.toml ./pyproject.toml
COPY backend/app ./app
RUN pip install --no-cache-dir .

# Alembic needs the migration tree and its configuration next to the app.
COPY backend/alembic ./alembic
COPY backend/alembic.ini ./alembic.ini

USER appuser
EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
