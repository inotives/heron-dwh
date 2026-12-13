"""Alembic environment (D19).

Migrations connect as the `migrator` role. Credentials come only from this
process's environment (MIGRATOR_PASSWORD, DB_HOST, DB_PORT, DB_NAME), not from
the backend runtime settings, so the runtime backend never needs
MIGRATOR_PASSWORD. The version table lives in `audit`, which `migrator` owns.
"""

import asyncio
import os
import sys
from logging.config import fileConfig

from alembic import context
from sqlalchemy import URL, pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

MIGRATOR_ROLE = "migrator"
VERSION_TABLE_SCHEMA = "audit"
PLACEHOLDER_SECRET = "change-me"  # noqa: S105 - the .env.example placeholder, not a secret
CONNECT_TIMEOUT_SECONDS = 10.0

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)
target_metadata = None


def _require(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit(f"alembic: required variable {name} is missing or empty")
    if value == PLACEHOLDER_SECRET:
        sys.exit(f"alembic: required variable {name} is still the change-me placeholder")
    return value


def _url(with_password: bool) -> URL:
    port = _require("DB_PORT")
    if not port.isdigit():
        sys.exit("alembic: DB_PORT must be a port number")
    return URL.create(
        "postgresql+asyncpg",
        username=MIGRATOR_ROLE,
        password=_require("MIGRATOR_PASSWORD") if with_password else None,
        host=_require("DB_HOST"),
        port=int(port),
        database=_require("DB_NAME"),
    )


def _configure(**kwargs) -> None:
    context.configure(
        target_metadata=target_metadata,
        version_table_schema=VERSION_TABLE_SCHEMA,
        **kwargs,
    )


def run_migrations_offline() -> None:
    """Emit SQL to stdout. No connection and no password are needed."""
    _configure(url=_url(with_password=False), literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def _run_sync(connection: Connection) -> None:
    _configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(
        _url(with_password=True),
        poolclass=pool.NullPool,
        connect_args={
            "timeout": CONNECT_TIMEOUT_SECONDS,
            "server_settings": {"application_name": "heron-migrate"},
        },
    )
    try:
        async with engine.connect() as connection:
            await connection.run_sync(_run_sync)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
