"""Idempotent user seed (spec 4.4, IP-0002 "Seeding").

One account per role comes from the settings. ``seed_users()`` runs in one
transaction as ``app_writer`` and holds a transaction-level advisory lock, so
a startup seed and a CLI seed never run at the same time. A user whose
normalized email already exists is never changed: no password, role or
status update. A new user gets a ``local`` auth account with an argon2 hash.

Nothing here logs or returns a password or hash; results carry only roles and
emails.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Final

from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from src.core.auth import Role
from src.core.config import Settings
from src.core.security import hash_password

logger = logging.getLogger(__name__)

# Fixed key for pg_advisory_xact_lock: ASCII "heronsed".
SEED_ADVISORY_LOCK_KEY: Final = 0x6865726F6E736564
LOCAL_PROVIDER: Final = "local"


@dataclass(frozen=True)
class SeedAccount:
    role: Role
    email: str
    password: SecretStr = field(repr=False)


@dataclass
class SeedResult:
    created: list[SeedAccount] = field(default_factory=list)
    existing: list[SeedAccount] = field(default_factory=list)
    skipped: list[Role] = field(default_factory=list)


def configured_accounts(settings: Settings) -> tuple[list[SeedAccount], list[Role]]:
    """Return the configured seed accounts and the roles whose pair is empty."""
    pairs = (
        (Role.SUPER_ADMIN, settings.seed_superadmin_email, settings.seed_superadmin_password),
        (
            Role.DATA_ENGINEER,
            settings.seed_data_engineer_email,
            settings.seed_data_engineer_password,
        ),
        (Role.DATA_ANALYST, settings.seed_data_analyst_email, settings.seed_data_analyst_password),
    )
    accounts = [SeedAccount(role, email, password) for role, email, password in pairs if email]
    skipped = [role for role, email, _ in pairs if not email]
    return accounts, skipped


async def seed_users(engine: AsyncEngine, settings: Settings) -> SeedResult:
    accounts, skipped = configured_accounts(settings)
    result = SeedResult(skipped=skipped)
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": SEED_ADVISORY_LOCK_KEY}
        )
        for account in accounts:
            exists = await conn.scalar(
                text("SELECT 1 FROM auth.users WHERE email = :email"), {"email": account.email}
            )
            if exists:
                result.existing.append(account)
                continue
            # argon2 is CPU-bound; keep the event loop free.
            password_hash = await asyncio.to_thread(
                hash_password, account.password.get_secret_value()
            )
            user_id = await conn.scalar(
                text(
                    "INSERT INTO auth.users (email, role) "
                    "VALUES (:email, CAST(:role AS auth.user_role)) RETURNING id"
                ),
                {"email": account.email, "role": account.role.value},
            )
            await conn.execute(
                text(
                    "INSERT INTO auth.auth_accounts "
                    "(user_id, provider, provider_subject, password_hash) "
                    "VALUES (:user_id, :provider, :subject, :password_hash)"
                ),
                {
                    "user_id": user_id,
                    "provider": LOCAL_PROVIDER,
                    "subject": account.email,
                    "password_hash": password_hash,
                },
            )
            result.created.append(account)
    logger.info(
        "user seed: %d created, %d already present, %d not configured",
        len(result.created),
        len(result.existing),
        len(result.skipped),
    )
    return result
