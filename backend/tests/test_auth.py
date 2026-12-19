from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
from fastapi import Depends, FastAPI

from src.core.auth import (
    AuthenticationError,
    AuthMethod,
    CurrentUser,
    PatRecord,
    Role,
    UserRecord,
    authenticate,
    get_auth_store,
    get_current_user,
    get_settings,
    parse_bearer,
    require_login_session,
    require_roles,
)
from src.core.config import Settings
from src.core.security import generate_pat, hash_pat, issue_access_token

FAKE_KEY = "test-secret-not-real-jwt-signing-key-".ljust(64, "x")
NOW = datetime(2026, 12, 14, 12, 0, 30, 500000, tzinfo=UTC)


def _settings() -> Settings:
    return Settings(
        db_host="db",
        db_port=5432,
        db_name="heron",
        app_writer_password="test-secret-not-real-writer",
        mcp_reader_password="test-secret-not-real-reader",
        ingest_writer_password="test-secret-not-real-ingest",
        dbt_transformer_password="test-secret-not-real-dbt",
        seed_superadmin_email="admin@example.com",
        seed_superadmin_password="test-secret-not-real-seed",
        jwt_secret_key=FAKE_KEY,
    )


class FakeStore:
    def __init__(self) -> None:
        self.users: dict[UUID, UserRecord] = {}
        self.pats: dict[str, list[PatRecord]] = {}
        self.touched: list[tuple[UUID, datetime]] = []

    def add_user(self, role: str = "data_analyst", **fields) -> UserRecord:
        user = UserRecord(
            id=uuid4(),
            email=f"{role}@example.test",
            display_name=None,
            role=role,
            is_active=True,
            sessions_valid_after=None,
        )
        user = replace(user, **fields)
        self.users[user.id] = user
        return user

    def add_pat(
        self, user: UserRecord, token: str | None = None, **fields
    ) -> tuple[str, PatRecord]:
        token = token or generate_pat().token
        record = PatRecord(
            id=uuid4(),
            user_id=user.id,
            token_hash=hash_pat(token),
            expires_at=NOW + timedelta(days=30),
            revoked_at=None,
            last_used_at=None,
        )
        record = replace(record, **fields)
        self.pats.setdefault(token[10:18], []).append(record)
        return token, record

    async def get_user(self, user_id: UUID) -> UserRecord | None:
        return self.users.get(user_id)

    async def find_pats_by_prefix(self, token_prefix: str) -> list[PatRecord]:
        return list(self.pats.get(token_prefix, []))

    async def touch_pat(self, token_id: UUID, now: datetime) -> None:
        self.touched.append((token_id, now))


@pytest.fixture
def store() -> FakeStore:
    return FakeStore()


def _jwt(user: UserRecord, *, role: str | None = None, issued: datetime | None = None) -> str:
    return issue_access_token(
        user.id, role or user.role, _settings(), now=issued or datetime.now(UTC)
    )


async def _auth(header: str | None, store: FakeStore, now: datetime | None = None) -> CurrentUser:
    return await authenticate(header, store, _settings(), now=now)


async def _rejected(header: str | None, store: FakeStore, reason: str, now=None) -> None:
    with pytest.raises(AuthenticationError) as info:
        await _auth(header, store, now)
    assert info.value.reason == reason
    assert str(info.value) == "invalid credentials"


# --- Header parsing ----------------------------------------------------------


@pytest.mark.parametrize(
    ("header", "token"),
    [("Bearer abc", "abc"), ("bearer abc", "abc"), ("BEARER  abc ", "abc")],
)
def test_parse_bearer(header: str, token: str) -> None:
    assert parse_bearer(header) == token


@pytest.mark.parametrize(
    "header", [None, "", "Bearer", "Bearer ", "Basic abc", "Token abc", "Bearer a b", "abc"]
)
def test_parse_bearer_rejects(header: str | None) -> None:
    with pytest.raises(AuthenticationError):
        parse_bearer(header)


# --- JWT path ----------------------------------------------------------------


async def test_valid_jwt_resolves_user(store: FakeStore) -> None:
    user = store.add_user("data_engineer", display_name="Engineer")
    current = await _auth(f"Bearer {_jwt(user)}", store)
    assert current == CurrentUser(
        id=user.id,
        email=user.email,
        display_name="Engineer",
        role=Role.DATA_ENGINEER,
        auth_method=AuthMethod.JWT,
        token_id=None,
    )


async def test_role_comes_from_db_not_jwt_claim(store: FakeStore) -> None:
    user = store.add_user("data_analyst")
    token = _jwt(user, role="super_admin")
    assert (await _auth(f"Bearer {token}", store)).role is Role.DATA_ANALYST
    # A demotion in the DB applies to an already-issued token.
    admin = store.add_user("super_admin")
    admin_token = _jwt(admin)
    store.users[admin.id] = replace(admin, role="data_analyst")
    assert (await _auth(f"Bearer {admin_token}", store)).role is Role.DATA_ANALYST


