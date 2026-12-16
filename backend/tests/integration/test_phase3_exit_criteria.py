"""Phase 3 end to end: ingestion -> automatic dbt build -> marts (IP-0004 T-0011).

Like Phase 2, the module runs the real `backend` container of the disposable
test project with the stub vendor. Every ingestion SUCCESS queues a dbt build;
the backend launches a dbt worker on the data network, which builds every
model as dbt_transformer.

To catch a dbt build while it runs (live inspection, coalescing, restart),
`_hold_mart` connects as dbt_transformer and holds an ACCESS EXCLUSIVE lock on
`mart.fct_daily_ohlcv`: the worker blocks when it rebuilds that table and
stays RUNNING until the lock is released.

Acceptance check -> test:
- chain to populated marts: `test_ingestion_success_runs_a_dbt_build_end_to_end`
- Yahoo isolation: `test_a_failing_yahoo_run_does_not_block_coingecko_marts`
- live dbt worker, coalescing, restart: `test_queue_while_a_build_runs`
- mcp_reader access: `test_mcp_reader_reads_marts_only`
- no secret anywhere (dbt password included): `test_no_secret_anywhere` (last)

Docker inspect output is parsed in memory and never printed (AGENTS.md).
Yahoo mappings changed here are restored; manual jobs are removed at module
end, because test_user_seed re-creates the seed users they reference.
"""

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
import pytest

from src.core.orchestrator import WORKER_ENV_DBT
from tests.integration.conftest import ComposeStack
from tests.integration.test_phase2_exit_criteria import (
    ISSUED,
    SEEN,
    Live,
    _containers,
    _docker,
    _inspect,
)

pytestmark = pytest.mark.integration

MARTS = ("dim_assets", "dim_coingecko_coins", "dim_coingecko_asset_platforms", "fct_daily_ohlcv")
STUB_COINS = ["bitcoin", "ethereum", "usd-coin"]
DBT_TIMEOUT = 420


@pytest.fixture(scope="module")
def live(stack: ComposeStack) -> Iterator[Live]:
    stack.compose("rm", "--stop", "--force", "backend", check=False, timeout=120)
    try:
        stack.compose("--profile", "stub", "up", "--detach", "stub-vendor", timeout=120)
        stack.compose("up", "--detach", "--wait", "--wait-timeout", "120", "backend", timeout=300)
        opened = Live(stack=stack)
        opened.refresh()
        control = stack.compose("--profile", "stub", "port", "stub-vendor", "8081")
        opened.stub_url = f"http://{control.stdout.strip()}"
        yield opened
    finally:
        stack.wait_jobs_idle()
        with stack.connect("app_writer") as conn:
            conn.execute("DELETE FROM audit.job_runs WHERE trigger_type = 'manual'")
            conn.commit()
        stack.compose("rm", "--stop", "--force", "backend", check=False, timeout=120)
        stack.compose(
            "--profile", "stub", "rm", "--stop", "--force", "stub-vendor", check=False, timeout=120
        )
        leftovers = _docker(
            "ps", "-a", "--filter", f"label=heron.compose_project={stack.project}", "-q"
        ).split()
        for container in leftovers:  # never leave a worker behind
            _docker("rm", "--force", container)
        assert leftovers == []


def _dbt_job_for(stack: ComposeStack, ingest_id: str, timeout: float = 30) -> str:
    """The dbt job that lists this ingestion job among its requesters."""
    deadline = time.monotonic() + timeout
    while True:
        with stack.connect("app_writer") as conn:
            row = conn.execute(
                "SELECT id FROM audit.job_runs WHERE job_type = 'dbt'"
                " AND args -> 'requested_by' @> %s::jsonb",
                (json.dumps([{"job_id": ingest_id}]),),
            ).fetchone()
        if row is not None:
            return str(row[0])
        assert time.monotonic() < deadline, "no dbt job was queued"
        time.sleep(1)


def _job_row(stack: ComposeStack, job_id: str) -> tuple:
    with stack.connect("app_writer") as conn:
        return conn.execute(
            "SELECT status, trigger_type, args FROM audit.job_runs WHERE id = %s", (job_id,)
        ).fetchone()


def _mart(stack: ComposeStack, sql: str) -> list[tuple]:
    with stack.connect("mcp_reader") as conn:
        return conn.execute(sql).fetchall()


@contextmanager
def _hold_mart(stack: ComposeStack) -> Iterator[None]:
    """Block every dbt build at its rebuild of mart.fct_daily_ohlcv."""
    conn = stack.connect("dbt_transformer")
    try:
        conn.execute("LOCK TABLE mart.fct_daily_ohlcv IN ACCESS EXCLUSIVE MODE")
        yield
    finally:
        conn.rollback()
        conn.close()


