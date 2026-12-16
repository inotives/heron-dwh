"""JobStore SQL and the coordinator lock against the real test database (IP-0003 T-0005).

Runs as app_writer, the backend's own role, so the audit grants are the real
ones. Every job created here is finalized before the test ends, so no active
job is left to block another test. An ingestion SUCCESS queues a dbt build
(IP-0004); `_no_active_dbt` closes every active dbt job before and after
each test, so no backend of a later module launches one.

dbt queue (IP-0004 T-0009): concurrent enqueues coalesce into one PENDING job
listing every requester; an ingestion SUCCESS and its enqueue commit together;
a claim moves PENDING to RUNNING only while no dbt job runs; a queued job is
reported as queued (reconciliation leaves it alone).
"""

import asyncio
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

import src.core.orchestrator as orchestrator
from src.core.coordinator import Coordinator
from src.core.orchestrator import (
    MAX_DBT_REQUESTERS,
    JobAlreadyActive,
    JobStore,
    NoActiveMappings,
)
from src.sources import SourceName
from tests.integration.conftest import DB_NAME, ComposeStack

pytestmark = pytest.mark.integration


@pytest.fixture
async def engine(stack: ComposeStack) -> AsyncIterator[AsyncEngine]:
    url = URL.create(
        "postgresql+asyncpg",
        username="app_writer",
        password=stack.passwords["app_writer"],
        host=stack.host,
        port=stack.port,
        database=DB_NAME,
    )
    created = create_async_engine(url, hide_parameters=True, connect_args={"ssl": False})
    try:
        yield created
    finally:
        await created.dispose()


def _close_dbt_jobs(stack: ComposeStack) -> None:
    with stack.connect("app_writer") as conn:
        conn.execute(
            "UPDATE audit.job_runs SET status = 'FAILED', failure_reason = 'launch_failed',"
            " finished_at = now() WHERE job_type = 'dbt' AND status IN ('PENDING', 'RUNNING')"
        )
        conn.commit()


@pytest.fixture(autouse=True)
def _no_active_dbt(stack: ComposeStack) -> Iterator[None]:
    _close_dbt_jobs(stack)
    yield
    _close_dbt_jobs(stack)


def _dbt_jobs(stack: ComposeStack) -> list[tuple]:
    with stack.connect("app_writer") as conn:
        return conn.execute(
            "SELECT id, status, trigger_type, triggered_by, args FROM audit.job_runs"
            " WHERE job_type = 'dbt' AND status IN ('PENDING', 'RUNNING') ORDER BY created_at"
        ).fetchall()


@pytest.fixture(scope="module")
def requester(stack: ComposeStack) -> Iterator:
    """A user who triggers dbt builds; removed with its dbt jobs at module end."""
    with stack.connect("app_writer") as conn:
        user_id = conn.execute(
            "INSERT INTO auth.users (email, role) VALUES (%s, 'data_engineer') RETURNING id",
            (f"it-dbt-{uuid4().hex[:8]}@example.com",),
        ).fetchone()[0]
        conn.commit()
    yield user_id
    with stack.connect("app_writer") as conn:
        conn.execute("DELETE FROM audit.job_runs WHERE triggered_by = %s", (user_id,))
        conn.execute("DELETE FROM auth.users WHERE id = %s", (user_id,))
        conn.commit()


def _job(stack: ComposeStack, job_id) -> tuple:
    with stack.connect("app_writer") as conn:
        return conn.execute(
            "SELECT status, failure_reason, exit_code, metadata, args, container_name, "
            "started_at IS NOT NULL, finished_at IS NOT NULL "
            "FROM audit.job_runs WHERE id = %s",
            (job_id,),
        ).fetchone()


