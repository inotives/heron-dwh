from uuid import uuid4

import httpx
import pytest

from src.core.auth import AuthMethod, CurrentUser, Role, get_current_user
from src.core.db import PoolStatus
from src.main import app

ENGINEER = CurrentUser(
    id=uuid4(),
    email="engineer@example.test",
    display_name=None,
    role=Role.DATA_ENGINEER,
    auth_method=AuthMethod.JWT,
)


class FakeDatabases:
    def __init__(self, writer_ok: bool, reader_ok: bool) -> None:
        self.statuses = {
            "app_writer": PoolStatus(ok=writer_ok, latency_ms=1.5),
            "mcp_reader": PoolStatus(ok=reader_ok, latency_ms=2.0),
        }

    async def check(self) -> dict[str, PoolStatus]:
        return self.statuses


class FakeOrchestrator:
    def __init__(self, docker_ok: bool) -> None:
        self.docker_ok = docker_ok

    async def ping(self) -> bool:
        return self.docker_ok


@pytest.fixture
def client_for():
    def make(writer_ok: bool, reader_ok: bool, docker_ok: bool = True) -> httpx.AsyncClient:
        app.state.databases = FakeDatabases(writer_ok, reader_ok)
        app.state.orchestrator = FakeOrchestrator(docker_ok)
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    # The details guard (data_engineer+) is covered in the integration suite.
    app.dependency_overrides[get_current_user] = lambda: ENGINEER
    yield make
    app.dependency_overrides.clear()
    del app.state.databases
    del app.state.orchestrator


async def test_health_ok_when_both_pools_ok(client_for) -> None:
    async with client_for(True, True) as client:
        response = await client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize(("writer_ok", "reader_ok"), [(False, True), (True, False), (False, False)])
async def test_health_degraded_when_any_pool_fails(client_for, writer_ok, reader_ok) -> None:
    async with client_for(writer_ok, reader_ok) as client:
        response = await client.get("/api/v1/health")
    assert response.status_code == 503
    assert response.json() == {"status": "degraded"}


async def test_health_details_reports_pools_and_docker(client_for) -> None:
    async with client_for(True, False) as client:
        response = await client.get("/api/v1/health/details")
    assert response.status_code == 503
    body = response.json()
    assert set(body["docker"]) == {"ok", "latency_ms"}
    assert body["docker"]["ok"] is True
    del body["docker"]
    assert body == {
        "status": "degraded",
        "pools": {
            "app_writer": {"ok": True, "latency_ms": 1.5},
            "mcp_reader": {"ok": False, "latency_ms": 2.0},
        },
    }


async def test_docker_outage_degrades_details_but_not_public_health(client_for) -> None:
    async with client_for(True, True, docker_ok=False) as client:
        details = await client.get("/api/v1/health/details")
        public = await client.get("/api/v1/health")
    assert details.status_code == 503
    assert details.json()["docker"]["ok"] is False
    assert public.status_code == 200


async def test_health_details_ok(client_for) -> None:
    async with client_for(True, True) as client:
        response = await client.get("/api/v1/health/details")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
