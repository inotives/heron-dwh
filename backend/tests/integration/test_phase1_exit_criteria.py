"""Phase 1 Exit Criteria (spec Section 8) in one place.

The live tests call the real `backend` container of the disposable test
project over its published 127.0.0.1 port: login, roles, `/mcp`, PATs, the
login-session-only rule for credential management and admin writes (D24)
and the CLI seed. Where another module
already proves a criterion in depth, this module checks it once live and
names that module instead of repeating it.

Exit Criterion -> proof:

1. All 3 seeded accounts log in and get valid Bearer tokens:
   `test_ec1_*`; `test_auth_api.test_seeded_account_logs_in_and_me_returns_role`.
2. `data_analyst` gets 403 on engineering and admin endpoints, `data_engineer`
   on user admin: `test_ec2_*`; `test_auth_api.test_role_matrix`.
3. `/mcp` returns 401 for missing or invalid tokens and accepts JWTs and PATs:
   `test_ec3_*`; `test_mcp.py` (in-process FastMCP client, session binding).
4. A revoked or expired PAT, and a PAT of a deactivated user, get 401:
   `test_ec4_*`; `test_auth_verifier.py`;
   `test_mcp.test_mcp_rejects_bad_credentials_with_401`.
5. Integration tests cover auth, role enforcement and idempotent seeding:
   this module, `test_auth_api.py`, `test_auth_verifier.py`, `test_mcp.py`,
   `test_user_seed.py` (restart and CLI change no row; bad seed config stops
   startup) and `test_seed_advisory_lock_serializes_concurrent_runs`.
6. No token is readable from browser JavaScript, and a cross-origin mutating
   request to the Next.js proxy is rejected: `test_frontend_auth.py`
   (`HttpOnly; Secure; SameSite=Lax` cookie, no JWT in any response body or
   page HTML, 403 for a missing or foreign `Origin` on login, logout and
   every mutating proxy method).

Users made here use `it-exit-...@example.com` and are removed at module end.
Passwords and tokens are generated per run. A JWT or PAT travels as `Token`
(redacted repr), and assertions compare only status codes or values that
hold no credential, so a failing test prints no secret.
"""

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
import jwt
import pytest

from src.core.config import APP_WRITER_ROLE, Settings
from src.core.db import _create_engine
from src.core.security import JWT_ALGORITHM
from src.core.seed import seed_users
from tests.integration.conftest import DB_NAME, SEED_ACCOUNTS, ComposeStack
from tests.integration.test_frontend_auth import Token
from tests.integration.test_mcp import (
    CALL_WHOAMI,
    INITIALIZE,
    INITIALIZED,
    MCP_HEADERS,
    _jsonrpc_message,
)

pytestmark = pytest.mark.integration

EMAIL_PATTERN = "it-exit-%@example.com"
SEED_EMAILS = [email for _, _, email in SEED_ACCOUNTS.values()]
SEED_CLI_LINE = "seed: 0 created, 3 already present, 0 not configured"
FORBIDDEN = {"detail": "forbidden"}
INVALID = {"detail": "invalid credentials"}
LOGIN_SESSION_REQUIRED = {"detail": "login session required"}


def _password() -> str:
    return f"test-secret-not-real-{uuid4().hex}"


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _delete_users(stack: ComposeStack, where: str, params: tuple) -> None:
    with stack.connect("app_writer", autocommit=True) as conn:
        query = f"SELECT id FROM auth.users WHERE {where}"  # noqa: S608 - fixed clauses
        ids = [row[0] for row in conn.execute(query, params)]
        conn.execute("DELETE FROM auth.personal_access_tokens WHERE user_id = ANY(%s)", (ids,))
        conn.execute("DELETE FROM auth.auth_accounts WHERE user_id = ANY(%s)", (ids,))
        conn.execute("DELETE FROM auth.users WHERE id = ANY(%s)", (ids,))


