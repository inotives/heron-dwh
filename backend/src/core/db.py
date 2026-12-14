"""The two async database engines (D8).

- ``app_writer``: read/write on ``auth``, ``config`` and ``audit``.
- ``mcp_reader``: read-only on ``mart``; every domain read goes through it.

Database URLs are rendered for logs only with the password hidden.
"""

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Final

from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from src.core.config import APP_WRITER_ROLE, MCP_READER_ROLE, Settings

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT_SECONDS: Final = 3.0
# Client-side limit for one statement. mcp_reader also has a server-side
# statement_timeout of 15s set on the role (bootstrap-roles.sh).
COMMAND_TIMEOUT_SECONDS: Final = 20.0
# Server-side statement_timeout for app_writer sessions.
APP_WRITER_STATEMENT_TIMEOUT_MS: Final = "15000"
HEALTH_CHECK_TIMEOUT_SECONDS: Final = 2.0


def build_url(settings: Settings, role: str) -> URL:
    passwords = {
        APP_WRITER_ROLE: settings.app_writer_password,
        MCP_READER_ROLE: settings.mcp_reader_password,
    }
    return URL.create(
        "postgresql+asyncpg",
        username=role,
        password=passwords[role].get_secret_value(),
        host=settings.db_host,
        port=settings.db_port,
        database=settings.db_name,
    )


def _create_engine(settings: Settings, role: str) -> AsyncEngine:
    server_settings = {"application_name": f"heron-backend-{role}"}
    if role == APP_WRITER_ROLE:
        server_settings["statement_timeout"] = APP_WRITER_STATEMENT_TIMEOUT_MS
    # mcp_reader keeps its role-level statement_timeout and read-only default.
    engine = create_async_engine(
        build_url(settings, role),
        pool_pre_ping=True,
        # Keep bound values (password hashes, token data) out of error text.
        hide_parameters=True,
        pool_size=5,
        max_overflow=5,
        pool_timeout=CONNECT_TIMEOUT_SECONDS,
        connect_args={
            "timeout": CONNECT_TIMEOUT_SECONDS,
            "command_timeout": COMMAND_TIMEOUT_SECONDS,
            "server_settings": server_settings,
        },
    )
    logger.info("created %s engine for %s", role, engine.url.render_as_string(hide_password=True))
    return engine


@dataclass(frozen=True)
class PoolStatus:
    ok: bool
    latency_ms: float


class Databases:
    """Holds the app_writer and mcp_reader engines for the app lifetime."""

    def __init__(self, settings: Settings) -> None:
        self.engines: dict[str, AsyncEngine] = {
            APP_WRITER_ROLE: _create_engine(settings, APP_WRITER_ROLE),
            MCP_READER_ROLE: _create_engine(settings, MCP_READER_ROLE),
        }

    @property
    def app_writer(self) -> AsyncEngine:
        return self.engines[APP_WRITER_ROLE]

    @property
    def mcp_reader(self) -> AsyncEngine:
        return self.engines[MCP_READER_ROLE]

    async def _ping(self, role: str) -> PoolStatus:
        start = time.perf_counter()
        try:
            async with asyncio.timeout(HEALTH_CHECK_TIMEOUT_SECONDS):
                async with self.engines[role].connect() as conn:
                    await conn.execute(text("SELECT 1"))
            ok = True
        except Exception as exc:
            # Log only the exception type: driver messages can carry hosts or
            # other connection detail, and are never returned to the caller.
            logger.warning("health check failed for pool %s: %s", role, type(exc).__name__)
            ok = False
        return PoolStatus(ok=ok, latency_ms=round((time.perf_counter() - start) * 1000, 1))

    async def check(self) -> dict[str, PoolStatus]:
        roles = list(self.engines)
        results = await asyncio.gather(*(self._ping(role) for role in roles))
        return dict(zip(roles, results, strict=True))

    async def dispose(self) -> None:
        await asyncio.gather(*(engine.dispose() for engine in self.engines.values()))
