"""Job endpoints, the Docker-down trigger and the log prune on the real database (IP-0003 T-0006).

The app runs in-process (the `api` fixture from test_auth_api) with Docker
unreachable, so a trigger must answer 503 without creating a job. The dbt
trigger tests (IP-0004 T-0010) also mark the in-process orchestrator ready and
switch off its queue launch, to check coalescing on the real database. Job rows
for the read endpoints are inserted directly as app_writer and finalized, so
no active job is left behind. The live launch is covered end to end in T-0007.
"""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import create_async_engine

from src.core.orchestrator import Orchestrator
from src.core.scheduler import JobScheduler
from tests.integration.conftest import DB_NAME, SEED_ACCOUNTS, ComposeStack
from tests.integration.test_auth_api import Api, bearer, open_api

pytestmark = pytest.mark.integration


@pytest.fixture
async def api(stack: ComposeStack, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Api]:
    async with open_api(stack, monkeypatch) as opened:
        yield opened


def _insert_job(stack: ComposeStack, *, source: str, lines: int, created: datetime) -> UUID:
    job_id = uuid4()
    result = {"status": "success", "rows_written": 2, "assets": []}
    with stack.connect("app_writer") as conn:
        conn.execute(
            "INSERT INTO audit.job_runs (id, job_type, source_name, status, trigger_type, args,"
            " container_name, exit_code, metadata, created_at, started_at, finished_at)"
            " VALUES (%s, 'ingest', %s, 'SUCCESS', 'schedule', %s::jsonb,"
            " 'heron-test-job-worker-x', 0, %s::jsonb, %s, %s, %s)",
            (
                job_id,
                source,
                json.dumps({"days": 30}),
                json.dumps({"result": result}),
                created,
                created,
                created + timedelta(minutes=1),
            ),
        )
        for seq in range(1, lines + 1):
            conn.execute(
                "INSERT INTO audit.job_logs (job_run_id, seq, stream, line)"
                " VALUES (%s, %s, %s, %s)",
                (job_id, seq, "stderr" if seq % 2 else "stdout", f"line {seq}"),
            )
        conn.commit()
    return job_id


async def test_trigger_answers_503_while_docker_is_down(api: Api, stack: ComposeStack) -> None:
    headers = await api.seed_headers("data_engineer")
    with stack.connect("app_writer") as conn:
        before = conn.execute("SELECT count(*) FROM audit.job_runs").fetchone()[0]
    response = await api.client.post(
        "/api/v1/sources/coingecko/trigger", json={"days": 3}, headers=headers
    )
    assert (response.status_code, response.json()) == (503, {"detail": "job launcher unavailable"})
    with stack.connect("app_writer") as conn:
        assert conn.execute("SELECT count(*) FROM audit.job_runs").fetchone()[0] == before


async def test_job_endpoints_need_data_engineer(api: Api) -> None:
    headers = await api.seed_headers("data_analyst")
    for method, path in [
        ("POST", "/api/v1/sources/coingecko/trigger"),
        ("GET", "/api/v1/jobs"),
        ("GET", f"/api/v1/jobs/{uuid4()}"),
        ("GET", f"/api/v1/jobs/{uuid4()}/logs"),
    ]:
        response = await api.client.request(method, path, headers=headers)
        assert response.status_code == 403, path
    assert (await api.client.get("/api/v1/jobs")).status_code == 401


async def test_jobs_list_detail_and_logs(api: Api, stack: ComposeStack) -> None:
    now = datetime.now(UTC)
    older = _insert_job(stack, source="yahoo_finance", lines=0, created=now - timedelta(hours=1))
    newer = _insert_job(stack, source="coingecko", lines=5, created=now)
    # A PAT works as well as a login JWT for these endpoints.
    pat = await api.create_pat(await api.seed_headers("data_engineer"))
    headers = bearer(pat["token"])

    listed = await api.client.get("/api/v1/jobs?limit=200", headers=headers)
    assert listed.status_code == 200
    ids = [job["id"] for job in listed.json()]
    assert ids.index(str(newer)) < ids.index(str(older))  # newest first

    only = await api.client.get("/api/v1/jobs?source=yahoo_finance&status=SUCCESS", headers=headers)
    assert {job["source_name"] for job in only.json()} == {"yahoo_finance"}
    assert str(older) in {job["id"] for job in only.json()}

    detail = await api.client.get(f"/api/v1/jobs/{newer}", headers=headers)
    body = detail.json()
    assert (body["status"], body["days"], body["exit_code"]) == ("SUCCESS", 30, 0)
    assert body["result"]["rows_written"] == 2
    assert not set(body) & {"args", "metadata", "environment", "env"}

    first = await api.client.get(f"/api/v1/jobs/{newer}/logs?limit=2", headers=headers)
    page = first.json()
    assert [line["seq"] for line in page["lines"]] == [1, 2]
    assert page["next_after_seq"] == 2
    rest = await api.client.get(
        f"/api/v1/jobs/{newer}/logs?after_seq={page['next_after_seq']}", headers=headers
    )
    assert [(line["seq"], line["line"]) for line in rest.json()["lines"]] == [
        (3, "line 3"),
        (4, "line 4"),
        (5, "line 5"),
    ]
    assert (await api.client.get(f"/api/v1/jobs/{uuid4()}", headers=headers)).status_code == 404
    missing_logs = await api.client.get(f"/api/v1/jobs/{uuid4()}/logs", headers=headers)
    assert missing_logs.status_code == 404