@contextmanager
def _failing_yahoo(stack: ComposeStack) -> Iterator[None]:
    """Point every active yahoo_finance mapping at its own impossible ticker."""
    with stack.connect("app_writer") as conn:
        saved = conn.execute(
            "SELECT id, external_id FROM config.asset_source_mappings"
            " WHERE source_name = 'yahoo_finance' AND is_active ORDER BY id"
        ).fetchall()
        for n, (mapping_id, _) in enumerate(saved, start=1):
            conn.execute(
                "UPDATE config.asset_source_mappings SET external_id = %s WHERE id = %s",
                (f"HERON-NO-SUCH-TICKER-{n}", mapping_id),
            )
        conn.commit()
    try:
        yield
    finally:
        with stack.connect("app_writer") as conn:
            for mapping_id, external_id in saved:
                conn.execute(
                    "UPDATE config.asset_source_mappings SET external_id = %s WHERE id = %s",
                    (external_id, mapping_id),
                )
            conn.commit()


def _running_dbt_container(live: Live, job_id: str, timeout: float = 120) -> str:
    deadline = time.monotonic() + timeout
    while True:
        job = live.job(job_id)
        found = _containers(job_id)
        if job["status"] == "RUNNING" and found:
            return found[0]
        assert job["status"] in {"PENDING", "RUNNING"}, job["status"]
        assert time.monotonic() < deadline, "the dbt worker did not start"
        time.sleep(1)


def test_ingestion_success_runs_a_dbt_build_end_to_end(live: Live, stack: ComposeStack) -> None:
    stack.wait_jobs_idle()
    ingest = live.trigger("coingecko")
    assert ingest.status_code == 202
    ingest_id = ingest.json()["id"]
    assert live.wait(ingest_id)["status"] == "SUCCESS"

    dbt_id = _dbt_job_for(stack, ingest_id)
    _, trigger_type, args = _job_row(stack, dbt_id)
    assert trigger_type == "dag"
    assert {"job_id": ingest_id} in args["requested_by"]
    job = live.wait(dbt_id, timeout=DBT_TIMEOUT)
    assert (job["job_type"], job["source_name"]) == ("dbt", None)
    assert (job["status"], job["failure_reason"], job["exit_code"]) == ("SUCCESS", None, 0)
    build = job["result"]["build"]
    assert build["failed"] == [] and build["failed_total"] == 0
    assert build["counts"].get("success", 0) >= 7  # 3 staging + 1 intermediate + 4 marts
    assert build["counts"].get("pass", 0) > 0  # data tests ran and passed
    assert _containers(dbt_id) == []  # removed

    coins = _mart(stack, "SELECT coin_id, snapshot_batch_id FROM mart.dim_coingecko_coins")
    assert sorted(coin for coin, _ in coins) == STUB_COINS
    assert {str(batch) for _, batch in coins} == {ingest_id}
    platforms = _mart(stack, "SELECT platform_id FROM mart.dim_coingecko_asset_platforms")
    assert sorted(row[0] for row in platforms) == ["ethereum", "solana"]
    assets = _mart(stack, "SELECT symbol, coingecko_id FROM mart.dim_assets WHERE symbol = 'BTC'")
    assert assets == [("BTC", "bitcoin")]
    logs = live.request("GET", f"/api/v1/jobs/{dbt_id}/logs").json()["lines"]
    stdout = [line["line"] for line in logs if line["stream"] == "stdout"]
    assert json.loads(stdout[-1])["heron_result"] == 1  # stderr may interleave after it


def test_a_failing_yahoo_run_does_not_block_coingecko_marts(
    live: Live, stack: ComposeStack
) -> None:
    stack.wait_jobs_idle()
    with _failing_yahoo(stack):
        yahoo = live.trigger("yahoo_finance", days=2)
        assert yahoo.status_code == 202
        coingecko = live.trigger("coingecko")
        assert coingecko.status_code == 202
        yahoo_job = live.wait(yahoo.json()["id"], timeout=DBT_TIMEOUT)
        coingecko_id = coingecko.json()["id"]
        assert live.wait(coingecko_id)["status"] == "SUCCESS"
    assert (yahoo_job["status"], yahoo_job["failure_reason"]) == ("FAILED", "worker_failed")
    with stack.connect("app_writer") as conn:
        queued_by_yahoo = conn.execute(
            "SELECT count(*) FROM audit.job_runs WHERE job_type = 'dbt'"
            " AND args -> 'requested_by' @> %s::jsonb",
            (json.dumps([{"job_id": yahoo.json()["id"]}]),),
        ).fetchone()[0]
    assert queued_by_yahoo == 0  # a failed ingestion queues nothing
    dbt = live.wait(_dbt_job_for(stack, coingecko_id), timeout=DBT_TIMEOUT)
    assert dbt["status"] == "SUCCESS"
    coins = _mart(stack, "SELECT snapshot_batch_id FROM mart.dim_coingecko_coins")
    assert {str(row[0]) for row in coins} == {coingecko_id}