async def test_job_lifecycle_through_the_store(stack, engine) -> None:
    store = JobStore(engine)
    job_id = await store.create(SourceName.COINGECKO, "manual", None, 7)
    try:
        assert _job(stack, job_id)[0] == "PENDING"
        assert _job(stack, job_id)[4] == {"days": 7}
        with pytest.raises(JobAlreadyActive):
            await store.create(SourceName.COINGECKO, "schedule", None, 30)

        await store.mark_running(job_id, datetime.now(UTC), "heron-test-job-worker-x")
        lines = [
            {"seq": 1, "stream": "stderr", "line": "one"},
            {"seq": 2, "stream": "stdout", "line": "two"},
        ]
        await store.append_logs(job_id, lines)
        await store.append_logs(job_id, lines[1:])  # a re-attach replays: no error
        [active] = [job for job in await store.active() if job.id == job_id]
        assert (active.status, active.max_seq) == ("RUNNING", 2)

        await store.finalize(job_id, "SUCCESS", None, 0, {"result": {"rows_written": 2}})
        await store.finalize(job_id, "FAILED", "timeout", 137, {})  # already final: no change
        status, reason, exit_code, metadata, _, name, started, finished = _job(stack, job_id)
        assert (status, reason, exit_code) == ("SUCCESS", None, 0)
        assert metadata == {"result": {"rows_written": 2}}
        assert name == "heron-test-job-worker-x"
        assert started and finished
        assert job_id not in {job.id for job in await store.active()}
    finally:
        await store.finalize(job_id, "FAILED", "worker_failed", None, {})


async def test_a_job_failed_before_start_needs_no_started_at(stack, engine) -> None:
    store = JobStore(engine)
    job_id = await store.create(SourceName.YAHOO_FINANCE, "schedule", None, 30)
    await store.finalize(job_id, "FAILED", "launch_failed", None, {})
    status, reason, *_, started, finished = _job(stack, job_id)
    assert (status, reason, started, finished) == ("FAILED", "launch_failed", False, True)


async def test_no_active_mappings_creates_no_job(stack, engine) -> None:
    with stack.connect("app_writer") as conn:
        active = [
            row[0]
            for row in conn.execute(
                "UPDATE config.asset_source_mappings SET is_active = false "
                "WHERE source_name = 'yahoo_finance' AND is_active RETURNING id"
            ).fetchall()
        ]
        conn.commit()
    try:
        with pytest.raises(NoActiveMappings):
            await JobStore(engine).create(SourceName.YAHOO_FINANCE, "manual", None, 30)
        with stack.connect("app_writer") as conn:
            pending = conn.execute(
                "SELECT count(*) FROM audit.job_runs "
                "WHERE source_name = 'yahoo_finance' AND status IN ('PENDING', 'RUNNING')"
            ).fetchone()[0]
        assert pending == 0
    finally:
        with stack.connect("app_writer") as conn:
            conn.execute(
                "UPDATE config.asset_source_mappings SET is_active = true WHERE id = ANY(%s)",
                (active,),
            )
            conn.commit()


async def test_catalogue_source_needs_no_mapping(stack, engine) -> None:
    with stack.connect("app_writer") as conn:
        active = [
            row[0]
            for row in conn.execute(
                "UPDATE config.asset_source_mappings SET is_active = false "
                "WHERE source_name = 'coingecko' AND is_active RETURNING id"
            ).fetchall()
        ]
        conn.commit()
    store = JobStore(engine)
    try:
        job_id = await store.create(SourceName.COINGECKO, "manual", None, 30)
        await store.finalize(job_id, "FAILED", "launch_failed", None, {})
    finally:
        with stack.connect("app_writer") as conn:
            conn.execute(
                "UPDATE config.asset_source_mappings SET is_active = true WHERE id = ANY(%s)",
                (active,),
            )
            conn.commit()


async def test_only_one_backend_holds_the_coordinator_lock(engine) -> None:
    first = Coordinator(engine)
    second = Coordinator(engine)
    try:
        assert await first.check()
        assert await first.check()  # still held on the same connection
        assert not await second.check()
        await first.stop()
        assert await second.check()
    finally:
        await first.stop()
        await second.stop()


async def test_concurrent_enqueues_coalesce_into_one_build(stack, engine, requester) -> None:
    store = JobStore(engine)
    user = requester
    ingest_ids = []
    for source in SourceName:  # one active ingestion per source at most
        ingest_ids.append(await store.create(source, "manual", None, 1))
    results = await asyncio.gather(
        *(store.finalize(job_id, "SUCCESS", None, 0, {}) for job_id in ingest_ids),
        *(store.enqueue_dbt("manual", user) for _ in range(6)),
    )
    [(job_id, status, trigger, _, args)] = _dbt_jobs(stack)
    assert status == "PENDING"
    assert args["requested_count"] == 8
    assert len(args["requested_by"]) == 8
    assert {r["job_id"] for r in args["requested_by"] if "job_id" in r} == {
        str(i) for i in ingest_ids
    }
    assert sum(1 for r in args["requested_by"] if r.get("user_id") == str(user)) == 6
    enqueued = [r for r in results if r is not None]
    assert {e.job_id for e in enqueued} == {job_id}
    assert sum(not e.coalesced for e in enqueued) <= 1
    assert trigger in {"manual", "dag"}  # whoever came first


