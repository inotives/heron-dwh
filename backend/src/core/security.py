"""Credential primitives: emails, passwords, login JWTs and PATs (spec 4.1, 4.2, D12).

Every function here is pure: no database and no logging of inputs. Errors
carry fixed messages and never include a password, token, hash or key.
"""

import base64
import hashlib
import hmac
import logging
import re
import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

import jwt
from pwdlib import PasswordHash
from pwdlib.exceptions import PwdlibError
from pwdlib.hashers.argon2 import Argon2Hasher

from src.core.config import Settings

logger = logging.getLogger(__name__)

# --- Emails ------------------------------------------------------------------

EMAIL_MAX_LENGTH: Final = 254
# One "@", non-empty local part and domain, printable ASCII without spaces.
# ASCII keeps Python's lower() equal to the users_email_normalized CHECK.
_EMAIL_PATTERN: Final = re.compile(r"[!-?A-~]+@[!-?A-~]+")


class InvalidEmailError(ValueError):
    def __init__(self) -> None:
        super().__init__("invalid email address")


def normalize_email(value: str) -> str:
    """Trim and lowercase an email; reject empty or malformed values."""
    email = value.strip().lower()
    if len(email) > EMAIL_MAX_LENGTH or not _EMAIL_PATTERN.fullmatch(email):
        raise InvalidEmailError
    return email


# --- Passwords ---------------------------------------------------------------

PASSWORD_MIN_LENGTH: Final = 12
# Upper bound for every password input (login, change, admin create/reset,
# seed), so a caller cannot send huge inputs into argon2.
PASSWORD_MAX_LENGTH: Final = 128

_password_hash: Final = PasswordHash((Argon2Hasher(),))

# Verified when no stored hash exists (unknown email, no local account), so a
# login does the same argon2 work whether or not the account exists.
DUMMY_PASSWORD_HASH: Final = _password_hash.hash(secrets.token_urlsafe(32))


class PasswordPolicyError(ValueError):
    def __init__(self) -> None:
        super().__init__(
            f"password must be {PASSWORD_MIN_LENGTH} to {PASSWORD_MAX_LENGTH} characters"
        )


def validate_new_password(password: str) -> str:
    """Enforce 12 to 128 characters (no composition rules)."""
    if not PASSWORD_MIN_LENGTH <= len(password) <= PASSWORD_MAX_LENGTH:
        raise PasswordPolicyError
    return password


def hash_password(password: str) -> str:
    return _password_hash.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    """Return True only if ``password`` matches ``password_hash``.

    A missing hash is checked against ``DUMMY_PASSWORD_HASH`` and fails.
    A malformed stored hash fails without raising; pwdlib errors can hold
    the hash, so they are never re-raised.
    """
    if password_hash is None:
        _password_hash.verify(password, DUMMY_PASSWORD_HASH)
        return False
    try:
        return _password_hash.verify(password, password_hash)
    except PwdlibError:
        logger.warning("stored password hash could not be verified")
        return False


# --- Login JWT ---------------------------------------------------------------

JWT_ALGORITHM: Final = "HS256"
_REQUIRED_CLAIMS: Final = ["sub", "iat", "exp"]


class InvalidAccessTokenError(Exception):
    def __init__(self) -> None:
        super().__init__("invalid access token")


@dataclass(frozen=True)
class AccessTokenClaims:
    user_id: UUID
    issued_at: int


def issue_access_token(user_id: UUID, role: str, settings: Settings, *, now: datetime) -> str:
    """Sign an HS256 JWT with ``sub``, ``role``, ``iat`` and ``exp`` (whole seconds).

    ``role`` is informational; the verifier always uses the current DB role.
    """
    issued_at = int(now.timestamp())
    payload = {
        "sub": str(user_id),
        "role": role,
        "iat": issued_at,
        "exp": issued_at + settings.jwt_ttl_minutes * 60,
    }
    return jwt.encode(payload, settings.jwt_secret_key.get_secret_value(), algorithm=JWT_ALGORITHM)


def decode_access_token(token: str, settings: Settings) -> AccessTokenClaims:
    """Verify signature, algorithm, ``exp`` and required claims, or raise."""
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret_key.get_secret_value(),
            algorithms=[JWT_ALGORITHM],
            options={"require": _REQUIRED_CLAIMS},
        )
        return AccessTokenClaims(user_id=UUID(claims["sub"]), issued_at=int(claims["iat"]))
    except jwt.PyJWTError, ValueError, TypeError:
        raise InvalidAccessTokenError from None


# --- Personal Access Tokens --------------------------------------------------

PAT_PREFIX: Final = "heron_pat_"
PAT_RANDOM_BYTES: Final = 32
PAT_BODY_LENGTH: Final = 43  # unpadded base64url of 32 bytes
PAT_LOOKUP_PREFIX_LENGTH: Final = 8
_PAT_PATTERN: Final = re.compile(rf"{PAT_PREFIX}[A-Za-z0-9_-]{{{PAT_BODY_LENGTH}}}")


class InvalidPersonalAccessTokenError(Exception):
    def __init__(self) -> None:
        super().__init__("invalid personal access token")


@dataclass(frozen=True)
class GeneratedPat:
    token: str
    token_prefix: str
    token_hash: str

    def __repr__(self) -> str:  # the plaintext is shown once, never in logs
        return f"GeneratedPat(token_prefix={self.token_prefix!r})"


def is_pat(token: str) -> bool:
    return token.startswith(PAT_PREFIX)


def hash_pat(token: str) -> str:
    """SHA-256 hex of the full token. Unsalted is adequate for 256 random bits."""
    return hashlib.sha256(token.encode()).hexdigest()


def pat_lookup_prefix(token: str) -> str:
    """Return the 8 characters after ``heron_pat_``; raise if the format is wrong."""
    if not _PAT_PATTERN.fullmatch(token):
        raise InvalidPersonalAccessTokenError
    return token[len(PAT_PREFIX) : len(PAT_PREFIX) + PAT_LOOKUP_PREFIX_LENGTH]


def generate_pat() -> GeneratedPat:
    body = base64.urlsafe_b64encode(secrets.token_bytes(PAT_RANDOM_BYTES)).rstrip(b"=").decode()
    token = PAT_PREFIX + body
    return GeneratedPat(
        token=token, token_prefix=pat_lookup_prefix(token), token_hash=hash_pat(token)
    )


def find_matching_hash[T](token: str, candidates: Iterable[tuple[str, T]]) -> T | None:
    """Return the item whose stored hash equals the token's hash, or None.

    Compares every candidate with ``hmac.compare_digest`` and never stops
    early, so timing does not depend on which row matches.
    """
    expected = hash_pat(token).encode()
    match: T | None = None
    for stored_hash, item in candidates:
        if hmac.compare_digest(expected, stored_hash.encode()) and match is None:
            match = item
    return match
