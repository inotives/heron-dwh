"""Phase 2 end to end: trigger -> worker container -> raw rows (IP-0003 T-0007).

The module starts the stub vendor and the real `backend` container of the
disposable test project. A trigger makes the backend launch a worker through
docker-proxy; the worker calls the stub vendor over egress and writes to raw
as ingest_writer. The tests read results through the API, the database (as
ingest_writer and app_writer) and the Docker CLI.

Since IP-0004 (D-o) a coingecko run fetches the two catalogue endpoints, not
per-asset market charts, so tests pick the stub's answer through its control
port (`_stub_mode`) instead of special coin ids. The skipped-mapping check
moved to `test_worker_db.py`.

Acceptance check -> test:
- trigger to cleanup: `test_trigger_runs_a_worker_end_to_end`
- failing vendor: `test_failing_vendor_fails_the_job_and_writes_nothing`
- 409 for an active job, live worker inspection: `test_live_worker_is_hardened_and_overlap_gets_409`
- 409 without mappings: `test_no_active_mappings_gets_409_without_a_container`
- 403: `test_analyst_gets_403_on_trigger_and_jobs`
- restart reconciliation: `test_restart_*`
- no secret in job logs, API responses or backend logs: `test_no_secret_anywhere` (last)

Docker inspect output is parsed in memory and never printed (AGENTS.md).
The module's manual job runs are removed at module end; raw rows stay
(append-only) and the session teardown drops the volume.
"""

import json
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from uuid import uuid4

import httpx
import pytest

from src.core.orchestrator import WORKER_ENV_BASE, WORKER_ENV_COINGECKO
from tests.integration.conftest import SEED_ACCOUNTS, ComposeStack

pytestmark = pytest.mark.integration

FINAL = {"SUCCESS", "FAILED"}
SEEN: list[str] = []  # every API response body, for the secret search
ISSUED: list[str] = []  # every login JWT issued here, also searched for


@dataclass
class Live:
    stack: ComposeStack
    base_url: str = ""
    stub_url: str = ""
    tokens: dict[str, str] = field(default_factory=dict)

    def __repr__(self) -> str:  # never show tokens
        return f"Live(base_url={self.base_url!r})"

    def refresh(self) -> None:
        published = self.stack.compose("port", "backend", "8000").stdout.strip()
        self.base_url = f"http://{published}"
        self.tokens.clear()

    def request(self, method: str, path: str, role: str = "data_engineer", **kwargs):
        headers = {"Authorization": f"Bearer {self.token(role)}"} if role else {}
        with httpx.Client(base_url=self.base_url, timeout=30) as client:
            response = client.request(method, path, headers=headers, **kwargs)
        SEEN.append(response.text)
        return response

    def token(self, role: str) -> str:
        if role not in self.tokens:
            _, _, email = SEED_ACCOUNTS[role]
            with httpx.Client(base_url=self.base_url, timeout=30) as client:
                response = client.post(
                    "/api/v1/auth/login",
                    json={"email": email, "password": self.stack.seed_passwords[role]},
                )
            assert response.status_code == 200
            self.tokens[role] = response.json()["access_token"]
            ISSUED.append(self.tokens[role])
        return self.tokens[role]

    def trigger(self, source: str = "coingecko", **body) -> httpx.Response:
        return self.request("POST", f"/api/v1/sources/{source}/trigger", json=body or None)

    def job(self, job_id: str) -> dict:
        response = self.request("GET", f"/api/v1/jobs/{job_id}")
        assert response.status_code == 200
        return response.json()

    def wait(self, job_id: str, statuses: set[str] = FINAL, timeout: float = 240) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            job = self.job(job_id)
            if job["status"] in statuses:
                return job
            if time.monotonic() > deadline:
                raise AssertionError(f"job stayed {job['status']}")
            time.sleep(1)

    def restart_backend(self, between=None) -> None:
        self.stack.compose("stop", "--timeout", "20", "backend", timeout=120)
        if between is not None:
            between()
        self.stack.compose(
            "up", "--detach", "--wait", "--wait-timeout", "120", "backend", timeout=300
        )
        self.refresh()


def _docker(*args: str) -> str:
    result = subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["docker", *args],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return result.stdout


def _containers(job_id: str) -> list[str]:
    return _docker(
        "ps", "-a", "--filter", f"label=heron.job_run_id={job_id}", "--format", "{{.ID}}"
    ).split()


def _inspect(container_id: str) -> dict:
    return json.loads(_docker("inspect", container_id))[0]


CATALOGUE_TABLES = ("coingecko_coins", "coingecko_asset_platforms")


def _raw_rows(stack: ComposeStack, batch_id: str) -> dict[str, list]:
    """The run's catalogue payloads per raw table (empty list: no row)."""
    with stack.connect("ingest_writer") as conn:
        return {
            table: [
                row[0]
                for row in conn.execute(
                    f"SELECT payload FROM raw.{table} WHERE batch_id = %s",  # noqa: S608
                    (batch_id,),
                )
            ]
            for table in CATALOGUE_TABLES
        }


