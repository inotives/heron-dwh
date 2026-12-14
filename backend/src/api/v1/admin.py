"""User administration for ``super_admin`` (spec 4.2, 4.3).

Emails are immutable in Phase 1: ``PATCH`` changes only ``display_name``,
``role``, ``is_active`` and ``password``. There is no delete; deactivation
removes access. A password reset or a deactivation ends the user's login
sessions (``sessions_valid_after``); PATs end only on deactivation.

Reads accept a login JWT or a PAT. Writes (create, update, PAT revocation)
need a login JWT: a ``super_admin`` PAT gets ``403``, so a leaked PAT cannot
create a user or reset a password (D24). The role check runs first, then the
login-session check, both before body schema validation and any database write.

The last active ``super_admin`` guard runs in the same transaction as the
update, after locking every active ``super_admin`` row (in id order, so two
concurrent requests cannot deadlock or both pass the check).
"""

import asyncio
import logging
from datetime import UTC, datetime
from typing import Self
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from src.api.v1.common import (
    LOCAL_PROVIDER,
    AppWriter,
    DisplayName,
    EmailInput,
    PasswordInput,
    TokenResponse,
    checked_new_password,
    invalid_email,
    list_tokens,
    not_found,
    require_super_admin,
    revoke_token,
    set_local_password,
)
from src.core.auth import Role, require_login_session
from src.core.security import InvalidEmailError, hash_password, normalize_email

logger = logging.getLogger(__name__)

# Runs after the router's super_admin guard, so a lower role still gets "forbidden".
LOGIN_SESSION = [Depends(require_login_session)]
ADMIN_WRITE_403 = {
    403: {"description": "Not a super_admin, or a PAT instead of a login session (JWT)"}
}

router = APIRouter(
    prefix="/api/v1/admin",
    tags=["admin"],
    dependencies=[Depends(require_super_admin)],
)


class AdminUserResponse(BaseModel):
    id: UUID
    email: str
    display_name: str | None
    role: Role
    is_active: bool
    created_at: datetime
    updated_at: datetime


class UserCreateRequest(BaseModel):
    email: EmailInput
    display_name: DisplayName | None = None
    role: Role
    password: PasswordInput


class UserUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")  # email and unknown fields are refused

    display_name: DisplayName | None = None
    role: Role | None = None
    is_active: bool | None = None
    password: PasswordInput | None = None

    @model_validator(mode="after")
    def _check_fields(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("no fields to update")
        for name in ("role", "is_active", "password"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


def _conflict(message: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=message)


async def _ensure_user(engine, user_id: UUID) -> None:
    async with engine.connect() as conn:
        exists = await conn.scalar(text("SELECT 1 FROM auth.users WHERE id = :id"), {"id": user_id})
    if exists is None:
        raise not_found()


@router.get("/users")
async def list_users(engine: AppWriter) -> list[AdminUserResponse]:
    async with engine.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT id, email, display_name, role::text AS role, is_active, created_at,"
                " updated_at FROM auth.users ORDER BY email"
            )
        )
        return [AdminUserResponse(**row._asdict()) for row in rows]


@router.post(
    "/users",
    status_code=status.HTTP_201_CREATED,
    dependencies=LOGIN_SESSION,
    responses={**ADMIN_WRITE_403, 409: {"description": "Email already exists"}},
)
async def create_user(body: UserCreateRequest, engine: AppWriter) -> AdminUserResponse:
    try:
        email = normalize_email(body.email)
    except InvalidEmailError:
        raise invalid_email() from None
    password = checked_new_password(body.password)
    password_hash = await asyncio.to_thread(hash_password, password)
    try:
        async with engine.begin() as conn:
            row = (
                await conn.execute(
                    text(
                        "INSERT INTO auth.users (email, display_name, role)"
                        " VALUES (:email, :display_name, CAST(:role AS auth.user_role))"
                        " RETURNING id, email, display_name, role::text AS role, is_active,"
                        " created_at, updated_at"
                    ),
                    {"email": email, "display_name": body.display_name, "role": body.role.value},
                )
            ).one()
            await conn.execute(
                text(
                    "INSERT INTO auth.auth_accounts"
                    " (user_id, provider, provider_subject, password_hash)"
                    " VALUES (:user_id, :provider, :email, :hash)"
                ),
                {
                    "user_id": row.id,
                    "provider": LOCAL_PROVIDER,
                    "email": email,
                    "hash": password_hash,
                },
            )
    except IntegrityError:
        # Unique email or (provider, provider_subject); the error text is not logged.
        raise _conflict("email already exists") from None
    logger.info("user created: %s (%s)", row.id, body.role.value)
    return AdminUserResponse(**row._asdict())


