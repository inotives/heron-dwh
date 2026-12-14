"""``/mcp`` behind the shared Bearer verifier, against the real test database.

The app runs in-process with its real lifespan (seed, both engines and the
FastMCP session manager). Rejection cases use raw JSON-RPC over HTTP; the
accepted cases use FastMCP's own client. Users made here use
`it-mcp-...@example.com` and are removed at module end. Passwords and tokens
are generated per run and never printed.
"""

from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import httpx2
import jwt
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from src.core.security import JWT_ALGORITHM, issue_access_token
from src.main import app, lifespan
from tests.integration.conftest import DB_NAME, SEED_ACCOUNTS, ComposeStack, running_lifespan

pytestmark = pytest.mark.integration

BASE_URL = "http://test"
TEST_EMAIL_PATTERN = "it-mcp-%@example.com"
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "heron-it", "version": "0"},
    },
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}


def _password() -> str:
    return f"test-secret-not-real-{uuid4().hex}"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="module", autouse=True)
def clean_users(stack: ComposeStack) -> Iterator[None]:
    yield
    with stack.connect("app_writer", autocommit=True) as conn:
        ids = [
            row[0]
            for row in conn.execute(
                "SELECT id FROM auth.users WHERE email LIKE %s", (TEST_EMAIL_PATTERN,)
            )
        ]
        conn.execute("DELETE FROM auth.personal_access_tokens WHERE user_id = ANY(%s)", (ids,))
        conn.execute("DELETE FROM auth.auth_accounts WHERE user_id = ANY(%s)", (ids,))
        conn.execute("DELETE FROM auth.users WHERE id = ANY(%s)", (ids,))


@dataclass
class Mcp:
    client: httpx.AsyncClient
    stack: ComposeStack

    async def jwt(self, email: str, password: str) -> str:
        response = await self.client.post(
            "/api/v1/auth/login", json={"email": email, "password": password}
        )
        assert response.status_code == 200
        return response.json()["access_token"]

    async def seed_jwt(self, role: str) -> str:
        _, _, email = SEED_ACCOUNTS[role]
        return await self.jwt(email, self.stack.seed_passwords[role])

    async def create_user(self, role: str = "data_analyst") -> tuple[UUID, str, str]:
        email, password = f"it-mcp-{uuid4().hex[:12]}@example.com", _password()
        response = await self.client.post(
            "/api/v1/admin/users",
            json={"email": email, "role": role, "password": password},
            headers=bearer(await self.seed_jwt("super_admin")),
        )
        assert response.status_code == 201
        return UUID(response.json()["id"]), email, password

    async def create_pat(self, jwt_token: str) -> dict:
        response = await self.client.post(
            "/api/v1/auth/tokens", json={"name": "it-mcp"}, headers=bearer(jwt_token)
        )
        assert response.status_code == 201
        return response.json()

    async def initialize(self, headers: dict[str, str]) -> httpx.Response:
        return await self.client.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **headers})

    def sql(self, query: str, params: tuple = ()) -> None:
        with self.stack.connect("app_writer", autocommit=True) as conn:
            conn.execute(query, params)

    def mcp_client(self, token: str) -> Client:
        """FastMCP's client, speaking streamable HTTP to the in-process app."""

        def factory(**kwargs) -> httpx2.AsyncClient:
            kwargs.setdefault("timeout", httpx2.Timeout(30.0))
            return httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url=BASE_URL, **kwargs
            )

        transport = StreamableHttpTransport(
            f"{BASE_URL}/mcp", auth=token, httpx_client_factory=factory
        )
        return Client(transport)

    async def whoami(self, token: str) -> dict:
        async with self.mcp_client(token) as client:
            tools = await client.list_tools()
            assert [tool.name for tool in tools] == ["whoami"]
            result = await client.call_tool("whoami")
        assert result.is_error is False
        return result.structured_content