NO_ROWS = {table: [] for table in CATALOGUE_TABLES}


@contextmanager
def _stub_mode(live: Live, mode: str, seconds: float = 0) -> Iterator[None]:
    """Make the stub vendor answer every request in `mode`, then reset it to ok."""

    def post(body: dict) -> None:
        response = httpx.post(f"{live.stub_url}/mode", json=body, timeout=10)
        assert response.status_code == 200

    post({"mode": mode, "seconds": seconds})
    try:
        yield
    finally:
        post({"mode": "ok"})


@pytest.fixture(scope="module")
def live(stack: ComposeStack) -> Iterator[Live]:
    # Start the stub first, so Compose creates the egress network itself; then
    # a fresh backend that sees the test-only vendor URL.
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
        # Every ingestion SUCCESS queues a dbt build (IP-0004 D-i): let the
        # backend finish it before the container count below.
        stack.wait_jobs_idle()
        with stack.connect("app_writer") as conn:
            # Manual jobs here reference the seed users (triggered_by), and
            # test_user_seed deletes and re-creates those users later.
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


def test_trigger_runs_a_worker_end_to_end(live: Live, stack: ComposeStack) -> None:
    response = live.trigger(days=5)
    assert response.status_code == 202
    job_id = response.json()["id"]
    job = live.wait(job_id)
    assert (job["status"], job["failure_reason"], job["exit_code"]) == ("SUCCESS", None, 0)
    assert job["trigger_type"] == "manual" and job["days"] == 5
    assert job["result"]["rows_written"] == 2
    assert job["result"]["assets"] == []
    assert [(c["table"], c["status"], c["rows"]) for c in job["result"]["catalogues"]] == [
        ("coingecko_coins", "loaded", 3),
        ("coingecko_asset_platforms", "loaded", 2),
    ]
    rows = _raw_rows(stack, job_id)  # one row per endpoint, with the run's batch_id
    assert [len(payloads) for payloads in rows.values()] == [1, 1]
    assert [len(rows[table][0]) for table in CATALOGUE_TABLES] == [3, 2]
    logs = live.request("GET", f"/api/v1/jobs/{job_id}/logs").json()["lines"]
    assert logs and logs[-1]["stream"] == "stdout"
    assert json.loads(logs[-1]["line"])["heron_result"] == 1
    assert _containers(job_id) == []


def test_failing_vendor_fails_the_job_and_writes_nothing(live: Live, stack: ComposeStack) -> None:
    with _stub_mode(live, "error"):
        response = live.trigger(days=2)
        assert response.status_code == 202
        job = live.wait(response.json()["id"])
    assert (job["status"], job["failure_reason"], job["exit_code"]) == (
        "FAILED",
        "worker_failed",
        1,
    )
    assert job["result"]["error"] == "vendor_unavailable"
    assert _raw_rows(stack, job["id"]) == NO_ROWS
    assert _containers(job["id"]) == []


def test_live_worker_is_hardened_and_overlap_gets_409(live: Live, stack: ComposeStack) -> None:
    with _stub_mode(live, "slow", 20):
        response = live.trigger(days=2)
        assert response.status_code == 202
        job_id = response.json()["id"]
        live.wait(job_id, {"RUNNING", "SUCCESS", "FAILED"})
        second = live.trigger()
        assert (second.status_code, second.json()["detail"]) == (
            409,
            "a job for this source is already active",
        )
        [container] = _containers(job_id)
        info = _inspect(container)
        host, config = info["HostConfig"], info["Config"]
        assert info["State"]["Running"] is True
        assert host["CapDrop"] == ["ALL"] and not host.get("CapAdd")
        assert host["SecurityOpt"] == ["no-new-privileges"]
        assert host["Privileged"] is False
        assert host["ReadonlyRootfs"] is True
        assert set(host["Tmpfs"]) == {"/tmp"}  # noqa: S108 - container path
        assert not host.get("Binds") and not host.get("Mounts")
        assert [mount["Type"] for mount in info.get("Mounts", [])] == []
        assert host["MemorySwap"] == 512 * 1024 * 1024
        assert (host["Memory"], host["NanoCpus"], host["PidsLimit"]) == (
            512 * 1024 * 1024,
            1_000_000_000,
            256,
        )
        assert config["User"] == "10001:10001"
        assert set(info["NetworkSettings"]["Networks"]) == {
            stack.network("data"),
            stack.network("egress"),
        }
        assert {k: v for k, v in config["Labels"].items() if k.startswith("heron.")} == {
            "heron.managed": "true",
            "heron.job_run_id": job_id,
            "heron.job_type": "ingest",
            "heron.compose_project": stack.project,
        }
        image_env = set(
            json.loads(_docker("image", "inspect", config["Image"]))[0]["Config"]["Env"]
        )
        # Every entry is either the image's own (name and value unchanged) or
        # on the planned list: no image variable is overridden.
        added = [item for item in config["Env"] if item not in image_env]
        env = dict(item.split("=", 1) for item in added)
        assert set(env) <= WORKER_ENV_BASE | WORKER_ENV_COINGECKO
        others = set(stack.secret_values) - {
            stack.passwords["ingest_writer"],
            stack.coingecko_api_key,
        }
        assert not set(env.values()) & others  # only its own credentials
        del env, info, config, host
        job = live.wait(job_id)
    assert job["status"] == "SUCCESS"
    assert _containers(job_id) == []


