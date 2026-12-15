"""Trigger and job endpoints: status mapping and request validation (IP-0003 T-0006).

The live endpoints are covered in tests/integration/test_jobs_api.py.
"""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute

from src.api.v1 import jobs
from src.api.v1.common import get_app_writer, require_data_engineer
from src.core.auth import AuthMethod, CurrentUser, Role
from src.core.orchestrator import (
    Enqueued,
    JobAlreadyActive,
    NoActiveMappings,
    OrchestratorUnavailable,
)

ENGINEER = CurrentUser(
    id=uuid4(),
    email="engineer@example.test",
    display_name=None,
    role=Role.DATA_ENGINEER,
    auth_method=AuthMethod.PAT,
    token_id=uuid4(),
)


class FakeOrchestrator:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[tuple] = []

    async def submit(self, source, trigger_type, triggered_by, days=None) -> UUID:
        self.calls.append((source, trigger_type, triggered_by, days))
        if self.error is not None:
            raise self.error
        return UUID(int=7)

    async def enqueue_dbt(self, triggered_by) -> Enqueued:
        self.calls.append(("dbt", triggered_by))
        if self.error is not None:
            raise self.error
        return Enqueued(UUID(int=9), coalesced=len(self.calls) > 1)


@pytest.fixture
def client(monkeypatch):
    app = FastAPI()
    app.include_router(jobs.router)
    app.dependency_overrides[require_data_engineer] = lambda: ENGINEER
    app.dependency_overrides[get_app_writer] = lambda: object()
    app.state.orchestrator = FakeOrchestrator()

    async def fake_load(engine, job_id):
        return jobs.JobResponse(
            id=job_id,
            job_type="ingest",
            source_name="coingecko",
            status="RUNNING",
            trigger_type="manual",
            triggered_by=ENGINEER.id,
            days=7,
            container_name="heron-job-worker-x",
            exit_code=None,
            failure_reason=None,
            result=None,
            created_at=datetime.now(UTC),
            started_at=datetime.now(UTC),
            finished_at=None,
        )

    monkeypatch.setattr(jobs, "load_job", fake_load)
    transport = httpx.ASGITransport(app=app)
    return app, httpx.AsyncClient(transport=transport, base_url="http://test")


async def test_trigger_accepts_and_passes_the_caller_and_days(client) -> None:
    app, http = client
    async with http:
        response = await http.post("/api/v1/sources/coingecko/trigger", json={"days": 7})
    assert response.status_code == 202
    assert response.json()["id"] == str(UUID(int=7))
    assert app.state.orchestrator.calls == [("coingecko", "manual", ENGINEER.id, 7)]


async def test_trigger_without_a_body_uses_the_default_window(client) -> None:
    app, http = client
    async with http:
        response = await http.post("/api/v1/sources/yahoo_finance/trigger")
    assert response.status_code == 202
    assert app.state.orchestrator.calls[0][3] is None


@pytest.mark.parametrize(
    ("error", "code", "detail"),
    [
        (OrchestratorUnavailable(), 503, "job launcher unavailable"),
        (NoActiveMappings(), 409, "no active mappings"),
        (JobAlreadyActive(), 409, "a job for this source is already active"),
    ],
)
async def test_trigger_refusals(client, error, code, detail) -> None:
    app, http = client
    app.state.orchestrator = FakeOrchestrator(error)
    async with http:
        response = await http.post("/api/v1/sources/coingecko/trigger")
    assert (response.status_code, response.json()["detail"]) == (code, detail)


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/api/v1/sources/binance/trigger", None),
        ("POST", "/api/v1/sources/coingecko/trigger", {"days": 0}),
        ("POST", "/api/v1/sources/coingecko/trigger", {"days": 366}),
        ("POST", "/api/v1/sources/coingecko/trigger", {"days": "x"}),
        ("POST", "/api/v1/sources/coingecko/trigger", {"days": 5, "image": "evil"}),
        ("GET", "/api/v1/jobs?limit=0", None),
        ("GET", "/api/v1/jobs?limit=201", None),
        ("GET", "/api/v1/jobs?status=DONE", None),
        ("GET", "/api/v1/jobs?source=binance", None),
        ("GET", "/api/v1/jobs?job_type=report", None),
        ("GET", "/api/v1/jobs/not-a-uuid", None),
        ("GET", f"/api/v1/jobs/{uuid4()}/logs?after_seq=-1", None),
        ("GET", f"/api/v1/jobs/{uuid4()}/logs?limit=0", None),
        ("GET", f"/api/v1/jobs/{uuid4()}/logs?limit=5001", None),
    ],
)
async def test_request_validation(client, method, path, body) -> None:
    app, http = client
    async with http:
        response = await http.request(method, path, json=body)
    assert response.status_code == 422
    assert app.state.orchestrator.calls == []


def test_every_job_route_requires_data_engineer() -> None:
    routes = [route for route in jobs.router.routes if isinstance(route, APIRoute)]
    assert {route.path for route in routes} == {
        "/api/v1/sources/{source}/trigger",
        "/api/v1/dbt/trigger",
        "/api/v1/jobs",
        "/api/v1/jobs/{job_id}",
        "/api/v1/jobs/{job_id}/logs",
    }
    for route in routes:
        assert require_data_engineer in [dep.call for dep in route.dependant.dependencies]


def test_job_response_has_no_container_internals() -> None:
    fields = set(jobs.JobResponse.model_fields)
    assert not fields & {"environment", "env", "args", "metadata", "labels", "image"}


async def test_dbt_trigger_queues_a_build_for_the_caller(client) -> None:
    app, http = client
    async with http:
        first = await http.post("/api/v1/dbt/trigger")
        second = await http.post("/api/v1/dbt/trigger")
    assert (first.status_code, second.status_code) == (202, 202)
    assert first.json()["id"] == second.json()["id"] == str(UUID(int=9))  # coalesced
    assert app.state.orchestrator.calls == [("dbt", ENGINEER.id), ("dbt", ENGINEER.id)]


async def test_dbt_trigger_answers_503_while_the_launcher_is_down(client) -> None:
    app, http = client
    app.state.orchestrator = FakeOrchestrator(OrchestratorUnavailable())
    async with http:
        response = await http.post("/api/v1/dbt/trigger")
    assert (response.status_code, response.json()["detail"]) == (503, "job launcher unavailable")


async def test_dbt_trigger_takes_no_parameters(client) -> None:
    app, http = client
    async with http:
        response = await http.post("/api/v1/dbt/trigger", json={"select": "fct_daily_ohlcv"})
    # The body is ignored: every build is a full dbt build (D-e).
    assert response.status_code == 202
    assert app.state.orchestrator.calls == [("dbt", ENGINEER.id)]