async def test_jwt_of_inactive_user_is_rejected(store: FakeStore) -> None:
    user = store.add_user(is_active=False)
    await _rejected(f"Bearer {_jwt(user)}", store, "inactive_user")


async def test_jwt_of_unknown_user_is_rejected(store: FakeStore) -> None:
    ghost = UserRecord(uuid4(), "ghost@example.test", None, "super_admin", True, None)
    await _rejected(f"Bearer {_jwt(ghost)}", store, "unknown_user")


async def test_jwt_with_unknown_db_role_is_rejected(store: FakeStore) -> None:
    user = store.add_user(role="root")
    await _rejected(f"Bearer {_jwt(user, role='super_admin')}", store, "unknown_role")


async def test_invalid_jwt_is_rejected(store: FakeStore) -> None:
    user = store.add_user()
    wrong_key = jwt.encode(
        {"sub": str(user.id), "iat": 1, "exp": 4_000_000_000},
        "test-secret-not-real-other-key".ljust(64, "y"),
        algorithm="HS256",
    )
    await _rejected(f"Bearer {wrong_key}", store, "invalid_jwt")
    await _rejected("Bearer not-a-jwt", store, "invalid_jwt")


async def test_jwt_issued_before_sessions_valid_after_is_rejected(store: FakeStore) -> None:
    issued = datetime.now(UTC) - timedelta(minutes=5)
    user = store.add_user(sessions_valid_after=issued + timedelta(seconds=1))
    await _rejected(f"Bearer {_jwt(user, issued=issued)}", store, "session_revoked")


async def test_jwt_issued_in_same_second_as_cutoff_is_accepted(store: FakeStore) -> None:
    # The cut-off has microseconds; the JWT iat is whole seconds and may be
    # "earlier" than the cut-off within the same second. It must stay valid.
    cutoff = datetime.now(UTC).replace(microsecond=900000) - timedelta(minutes=1)
    user = store.add_user(sessions_valid_after=cutoff)
    issued = cutoff.replace(microsecond=0)
    assert (await _auth(f"Bearer {_jwt(user, issued=issued)}", store)).id == user.id
    later = cutoff + timedelta(seconds=10)
    assert (await _auth(f"Bearer {_jwt(user, issued=later)}", store)).id == user.id


# --- PAT path ----------------------------------------------------------------


async def test_valid_pat_resolves_current_db_role(store: FakeStore) -> None:
    user = store.add_user("super_admin")
    token, record = store.add_pat(user)
    current = await _auth(f"Bearer {token}", store, NOW)
    assert current.role is Role.SUPER_ADMIN
    assert current.auth_method is AuthMethod.PAT
    assert current.token_id == record.id
    store.users[user.id] = replace(user, role="data_engineer")
    assert (await _auth(f"Bearer {token}", store, NOW)).role is Role.DATA_ENGINEER


async def test_revoked_pat_is_rejected(store: FakeStore) -> None:
    token, _ = store.add_pat(store.add_user(), revoked_at=NOW - timedelta(seconds=1))
    await _rejected(f"Bearer {token}", store, "revoked_pat", NOW)
    assert store.touched == []


@pytest.mark.parametrize("offset", [timedelta(0), timedelta(seconds=-1)])
async def test_expired_pat_is_rejected(store: FakeStore, offset: timedelta) -> None:
    token, _ = store.add_pat(store.add_user(), expires_at=NOW + offset)
    await _rejected(f"Bearer {token}", store, "expired_pat", NOW)


async def test_pat_of_inactive_user_is_rejected(store: FakeStore) -> None:
    token, _ = store.add_pat(store.add_user(is_active=False))
    await _rejected(f"Bearer {token}", store, "inactive_user", NOW)
    assert store.touched == []


async def test_unknown_and_malformed_pats_are_rejected(store: FakeStore) -> None:
    store.add_pat(store.add_user())
    await _rejected(f"Bearer {generate_pat().token}", store, "unknown_pat", NOW)
    await _rejected("Bearer heron_pat_short", store, "malformed_pat", NOW)


async def test_pat_prefix_collision_resolves_the_right_row(store: FakeStore) -> None:
    alice, bob = store.add_user("data_analyst"), store.add_user("data_engineer")
    alice_token, alice_pat = store.add_pat(alice)
    bob_token = alice_token[:18] + generate_pat().token[18:]
    _, bob_pat = store.add_pat(bob, token=bob_token)
    assert len(store.pats[alice_token[10:18]]) == 2

    assert (await _auth(f"Bearer {alice_token}", store, NOW)).token_id == alice_pat.id
    bob_current = await _auth(f"Bearer {bob_token}", store, NOW)
    assert (bob_current.id, bob_current.token_id) == (bob.id, bob_pat.id)
    # Same prefix, wrong rest of token: no row matches.
    forged = alice_token[:18] + generate_pat().token[18:]
    await _rejected(f"Bearer {forged}", store, "unknown_pat", NOW)