def test_no_active_mappings_gets_409_without_a_container(live: Live, stack: ComposeStack) -> None:
    with stack.connect("app_writer") as conn:
        active = [
            row[0]
            for row in conn.execute(
                "UPDATE config.asset_source_mappings SET is_active = false"
                " WHERE source_name = 'yahoo_finance' AND is_active RETURNING id"
            ).fetchall()
        ]
        conn.commit()
    try:
        before = _docker("ps", "-a", "--filter", "label=heron.managed=true", "-q").split()
        response = live.trigger("yahoo_finance")
        assert (response.status_code, response.json()["detail"]) == (409, "no active mappings")
        after = _docker("ps", "-a", "--filter", "label=heron.managed=true", "-q").split()
        assert after == before
    finally:
        with stack.connect("app_writer") as conn:
            conn.execute(
                "UPDATE config.asset_source_mappings SET is_active = true WHERE id = ANY(%s)",
                (active,),
            )
            conn.commit()


def test_analyst_gets_403_on_trigger_and_jobs(live: Live) -> None:
    for method, path in [
        ("POST", "/api/v1/sources/coingecko/trigger"),
        ("GET", "/api/v1/jobs"),
        ("GET", f"/api/v1/jobs/{uuid4()}/logs"),
    ]:
        assert live.request(method, path, role="data_analyst").status_code == 403


def test_restart_reattaches_a_running_worker(live: Live, stack: ComposeStack) -> None:
    # Two requests of 25 s each (under the 30 s client timeout): about 52 s.
    with _stub_mode(live, "slow", 25):
        job_id = live.trigger(days=2).json()["id"]
        live.wait(job_id, {"RUNNING"})
        live.restart_backend()
        assert live.job(job_id)["status"] == "RUNNING"
        job = live.wait(job_id)
    assert (job["status"], job["result"]["rows_written"]) == ("SUCCESS", 2)
    assert [len(payloads) for payloads in _raw_rows(stack, job_id).values()] == [1, 1]
    assert _containers(job_id) == []
    # Lines are not stored twice after the re-attach.
    seqs = [
        line["seq"] for line in live.request("GET", f"/api/v1/jobs/{job_id}/logs").json()["lines"]
    ]
    assert seqs == list(range(1, len(seqs) + 1))


def test_restart_finalizes_a_worker_that_exited_while_down(live: Live, stack: ComposeStack) -> None:
    with _stub_mode(live, "slow", 10):
        job_id = live.trigger(days=2).json()["id"]
        live.wait(job_id, {"RUNNING"})

        def wait_for_exit() -> None:
            deadline = time.monotonic() + 120
            while _inspect(_containers(job_id)[0])["State"]["Running"]:
                assert time.monotonic() < deadline
                time.sleep(1)

        live.restart_backend(between=wait_for_exit)
        job = live.wait(job_id)
    assert (job["status"], job["exit_code"]) == ("SUCCESS", 0)  # the real outcome
    assert job["result"]["rows_written"] == 2
    assert [len(payloads) for payloads in _raw_rows(stack, job_id).values()] == [1, 1]
    assert _containers(job_id) == []


def test_restart_fails_a_job_whose_container_is_gone(live: Live, stack: ComposeStack) -> None:
    with _stub_mode(live, "slow", 20):
        job_id = live.trigger(days=2).json()["id"]
        live.wait(job_id, {"RUNNING"})
        live.restart_backend(between=lambda: _docker("rm", "--force", _containers(job_id)[0]))
        job = live.wait(job_id)
    assert (job["status"], job["failure_reason"]) == (
        "FAILED",
        "orchestrator_restarted_or_container_lost",
    )
    assert _raw_rows(stack, job_id) == NO_ROWS


def test_no_secret_anywhere(live: Live, stack: ComposeStack) -> None:
    """Every fake secret is absent from job logs, API responses and backend logs."""
    with stack.connect("app_writer") as conn:
        job_logs = "\n".join(row[0] for row in conn.execute("SELECT line FROM audit.job_logs"))
        metadata = "\n".join(
            json.dumps(row[0]) for row in conn.execute("SELECT metadata FROM audit.job_runs")
        )
    backend_logs = live.stack.compose("logs", "--no-color", "backend")
    places = {
        "audit.job_logs": job_logs,
        "audit.job_runs.metadata": metadata,
        "api responses": "\n".join(SEEN),
        "backend logs": backend_logs.stdout + backend_logs.stderr,
    }
    assert job_logs and SEEN and ISSUED
    leaks = [
        (place, index)
        for place, text in places.items()
        for index, secret in enumerate([*stack.secret_values, *ISSUED])
        if secret in text
    ]
    assert leaks == []  # (place, secret index): never the value