async def test_success_and_enqueue_commit_together(stack, engine, monkeypatch) -> None:
    store = JobStore(engine)
    job_id = await store.create(SourceName.YAHOO_FINANCE, "manual", None, 1)

    async def broken(*args, **kwargs):
        raise RuntimeError("enqueue failed")

    monkeypatch.setattr(orchestrator, "_enqueue_dbt", broken)
    with pytest.raises(RuntimeError):
        await store.finalize(job_id, "SUCCESS", None, 0, {})
    assert _job(stack, job_id)[0] == "PENDING"  # the SUCCESS rolled back with it
    monkeypatch.undo()
    await store.finalize(job_id, "SUCCESS", None, 0, {})
    assert _job(stack, job_id)[0] == "SUCCESS"
    [(_, status, trigger, triggered_by, args)] = _dbt_jobs(stack)
    assert (status, trigger, triggered_by) == ("PENDING", "dag", None)
    assert args == {"requested_by": [{"job_id": str(job_id)}], "requested_count": 1}


async def test_only_an_ingestion_success_enqueues(stack, engine, requester) -> None:
    store = JobStore(engine)
    job_id = await store.create(SourceName.YAHOO_FINANCE, "manual", None, 1)
    await store.finalize(job_id, "FAILED", "worker_failed", 1, {})
    assert _dbt_jobs(stack) == []
    first = await store.enqueue_dbt("manual", requester)
    claimed = await store.claim_dbt()
    assert claimed == first.job_id
    await store.finalize(claimed, "SUCCESS", None, 0, {})  # a dbt success queues nothing
    assert _dbt_jobs(stack) == []


async def test_claim_moves_pending_to_running_only_when_none_runs(stack, engine, requester) -> None:
    store = JobStore(engine)
    user = requester
    assert await store.claim_dbt() is None  # empty queue
    first = await store.enqueue_dbt("manual", user)
    assert await store.claim_dbt() == first.job_id
    status, *_, started, _ = _job(stack, first.job_id)
    assert (status, started) == ("RUNNING", True)
    # A request after the claim does not join the running build.
    second = await store.enqueue_dbt("manual", user)
    assert (second.job_id != first.job_id, second.coalesced) == (True, False)
    assert await store.claim_dbt() is None  # one RUNNING at a time
    assert _job(stack, second.job_id)[0] == "PENDING"
    await store.finalize(first.job_id, "SUCCESS", None, 0, {})
    assert await store.claim_dbt() == second.job_id


async def test_concurrent_claims_launch_one_build(stack, engine, requester) -> None:
    store = JobStore(engine)
    queued = await store.enqueue_dbt("manual", requester)
    claims = await asyncio.gather(*(store.claim_dbt() for _ in range(5)))
    assert [c for c in claims if c is not None] == [queued.job_id]


async def test_requesters_are_capped_but_counted(stack, engine, requester) -> None:
    store = JobStore(engine)
    user = requester
    for _ in range(MAX_DBT_REQUESTERS + 5):
        await store.enqueue_dbt("manual", user)
    [(_, _, _, _, args)] = _dbt_jobs(stack)
    assert len(args["requested_by"]) == MAX_DBT_REQUESTERS
    assert args["requested_count"] == MAX_DBT_REQUESTERS + 5


async def test_active_reports_a_queued_build_as_queued(stack, engine, requester) -> None:
    store = JobStore(engine)
    queued = await store.enqueue_dbt("manual", requester)
    [job] = [j for j in await store.active() if j.id == queued.job_id]
    assert (job.job_type, job.queued_dbt) == ("dbt", True)
    await store.claim_dbt()
    [job] = [j for j in await store.active() if j.id == queued.job_id]
    assert (job.status, job.queued_dbt) == ("RUNNING", False)  # lost if no container
    await store.mark_running(queued.job_id, datetime.now(UTC), f"heron-test-job-worker-{uuid4()}")
    assert _job(stack, queued.job_id)[5].startswith("heron-test-job-worker-")
