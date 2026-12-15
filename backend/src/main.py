"""FastAPI application entry point.

Run with exactly one worker (D8): ``uvicorn src.main:app --workers 1``.
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from src.api.v1 import admin, assets, auth
from src.api.v1.common import require_data_engineer
from src.core.config import SettingsError, load_settings
from src.core.db import Databases
from src.core.login_limiter import LoginLimiter
from src.core.seed import seed_users
from src.mcp_app import mcp_http_app, mcp_route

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
    app.state.login_limiter = LoginLimiter()
    try:
        # The FastMCP lifespan starts the /mcp session manager.
        async with mcp_http_app.lifespan(mcp_http_app):
            yield
    finally:
        await databases.dispose()


app = FastAPI(title="heron-dwh backend", version="0.1.0", lifespan=lifespan)
app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(assets.router)
app.router.routes.append(mcp_route)  # /mcp, behind the Bearer verifier


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    """422 without the rejected input: request bodies can hold passwords."""
    errors = [
        {"loc": list(error.get("loc", ())), "msg": error.get("msg", ""), "type": error.get("type")}
        for error in exc.errors()
    ]
    return JSONResponse({"detail": errors}, status_code=422)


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


@app.get("/api/v1/health/details", dependencies=[Depends(require_data_engineer)])
async def health_details(request: Request) -> JSONResponse:
    """Per-pool status and latency (D16), for data_engineer and super_admin.
    Never returns hosts, DSNs or exception text."""
    healthy, pools = await _check_pools(request)
    return JSONResponse(
        {"status": "ok" if healthy else "degraded", "pools": pools},
        status_code=200 if healthy else 503,
    )
