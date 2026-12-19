"""The shared Bearer verifier and role guards (spec 4.2, 4.3, D9, D12).

``authenticate()`` is the one verifier for REST and ``/mcp``. It reads
``auth.*`` through the ``app_writer`` pool, because ``mcp_reader`` has no
access to ``auth`` (D8). The effective role is always the user's current
role in the database; the JWT ``role`` claim is ignored.

Every failure raises ``AuthenticationError`` with one fixed message. The
REST dependency turns it into ``401`` with ``WWW-Authenticate: Bearer``.
Logs carry only a fixed reason code, never a token, hash or header.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Annotated, Final, Protocol
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from src.core.config import Settings
from src.core.security import (
    InvalidAccessTokenError,
    InvalidPersonalAccessTokenError,
    decode_access_token,
    find_matching_hash,
    is_pat,
    pat_lookup_prefix,
)

logger = logging.getLogger(__name__)

PAT_TOUCH_INTERVAL: Final = timedelta(minutes=1)
LOGIN_SESSION_REQUIRED: Final = "login session required"


class Role(StrEnum):
    SUPER_ADMIN = "super_admin"
    DATA_ENGINEER = "data_engineer"
    DATA_ANALYST = "data_analyst"


class AuthMethod(StrEnum):
    JWT = "jwt"
    PAT = "pat"


class AuthenticationError(Exception):
    """Any Bearer failure. The message is fixed and generic."""

    def __init__(self, reason: str) -> None:
        super().__init__("invalid credentials")
        self.reason = reason  # fixed internal code for logs, never user input


@dataclass(frozen=True)
class UserRecord:
    id: UUID
    email: str
    display_name: str | None
    role: str
    is_active: bool
    sessions_valid_after: datetime | None


@dataclass(frozen=True)
class PatRecord:
    id: UUID
    user_id: UUID
    token_hash: str
    expires_at: datetime | None  # None: never expires (D22)
    revoked_at: datetime | None
    last_used_at: datetime | None

    def __repr__(self) -> str:  # keep the hash out of logs and tracebacks
        return f"PatRecord(id={self.id!s}, user_id={self.user_id!s})"


@dataclass(frozen=True)
class CurrentUser:
    id: UUID
    email: str
    display_name: str | None
    role: Role
    auth_method: AuthMethod
    token_id: UUID | None = None  # the PAT id when auth_method is PAT


class AuthStore(Protocol):
    async def get_user(self, user_id: UUID) -> UserRecord | None: ...

    async def find_pats_by_prefix(self, token_prefix: str) -> list[PatRecord]: ...

    async def touch_pat(self, token_id: UUID, now: datetime) -> None: ...


class SqlAuthStore:
    """``AuthStore`` on the ``app_writer`` engine. Binds no secret as a parameter."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def get_user(self, user_id: UUID) -> UserRecord | None:
        async with self._engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT id, email, display_name, role::text AS role, is_active,"
                        " sessions_valid_after FROM auth.users WHERE id = :id"
                    ),
                    {"id": user_id},
                )
            ).one_or_none()
        return None if row is None else UserRecord(**row._asdict())

    async def find_pats_by_prefix(self, token_prefix: str) -> list[PatRecord]:
        async with self._engine.connect() as conn:
            rows = await conn.execute(
                text(
                    "SELECT id, user_id, token_hash, expires_at, revoked_at, last_used_at"
                    " FROM auth.personal_access_tokens WHERE token_prefix = :prefix"
                ),
                {"prefix": token_prefix},
            )
            return [PatRecord(**row._asdict()) for row in rows]

    async def touch_pat(self, token_id: UUID, now: datetime) -> None:
        # The WHERE clause keeps concurrent requests to one write per minute.
        async with self._engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE auth.personal_access_tokens SET last_used_at = :now"
                    " WHERE id = :id AND (last_used_at IS NULL OR last_used_at <= :cutoff)"
                ),
                {"id": token_id, "now": now, "cutoff": now - PAT_TOUCH_INTERVAL},
            )


