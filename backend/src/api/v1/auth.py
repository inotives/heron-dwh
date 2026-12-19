"""Login, current user, profile, password change and own PATs (spec 4.2, D12).

Request bodies here hold passwords; they are never logged. Login failures
return one generic ``401`` after a password check, also for unknown emails
(dummy hash) and inactive users. Token responses carry ``Cache-Control:
no-store``.
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import text

from src.api.v1.common import (
    LOCAL_PROVIDER,
    AppWriter,
    DisplayName,
    EmailInput,
    PasswordInput,
    TokenResponse,
    checked_new_password,
    get_login_limiter,
    list_tokens,
    revoke_token,
    set_local_password,
)
from src.core.auth import (
    CurrentUser,
    Role,
    get_current_user,
    get_settings,
    require_login_session,
)
from src.core.config import Settings
from src.core.login_limiter import LoginLimiter
from src.core.security import (
    InvalidEmailError,
    generate_pat,
    hash_password,
    issue_access_token,
    normalize_email,
    verify_password,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

PAT_DEFAULT_DAYS = 90
PAT_MAX_DAYS = 365
NO_STORE = {"Cache-Control": "no-store"}

CurrentUserDep = Annotated[CurrentUser, Depends(get_current_user)]
# Credential management needs a login JWT; a PAT gets 403 (IP-0002, T-0004 review).
LoginSessionDep = Annotated[CurrentUser, Depends(require_login_session)]
LOGIN_SESSION_RESPONSE = {403: {"description": "Login session (JWT) required; PATs are refused"}}
SettingsDep = Annotated[Settings, Depends(get_settings)]
LimiterDep = Annotated[LoginLimiter, Depends(get_login_limiter)]


def _invalid_credentials() -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid credentials")


def _too_many_attempts() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="too many failed attempts"
    )


class LoginRequest(BaseModel):
    email: EmailInput
    password: PasswordInput


class AccessTokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 - the OAuth token type
    expires_in: int = Field(description="Lifetime in seconds")


class MeResponse(BaseModel):
    id: UUID
    email: str
    display_name: str | None
    role: Role
    is_active: bool


class PasswordChangeRequest(BaseModel):
    current_password: PasswordInput
    new_password: PasswordInput


class ProfileUpdateRequest(BaseModel):
    display_name: DisplayName | None = Field(
        description="Shown in the header; empty or null clears it and the email is shown"
    )


class TokenCreateRequest(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    expires_in_days: int | None = Field(
        default=PAT_DEFAULT_DAYS,
        ge=1,
        le=PAT_MAX_DAYS,
        description="1-365 days, default 90; null for a token that never expires (D22)",
    )


class TokenCreatedResponse(TokenResponse):
    token: str = Field(description="The plaintext token. Shown once; store it now.")


def _access_token(user_id: UUID, role: str, settings: Settings, now: datetime) -> dict:
    return {
        "access_token": issue_access_token(user_id, role, settings, now=now),
        "expires_in": settings.jwt_ttl_minutes * 60,
    }


async def _local_login_row(engine, email: str):
    async with engine.connect() as conn:
        return (
            await conn.execute(
                text(
                    "SELECT u.id, u.role::text AS role, u.is_active, a.password_hash"
                    " FROM auth.users u LEFT JOIN auth.auth_accounts a"
                    " ON a.user_id = u.id AND a.provider = :provider"
                    " WHERE u.email = :email"
                ),
                {"email": email, "provider": LOCAL_PROVIDER},
            )
        ).one_or_none()


@router.post(
    "/login",
    responses={401: {"description": "Invalid credentials"}, 429: {"description": "Locked"}},
)
async def login(
    body: LoginRequest,
    response: Response,
    engine: AppWriter,
    settings: SettingsDep,
    limiter: LimiterDep,
) -> AccessTokenResponse:
    key = body.email.strip().lower()
    if not limiter.try_acquire(key):
        logger.info("login refused: too many failed attempts")
        raise _too_many_attempts()
    try:
        row = await _local_login_row(engine, normalize_email(body.email))
    except InvalidEmailError:
        row = None
    stored_hash = row.password_hash if row is not None else None
    # argon2 runs for unknown emails too (dummy hash), so timing does not tell.
    matches = await asyncio.to_thread(verify_password, body.password, stored_hash)
    if not matches or row is None or not row.is_active:
        logger.info("login rejected: invalid credentials")
        raise _invalid_credentials()
    limiter.reset(key)
    response.headers.update(NO_STORE)
    return AccessTokenResponse(**_access_token(row.id, row.role, settings, datetime.now(UTC)))


@router.get("/me")
async def me(user: CurrentUserDep) -> MeResponse:
    # Authentication rejects inactive users, so an answer is always active.
    return MeResponse(
        id=user.id, email=user.email, display_name=user.display_name, role=user.role, is_active=True
    )


@router.patch("/me", responses=LOGIN_SESSION_RESPONSE)
async def update_me(
    body: ProfileUpdateRequest, response: Response, user: LoginSessionDep, engine: AppWriter
) -> MeResponse:
    """Change the caller's display name. The email is the sign-in and never changes (D27)."""
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "UPDATE auth.users SET display_name = :name, updated_at = now()"
                    " WHERE id = :id RETURNING id, email, display_name, role::text AS role"
                ),
                {"name": body.display_name or None, "id": user.id},
            )
        ).one()
    response.headers.update(NO_STORE)
    return MeResponse(
        id=row.id, email=row.email, display_name=row.display_name, role=row.role, is_active=True
    )