@dataclass
class Live:
    """HTTP access to the running backend container."""

    stack: ComposeStack
    base_url: str

    def __repr__(self) -> str:
        return f"Live(base_url={self.base_url!r})"

    def request(
        self, method: str, path: str, token: Token | None = None, **kwargs
    ) -> httpx.Response:
        headers = dict(kwargs.pop("headers", None) or {})
        if token is not None:
            headers.update(_bearer(token))
        with httpx.Client(base_url=self.base_url, timeout=30) as client:
            return client.request(method, path, headers=headers, **kwargs)

    def login(self, email: str, password: str) -> httpx.Response:
        return self.request(
            "POST", "/api/v1/auth/login", json={"email": email, "password": password}
        )

    def jwt(self, email: str, password: str) -> Token:
        response = self.login(email, password)
        assert response.status_code == 200
        return Token(response.json()["access_token"])

    def seed_jwt(self, role: str) -> Token:
        _, _, email = SEED_ACCOUNTS[role]
        return self.jwt(email, self.stack.seed_passwords[role])

    def create_user(self, role: str = "data_analyst") -> tuple[UUID, str, str]:
        email, password = f"it-exit-{uuid4().hex[:12]}@example.com", _password()
        response = self.request(
            "POST",
            "/api/v1/admin/users",
            self.seed_jwt("super_admin"),
            json={"email": email, "role": role, "password": password},
        )
        assert response.status_code == 201
        return UUID(response.json()["id"]), email, password

    def create_pat(self, session: Token) -> tuple[UUID, Token]:
        response = self.request("POST", "/api/v1/auth/tokens", session, json={"name": "it-exit"})
        assert response.status_code == 201
        body = response.json()
        return UUID(body["id"]), Token(body["token"])

    def me_status(self, token: Token) -> int:
        return self.request("GET", "/api/v1/auth/me", token).status_code

    def mcp(self, token: Token | None, body: dict, session_id: str | None = None) -> httpx.Response:
        headers = dict(MCP_HEADERS)
        if session_id is not None:
            headers["mcp-session-id"] = session_id
            headers["mcp-protocol-version"] = INITIALIZE["params"]["protocolVersion"]
        return self.request("POST", "/mcp", token, json=body, headers=headers)

    def whoami(self, token: Token) -> dict:
        """Open an MCP session, call ``whoami`` and close the session."""
        opened = self.mcp(token, INITIALIZE)
        assert opened.status_code == 200
        session_id = opened.headers["mcp-session-id"]
        assert self.mcp(token, INITIALIZED, session_id).status_code == 202
        called = self.mcp(token, CALL_WHOAMI, session_id)
        assert called.status_code == 200
        result = _jsonrpc_message(called)["result"]
        closed = self.request(
            "DELETE",
            "/mcp",
            token,
            headers={**MCP_HEADERS, "mcp-session-id": session_id},
        )
        assert closed.status_code == 200
        assert result["isError"] is False
        return result["structuredContent"]

    def logs(self) -> str:
        result = self.stack.compose("logs", "--no-color", "backend")
        return result.stdout + result.stderr


@pytest.fixture(scope="module")
def live(stack: ComposeStack) -> Iterator[Live]:
    # Fresh seed accounts, so the container's startup seed creates them with
    # this run's passwords. Remove a backend left running by an earlier module
    # first: `up` does not restart a running container, so no seed would run.
    stack.compose("rm", "--stop", "--force", "backend", check=False, timeout=120)
    _delete_users(stack, "email = ANY(%s)", (SEED_EMAILS,))
    try:
        stack.compose("up", "--detach", "--wait", "--wait-timeout", "120", "backend", timeout=300)
        published = stack.compose("port", "backend", "8000").stdout.strip()
        host, _, port = published.rpartition(":")
        if host != "127.0.0.1" or not port.isdigit():
            raise RuntimeError(f"backend is not published on 127.0.0.1 (got {published!r})")
        yield Live(stack=stack, base_url=f"http://{published}")
    finally:
        _delete_users(stack, "email LIKE %s", (EMAIL_PATTERN,))
        # Later modules start the backend themselves (test_user_seed needs a first start).
        stack.compose("rm", "--stop", "--force", "backend", check=False, timeout=120)