@pytest.mark.parametrize(
    ("last_used", "touched"),
    [
        (None, True),
        (NOW - timedelta(minutes=1), True),
        (NOW - timedelta(minutes=5), True),
        (NOW - timedelta(seconds=59), False),
    ],
)
async def test_pat_last_used_touched_at_most_once_per_minute(
    store: FakeStore, last_used: datetime | None, touched: bool
) -> None:
    token, record = store.add_pat(store.add_user(), last_used_at=last_used)
    await _auth(f"Bearer {token}", store, NOW)
    assert store.touched == ([(record.id, NOW)] if touched else [])


# --- No secret in logs or errors ---------------------------------------------


async def test_failures_log_reason_only(store: FakeStore, caplog) -> None:
    caplog.set_level("DEBUG")
    user = store.add_user(is_active=False)
    token, _ = store.add_pat(user)
    jwt_token = _jwt(user)
    for header in (f"Bearer {token}", f"Bearer {jwt_token}", "Bearer heron_pat_secretish"):
        with pytest.raises(AuthenticationError) as info:
            await _auth(header, store, NOW)
        assert header.split()[1] not in str(info.value)
        assert info.value.__cause__ is None
    for secret in (token, hash_pat(token), jwt_token, "heron_pat_secretish", FAKE_KEY):
        assert secret not in caplog.text
    assert "inactive_user" in caplog.text


# --- FastAPI dependencies ----------------------------------------------------


def _app(store: FakeStore) -> FastAPI:
    app = FastAPI()
    app.dependency_overrides[get_auth_store] = lambda: store
    app.dependency_overrides[get_settings] = _settings

    @app.get("/me")
    async def me(user: CurrentUser = Depends(get_current_user)) -> dict:  # noqa: B008
        return {"role": user.role}

    @app.get("/admin")
    async def admin(
        user: CurrentUser = Depends(require_roles(Role.SUPER_ADMIN)),  # noqa: B008
    ) -> dict:
        return {"role": user.role}

    @app.get("/engineering")
    async def engineering(
        user: CurrentUser = Depends(require_roles("super_admin", "data_engineer")),  # noqa: B008
    ) -> dict:
        return {"role": user.role}

    @app.get("/session")
    async def session(
        user: CurrentUser = Depends(require_login_session),  # noqa: B008
    ) -> dict:
        return {"method": user.auth_method}

    return app


async def _get(store: FakeStore, path: str, header: str | None) -> httpx.Response:
    headers = {"Authorization": header} if header else {}
    transport = httpx.ASGITransport(app=_app(store))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path, headers=headers)


@pytest.mark.parametrize("header", [None, "Bearer nope", "Basic abc", "Bearer heron_pat_x"])
async def test_dependency_returns_generic_401(store: FakeStore, header: str | None) -> None:
    response = await _get(store, "/me", header)
    assert response.status_code == 401
    assert response.json() == {"detail": "invalid credentials"}
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize(
    ("role", "admin", "engineering"),
    [
        ("super_admin", 200, 200),
        ("data_engineer", 403, 200),
        ("data_analyst", 403, 403),
    ],
)
async def test_require_roles(store: FakeStore, role: str, admin: int, engineering: int) -> None:
    header = f"Bearer {_jwt(store.add_user(role))}"
    assert (await _get(store, "/me", header)).json() == {"role": role}
    admin_response = await _get(store, "/admin", header)
    assert admin_response.status_code == admin
    if admin == 403:
        assert admin_response.json() == {"detail": "forbidden"}
    assert (await _get(store, "/engineering", header)).status_code == engineering


async def test_require_roles_checks_auth_before_role(store: FakeStore) -> None:
    assert (await _get(store, "/admin", None)).status_code == 401


def test_require_roles_rejects_unknown_or_empty_roles() -> None:
    with pytest.raises(ValueError):
        require_roles("root")
    with pytest.raises(ValueError):
        require_roles()


async def test_require_login_session_refuses_pats(store: FakeStore) -> None:
    user = store.add_user()
    token, _ = store.add_pat(user, expires_at=datetime.now(UTC) + timedelta(days=30))
    pat = f"Bearer {token}"
    assert (await _get(store, "/me", pat)).status_code == 200
    refused = await _get(store, "/session", pat)
    assert refused.status_code == 403
    assert refused.json() == {"detail": "login session required"}
    allowed = await _get(store, "/session", f"Bearer {_jwt(user)}")
    assert allowed.json() == {"method": "jwt"}
    assert (await _get(store, "/session", None)).status_code == 401


async def test_never_expiring_pat_is_accepted(store: FakeStore) -> None:
    """D22 as amended: ``expires_at`` NULL means the PAT never expires."""
    token, record = store.add_pat(store.add_user(), expires_at=None)
    current = await _auth(f"Bearer {token}", store, NOW + timedelta(days=3650))
    assert current.token_id == record.id


async def test_never_expiring_pat_still_stops_on_revoke(store: FakeStore) -> None:
    token, _ = store.add_pat(store.add_user(), expires_at=None, revoked_at=NOW)
    await _rejected(f"Bearer {token}", store, "revoked_pat", NOW)