@router.post(
    "/password",
    responses={
        400: {"description": "Current password is wrong"},
        **LOGIN_SESSION_RESPONSE,
        429: {"description": "Too many failed attempts"},
    },
)
async def change_password(
    body: PasswordChangeRequest,
    response: Response,
    user: LoginSessionDep,
    engine: AppWriter,
    settings: SettingsDep,
    limiter: LimiterDep,
) -> AccessTokenResponse:
    """Change the caller's password, end all their login sessions and return a fresh JWT.

    Existing PATs stay valid after the change. Wrong current passwords count in the login limiter.
    Only a login JWT may call this; a PAT gets ``403``.
    """
    new_password = checked_new_password(body.new_password)
    if not limiter.try_acquire(user.email):
        raise _too_many_attempts()
    async with engine.connect() as conn:
        stored_hash = await conn.scalar(
            text(
                "SELECT password_hash FROM auth.auth_accounts"
                " WHERE user_id = :user_id AND provider = :provider"
            ),
            {"user_id": user.id, "provider": LOCAL_PROVIDER},
        )
    if not await asyncio.to_thread(verify_password, body.current_password, stored_hash):
        logger.info("password change rejected: wrong current password")
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="invalid current password")
    limiter.reset(user.email)
    new_hash = await asyncio.to_thread(hash_password, new_password)
    # One value for the cut-off and the new token's iat: the verifier compares
    # whole seconds, so the fresh token is valid and older ones are not.
    now = datetime.now(UTC)
    # Update auth.users before auth.auth_accounts, the same lock order as the
    # admin PATCH reset, so a concurrent self change and reset cannot deadlock.
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE auth.users SET sessions_valid_after = :now, updated_at = :now"
                " WHERE id = :id"
            ),
            {"now": now, "id": user.id},
        )
        await set_local_password(conn, user.id, user.email, new_hash, now)
    response.headers.update(NO_STORE)
    return AccessTokenResponse(**_access_token(user.id, user.role, settings, now))


@router.get("/tokens")
async def list_own_tokens(user: CurrentUserDep, engine: AppWriter) -> list[TokenResponse]:
    return await list_tokens(engine, user.id)


@router.post("/tokens", status_code=status.HTTP_201_CREATED, responses=LOGIN_SESSION_RESPONSE)
async def create_token(
    body: TokenCreateRequest, response: Response, user: LoginSessionDep, engine: AppWriter
) -> TokenCreatedResponse:
    pat = generate_pat()
    expires_at = (
        None
        if body.expires_in_days is None
        else datetime.now(UTC) + timedelta(days=body.expires_in_days)
    )
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "INSERT INTO auth.personal_access_tokens"
                    " (user_id, name, token_prefix, token_hash, expires_at)"
                    " VALUES (:user_id, :name, :prefix, :hash, :expires_at)"
                    " RETURNING id, name, token_prefix, created_at, expires_at,"
                    " last_used_at, revoked_at"
                ),
                {
                    "user_id": user.id,
                    "name": body.name,
                    "prefix": pat.token_prefix,
                    "hash": pat.token_hash,
                    "expires_at": expires_at,
                },
            )
        ).one()
    logger.info(
        "personal access token created: prefix %s%s",
        pat.token_prefix,
        "" if expires_at else " (never expires)",
    )
    response.headers.update(NO_STORE)
    return TokenCreatedResponse(**row._asdict(), token=pat.token)


@router.delete(
    "/tokens/{token_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={**LOGIN_SESSION_RESPONSE, 404: {"description": "No such token for the caller"}},
)
async def revoke_own_token(token_id: UUID, user: LoginSessionDep, engine: AppWriter) -> None:
    await revoke_token(engine, user.id, token_id)
