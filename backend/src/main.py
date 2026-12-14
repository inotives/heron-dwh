"""FastAPI application entry point.

Run with exactly one worker (D8): ``uvicorn src.main:app --workers 1``.
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from src.core.config import SettingsError, load_settings
from src.core.db import Databases
from src.core.seed import seed_users

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("heron.backend")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    try:
        settings = load_settings()
    except SettingsError as exc:
        # The message names variables only, never values (D15).
        logger.error("startup aborted: %s", exc)
        raise SystemExit(1) from None
    databases = Databases(settings)
    try:
        await seed_users(databases.app_writer, settings)
    except Exception as exc:
        # Only the exception type: driver messages can carry connection detail.
        logger.error("startup aborted: user seed failed (%s)", type(exc).__name__)
        await databases.dispose()
        raise SystemExit(1) from None
    app.state.settings = settings
    app.state.databases = databases
    try:
        yield
    finally:
        await databases.dispose()


app = FastAPI(title="heron-dwh backend", version="0.1.0", lifespan=lifespan)


async def _check_pools(request: Request) -> tuple[bool, dict]:
    statuses = await request.app.state.databases.check()
    healthy = all(status.ok for status in statuses.values())
    pools = {
        name: {"ok": status.ok, "latency_ms": status.latency_ms}
        for name, status in statuses.items()
    }
    return healthy, pools


@app.get("/api/v1/health")
async def health(request: Request) -> JSONResponse:
    """Public liveness (D16): status only, 200 when both pools answer, else 503."""
    healthy, _ = await _check_pools(request)
    if healthy:
        return JSONResponse({"status": "ok"}, status_code=200)
    return JSONResponse({"status": "degraded"}, status_code=503)


@app.get("/api/v1/health/details")
async def health_details(request: Request) -> JSONResponse:
    """Per-pool status and latency (D16). Unauthenticated until Phase 1 adds the
    data_engineer+ guard. Never returns hosts, DSNs or exception text."""
    healthy, pools = await _check_pools(request)
    return JSONResponse(
        {"status": "ok" if healthy else "degraded", "pools": pools},
        status_code=200 if healthy else 503,
    )