def parse_bearer(authorization: str | None) -> str:
    """Return the token from ``Authorization: Bearer <token>`` or raise."""
    if not authorization:
        raise AuthenticationError("missing_header")
    scheme, _, token = authorization.partition(" ")
    parts = token.split()
    if scheme.lower() != "bearer" or len(parts) != 1:
        raise AuthenticationError("malformed_header")
    return parts[0]


def _active_user(user: UserRecord | None) -> UserRecord:
    if user is None:
        raise AuthenticationError("unknown_user")
    if not user.is_active:
        raise AuthenticationError("inactive_user")
    return user


def _current_user(user: UserRecord, method: AuthMethod, token_id: UUID | None) -> CurrentUser:
    try:
        role = Role(user.role)
    except ValueError:
        raise AuthenticationError("unknown_role") from None
    return CurrentUser(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=role,
        auth_method=method,
        token_id=token_id,
    )


async def _authenticate_jwt(token: str, store: AuthStore, settings: Settings) -> CurrentUser:
    try:
        claims = decode_access_token(token, settings)
    except InvalidAccessTokenError:
        raise AuthenticationError("invalid_jwt") from None
    user = _active_user(await store.get_user(claims.user_id))
    # Whole-second precision: a JWT issued in the same second as the
    # cut-off (the fresh token from a password change) stays valid.
    if user.sessions_valid_after is not None and claims.issued_at < int(
        user.sessions_valid_after.timestamp()
    ):
        raise AuthenticationError("session_revoked")
    return _current_user(user, AuthMethod.JWT, None)


async def _authenticate_pat(token: str, store: AuthStore, now: datetime) -> CurrentUser:
    try:
        prefix = pat_lookup_prefix(token)
    except InvalidPersonalAccessTokenError:
        raise AuthenticationError("malformed_pat") from None
    candidates = await store.find_pats_by_prefix(prefix)
    pat = find_matching_hash(token, ((row.token_hash, row) for row in candidates))
    if pat is None:
        raise AuthenticationError("unknown_pat")
    if pat.revoked_at is not None:
        raise AuthenticationError("revoked_pat")
    if pat.expires_at is not None and pat.expires_at <= now:
        raise AuthenticationError("expired_pat")
    user = _active_user(await store.get_user(pat.user_id))
    current = _current_user(user, AuthMethod.PAT, pat.id)
    if pat.last_used_at is None or pat.last_used_at <= now - PAT_TOUCH_INTERVAL:
        await store.touch_pat(pat.id, now)
    return current


async def authenticate(
    authorization: str | None,
    store: AuthStore,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> CurrentUser:
    """Verify an ``Authorization`` header value and return the current user."""
    try:
        token = parse_bearer(authorization)
        if is_pat(token):
            return await _authenticate_pat(token, store, now or datetime.now(UTC))
        return await _authenticate_jwt(token, store, settings)
    except AuthenticationError as exc:
        logger.info("bearer authentication rejected: %s", exc.reason)
        raise


# --- FastAPI dependencies ----------------------------------------------------


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_auth_store(request: Request) -> AuthStore:
    return SqlAuthStore(request.app.state.databases.app_writer)


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="invalid credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user(
    request: Request,
    store: Annotated[AuthStore, Depends(get_auth_store)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> CurrentUser:
    try:
        return await authenticate(request.headers.get("authorization"), store, settings)
    except AuthenticationError:
        raise _unauthorized() from None


def require_roles(*roles: Role | str):
    """Dependency factory: the current user if their role is allowed, else ``403``."""
    allowed = frozenset(Role(role) for role in roles)
    if not allowed:
        raise ValueError("require_roles needs at least one role")

    async def dependency(
        user: Annotated[CurrentUser, Depends(get_current_user)],
    ) -> CurrentUser:
        if user.role not in allowed:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="forbidden")
        return user

    return dependency


async def require_login_session(
    user: Annotated[CurrentUser, Depends(get_current_user)],
) -> CurrentUser:
    """The current user if they hold a login JWT, else ``403``.

    Guards credential management (new PATs, PAT revocation, password change)
    and admin writes, so a leaked PAT cannot mint a longer-lived PAT, revoke
    the user's others, create a user or reset a password.
    """
    if user.auth_method is not AuthMethod.JWT:
        logger.info("request refused: login session required")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=LOGIN_SESSION_REQUIRED)
    return user
