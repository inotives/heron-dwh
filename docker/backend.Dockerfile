# Backend and worker image: heron-backend:latest (D10).
# Build from the repository root:
#   docker build -f docker/backend.Dockerfile -t heron-backend:latest .
# The build context is filtered by docker/backend.Dockerfile.dockerignore.
# No secret is baked into this image; all credentials come from the runtime
# environment (D15).

FROM python:3.14-slim

# git is required by `dbt debug` (dependency check) and by dbt packages.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /usr/local/bin/uv

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH

WORKDIR /app

# Locked runtime dependencies only (no dev group), in a cached layer.
COPY backend/pyproject.toml backend/uv.lock backend/.python-version ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project

# Application, Alembic and dbt files.
COPY backend/ ./

RUN groupadd --gid 10001 heron \
    && useradd --uid 10001 --gid heron --create-home --home-dir /home/heron heron

USER 10001:10001

EXPOSE 8000

CMD ["uvicorn", "src.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
