"""The Bearer verifier against the real auth schema through the app_writer pool.

Rows are inserted as `app_writer` (its own DML grants) and removed at module
teardown. Tokens and hashes are generated per run and never printed.
"""

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import psycopg
import pytest

from src.core.auth import (
    AuthenticationError,
    AuthMethod,
    Role,
    SqlAuthStore,
    authenticate,
)
from src.core.config import APP_WRITER_ROLE, Settings
from src.core.db import _create_engine
from src.core.security import generate_pat, hash_pat, issue_access_token
from tests.integration.conftest import DB_NAME, ComposeStack

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def settings(stack: ComposeStack) -> Settings:
    return Settings(
        db_host=stack.host,
        db_port=stack.port,
        db_name=DB_NAME,
        app_writer_password=stack.passwords["app_writer"],
        mcp_reader_password=stack.passwords["mcp_reader"],
        ingest_writer_password=stack.passwords["ingest_writer"],
        dbt_transformer_password=stack.passwords["dbt_transformer"],
        jwt_secret_key=stack.jwt_secret_key,
        **{key.lower(): value for key, value in stack.seed_env().items()},
    )


class Writer:
    """An app_writer connection that remembers the users it created."""

    def __init__(self, conn: psycopg.Connection) -> None:
        self.conn = conn
        self.created_users: list[UUID] = []

    def execute(self, query: str, params: tuple = ()) -> psycopg.Cursor:
        return self.conn.execute(query, params)


@pytest.fixture(scope="module")
def writer(stack: ComposeStack) -> Iterator[Writer]:
    with stack.connect("app_writer", autocommit=True) as conn:
        writer = Writer(conn)
        try:
            yield writer
        finally:
            ids = writer.created_users
            conn.execute("DELETE FROM auth.personal_access_tokens WHERE user_id = ANY(%s)", (ids,))
            conn.execute("DELETE FROM auth.users WHERE id = ANY(%s)", (ids,))


@pytest.fixture
async def store(settings: Settings) -> AsyncIterator[SqlAuthStore]:
    engine = _create_engine(settings, APP_WRITER_ROLE)
    try:
        yield SqlAuthStore(engine)
    finally:
        await engine.dispose()


def _user(writer: Writer, role: str, **fields) -> UUID:
    user_id = uuid4()
    writer.execute(
        "INSERT INTO auth.users (id, email, role, is_active, sessions_valid_after) "
        "VALUES (%s, %s, %s, %s, %s)",
        (
            user_id,
            f"verifier-{user_id.hex[:12]}@example.test",
            role,
            fields.get("is_active", True),
            fields.get("sessions_valid_after"),
        ),
    )
    writer.created_users.append(user_id)
    return user_id


def _pat(writer: Writer, user_id: UUID, **fields) -> tuple[str, UUID]:
    pat = generate_pat()
    row = writer.execute(
        "INSERT INTO auth.personal_access_tokens "
        "(user_id, name, token_prefix, token_hash, expires_at, revoked_at, last_used_at) "
        "VALUES (%s, 'verifier', %s, %s, %s, %s, %s) RETURNING id",
        (
            user_id,
            pat.token_prefix,
            pat.token_hash,
            fields.get("expires_at", datetime.now(UTC) + timedelta(days=1)),
            fields.get("revoked_at"),
            fields.get("last_used_at"),
        ),
    ).fetchone()
    return pat.token, row[0]


def _jwt(user_id: UUID, role: str, settings: Settings, issued: datetime | None = None) -> str:
    return issue_access_token(user_id, role, settings, now=issued or datetime.now(UTC))


async def _reason(header: str, store: SqlAuthStore, settings: Settings) -> str:
    with pytest.raises(AuthenticationError) as info:
        await authenticate(header, store, settings)
    return info.value.reason


async def test_jwt_resolves_role_from_db(writer, store, settings) -> None:
    user_id = _user(writer, "data_analyst")
    current = await authenticate(
        f"Bearer {_jwt(user_id, 'super_admin', settings)}", store, settings
    )
    assert (current.id, current.role, current.auth_method) == (
        user_id,
        Role.DATA_ANALYST,
        AuthMethod.JWT,
    )
    assert isinstance(current.id, UUID)