# --- Exit Criterion 1: seeded accounts log in --------------------------------------------


@pytest.mark.parametrize("role", list(SEED_ACCOUNTS))
def test_ec1_seeded_account_logs_in_and_token_works(live: Live, role: str) -> None:
    _, _, email = SEED_ACCOUNTS[role]
    response = live.login(email, live.stack.seed_passwords[role])
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert (body["token_type"], body["expires_in"]) == ("bearer", 3600)
    me = live.request("GET", "/api/v1/auth/me", Token(body["access_token"]))
    assert me.status_code == 200
    assert {k: me.json()[k] for k in ("email", "role", "is_active")} == {
        "email": email,
        "role": role,
        "is_active": True,
    }


# --- Exit Criterion 2: role enforcement ---------------------------------------------------


@pytest.mark.parametrize(
    ("role", "details", "admin"),
    [
        ("data_analyst", 403, 403),
        ("data_engineer", 200, 403),
        ("super_admin", 200, 200),
    ],
)
def test_ec2_role_matrix(live: Live, role: str, details: int, admin: int) -> None:
    session = live.seed_jwt(role)
    pat = live.create_pat(session)[1]
    for token in (session, pat):
        health = live.request("GET", "/api/v1/health/details", token)
        users = live.request("GET", "/api/v1/admin/users", token)
        assert (health.status_code, users.status_code) == (details, admin)
        for response in (health, users):
            if response.status_code == 403:
                assert response.json() == FORBIDDEN
    assert live.request("GET", "/api/v1/health").status_code == 200


# --- Exit Criterion 3: /mcp ---------------------------------------------------------------


