"""GET /api/v1/health against the real test database (Phase 0 exit criteria).

The app runs in-process with its real lifespan and both real engines. For the
503 case, one pool is pointed at a closed localhost port.
"""

import socket
from collections.abc import Iterator
from uuid import uuid4

import httpx
import pytest

from src.core.auth import AuthMethod, CurrentUser, Role, get_current_user
from src.core.config import APP_WRITER_ROLE, MCP_READER_ROLE, load_settings
from src.core.db import _create_engine
from src.main import app, lifespan
from tests.integration.conftest import DB_NAME, UNREACHABLE_DOCKER_HOST, ComposeStack

pytestmark = pytest.mark.integration


@pytest.fixture
def backend_env(stack: ComposeStack, monkeypatch: pytest.MonkeyPatch) -> None:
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


@pytest.fixture(autouse=True)
def engineer() -> Iterator[None]:
    """Pass the details guard; the role matrix is in test_auth_api.py."""
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        id=uuid4(),
        email="engineer@example.test",
        display_name=None,
        role=Role.DATA_ENGINEER,
        auth_method=AuthMethod.JWT,
    )
    yield
    app.dependency_overrides.clear()


def _closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def test_health_ok_against_test_database(backend_env) -> None:
    async with lifespan(app), _client() as client:
        response = await client.get("/api/v1/health")
        details = await client.get("/api/v1/health/details")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    # Pools are fine; Docker is unreachable here, so details are degraded
    # while the public check stays 200 (a Docker outage never restarts the backend).
    assert details.status_code == 503
    assert {name: pool["ok"] for name, pool in details.json()["pools"].items()} == {
        APP_WRITER_ROLE: True,
        MCP_READER_ROLE: True,
    }
    assert details.json()["docker"]["ok"] is False


@pytest.mark.parametrize("broken_role", [APP_WRITER_ROLE, MCP_READER_ROLE])
async def test_health_degraded_when_one_pool_unreachable(backend_env, broken_role: str) -> None:
    unreachable = load_settings().model_copy(update={"db_port": _closed_port()})
    async with lifespan(app), _client() as client:
        databases = app.state.databases
        await databases.engines[broken_role].dispose()
        databases.engines[broken_role] = _create_engine(unreachable, broken_role)
        response = await client.get("/api/v1/health")
        details = await client.get("/api/v1/health/details")
    assert response.status_code == 503
    assert response.json() == {"status": "degraded"}
    pools = {name: pool["ok"] for name, pool in details.json()["pools"].items()}
    assert pools == {
        APP_WRITER_ROLE: broken_role != APP_WRITER_ROLE,
        MCP_READER_ROLE: broken_role != MCP_READER_ROLE,
    }