async def test_jwt_of_inactive_user_is_rejected(writer, store, settings) -> None:
    user_id = _user(writer, "super_admin", is_active=False)
    header = f"Bearer {_jwt(user_id, 'super_admin', settings)}"
    assert await _reason(header, store, settings) == "inactive_user"


async def test_jwt_before_sessions_valid_after_is_rejected(writer, store, settings) -> None:
    cutoff = datetime.now(UTC) - timedelta(seconds=30)
    user_id = _user(writer, "data_engineer", sessions_valid_after=cutoff)
    old = f"Bearer {_jwt(user_id, 'data_engineer', settings, cutoff - timedelta(seconds=1))}"
    assert await _reason(old, store, settings) == "session_revoked"
    fresh = f"Bearer {_jwt(user_id, 'data_engineer', settings, cutoff)}"
    assert (await authenticate(fresh, store, settings)).id == user_id


async def test_valid_pat_resolves_user_and_touches_once(writer, store, settings) -> None:
    user_id = _user(writer, "data_engineer")
    token, token_id = _pat(writer, user_id)
    current = await authenticate(f"Bearer {token}", store, settings)
    assert (current.id, current.role, current.auth_method, current.token_id) == (
        user_id,
        Role.DATA_ENGINEER,
        AuthMethod.PAT,
        token_id,
    )
    first = writer.execute(
        "SELECT last_used_at FROM auth.personal_access_tokens WHERE id = %s", (token_id,)
    ).fetchone()[0]
    assert first is not None
    await authenticate(f"Bearer {token}", store, settings)
    second = writer.execute(
        "SELECT last_used_at FROM auth.personal_access_tokens WHERE id = %s", (token_id,)
    ).fetchone()[0]
    assert second == first


async def test_pat_touch_respects_concurrent_recent_use(writer, store) -> None:
    # The SQL guard skips the write when another request touched it < 1 min ago.
    user_id = _user(writer, "data_analyst")
    recent = datetime.now(UTC) - timedelta(seconds=10)
    _, token_id = _pat(writer, user_id, last_used_at=recent)
    await store.touch_pat(token_id, datetime.now(UTC))
    stored = writer.execute(
        "SELECT last_used_at FROM auth.personal_access_tokens WHERE id = %s", (token_id,)
    ).fetchone()[0]
    assert stored == recent


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"revoked_at": datetime.now(UTC) - timedelta(minutes=1)}, "revoked_pat"),
        ({"expires_at": datetime.now(UTC) - timedelta(minutes=1)}, "expired_pat"),
    ],
)
async def test_revoked_or_expired_pat_is_rejected(writer, store, settings, fields, reason) -> None:
    token, _ = _pat(writer, _user(writer, "super_admin"), **fields)
    assert await _reason(f"Bearer {token}", store, settings) == reason


async def test_pat_of_inactive_user_is_rejected(writer, store, settings) -> None:
    token, _ = _pat(writer, _user(writer, "super_admin", is_active=False))
    assert await _reason(f"Bearer {token}", store, settings) == "inactive_user"


async def test_pat_prefix_collision_in_db(writer, store, settings) -> None:
    first_user = _user(writer, "data_analyst")
    second_user = _user(writer, "data_engineer")
    first_token, first_id = _pat(writer, first_user)
    second_token = first_token[:18] + generate_pat().token[18:]
    second_id = writer.execute(
        "INSERT INTO auth.personal_access_tokens "
        "(user_id, name, token_prefix, token_hash, expires_at) "
        "VALUES (%s, 'collision', %s, %s, now() + interval '1 day') RETURNING id",
        (second_user, first_token[10:18], hash_pat(second_token)),
    ).fetchone()[0]
    assert len(await store.find_pats_by_prefix(first_token[10:18])) == 2
    assert (await authenticate(f"Bearer {first_token}", store, settings)).token_id == first_id
    second = await authenticate(f"Bearer {second_token}", store, settings)
    assert (second.id, second.token_id) == (second_user, second_id)