def test_ec3_mcp_rejects_missing_and_invalid_tokens(live: Live) -> None:
    user_id, _, _ = live.create_user()
    now = int(datetime.now(UTC).timestamp())
    claims = {"sub": str(user_id), "role": "data_analyst"}
    expired = jwt.encode(
        {**claims, "iat": now - 7200, "exp": now - 3600},
        live.stack.jwt_secret_key,
        algorithm=JWT_ALGORITHM,
    )
    foreign = jwt.encode(
        {**claims, "iat": now, "exp": now + 600},
        "test-secret-not-real-other-signing-key-0123456789",
        algorithm=JWT_ALGORITHM,
    )
    cases = {
        "missing": {},
        "not bearer": {"Authorization": "Basic abc"},
        "malformed": _bearer("not-a-token"),
        "unknown pat": _bearer("heron_pat_" + "A" * 43),
        "expired jwt": _bearer(expired),
        "wrong key jwt": _bearer(foreign),
    }
    for name, headers in cases.items():
        response = live.request("POST", "/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **headers})
        assert response.status_code == 401, name
        assert response.headers["www-authenticate"] == "Bearer", name
        assert response.json() == INVALID, name
        assert "mcp-session-id" not in response.headers, name


@pytest.mark.parametrize("role", list(SEED_ACCOUNTS))
def test_ec3_mcp_accepts_jwt_and_pat(live: Live, role: str) -> None:
    session = live.seed_jwt(role)
    me = live.request("GET", "/api/v1/auth/me", session).json()
    expected = {"id": me["id"], "email": me["email"], "role": role}
    pat = live.create_pat(session)[1]
    assert live.whoami(session) == expected
    assert live.whoami(pat) == expected


# --- Exit Criterion 4: revoked, expired and deactivated-user PATs ------------------------


def test_ec4_revoked_expired_and_deactivated_user_pats_get_401(live: Live) -> None:
    _, email, password = live.create_user()
    session = live.jwt(email, password)
    revoked_id, revoked = live.create_pat(session)
    expired_id, expired = live.create_pat(session)
    kept = live.create_pat(session)[1]
    inactive_id, inactive_email, inactive_password = live.create_user()
    inactive = live.create_pat(live.jwt(inactive_email, inactive_password))[1]
    for token in (revoked, expired, kept, inactive):
        assert live.me_status(token) == 200

    response = live.request("DELETE", f"/api/v1/auth/tokens/{revoked_id}", session)
    assert response.status_code == 204
    with live.stack.connect("app_writer", autocommit=True) as conn:
        conn.execute(
            "UPDATE auth.personal_access_tokens SET expires_at = now() - interval '1 second'"
            " WHERE id = %s",
            (expired_id,),
        )
    response = live.request(
        "PATCH",
        f"/api/v1/admin/users/{inactive_id}",
        live.seed_jwt("super_admin"),
        json={"is_active": False},
    )
    assert response.status_code == 200

    for name, token in (("revoked", revoked), ("expired", expired), ("deactivated", inactive)):
        rest = live.request("GET", "/api/v1/auth/me", token)
        mcp = live.mcp(token, INITIALIZE)
        assert (rest.status_code, mcp.status_code) == (401, 401), name
        assert rest.json() == mcp.json() == INVALID, name
    assert live.me_status(kept) == 200


# --- Login session only for credential management and admin writes (D24) -----------------


def test_pat_cannot_manage_credentials(live: Live) -> None:
    _, email, password = live.create_user()
    session = live.jwt(email, password)
    pat_id, pat = live.create_pat(session)
    refused = [
        live.request("POST", "/api/v1/auth/tokens", pat, json={"name": "minted"}),
        live.request("DELETE", f"/api/v1/auth/tokens/{pat_id}", pat),
        live.request(
            "POST",
            "/api/v1/auth/password",
            pat,
            json={"current_password": password, "new_password": _password()},
        ),
    ]
    assert [r.status_code for r in refused] == [403, 403, 403]
    assert all(r.json() == LOGIN_SESSION_REQUIRED for r in refused)
    # The PAT still works for everything else, and the old password still logs in.
    assert live.me_status(pat) == 200
    assert live.request("GET", "/api/v1/auth/tokens", pat).status_code == 200
    assert live.login(email, password).status_code == 200


def test_admin_writes_need_login_session(live: Live) -> None:
    user_id, email, password = live.create_user()
    target_id, target = live.create_pat(live.jwt(email, password))
    admin_jwt = live.seed_jwt("super_admin")
    admin_pat = live.create_pat(admin_jwt)[1]
    new_email = f"it-exit-{uuid4().hex[:12]}@example.com"
    query = (
        "SELECT u.id, u.role::text, u.is_active, u.sessions_valid_after, u.updated_at,"
        " md5(a.password_hash), t.revoked_at"
        " FROM auth.users u JOIN auth.auth_accounts a ON a.user_id = u.id"
        " LEFT JOIN auth.personal_access_tokens t ON t.user_id = u.id"
        " ORDER BY u.id, t.id"
    )
    with live.stack.connect("app_writer") as conn:
        before = conn.execute(query).fetchall()
    refused = [
        live.request(
            "POST",
            "/api/v1/admin/users",
            admin_pat,
            json={"email": new_email, "role": "super_admin", "password": _password()},
        ),
        live.request(
            "PATCH", f"/api/v1/admin/users/{user_id}", admin_pat, json={"password": _password()}
        ),
        live.request("DELETE", f"/api/v1/admin/users/{user_id}/tokens/{target_id}", admin_pat),
    ]
    assert [r.status_code for r in refused] == [403, 403, 403]
    assert all(r.json() == LOGIN_SESSION_REQUIRED for r in refused)
    with live.stack.connect("app_writer") as conn:
        after = conn.execute(query).fetchall()
    assert after == before
    assert live.login(email, password).status_code == 200
    assert live.me_status(target) == 200
    # Admin reads accept the PAT; the login JWT can still write.
    assert live.request("GET", "/api/v1/admin/users", admin_pat).status_code == 200
    tokens = live.request("GET", f"/api/v1/admin/users/{user_id}/tokens", admin_pat)
    assert tokens.status_code == 200
    revoked = live.request("DELETE", f"/api/v1/admin/users/{user_id}/tokens/{target_id}", admin_jwt)
    assert revoked.status_code == 204
    assert live.me_status(target) == 401


# --- Exit Criterion 5: idempotent seeding --------------------------------------------------


def test_ec5_cli_seed_changes_nothing(live: Live) -> None:
    query = (
        "SELECT u.id, u.role::text, u.is_active, u.updated_at, md5(a.password_hash),"
        " a.updated_at"
        " FROM auth.users u JOIN auth.auth_accounts a ON a.user_id = u.id"
        " WHERE u.email = ANY(%s) ORDER BY u.email"
    )
    with live.stack.connect("app_writer") as conn:
        before = conn.execute(query, (SEED_EMAILS,)).fetchall()
    result = live.stack.compose("exec", "-T", "backend", "python", "-m", "src.cli", "seed")
    with live.stack.connect("app_writer") as conn:
        after = conn.execute(query, (SEED_EMAILS,)).fetchall()
    assert len(before) == 3
    assert after == before
    assert result.stdout.splitlines()[0] == SEED_CLI_LINE


async def test_seed_advisory_lock_serializes_concurrent_runs(stack: ComposeStack) -> None:
    """Two concurrent seeds on a fresh email: one creates it, one finds it, no error."""
    email = f"it-exit-lock-{uuid4().hex[:12]}@example.com"
    settings = Settings(
        db_host=stack.host,
        db_port=stack.port,
        db_name=DB_NAME,
        app_writer_password=stack.passwords["app_writer"],
        mcp_reader_password=stack.passwords["mcp_reader"],
        ingest_writer_password=stack.passwords["ingest_writer"],
        dbt_transformer_password=stack.passwords["dbt_transformer"],
        jwt_secret_key=stack.jwt_secret_key,
        seed_superadmin_email=email,
        seed_superadmin_password=stack.seed_passwords["super_admin"],
    )
    engines = [_create_engine(settings, APP_WRITER_ROLE) for _ in range(2)]
    try:
        results = await asyncio.gather(
            *(seed_users(engine, settings) for engine in engines), return_exceptions=True
        )
    finally:
        for engine in engines:
            await engine.dispose()
    try:
        errors = [type(r).__name__ for r in results if isinstance(r, BaseException)]
        assert errors == []
        created = sorted(len(r.created) for r in results)
        existing = sorted(len(r.existing) for r in results)
        assert (created, existing) == ([0, 1], [0, 1])
        with stack.connect("app_writer") as conn:
            rows = conn.execute(
                "SELECT count(*) FROM auth.users u JOIN auth.auth_accounts a"
                " ON a.user_id = u.id WHERE u.email = %s",
                (email,),
            ).fetchone()[0]
        assert rows == 1
    finally:
        _delete_users(stack, "email = %s", (email,))


# --- No secret in the container logs -------------------------------------------------------


def test_backend_logs_hold_no_secret(live: Live) -> None:
    _, email, password = live.create_user()
    session = live.jwt(email, password)
    pat = live.create_pat(session)[1]
    assert live.whoami(pat)["email"] == email
    assert live.login(email, _password()).status_code == 401
    logs = live.logs()
    secrets = [password, session, pat, *live.stack.secret_values]
    leaked = [i for i, value in enumerate(secrets) if value in logs]
    assert leaked == []
    holds_hash = "$argon2" in logs
    assert not holds_hash
