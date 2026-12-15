"""Coordinator advisory lock (D5, D8).

The backend runs with one uvicorn worker (D8). As a guard against a second
backend process, only the process holding this session-level advisory lock
runs startup reconciliation, the scheduler, and job launches. The lock lives on
one dedicated ``app_writer`` connection for the process lifetime; a check every
``CHECK_INTERVAL_SECONDS`` notices a lost connection (for example a database
restart), drops ``held``, and keeps trying to take the lock again.
"""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

logger = logging.getLogger(__name__)

# Fixed key for pg_try_advisory_lock; distinct from the user seed's lock key.
COORDINATOR_LOCK_KEY: Final = 7_201_510_002
CHECK_INTERVAL_SECONDS: Final = 30.0


class Coordinator:
    def __init__(
        self,
        engine: AsyncEngine,
        interval: float = CHECK_INTERVAL_SECONDS,
        on_acquired: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._engine = engine
        self._interval = interval
        self._on_acquired = on_acquired
        self._conn: AsyncConnection | None = None
        self._task: asyncio.Task | None = None
        self.held = False

    async def _close(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            with contextlib.suppress(Exception):
                await conn.close()

    async def _try_acquire(self) -> bool:
        try:
            conn = await self._engine.connect()
        except Exception as exc:
            logger.warning("coordinator: database unavailable (%s)", type(exc).__name__)
            return False
        try:
            got = await conn.scalar(
                text("SELECT pg_try_advisory_lock(:key)"), {"key": COORDINATOR_LOCK_KEY}
            )
            # Commit the implicit transaction; the session-level lock stays.
            await conn.commit()
        except Exception as exc:
            logger.warning("coordinator: lock attempt failed (%s)", type(exc).__name__)
            with contextlib.suppress(Exception):
                await conn.close()
            return False
        if not got:
            with contextlib.suppress(Exception):
                await conn.close()
            logger.warning("coordinator: lock is held by another backend process")
            return False
        self._conn = conn
        return True

    async def _still_held(self) -> bool:
        if self._conn is None:
            return False
        try:
            await self._conn.scalar(text("SELECT 1"))
            await self._conn.commit()
        except Exception as exc:
            logger.warning("coordinator: lock connection lost (%s)", type(exc).__name__)
            await self._close()
            return False
        return True

    async def check(self) -> bool:
        """Confirm or (re)take the lock; returns whether this process holds it."""
        if self.held and await self._still_held():
            return True
        was_held, self.held = self.held, False
        if await self._try_acquire():
            self.held = True
            logger.info("coordinator: lock %s", "re-acquired" if was_held else "acquired")
            if self._on_acquired is not None:
                try:
                    await self._on_acquired()
                except Exception as exc:
                    logger.error("coordinator: on-acquire step failed (%s)", type(exc).__name__)
        return self.held

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self._interval)
            try:
                await self.check()
            except Exception as exc:  # keep checking: one failure must not end the loop
                logger.error("coordinator: check failed (%s)", type(exc).__name__)

    async def start(self) -> None:
        await self.check()
        self._task = asyncio.create_task(self._loop(), name="heron-coordinator")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        if self._conn is not None and self.held:
            with contextlib.suppress(Exception):
                await self._conn.scalar(
                    text("SELECT pg_advisory_unlock(:key)"), {"key": COORDINATOR_LOCK_KEY}
                )
        self.held = False
        await self._close()