@pytest.fixture
async def mcp(stack: ComposeStack, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Mcp]:
    monkeypatch.setenv("DB_HOST", stack.host)
    monkeypatch.setenv("DB_PORT", str(stack.port))
    monkeypatch.setenv("DB_NAME", DB_NAME)
    monkeypatch.setenv("APP_WRITER_PASSWORD", stack.passwords["app_writer"])
    monkeypatch.setenv("MCP_READER_PASSWORD", stack.passwords["mcp_reader"])
    monkeypatch.setenv("JWT_SECRET_KEY", stack.jwt_secret_key)
    for key, value in stack.seed_env().items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("JWT_TTL_MINUTES", raising=False)
    monkeypatch.delenv("MIGRATOR_PASSWORD", raising=False)
    async with running_lifespan(lifespan, app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client:
            yield Mcp(client=client, stack=stack)


def _assert_rejected(response: httpx.Response) -> None:
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json() == {"detail": "invalid credentials"}


async def test_mcp_rejects_bad_credentials_with_401(mcp: Mcp, caplog) -> None:
    user_id, email, password = await mcp.create_user()
    user_jwt = await mcp.jwt(email, password)
    settings = app.state.settings
    long_ago = datetime.now(UTC) - timedelta(days=1)
    expired_jwt = issue_access_token(user_id, "data_analyst", settings, now=long_ago)
    now = int(datetime.now(UTC).timestamp())
    foreign_jwt = jwt.encode(
        {"sub": str(user_id), "role": "data_analyst", "iat": now, "exp": now + 600},
        "test-secret-not-real-other-signing-key",
        algorithm=JWT_ALGORITHM,
    )

    revoked = await mcp.create_pat(user_jwt)
    revoke = await mcp.client.delete(
        f"/api/v1/auth/tokens/{revoked['id']}", headers=bearer(user_jwt)
    )
    assert revoke.status_code == 204

    expired = await mcp.create_pat(user_jwt)
    mcp.sql(
        "UPDATE auth.personal_access_tokens SET expires_at = now() - interval '1 minute'"
        " WHERE id = %s",
        (expired["id"],),
    )

    inactive_id, inactive_email, inactive_password = await mcp.create_user()
    inactive = await mcp.create_pat(await mcp.jwt(inactive_email, inactive_password))
    assert (await mcp.initialize(bearer(inactive["token"]))).status_code == 200
    patch = await mcp.client.patch(
        f"/api/v1/admin/users/{inactive_id}",
        json={"is_active": False},
        headers=bearer(await mcp.seed_jwt("super_admin")),
    )
    assert patch.status_code == 200

    cases = {
        "no token": {},
        "malformed": bearer("not-a-token"),
        "not bearer": {"Authorization": "Basic abc"},
        "expired jwt": bearer(expired_jwt),
        "foreign key jwt": bearer(foreign_jwt),
        "revoked pat": bearer(revoked["token"]),
        "expired pat": bearer(expired["token"]),
        "deactivated user pat": bearer(inactive["token"]),
    }
    for name, headers in cases.items():
        for method in ("POST", "GET", "DELETE"):
            body = INITIALIZE if method == "POST" else None
            response = await mcp.client.request(
                method, "/mcp", json=body, headers={**MCP_HEADERS, **headers}
            )
            _assert_rejected(response)
            assert "mcp-session-id" not in response.headers, name

    secrets = [
        password,
        inactive_password,
        user_jwt,
        expired_jwt,
        foreign_jwt,
        revoked["token"],
        expired["token"],
        inactive["token"],
        *mcp.stack.secret_values,
    ]
    assert [i for i, value in enumerate(secrets) if value in caplog.text] == []


@pytest.mark.parametrize("role", list(SEED_ACCOUNTS))
async def test_every_role_calls_whoami_with_jwt_and_pat(mcp: Mcp, role: str, caplog) -> None:
    _, _, email = SEED_ACCOUNTS[role]
    user_jwt = await mcp.seed_jwt(role)
    me = (await mcp.client.get("/api/v1/auth/me", headers=bearer(user_jwt))).json()
    pat = (await mcp.create_pat(user_jwt))["token"]
    expected = {"id": me["id"], "email": email, "role": role}
    assert await mcp.whoami(user_jwt) == expected
    assert await mcp.whoami(pat) == expected
    for value in (user_jwt, pat, *mcp.stack.secret_values):
        assert value not in caplog.text


async def test_whoami_shows_the_current_role(mcp: Mcp) -> None:
    user_id, email, password = await mcp.create_user("data_engineer")
    pat = (await mcp.create_pat(await mcp.jwt(email, password)))["token"]
    assert (await mcp.whoami(pat))["role"] == "data_engineer"
    patch = await mcp.client.patch(
        f"/api/v1/admin/users/{user_id}",
        json={"role": "data_analyst"},
        headers=bearer(await mcp.seed_jwt("super_admin")),
    )
    assert patch.status_code == 200
    assert await mcp.whoami(pat) == {"id": str(user_id), "email": email, "role": "data_analyst"}


async def test_health_still_public(mcp: Mcp) -> None:
    response = await mcp.client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
