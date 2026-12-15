"""JobStore SQL and the coordinator lock against the real test database (IP-0003 T-0005).

Runs as app_writer, the backend's own role, so the audit grants are the real
ones. Every job created here is finalized before the test ends, so no active
job is left to block another test.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from src.core.coordinator import Coordinator
from src.core.orchestrator import JobAlreadyActive, JobStore, NoActiveMappings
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
