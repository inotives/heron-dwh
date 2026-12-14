"""Backend command line (spec 4.4).

Usage, inside the backend container:
    docker compose exec backend python -m src.cli seed

``seed`` runs the same idempotent seed as backend startup, as ``app_writer``.
It prints only counts, roles and emails, never a password or hash.
"""

import argparse
import asyncio
import sys

from src.core.config import SettingsError, load_settings
from src.core.db import Databases
from src.core.seed import SeedResult, seed_users


def _report(result: SeedResult) -> str:
    lines = [
        f"seed: {len(result.created)} created, {len(result.existing)} already present, "
        f"{len(result.skipped)} not configured"
    ]
    lines += [f"created {a.role.value} {a.email}" for a in result.created]
    lines += [f"already present {a.role.value} {a.email}" for a in result.existing]
    lines += [f"not configured {role.value}" for role in result.skipped]
    return "\n".join(lines)


async def _seed() -> int:
    try:
        settings = load_settings()
    except SettingsError as exc:
        # The message names variables only, never values (D15).
        print(f"seed aborted: {exc}", file=sys.stderr)
        return 2
    databases = Databases(settings)
    try:
        result = await seed_users(databases.app_writer, settings)
    except Exception as exc:
        # Only the exception type: driver messages can carry connection detail.
        print(f"seed failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    finally:
        await databases.dispose()
    print(_report(result))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("seed", help="create the configured seed users if they do not exist")
    args = parser.parse_args(argv)
    if args.command == "seed":
        return asyncio.run(_seed())
    return 2  # unreachable: argparse rejects unknown commands


if __name__ == "__main__":
    sys.exit(main())