def test_queue_while_a_build_runs(live: Live, stack: ComposeStack) -> None:
    """Live dbt worker, coalescing behind a running build, and restarts.

    `_hold_mart` needs `mart.fct_daily_ohlcv` to exist, so this test relies on
    an earlier build in the run (the first test of this module)."""
    stack.wait_jobs_idle()
    with _hold_mart(stack):
        first = live.request("POST", "/api/v1/dbt/trigger")
        assert first.status_code == 202
        first_id = first.json()["id"]
        container = _running_dbt_container(live, first_id)
        _check_live_dbt_worker(stack, container, first_id)

        # An ingestion that ends while the build runs queues a new build...
        ingest_id = live.trigger("coingecko").json()["id"]
        assert live.wait(ingest_id)["status"] == "SUCCESS"
        second_id = _dbt_job_for(stack, ingest_id)
        assert second_id != first_id
        # ...and a manual trigger joins it instead of queuing a third.
        joined = live.request("POST", "/api/v1/dbt/trigger", role="super_admin")
        assert (joined.status_code, joined.json()["id"]) == (202, second_id)
        status, _, args = _job_row(stack, second_id)
        assert status == "PENDING"
        assert args["requested_count"] == 2
        assert args["requested_by"][0] == {"job_id": ingest_id}

        # Restarts re-attach the running build and leave the queued one alone.
        for _ in range(2):
            live.restart_backend()
            time.sleep(5)  # let the startup reconciliation pass run
            assert live.job(first_id)["status"] == "RUNNING"
            assert live.job(second_id)["status"] == "PENDING"
    first_job = live.wait(first_id, timeout=DBT_TIMEOUT)
    assert first_job["status"] == "SUCCESS"
    second_job = live.wait(second_id, timeout=DBT_TIMEOUT)
    assert second_job["status"] == "SUCCESS"
    assert second_job["started_at"] >= first_job["finished_at"]  # one build at a time


def _check_live_dbt_worker(stack: ComposeStack, container: str, job_id: str) -> None:
    info = _inspect(container)
    host, config = info["HostConfig"], info["Config"]
    assert info["State"]["Running"] is True
    assert set(info["NetworkSettings"]["Networks"]) == {stack.network("data")}  # no egress
    assert host["CapDrop"] == ["ALL"] and not host.get("CapAdd")
    assert host["SecurityOpt"] == ["no-new-privileges"]
    assert host["Privileged"] is False and host["ReadonlyRootfs"] is True
    assert not host.get("Binds") and [m["Type"] for m in info.get("Mounts", [])] == []
    assert config["User"] == "10001:10001"
    assert config["Cmd"] == ["python", "-m", "src.worker", "dbt"]
    assert config["Labels"]["heron.job_type"] == "dbt"
    assert config["Labels"]["heron.job_run_id"] == job_id
    image_env = set(json.loads(_docker("image", "inspect", config["Image"]))[0]["Config"]["Env"])
    added = [item for item in config["Env"] if item not in image_env]
    env = dict(item.split("=", 1) for item in added)
    assert set(env) <= WORKER_ENV_DBT
    others = set(stack.secret_values) - {stack.passwords["dbt_transformer"]}
    assert not set(env.values()) & others  # no ingestion password, no vendor key
    del env, info, config, host


@pytest.mark.parametrize("mart", MARTS)
def test_mcp_reader_reads_marts_only(live: Live, stack: ComposeStack, mart: str) -> None:
    _mart(stack, f"SELECT * FROM mart.{mart} LIMIT 1")  # noqa: S608
    relation = {
        "dim_assets": "raw.coingecko_coins",
        "dim_coingecko_coins": "staging.stg_coingecko__coins",
        "dim_coingecko_asset_platforms": "staging.stg_yahoo_finance__ohlcv",
        "fct_daily_ohlcv": "intermediate.int__asset_daily_ohlcv",
    }[mart]
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _mart(stack, f"SELECT 1 FROM {relation} LIMIT 1")  # noqa: S608


def test_no_secret_anywhere(live: Live, stack: ComposeStack) -> None:
    """Every fake secret, the dbt password included, is absent everywhere."""
    with stack.connect("app_writer") as conn:
        job_logs = "\n".join(row[0] for row in conn.execute("SELECT line FROM audit.job_logs"))
        metadata = "\n".join(
            json.dumps(row[0]) for row in conn.execute("SELECT metadata FROM audit.job_runs")
        )
        dbt_lines = conn.execute(
            "SELECT count(*) FROM audit.job_logs l JOIN audit.job_runs j ON j.id = l.job_run_id"
            " WHERE j.job_type = 'dbt'"
        ).fetchone()[0]
    assert dbt_lines > 0  # dbt output was captured and searched
    backend_logs = live.stack.compose("logs", "--no-color", "backend")
    places = {
        "audit.job_logs": job_logs,
        "audit.job_runs.metadata": metadata,
        "api responses": "\n".join(SEEN),
        "backend logs": backend_logs.stdout + backend_logs.stderr,
    }
    assert stack.passwords["dbt_transformer"] in stack.secret_values
    leaks = [
        (place, index)
        for place, text in places.items()
        for index, secret in enumerate([*stack.secret_values, *ISSUED])
        if secret in text
    ]
    assert leaks == []  # (place, secret index): never the value