@router.patch(
    "/users/{user_id}",
    dependencies=LOGIN_SESSION,
    responses={
        **ADMIN_WRITE_403,
        404: {"description": "No such user"},
        409: {"description": "Would leave no active super_admin"},
    },
)
async def update_user(
    user_id: UUID, body: UserUpdateRequest, engine: AppWriter
) -> AdminUserResponse:
    fields = body.model_fields_set
    password_hash = None
    if "password" in fields:
        password = checked_new_password(body.password)
        password_hash = await asyncio.to_thread(hash_password, password)
    now = datetime.now(UTC)
    async with engine.begin() as conn:
        # Lock the active super_admins first, always in id order, then the target.
        admins = set(
            (
                await conn.execute(
                    text(
                        "SELECT id FROM auth.users"
                        " WHERE role = 'super_admin' AND is_active ORDER BY id FOR UPDATE"
                    )
                )
            ).scalars()
        )
        target = (
            await conn.execute(
                text(
                    "SELECT id, email, role::text AS role, is_active FROM auth.users"
                    " WHERE id = :id FOR UPDATE"
                ),
                {"id": user_id},
            )
        ).one_or_none()
        if target is None:
            raise not_found()
        new_role = body.role if "role" in fields else Role(target.role)
        new_active = body.is_active if "is_active" in fields else target.is_active
        stays_admin = new_role == Role.SUPER_ADMIN and new_active
        if admins == {user_id} and not stays_admin:
            raise _conflict("change would leave no active super_admin")
        # A password reset or a deactivation ends existing login sessions.
        ends_sessions = password_hash is not None or new_active is False
        row = (
            await conn.execute(
                text(
                    "UPDATE auth.users SET"
                    " display_name = CASE WHEN :set_name"
                    " THEN CAST(:display_name AS text) ELSE display_name END,"
                    " role = CAST(:role AS auth.user_role),"
                    " is_active = :is_active,"
                    " sessions_valid_after = CASE WHEN :end_sessions"
                    " THEN CAST(:now AS timestamptz) ELSE sessions_valid_after END,"
                    " updated_at = :now"
                    " WHERE id = :id"
                    " RETURNING id, email, display_name, role::text AS role, is_active,"
                    " created_at, updated_at"
                ),
                {
                    "set_name": "display_name" in fields,
                    "display_name": body.display_name,
                    "role": new_role.value,
                    "is_active": new_active,
                    "end_sessions": ends_sessions,
                    "now": now,
                    "id": user_id,
                },
            )
        ).one()
        if password_hash is not None:
            await set_local_password(conn, user_id, target.email, password_hash, now)
    logger.info("user updated: %s (fields: %s)", user_id, ",".join(sorted(fields)))
    return AdminUserResponse(**row._asdict())


@router.get("/users/{user_id}/tokens", responses={404: {"description": "No such user"}})
async def list_user_tokens(user_id: UUID, engine: AppWriter) -> list[TokenResponse]:
    await _ensure_user(engine, user_id)
    return await list_tokens(engine, user_id)


@router.delete(
    "/users/{user_id}/tokens/{token_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=LOGIN_SESSION,
    responses={**ADMIN_WRITE_403, 404: {"description": "No such token for this user"}},
)
async def revoke_user_token(user_id: UUID, token_id: UUID, engine: AppWriter) -> None:
    await revoke_token(engine, user_id, token_id)