async def test_prune_deletes_only_lines_past_retention(api: Api, stack: ComposeStack) -> None:
    job_id = _insert_job(stack, source="coingecko", lines=3, created=datetime.now(UTC))
    with stack.connect("app_writer") as conn:
        conn.execute(
            "UPDATE audit.job_logs SET ts = now() - interval '31 days'"
            " WHERE job_run_id = %s AND seq = 1",
            (job_id,),
        )
        conn.execute(
            "UPDATE audit.job_logs SET ts = now() - interval '29 days'"
            " WHERE job_run_id = %s AND seq = 2",
            (job_id,),
        )
        conn.commit()
    url = URL.create(
        "postgresql+asyncpg",
        username="app_writer",
        password=stack.passwords["app_writer"],
        host=stack.host,
        port=stack.port,
        database=DB_NAME,
    )
    engine = create_async_engine(url, hide_parameters=True, connect_args={"ssl": False})
    try:
        settings = api.client._transport.app.state.settings  # the running app's settings
        scheduler = JobScheduler(settings, None, engine, is_leader=lambda: True)
        assert await scheduler.prune() >= 1
    finally:
        await engine.dispose()
    with stack.connect("app_writer") as conn:
        kept = conn.execute(
            "SELECT seq FROM audit.job_logs WHERE job_run_id = %s ORDER BY seq", (job_id,)
        ).fetchall()
        assert [row[0] for row in kept] == [2, 3]
        assert (
            conn.execute("SELECT count(*) FROM audit.job_runs WHERE id = %s", (job_id,)).fetchone()[
                0
            ]
            == 1
        )  # runs are kept


def _close_dbt_jobs(stack: ComposeStack) -> None:
    with stack.connect("app_writer") as conn:
        conn.execute(
            "UPDATE audit.job_runs SET status = 'FAILED', failure_reason = 'launch_failed',"
            " finished_at = now() WHERE job_type = 'dbt' AND status IN ('PENDING', 'RUNNING')"
        )
        conn.commit()


@pytest.fixture
def ready_launcher(api: Api, stack: ComposeStack, monkeypatch: pytest.MonkeyPatch):
    """The in-process orchestrator answers ready but never launches a container."""
    orchestrator = api.client._transport.app.state.orchestrator  # httpx ASGITransport

    async def ping() -> bool:
        return True

    monkeypatch.setattr(Orchestrator, "available", property(lambda self: True))
    monkeypatch.setattr(orchestrator, "ping", ping)
    monkeypatch.setattr(orchestrator, "_schedule_queue_check", lambda: None)
    _close_dbt_jobs(stack)
    yield orchestrator
    # These jobs reference the seed users, and test_user_seed re-creates them.
    with stack.connect("app_writer") as conn:
        conn.execute(
            "DELETE FROM audit.job_runs WHERE job_type = 'dbt' AND trigger_type = 'manual'"
        )
        conn.commit()


async def test_dbt_trigger_answers_503_while_docker_is_down(api: Api, stack: ComposeStack) -> None:
    headers = await api.seed_headers("data_engineer")
    with stack.connect("app_writer") as conn:
        before = conn.execute("SELECT count(*) FROM audit.job_runs").fetchone()[0]
    response = await api.client.post("/api/v1/dbt/trigger", headers=headers)
    assert (response.status_code, response.json()) == (503, {"detail": "job launcher unavailable"})
    with stack.connect("app_writer") as conn:
        assert conn.execute("SELECT count(*) FROM audit.job_runs").fetchone()[0] == before


async def test_dbt_trigger_roles_tokens_and_coalescing(
    api: Api, stack: ComposeStack, ready_launcher
) -> None:
    analyst = await api.seed_headers("data_analyst")
    assert (await api.client.post("/api/v1/dbt/trigger", headers=analyst)).status_code == 403
    assert (await api.client.post("/api/v1/dbt/trigger")).status_code == 401

    engineer_jwt = await api.seed_headers("data_engineer")
    admin_pat = bearer((await api.create_pat(await api.seed_headers("super_admin")))["token"])
    first = await api.client.post("/api/v1/dbt/trigger", headers=engineer_jwt)
    second = await api.client.post("/api/v1/dbt/trigger", headers=admin_pat)
    assert (first.status_code, second.status_code) == (202, 202)
    job = first.json()
    assert second.json()["id"] == job["id"]  # joined the queued build
    assert (job["job_type"], job["source_name"], job["status"]) == ("dbt", None, "PENDING")
    assert (job["trigger_type"], job["days"]) == ("manual", None)

    with stack.connect("app_writer") as conn:
        args, triggered_by = conn.execute(
            "SELECT args, triggered_by FROM audit.job_runs WHERE id = %s", (job["id"],)
        ).fetchone()
        users = dict(
            conn.execute(
                "SELECT role::text, id FROM auth.users WHERE email = ANY(%s)",
                ([email for _, _, email in SEED_ACCOUNTS.values()],),
            ).fetchall()
        )
    assert str(triggered_by) == str(users["data_engineer"])  # the first requester
    assert args["requested_count"] == 2
    assert args["requested_by"] == [
        {"user_id": str(users["data_engineer"])},
        {"user_id": str(users["super_admin"])},
    ]

    listed = await api.client.get("/api/v1/jobs?job_type=dbt&status=PENDING", headers=engineer_jwt)
    assert [j["id"] for j in listed.json()] == [job["id"]]
    ingest_only = await api.client.get("/api/v1/jobs?job_type=ingest", headers=engineer_jwt)
    assert {j["job_type"] for j in ingest_only.json()} <= {"ingest"}
