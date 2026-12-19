"""Auth, token and user-admin REST endpoints against the real test database.

The app runs in-process with its real lifespan, so the startup seed and both
engines are real. Each test gets a fresh login limiter with a fake clock.
Users made here use `it-api-...@example.com` and are removed at module end.
Passwords and tokens are generated per run and never printed.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest

from src.core.login_limiter import LOGIN_WINDOW_SECONDS, LoginLimiter
from src.core.security import hash_pat, issue_access_token
from src.main import app, lifespan
from tests.integration.conftest import (
    DB_NAME,
    SEED_ACCOUNTS,
    UNREACHABLE_DOCKER_HOST,
    ComposeStack,
    running_lifespan,
)

pytestmark = pytest.mark.integration

INVALID = {"detail": "invalid credentials"}
TEST_EMAIL_PATTERN = "it-api-%@example.com"
SEED_EMAILS = [email for _, _, email in SEED_ACCOUNTS.values()]


def _password() -> str:
    return f"test-secret-not-real-{uuid4().hex}"


def _email() -> str:
    return f"it-api-{uuid4().hex[:12]}@example.com"


def _delete_users(stack: ComposeStack, where: str, params: tuple) -> None:
    with stack.connect("app_writer", autocommit=True) as conn:
        query = f"SELECT id FROM auth.users WHERE {where}"  # noqa: S608 - fixed clauses
        ids = [row[0] for row in conn.execute(query, params)]
        conn.execute("DELETE FROM auth.personal_access_tokens WHERE user_id = ANY(%s)", (ids,))
        conn.execute("DELETE FROM auth.auth_accounts WHERE user_id = ANY(%s)", (ids,))
        conn.execute("DELETE FROM auth.users WHERE id = ANY(%s)", (ids,))


@pytest.fixture(scope="module", autouse=True)
def clean_users(stack: ComposeStack) -> Iterator[None]:
    # Start from freshly seeded accounts, so their passwords are this run's.
    _delete_users(stack, "email = ANY(%s)", (SEED_EMAILS,))
    yield
    _delete_users(stack, "email LIKE %s", (TEST_EMAIL_PATTERN,))


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@dataclass
class Api:
    client: httpx.AsyncClient
    stack: ComposeStack
    clock: Clock

    async def login(self, email: str, password: str) -> httpx.Response:
        return await self.client.post(
            "/api/v1/auth/login", json={"email": email, "password": password}
        )

    async def token(self, email: str, password: str) -> str:
        response = await self.login(email, password)
        assert response.status_code == 200
        return response.json()["access_token"]

    async def seed_headers(self, role: str) -> dict[str, str]:
        _, _, email = SEED_ACCOUNTS[role]
        return bearer(await self.token(email, self.stack.seed_passwords[role]))

    async def create_user(self, role: str = "data_analyst") -> tuple[UUID, str, str]:
        email, password = _email(), _password()
        response = await self.client.post(
            "/api/v1/admin/users",
            json={"email": email, "role": role, "password": password},
            headers=await self.seed_headers("super_admin"),
        )
        assert response.status_code == 201
        return UUID(response.json()["id"]), email, password

    async def create_pat(self, headers: dict[str, str], **body) -> dict:
        response = await self.client.post(
            "/api/v1/auth/tokens", json={"name": "it-token", **body}, headers=headers
        )
        assert response.status_code == 201
        return response.json()

    async def status(self, headers: dict[str, str]) -> int:
        return (await self.client.get("/api/v1/auth/me", headers=headers)).status_code

    def old_jwt(self, user_id: UUID, role: str) -> dict[str, str]:
        """A JWT issued a few seconds ago, before any change in this test."""
        issued = datetime.now(UTC) - timedelta(seconds=5)
        return bearer(issue_access_token(user_id, role, app.state.settings, now=issued))

    def sql(self, query: str, params: tuple = ()) -> list[tuple]:
        with self.stack.connect("app_writer", autocommit=True) as conn:
            cursor = conn.execute(query, params)
            return cursor.fetchall() if cursor.description else []


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def api(stack: ComposeStack, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Api]:
    async with open_api(stack, monkeypatch) as opened:
        yield opened


@asynccontextmanager
async def open_api(stack: ComposeStack, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Api]:
    """Run the app in-process against the test database; shared with other API tests."""
    monkeypatch.setenv("DB_HOST", stack.host)
    monkeypatch.setenv("DB_PORT", str(stack.port))
    monkeypatch.setenv("DB_NAME", DB_NAME)
    monkeypatch.setenv("APP_WRITER_PASSWORD", stack.passwords["app_writer"])
    monkeypatch.setenv("MCP_READER_PASSWORD", stack.passwords["mcp_reader"])
    monkeypatch.setenv("INGEST_WRITER_PASSWORD", stack.passwords["ingest_writer"])
    monkeypatch.setenv("DBT_TRANSFORMER_PASSWORD", stack.passwords["dbt_transformer"])
    monkeypatch.setenv("JWT_SECRET_KEY", stack.jwt_secret_key)
    for key, value in stack.seed_env().items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("JWT_TTL_MINUTES", raising=False)
    monkeypatch.delenv("MIGRATOR_PASSWORD", raising=False)
    monkeypatch.setenv("DOCKER_HOST", UNREACHABLE_DOCKER_HOST)
    clock = Clock()
    async with running_lifespan(lifespan, app):
        app.state.login_limiter = LoginLimiter(clock=clock)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield Api(client=client, stack=stack, clock=clock)


def _assert_no_secret(api: Api, text: str, *extra: str) -> None:
    leaked = [i for i, value in enumerate([*api.stack.secret_values, *extra]) if value in text]
    assert leaked == []
    holds_hash = "$argon2" in text
    assert not holds_hash


# --- Login and /me -----------------------------------------------------------


@pytest.mark.parametrize("role", list(SEED_ACCOUNTS))
async def test_seeded_account_logs_in_and_me_returns_role(api: Api, role: str) -> None:
    _, _, email = SEED_ACCOUNTS[role]
    response = await api.login(email.upper(), api.stack.seed_passwords[role])
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"access_token", "token_type", "expires_in"}
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 3600
    assert response.headers["cache-control"] == "no-store"
    me = await api.client.get("/api/v1/auth/me", headers=bearer(body["access_token"]))
    assert me.status_code == 200
    assert me.json()["role"] == role
    assert me.json()["email"] == email
    assert me.json()["is_active"] is True
    assert set(me.json()) == {"id", "email", "display_name", "role", "is_active"}


async def test_login_failures_are_identical(api: Api, caplog) -> None:
    user_id, email, password = await api.create_user()
    admin = await api.seed_headers("super_admin")
    patch = await api.client.patch(
        f"/api/v1/admin/users/{user_id}", json={"is_active": False}, headers=admin
    )
    assert patch.status_code == 200
    _, active_email, active_password = await api.create_user()
    attempts = [
        (_email(), _password()),  # unknown email
        (active_email, _password()),  # wrong password
        (email, password),  # inactive user, right password
        ("not-an-email", _password()),  # malformed email
    ]
    responses = [await api.login(e, p) for e, p in attempts]
    assert [r.status_code for r in responses] == [401] * 4
    assert {r.content for r in responses} == {b'{"detail":"invalid credentials"}'}
    assert all(r.json() == INVALID for r in responses)
    _assert_no_secret(api, caplog.text, password, active_password)
    for e, p in attempts:
        assert e not in caplog.text
        assert p not in caplog.text


@pytest.mark.parametrize("exists", [True, False])
async def test_eleventh_failure_in_window_gets_429(api: Api, exists: bool) -> None:
    if exists:
        _, email, password = await api.create_user()
    else:
        email, password = _email(), _password()
    variants = [email, email.upper(), f"  {email}  "]  # one normalized key
    for i in range(10):
        response = await api.login(variants[i % 3], _password())
        assert response.status_code == 401
    locked = await api.login(email, _password())
    assert locked.status_code == 429
    # Every attempt while locked, even with the right password.
    assert (await api.login(email, password)).status_code == 429
    # Other emails are not affected.
    assert (await api.login(_email(), _password())).status_code == 401
    api.clock.now += LOGIN_WINDOW_SECONDS
    after = await api.login(email, password)
    assert after.status_code == (200 if exists else 401)


async def test_successful_login_clears_failures(api: Api) -> None:
    _, email, password = await api.create_user()
    for _ in range(9):
        assert (await api.login(email, _password())).status_code == 401
    assert (await api.login(email, password)).status_code == 200
    for _ in range(10):
        assert (await api.login(email, _password())).status_code == 401
    assert (await api.login(email, _password())).status_code == 429


async def test_overlong_password_gets_422_without_echo(api: Api) -> None:
    overlong = "test-secret-not-real-" + "y" * 120
    response = await api.login(SEED_ACCOUNTS["super_admin"][2], overlong)
    assert response.status_code == 422
    assert "test-secret-not-real" not in response.text


# --- Role matrix -------------------------------------------------------------

UNKNOWN = uuid4()
ADMIN_CALLS = [
    ("GET", "/api/v1/admin/users", None),
    ("POST", "/api/v1/admin/users", {"email": "it-api-x@example.com", "role": "data_analyst"}),
    ("PATCH", f"/api/v1/admin/users/{UNKNOWN}", {"display_name": "x"}),
    ("GET", f"/api/v1/admin/users/{UNKNOWN}/tokens", None),
    ("DELETE", f"/api/v1/admin/users/{UNKNOWN}/tokens/{UNKNOWN}", None),
]
# super_admin passes the guard: the POST body lacks a password (422), the
# unknown ids give 404.
SUPER_ADMIN_STATUS = [200, 422, 404, 404, 404]


async def _call(api: Api, method: str, path: str, body, headers) -> httpx.Response:
    return await api.client.request(method, path, json=body, headers=headers)


@pytest.mark.parametrize(
    ("role", "details", "admin"),
    [
        ("data_analyst", 403, [403] * 5),
        # Allowed, and degraded: in-process tests run without Docker.
        ("data_engineer", 503, [403] * 5),
        ("super_admin", 503, SUPER_ADMIN_STATUS),
    ],
)
async def test_role_matrix(api: Api, role: str, details: int, admin: list[int]) -> None:
    headers = await api.seed_headers(role)
    response = await api.client.get("/api/v1/health/details", headers=headers)
    assert response.status_code == details
    if details == 503:
        assert set(response.json()["pools"]) == {"app_writer", "mcp_reader"}
        assert response.json()["docker"]["ok"] is False
    else:
        assert response.json() == {"detail": "forbidden"}
    results = [await _call(api, m, p, b, headers) for m, p, b in ADMIN_CALLS]
    assert [r.status_code for r in results] == admin
    for result in results:
        if result.status_code == 403:
            assert result.json() == {"detail": "forbidden"}
    for path in ("/api/v1/auth/me", "/api/v1/auth/tokens"):
        assert (await api.client.get(path, headers=headers)).status_code == 200


async def test_no_token_gets_401_and_health_stays_public(api: Api) -> None:
    calls = [
        *ADMIN_CALLS,
        ("GET", "/api/v1/health/details", None),
        ("GET", "/api/v1/auth/me", None),
        ("GET", "/api/v1/auth/tokens", None),
        ("POST", "/api/v1/auth/tokens", {"name": "x"}),
        ("DELETE", f"/api/v1/auth/tokens/{UNKNOWN}", None),
        ("POST", "/api/v1/auth/password", {"current_password": "a", "new_password": "b"}),
    ]
    for headers in ({}, bearer("not-a-token"), {"Authorization": "Basic abc"}):
        for method, path, body in calls:
            response = await _call(api, method, path, body, headers)
            assert response.status_code == 401, (method, path)
            assert response.json() == INVALID
            assert response.headers["www-authenticate"] == "Bearer"
    health = await api.client.get("/api/v1/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}


# --- Personal Access Tokens --------------------------------------------------


async def test_pat_create_list_and_revoke(api: Api, caplog) -> None:
    user_id, email, password = await api.create_user()
    headers = bearer(await api.token(email, password))
    response = await api.client.post(
        "/api/v1/auth/tokens", json={"name": "  laptop  "}, headers=headers
    )
    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    created = response.json()
    token = created["token"]
    assert token.startswith("heron_pat_")
    assert created["name"] == "laptop"
    assert created["token_prefix"] == token[10:18]
    assert created["revoked_at"] is None
    expires = datetime.fromisoformat(created["expires_at"])
    assert abs(expires - (datetime.now(UTC) + timedelta(days=90))) < timedelta(minutes=1)

    pat = bearer(token)
    assert await api.status(pat) == 200
    listed = await api.client.get("/api/v1/auth/tokens", headers=headers)
    assert listed.status_code == 200
    assert [t["id"] for t in listed.json()] == [created["id"]]
    assert set(listed.json()[0]) == {
        "id",
        "name",
        "token_prefix",
        "created_at",
        "expires_at",
        "last_used_at",
        "revoked_at",
    }
    assert listed.json()[0]["last_used_at"] is not None
    assert token not in listed.text
    assert hash_pat(token) not in listed.text

    # Another user cannot see or revoke it.
    _, other_email, other_password = await api.create_user()
    other = bearer(await api.token(other_email, other_password))
    assert (await api.client.get("/api/v1/auth/tokens", headers=other)).json() == []
    foreign = await api.client.delete(f"/api/v1/auth/tokens/{created['id']}", headers=other)
    assert foreign.status_code == 404
    assert await api.status(pat) == 200

    revoke = await api.client.delete(f"/api/v1/auth/tokens/{created['id']}", headers=headers)
    assert revoke.status_code == 204
    assert await api.status(pat) == 401
    revoked_at = (await api.client.get("/api/v1/auth/tokens", headers=headers)).json()[0][
        "revoked_at"
    ]
    assert revoked_at is not None
    again = await api.client.delete(f"/api/v1/auth/tokens/{created['id']}", headers=headers)
    assert again.status_code == 204
    listed_again = (await api.client.get("/api/v1/auth/tokens", headers=headers)).json()
    assert listed_again[0]["revoked_at"] == revoked_at  # kept, row not deleted
    assert (
        api.sql("SELECT count(*) FROM auth.personal_access_tokens WHERE user_id = %s", (user_id,))[
            0
        ][0]
        == 1
    )
    _assert_no_secret(api, caplog.text, token, password, other_password)
    assert hash_pat(token) not in caplog.text


async def test_pat_cannot_manage_credentials(api: Api) -> None:
    user_id, email, password = await api.create_user()
    jwt = bearer(await api.token(email, password))
    created = await api.create_pat(jwt)
    pat = bearer(created["token"])
    other = await api.create_pat(jwt, name="other")

    def state() -> list[tuple]:
        return api.sql(
            "SELECT u.sessions_valid_after, u.updated_at, a.password_hash, a.updated_at,"
            " (SELECT array_agg((t.id, t.revoked_at) ORDER BY t.id)"
            " FROM auth.personal_access_tokens t WHERE t.user_id = u.id)"
            " FROM auth.users u JOIN auth.auth_accounts a ON a.user_id = u.id"
            " WHERE u.id = %s",
            (user_id,),
        )

    before = state()
    refused = [
        await api.client.post("/api/v1/auth/tokens", json={"name": "minted"}, headers=pat),
        await api.client.post("/api/v1/auth/tokens", json={}, headers=pat),  # 403 before 422
        await api.client.delete(f"/api/v1/auth/tokens/{other['id']}", headers=pat),
        await api.client.delete(f"/api/v1/auth/tokens/{created['id']}", headers=pat),
        await api.client.post(
            "/api/v1/auth/password",
            json={"current_password": password, "new_password": _password()},
            headers=pat,
        ),
        await api.client.post(
            "/api/v1/auth/password",
            json={"current_password": _password(), "new_password": _password()},
            headers=pat,
        ),
    ]
    for response in refused:
        assert response.status_code == 403
        assert response.json() == {"detail": "login session required"}
    assert state() == before
    assert len(app.state.login_limiter) == 0
    for path in ("/api/v1/auth/me", "/api/v1/auth/tokens"):
        assert (await api.client.get(path, headers=pat)).status_code == 200
    assert (await api.login(email, password)).status_code == 200

    # A super_admin PAT keeps admin read access (writes: test_admin_writes_need_login_session).
    admin_created = await api.create_pat(await api.seed_headers("super_admin"))
    admin_pat = bearer(admin_created["token"])
    users = await api.client.get("/api/v1/admin/users", headers=admin_pat)
    assert users.status_code == 200
    tokens = await api.client.get(f"/api/v1/admin/users/{user_id}/tokens", headers=admin_pat)
    assert tokens.status_code == 200
    minted = await api.client.post("/api/v1/auth/tokens", json={}, headers=admin_pat)
    assert minted.status_code == 403
    api.sql("DELETE FROM auth.personal_access_tokens WHERE id = %s", (admin_created["id"],))


async def test_admin_writes_need_login_session(api: Api) -> None:
    user_id, email, password = await api.create_user()
    user_jwt = bearer(await api.token(email, password))
    target = await api.create_pat(user_jwt)
    admin_jwt = await api.seed_headers("super_admin")
    admin_created = await api.create_pat(admin_jwt)
    admin_pat = bearer(admin_created["token"])
    new_email = _email()

    def state() -> list[tuple]:
        return api.sql(
            "SELECT u.id, u.email, u.display_name, u.role::text, u.is_active,"
            " u.sessions_valid_after, u.updated_at, a.password_hash, a.updated_at,"
            " (SELECT array_agg((t.id, t.revoked_at) ORDER BY t.id)"
            " FROM auth.personal_access_tokens t WHERE t.user_id = u.id)"
            " FROM auth.users u LEFT JOIN auth.auth_accounts a ON a.user_id = u.id"
            " ORDER BY u.id"
        )

    writes = [
        (
            "POST",
            "/api/v1/admin/users",
            {"email": new_email, "role": "super_admin", "password": _password()},
        ),
        ("POST", "/api/v1/admin/users", {}),  # 403 before 422
        ("PATCH", f"/api/v1/admin/users/{user_id}", {"password": _password()}),
        ("PATCH", f"/api/v1/admin/users/{user_id}", {"role": "super_admin"}),
        ("PATCH", f"/api/v1/admin/users/{user_id}", {"email": "x"}),  # 403 before 422
        ("PATCH", f"/api/v1/admin/users/{UNKNOWN}", {"is_active": False}),  # 403 before 404
        ("DELETE", f"/api/v1/admin/users/{user_id}/tokens/{target['id']}", None),
        ("DELETE", f"/api/v1/admin/users/{user_id}/tokens/{UNKNOWN}", None),
    ]
    before = state()
    for method, path, body in writes:
        response = await _call(api, method, path, body, admin_pat)
        assert response.status_code == 403, (method, path)
        assert response.json() == {"detail": "login session required"}
    assert state() == before
    assert api.sql("SELECT count(*) FROM auth.users WHERE email = %s", (new_email,)) == [(0,)]
    assert await api.status(bearer(target["token"])) == 200
    assert (await api.login(email, password)).status_code == 200

    # A lower role with a PAT gets the role error first.
    analyst_pat = bearer((await api.create_pat(user_jwt, name="analyst"))["token"])
    for method, path, body in writes:
        response = await _call(api, method, path, body, analyst_pat)
        assert response.status_code == 403, (method, path)
        assert response.json() == {"detail": "forbidden"}

    # Reads still accept the PAT; the same writes work with the login JWT.
    assert (await api.client.get("/api/v1/admin/users", headers=admin_pat)).status_code == 200
    tokens = await api.client.get(f"/api/v1/admin/users/{user_id}/tokens", headers=admin_pat)
    assert tokens.status_code == 200
    renamed = await api.client.patch(
        f"/api/v1/admin/users/{user_id}", json={"display_name": "renamed"}, headers=admin_jwt
    )
    assert renamed.status_code == 200
    revoked = await api.client.delete(
        f"/api/v1/admin/users/{user_id}/tokens/{target['id']}", headers=admin_jwt
    )
    assert revoked.status_code == 204
    api.sql("DELETE FROM auth.personal_access_tokens WHERE id = %s", (admin_created["id"],))


async def test_credential_management_checks_auth_before_body(api: Api) -> None:
    calls = [
        ("POST", "/api/v1/auth/tokens", {}),
        ("POST", "/api/v1/auth/tokens", {"name": "x", "expires_in_days": 0}),
        ("DELETE", "/api/v1/auth/tokens/not-a-uuid", None),
        ("POST", "/api/v1/auth/password", {}),
    ]
    for headers in ({}, bearer("not-a-token"), bearer("heron_pat_not-a-real-token")):
        for method, path, body in calls:
            response = await _call(api, method, path, body, headers)
            assert response.status_code == 401, (method, path)
            assert response.json() == INVALID
            assert response.headers["www-authenticate"] == "Bearer"


async def test_admin_lists_and_revokes_user_pat(api: Api) -> None:
    user_id, email, password = await api.create_user()
    headers = bearer(await api.token(email, password))
    created = await api.create_pat(headers, expires_in_days=7)
    pat = bearer(created["token"])
    admin = await api.seed_headers("super_admin")
    listed = await api.client.get(f"/api/v1/admin/users/{user_id}/tokens", headers=admin)
    assert listed.status_code == 200
    assert [t["id"] for t in listed.json()] == [created["id"]]
    assert created["token"] not in listed.text
    wrong_user = await api.client.delete(
        f"/api/v1/admin/users/{uuid4()}/tokens/{created['id']}", headers=admin
    )
    assert wrong_user.status_code == 404
    assert await api.status(pat) == 200
    revoke = await api.client.delete(
        f"/api/v1/admin/users/{user_id}/tokens/{created['id']}", headers=admin
    )
    assert revoke.status_code == 204
    assert await api.status(pat) == 401
    rows = api.sql(
        "SELECT revoked_at FROM auth.personal_access_tokens WHERE id = %s", (created["id"],)
    )
    assert rows[0][0] is not None


async def test_expired_pat_gets_401(api: Api) -> None:
    headers = await api.seed_headers("data_analyst")
    created = await api.create_pat(headers, expires_in_days=1)
    pat = bearer(created["token"])
    assert await api.status(pat) == 200
    api.sql(
        "UPDATE auth.personal_access_tokens SET expires_at = now() - interval '1 second'"
        " WHERE id = %s",
        (created["id"],),
    )
    assert await api.status(pat) == 401
    api.sql("DELETE FROM auth.personal_access_tokens WHERE id = %s", (created["id"],))


@pytest.mark.parametrize(
    "body",
    [
        {"name": "x", "expires_in_days": 0},
        {"name": "x", "expires_in_days": 366},
        {"name": "x", "expires_in_days": -1},
        {"name": "x", "expires_in_days": "soon"},
        {"name": "   "},
        {},
    ],
)
async def test_invalid_pat_request_gets_422(api: Api, body: dict) -> None:
    headers = await api.seed_headers("data_analyst")
    response = await api.client.post("/api/v1/auth/tokens", json=body, headers=headers)
    assert response.status_code == 422


@pytest.mark.parametrize("days", [1, 365])
async def test_pat_expiry_bounds_are_accepted(api: Api, days: int) -> None:
    headers = await api.seed_headers("data_analyst")
    created = await api.create_pat(headers, expires_in_days=days)
    expires = datetime.fromisoformat(created["expires_at"])
    assert abs(expires - (datetime.now(UTC) + timedelta(days=days))) < timedelta(minutes=1)
    api.sql("DELETE FROM auth.personal_access_tokens WHERE id = %s", (created["id"],))


# --- Passwords ---------------------------------------------------------------


async def test_self_password_change_ends_old_sessions(api: Api, caplog) -> None:
    user_id, email, password = await api.create_user("data_engineer")
    old = api.old_jwt(user_id, "data_engineer")
    current = bearer(await api.token(email, password))
    pat = bearer((await api.create_pat(current))["token"])
    assert await api.status(old) == 200

    wrong = await api.client.post(
        "/api/v1/auth/password",
        json={"current_password": _password(), "new_password": _password()},
        headers=current,
    )
    assert wrong.status_code == 400
    assert wrong.json() == {"detail": "invalid current password"}
    short = await api.client.post(
        "/api/v1/auth/password",
        json={"current_password": password, "new_password": "short-pw"},
        headers=current,
    )
    assert short.status_code == 422
    assert short.json() == {"detail": "password must be 12 to 128 characters"}
    assert await api.status(old) == 200  # nothing changed yet

    new_password = _password()
    response = await api.client.post(
        "/api/v1/auth/password",
        json={"current_password": password, "new_password": new_password},
        headers=current,
    )
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    fresh = bearer(response.json()["access_token"])
    assert await api.status(old) == 401
    assert await api.status(fresh) == 200
    assert await api.status(pat) == 200
    assert (await api.login(email, password)).status_code == 401
    assert (await api.login(email, new_password)).status_code == 200
    sva, updated_at = api.sql(
        "SELECT sessions_valid_after, updated_at FROM auth.users WHERE id = %s", (user_id,)
    )[0]
    assert sva is not None
    assert updated_at == sva
    _assert_no_secret(api, caplog.text, password, new_password)


async def test_wrong_current_password_counts_in_limiter(api: Api) -> None:
    _, email, password = await api.create_user()
    headers = bearer(await api.token(email, password))
    body = {"current_password": _password(), "new_password": _password()}
    for _ in range(10):
        response = await api.client.post("/api/v1/auth/password", json=body, headers=headers)
        assert response.status_code == 400
    response = await api.client.post("/api/v1/auth/password", json=body, headers=headers)
    assert response.status_code == 429
    assert (await api.login(email, password)).status_code == 429


async def test_admin_password_reset_ends_sessions_but_not_pats(api: Api) -> None:
    user_id, email, password = await api.create_user()
    old = api.old_jwt(user_id, "data_analyst")
    pat = bearer((await api.create_pat(bearer(await api.token(email, password))))["token"])
    admin = await api.seed_headers("super_admin")
    short = await api.client.patch(
        f"/api/v1/admin/users/{user_id}", json={"password": "short-pw"}, headers=admin
    )
    assert short.status_code == 422
    assert short.json() == {"detail": "password must be 12 to 128 characters"}
    assert await api.status(old) == 200
    new_password = _password()
    response = await api.client.patch(
        f"/api/v1/admin/users/{user_id}", json={"password": new_password}, headers=admin
    )
    assert response.status_code == 200
    assert await api.status(old) == 401
    assert await api.status(pat) == 200
    assert (await api.login(email, password)).status_code == 401
    assert (await api.login(email, new_password)).status_code == 200
    _assert_no_secret(api, response.text, new_password)


async def test_self_password_change_locks_users_before_accounts(api: Api) -> None:
    """While ``auth.users`` is locked, the change waits without holding ``auth_accounts``."""
    user_id, email, password = await api.create_user()
    headers = bearer(await api.token(email, password))
    with api.stack.connect("app_writer") as holder, api.stack.connect("app_writer") as probe:
        holder.execute("SELECT 1 FROM auth.users WHERE id = %s FOR UPDATE", (user_id,))
        change = asyncio.create_task(
            api.client.post(
                "/api/v1/auth/password",
                json={"current_password": password, "new_password": _password()},
                headers=headers,
            )
        )
        try:
            for _ in range(200):  # wait until the change blocks on a row lock
                await asyncio.sleep(0.05)
                waiting = probe.execute(
                    "SELECT count(*) FROM pg_stat_activity"
                    " WHERE wait_event_type = 'Lock' AND pid <> pg_backend_pid()"
                ).fetchone()[0]
                probe.rollback()
                if waiting:
                    break
            assert waiting == 1
            # The old order (auth_accounts first) would make this NOWAIT fail.
            probe.execute(
                "SELECT 1 FROM auth.auth_accounts WHERE user_id = %s FOR UPDATE NOWAIT",
                (user_id,),
            )
            probe.rollback()
        finally:
            holder.rollback()
        response = await change
    assert response.status_code == 200


async def test_concurrent_self_change_and_admin_reset_do_not_deadlock(api: Api) -> None:
    user_id, email, password = await api.create_user()
    admin = await api.seed_headers("super_admin")
    for _ in range(5):
        headers = bearer(await api.token(email, password))
        self_password, admin_password = _password(), _password()
        responses = await asyncio.gather(
            api.client.post(
                "/api/v1/auth/password",
                json={"current_password": password, "new_password": self_password},
                headers=headers,
            ),
            api.client.patch(
                f"/api/v1/admin/users/{user_id}",
                json={"password": admin_password},
                headers=admin,
            ),
        )
        self_code, admin_code = (r.status_code for r in responses)
        # The reset always succeeds. The self change succeeds; or it gets 401
        # when the reset committed before its JWT was checked, or 400 when the
        # reset committed before its current password was checked.
        assert admin_code == 200
        assert self_code in (200, 400, 401)
        works = [
            candidate
            for candidate in (self_password, admin_password)
            if (await api.login(email, candidate)).status_code == 200
        ]
        assert len(works) == 1  # one of the two passwords wins
        password = works[0]


# --- User administration -----------------------------------------------------


async def test_admin_creates_and_lists_users(api: Api) -> None:
    admin = await api.seed_headers("super_admin")
    email, password = _email(), _password()
    response = await api.client.post(
        "/api/v1/admin/users",
        json={
            "email": f"  {email.upper()} ",
            "display_name": " Ada ",
            "role": "data_engineer",
            "password": password,
        },
        headers=admin,
    )
    assert response.status_code == 201
    user = response.json()
    assert set(user) == {
        "id",
        "email",
        "display_name",
        "role",
        "is_active",
        "created_at",
        "updated_at",
    }
    assert (user["email"], user["display_name"], user["role"], user["is_active"]) == (
        email,
        "Ada",
        "data_engineer",
        True,
    )
    _assert_no_secret(api, response.text, password)
    rows = api.sql(
        "SELECT provider, provider_subject FROM auth.auth_accounts WHERE user_id = %s",
        (user["id"],),
    )
    assert rows == [("local", email)]
    me = await api.client.get("/api/v1/auth/me", headers=bearer(await api.token(email, password)))
    assert me.json()["role"] == "data_engineer"

    listed = await api.client.get("/api/v1/admin/users", headers=admin)
    assert listed.status_code == 200
    emails = [u["email"] for u in listed.json()]
    assert email in emails
    assert set(SEED_EMAILS) <= set(emails)
    _assert_no_secret(api, listed.text)

    duplicate = await api.client.post(
        "/api/v1/admin/users",
        json={"email": email.upper(), "role": "data_analyst", "password": _password()},
        headers=admin,
    )
    assert duplicate.status_code == 409
    assert duplicate.json() == {"detail": "email already exists"}


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        ({"email": "no-at-sign", "role": "data_analyst"}, "invalid email address"),
        ({"email": "it-api-ok@example.com", "role": "data_analyst", "password": "short-pw"}, None),
        ({"email": "it-api-ok@example.com", "role": "owner"}, None),
        ({"email": "it-api-ok@example.com", "role": "data_analyst", "password": "x" * 129}, None),
    ],
)
async def test_admin_create_rejects_bad_input(api: Api, body: dict, detail) -> None:
    admin = await api.seed_headers("super_admin")
    body = {"password": _password(), **body}
    response = await api.client.post("/api/v1/admin/users", json=body, headers=admin)
    assert response.status_code == 422
    if detail:
        assert response.json() == {"detail": detail}
    assert body["password"] not in response.text
    assert api.sql("SELECT 1 FROM auth.users WHERE email = 'it-api-ok@example.com'") == []


async def test_admin_patch_changes_allowed_fields_only(api: Api) -> None:
    user_id, email, _ = await api.create_user()
    admin = await api.seed_headers("super_admin")
    path = f"/api/v1/admin/users/{user_id}"
    before = api.sql("SELECT updated_at FROM auth.users WHERE id = %s", (user_id,))[0][0]
    response = await api.client.patch(
        path, json={"display_name": "Grace", "role": "data_engineer"}, headers=admin
    )
    assert response.status_code == 200
    assert response.json()["display_name"] == "Grace"
    assert response.json()["role"] == "data_engineer"
    assert datetime.fromisoformat(response.json()["updated_at"]) > before
    cleared = await api.client.patch(path, json={"display_name": None}, headers=admin)
    assert cleared.json()["display_name"] is None
    assert cleared.json()["role"] == "data_engineer"
    for body in ({"email": "it-api-new@example.com"}, {}, {"role": None}, {"is_active": None}):
        bad = await api.client.patch(path, json=body, headers=admin)
        assert bad.status_code == 422, body
    assert api.sql("SELECT email FROM auth.users WHERE id = %s", (user_id,)) == [(email,)]


async def test_deactivation_ends_jwts_and_pats(api: Api) -> None:
    user_id, email, password = await api.create_user()
    jwt_headers = bearer(await api.token(email, password))
    old = api.old_jwt(user_id, "data_analyst")
    pat = bearer((await api.create_pat(jwt_headers))["token"])
    admin = await api.seed_headers("super_admin")
    path = f"/api/v1/admin/users/{user_id}"
    response = await api.client.patch(path, json={"is_active": False}, headers=admin)
    assert response.status_code == 200
    assert response.json()["is_active"] is False
    assert await api.status(jwt_headers) == 401
    assert await api.status(pat) == 401
    assert (await api.login(email, password)).json() == INVALID
    reactivated = await api.client.patch(path, json={"is_active": True}, headers=admin)
    assert reactivated.status_code == 200
    assert await api.status(pat) == 200
    assert await api.status(old) == 401  # sessions from before deactivation stay ended


# --- Last active super_admin -------------------------------------------------


@pytest.fixture
def only_seed_admin(api: Api) -> Iterator[UUID]:
    """Make the seed super_admin the only active one; restore it afterwards."""
    seed_email = SEED_ACCOUNTS["super_admin"][2]
    others = api.sql(
        "UPDATE auth.users SET is_active = false, updated_at = now()"
        " WHERE role = 'super_admin' AND is_active AND email <> %s RETURNING id",
        (seed_email,),
    )
    seed_id = api.sql("SELECT id FROM auth.users WHERE email = %s", (seed_email,))[0][0]
    yield seed_id
    api.sql(
        "UPDATE auth.users SET role = 'super_admin', is_active = true, updated_at = now()"
        " WHERE id = %s",
        (seed_id,),
    )
    api.sql(
        "UPDATE auth.users SET is_active = true, updated_at = now() WHERE id = ANY(%s)",
        ([row[0] for row in others],),
    )


@pytest.mark.parametrize(
    "body",
    [
        {"role": "data_engineer"},
        {"is_active": False},
        {"role": "data_analyst", "is_active": False},
    ],
)
async def test_last_super_admin_cannot_be_demoted_or_deactivated(
    api: Api, only_seed_admin: UUID, body: dict
) -> None:
    admin = await api.seed_headers("super_admin")
    response = await api.client.patch(
        f"/api/v1/admin/users/{only_seed_admin}", json=body, headers=admin
    )
    assert response.status_code == 409
    assert response.json() == {"detail": "change would leave no active super_admin"}
    assert api.sql(
        "SELECT role::text, is_active FROM auth.users WHERE id = %s", (only_seed_admin,)
    ) == [("super_admin", True)]
    # Other changes to the last super_admin are allowed.
    ok = await api.client.patch(
        f"/api/v1/admin/users/{only_seed_admin}",
        json={"display_name": "Root", "role": "super_admin"},
        headers=admin,
    )
    assert ok.status_code == 200


async def test_second_super_admin_can_be_demoted(api: Api, only_seed_admin: UUID) -> None:
    other_id, _, _ = await api.create_user("super_admin")
    admin = await api.seed_headers("super_admin")
    response = await api.client.patch(
        f"/api/v1/admin/users/{other_id}", json={"role": "data_analyst"}, headers=admin
    )
    assert response.status_code == 200
    last = await api.client.patch(
        f"/api/v1/admin/users/{only_seed_admin}", json={"is_active": False}, headers=admin
    )
    assert last.status_code == 409


async def test_concurrent_demotions_keep_one_super_admin(api: Api, only_seed_admin: UUID) -> None:
    for _ in range(3):
        other_id, _, _ = await api.create_user("super_admin")
        admin = await api.seed_headers("super_admin")
        responses = await asyncio.gather(
            api.client.patch(
                f"/api/v1/admin/users/{only_seed_admin}",
                json={"is_active": False},
                headers=admin,
            ),
            api.client.patch(
                f"/api/v1/admin/users/{other_id}", json={"is_active": False}, headers=admin
            ),
        )
        # One wins. The other gets 409 from the locked guard, or 401 when the
        # deactivated seed admin's own request authenticates after the commit.
        codes = sorted(r.status_code for r in responses)
        assert codes in ([200, 409], [200, 401])
        active = api.sql("SELECT count(*) FROM auth.users WHERE role = 'super_admin' AND is_active")
        assert active == [(1,)]
        # Reset: the seed admin active again, the other one inactive.
        api.sql(
            "UPDATE auth.users SET is_active = (id = %s), updated_at = now() WHERE id = ANY(%s)",
            (only_seed_admin, [only_seed_admin, other_id]),
        )


# --- Phase 5a: profile, never-expiring PATs, response headers (IP-0006) -------


async def test_user_edits_own_display_name(api: Api) -> None:
    _, email, password = await api.create_user()
    headers = bearer(await api.token(email, password))
    response = await api.client.patch(
        "/api/v1/auth/me", json={"display_name": "  Ada Analyst  "}, headers=headers
    )
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert (body["email"], body["display_name"], body["role"]) == (
        email,
        "Ada Analyst",
        "data_analyst",
    )
    me = (await api.client.get("/api/v1/auth/me", headers=headers)).json()
    assert me["display_name"] == "Ada Analyst"


@pytest.mark.parametrize("body", [{"display_name": "x" * 201}, {"display_name": 5}, {}])
async def test_invalid_display_name_gets_422(api: Api, body: dict) -> None:
    headers = await api.seed_headers("data_analyst")
    response = await api.client.patch("/api/v1/auth/me", json=body, headers=headers)
    assert response.status_code == 422


@pytest.mark.parametrize("cleared", ["", "   ", None])
async def test_empty_display_name_clears_it(api: Api, cleared) -> None:
    _, email, password = await api.create_user()
    headers = bearer(await api.token(email, password))
    await api.client.patch("/api/v1/auth/me", json={"display_name": "Temp"}, headers=headers)
    response = await api.client.patch(
        "/api/v1/auth/me", json={"display_name": cleared}, headers=headers
    )
    assert response.status_code == 200
    assert response.json()["display_name"] is None


async def test_profile_update_ignores_other_fields(api: Api) -> None:
    _, email, password = await api.create_user()
    headers = bearer(await api.token(email, password))
    response = await api.client.patch(
        "/api/v1/auth/me",
        json={"display_name": "Still Analyst", "role": "super_admin", "email": "x@example.com"},
        headers=headers,
    )
    assert response.status_code == 200
    assert (response.json()["role"], response.json()["email"]) == ("data_analyst", email)


async def test_profile_update_needs_login_session(api: Api) -> None:
    headers = await api.seed_headers("data_analyst")
    pat = bearer((await api.create_pat(headers))["token"])
    response = await api.client.patch(
        "/api/v1/auth/me", json={"display_name": "Via Token"}, headers=pat
    )
    assert response.status_code == 403


async def test_never_expiring_pat_works_until_revoked(api: Api, caplog) -> None:
    caplog.set_level(logging.INFO)
    headers = await api.seed_headers("data_analyst")
    created = await api.create_pat(headers, expires_in_days=None)
    assert created["expires_at"] is None
    pat = bearer(created["token"])
    assert await api.status(pat) == 200
    listed = (await api.client.get("/api/v1/auth/tokens", headers=headers)).json()
    [row] = [t for t in listed if t["id"] == created["id"]]
    assert row["expires_at"] is None and "token" not in row
    assert "never expires" in caplog.text
    assert created["token"] not in caplog.text
    revoke = await api.client.delete(f"/api/v1/auth/tokens/{created['id']}", headers=headers)
    assert revoke.status_code == 204
    assert await api.status(pat) == 401
    api.sql("DELETE FROM auth.personal_access_tokens WHERE id = %s", (created["id"],))


async def test_never_expiring_pat_stops_when_user_is_turned_off(api: Api) -> None:
    user_id, email, password = await api.create_user()
    created = await api.create_pat(bearer(await api.token(email, password)), expires_in_days=None)
    pat = bearer(created["token"])
    assert await api.status(pat) == 200
    patch = await api.client.patch(
        f"/api/v1/admin/users/{user_id}",
        json={"is_active": False},
        headers=await api.seed_headers("super_admin"),
    )
    assert patch.status_code == 200
    assert await api.status(pat) == 401


async def test_omitted_expiry_still_defaults_to_90_days(api: Api) -> None:
    headers = await api.seed_headers("data_analyst")
    created = await api.create_pat(headers)
    expires = datetime.fromisoformat(created["expires_at"])
    assert abs(expires - (datetime.now(UTC) + timedelta(days=90))) < timedelta(minutes=1)
    api.sql("DELETE FROM auth.personal_access_tokens WHERE id = %s", (created["id"],))


async def test_authenticated_responses_are_no_store_with_correlation_id(api: Api) -> None:
    headers = await api.seed_headers("data_analyst")
    for path, code in (
        ("/api/v1/auth/me", 200),
        ("/api/v1/auth/tokens", 200),
        ("/api/v1/jobs", 403),  # a refusal is not cached either
    ):
        response = await api.client.get(path, headers=headers)
        assert response.status_code == code, path
        assert response.headers["cache-control"] == "no-store", path
        assert len(response.headers["x-request-id"]) == 32, path
    public = await api.client.get("/api/v1/health")
    assert "cache-control" not in public.headers
    assert "x-request-id" in public.headers
