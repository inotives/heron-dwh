"""Shared pieces of the v1 routers: role guards, pools, models and SQL helpers.

Every auth and admin read or write uses the ``app_writer`` pool (D8). Response
models are explicit and never carry a password, a hash or connection data.
"""

from datetime import datetime
from typing import Annotated, Final
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from src.core.auth import Role, require_roles
from src.core.login_limiter import LoginLimiter
from src.core.security import (
    PASSWORD_MAX_LENGTH,
    InvalidEmailError,
    PasswordPolicyError,
    validate_new_password,
)
from src.domains.market_service import MarketService

LOCAL_PROVIDER: Final = "local"

# Role guards, built once (spec 4.3).
require_super_admin = require_roles(Role.SUPER_ADMIN)
require_data_engineer = require_roles(Role.SUPER_ADMIN, Role.DATA_ENGINEER)

# Input types. The password bound keeps huge inputs away from argon2; the
# 12-character minimum is checked by validate_new_password() for new passwords.
PasswordInput = Annotated[str, Field(max_length=PASSWORD_MAX_LENGTH)]
EmailInput = Annotated[str, Field(max_length=320)]
DisplayName = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]


def get_app_writer(request: Request) -> AsyncEngine:
    return request.app.state.databases.app_writer


def get_market_service(request: Request) -> MarketService:
    """The market service on the ``mcp_reader`` engine: all domain reads (D8)."""
    return MarketService.for_engine(request.app.state.databases.mcp_reader)


def get_login_limiter(request: Request) -> LoginLimiter:
    return request.app.state.login_limiter


AppWriter = Annotated[AsyncEngine, Depends(get_app_writer)]
Market = Annotated[MarketService, Depends(get_market_service)]


def not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="not found")


def unprocessable(message: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=message)


def checked_new_password(password: str) -> str:
    """Apply the password policy; ``422`` with a fixed message on failure."""
    try:
        return validate_new_password(password)
    except PasswordPolicyError as exc:
        raise unprocessable(str(exc)) from None


def invalid_email() -> HTTPException:
    return unprocessable(str(InvalidEmailError()))


async def set_local_password(
    conn: AsyncConnection, user_id: UUID, email: str, password_hash: str, now: datetime
) -> None:
    """Set the ``local`` account's hash, creating the account if it is missing."""
    result = await conn.execute(
        text(
            "UPDATE auth.auth_accounts SET password_hash = :hash, updated_at = :now"
            " WHERE user_id = :user_id AND provider = :provider"
        ),
        {"hash": password_hash, "now": now, "user_id": user_id, "provider": LOCAL_PROVIDER},
    )
    if result.rowcount == 0:
        await conn.execute(
            text(
                "INSERT INTO auth.auth_accounts"
                " (user_id, provider, provider_subject, password_hash)"
                " VALUES (:user_id, :provider, :email, :hash)"
            ),
            {"user_id": user_id, "provider": LOCAL_PROVIDER, "email": email, "hash": password_hash},
        )


# --- Personal Access Tokens --------------------------------------------------


class TokenResponse(BaseModel):
    """A PAT as listed: never the token or its hash."""

    id: UUID
    name: str
    token_prefix: str
    created_at: datetime
    expires_at: datetime | None = Field(description="None: the token never expires (D22)")
    last_used_at: datetime | None
    revoked_at: datetime | None


async def list_tokens(engine: AsyncEngine, user_id: UUID) -> list[TokenResponse]:
    async with engine.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT id, name, token_prefix, created_at, expires_at, last_used_at, revoked_at"
                " FROM auth.personal_access_tokens"
                " WHERE user_id = :user_id ORDER BY created_at DESC, id"
            ),
            {"user_id": user_id},
        )
        return [TokenResponse(**row._asdict()) for row in rows]


async def revoke_token(engine: AsyncEngine, user_id: UUID, token_id: UUID) -> None:
    """Set ``revoked_at`` on one of the user's tokens (kept if already set); else ``404``."""
    async with engine.begin() as conn:
        revoked = await conn.scalar(
            text(
                "UPDATE auth.personal_access_tokens"
                " SET revoked_at = COALESCE(revoked_at, now())"
                " WHERE id = :id AND user_id = :user_id RETURNING id"
            ),
            {"id": token_id, "user_id": user_id},
        )
    if revoked is None:
        raise not_found()
