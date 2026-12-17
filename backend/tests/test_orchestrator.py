"""Orchestrator: launch template, log capture, job outcomes, reconciliation (IP-0003 T-0005).

Docker and the database are fakes here. The real launch through docker-proxy
is covered by the end-to-end integration test (T-0007).
"""

import asyncio
import json
import logging
import threading
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from src.core.config import Settings
from src.core.docker_gateway import STDERR, STDOUT, ContainerInfo, NetworkInfo
from src.core.orchestrator import (
    CONTAINER_LOST,
    INVALID_RESULT,
    LAUNCH_FAILED,
    LOG_TRUNCATED_LINE,
    MEMORY_LIMIT,
    TIMEOUT,
    WORKER_FAILED,
    ActiveJob,
    Enqueued,
    JobAlreadyActive,
    LaunchSpec,
    LaunchSpecError,
    LogCapture,
    Networks,
    NoActiveMappings,
    Orchestrator,
    OrchestratorUnavailable,
    build_dbt_launch_spec,
    build_launch_spec,
    decide,
    parse_dbt_result,
    parse_result,
    validate_launch_spec,
)
from src.core.redaction import REDACTED, Redactor
from src.sources import SourceName

WRITER = "test-secret-not-real-writer"
READER = "test-secret-not-real-reader"
INGEST = "test-secret-not-real-ingest"
DBT = "test-secret-not-real-dbt"
JWT = "test-secret-not-real-jwt-signing-key-0123456789"
VENDOR = "test-secret-not-real-coingecko"
ADMIN = "test-secret-not-real-seed-admin"
PROJECT = "heron-test"
NETWORKS = Networks(data="heron-test_data", egress="heron-test_egress")
T0 = datetime(2026, 12, 15, 12, tzinfo=UTC)


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "db_host": "db",
        "db_port": 5432,
        "db_name": "heron",
        "app_writer_password": WRITER,
        "mcp_reader_password": READER,
        "ingest_writer_password": INGEST,
        "dbt_transformer_password": DBT,
        "jwt_secret_key": JWT,
        "seed_superadmin_email": "admin@example.com",
        "seed_superadmin_password": ADMIN,
        "coingecko_api_key": VENDOR,
    }
    return Settings(**{**values, **overrides})


SETTINGS = _settings()


def _spec(job_id: UUID, source: SourceName = SourceName.COINGECKO, settings=SETTINGS):
    return build_launch_spec(settings, PROJECT, NETWORKS, job_id, source, 30)


def _result(job_id: UUID, status: str = "success", **extra: Any) -> str:
    body = {
        "heron_result": 1,
        "status": status,
        "source": "coingecko",
        "job_run_id": str(job_id),
        "window": {"days": 30, "start": "2026-11-15", "end_exclusive": "2026-12-16"},
        "rows_written": 1 if status == "success" else 0,
        "error": None if status == "success" else "rate_limited",
        "assets": [
            {
                "symbol": "BTC",
                "external_id": "bitcoin",
                "status": "loaded" if status == "success" else "failed",
                "points": 31,
                "nul_stripped": 0,
                "error": None if status == "success" else "rate_limited",
            }
        ],
        **extra,
    }
    return json.dumps(body)


# --- Launch template and validator ---------------------------------------------


def test_built_spec_matches_the_template_exactly() -> None:
    job_id = uuid4()
    spec = _spec(job_id)
    assert spec.connect == ("heron-test_egress",)
    assert spec.create == {
        "image": "heron-backend:latest",
        "command": ["python", "-m", "src.worker", "ingest"],
        "name": f"heron-test-job-worker-{job_id}",
        "environment": {
            "DB_HOST": "db",
            "DB_PORT": "5432",
            "DB_NAME": "heron",
            "INGEST_WRITER_PASSWORD": INGEST,
            "HERON_JOB_RUN_ID": str(job_id),
            "HERON_SOURCE": "coingecko",
            "HERON_LOOKBACK_DAYS": "30",
            "HOME": "/tmp",  # noqa: S108 - container path
            "XDG_CACHE_HOME": "/tmp",  # noqa: S108
            "COINGECKO_API_KEY": VENDOR,
        },
        "labels": {
            "heron.managed": "true",
            "heron.job_run_id": str(job_id),
            "heron.job_type": "ingest",
            "heron.compose_project": PROJECT,
        },
        "user": "10001:10001",
        "privileged": False,
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges"],
        "read_only": True,
        "tmpfs": {"/tmp": "rw,noexec,nosuid,nodev,size=64m"},  # noqa: S108
        "mem_limit": 512 * 1024 * 1024,
        "memswap_limit": 512 * 1024 * 1024,
        "nano_cpus": 1_000_000_000,
        "pids_limit": 256,
        "auto_remove": False,
        "network": "heron-test_data",
        "detach": True,
        "tty": False,
        "stdin_open": False,
    }
    validate_launch_spec(spec, SETTINGS, PROJECT, NETWORKS, job_id)


def test_worker_environment_holds_only_its_own_credentials() -> None:
    job_id = uuid4()
    yahoo = _spec(job_id, SourceName.YAHOO_FINANCE).create["environment"]
    assert not any(name.startswith("COINGECKO") for name in yahoo)
    for spec in (_spec(job_id), _spec(job_id, SourceName.YAHOO_FINANCE)):
        values = set(spec.create["environment"].values())
        assert not values & {WRITER, READER, JWT, ADMIN}
    keyless = _settings(coingecko_api_key="")
    assert "COINGECKO_API_KEY" not in _spec(job_id, settings=keyless).create["environment"]


def test_vendor_url_override_is_passed_only_with_the_flag() -> None:
    job_id = uuid4()
    allowed = _settings(heron_allow_vendor_url_override=True, coingecko_base_url="http://stub:8080")
    env = _spec(job_id, settings=allowed).create["environment"]
    assert env["COINGECKO_BASE_URL"] == "http://stub:8080"
    assert env["HERON_ALLOW_VENDOR_URL_OVERRIDE"] == "true"
    validate_launch_spec(_spec(job_id, settings=allowed), allowed, PROJECT, NETWORKS, job_id)
    yahoo = _spec(job_id, SourceName.YAHOO_FINANCE, settings=allowed).create["environment"]
    assert "COINGECKO_BASE_URL" not in yahoo


def test_dev_workspace_is_the_only_mount_and_read_only() -> None:
    job_id = uuid4()
    dev = _settings(dev_workspace_path="/Users/dev/heron-dwh/backend")
    spec = _spec(job_id, settings=dev)
    assert spec.create["volumes"] == {
        "/Users/dev/heron-dwh/backend": {"bind": "/app", "mode": "ro"}
    }
    validate_launch_spec(spec, dev, PROJECT, NETWORKS, job_id)
    with pytest.raises(LaunchSpecError):  # the mount without the setting
        validate_launch_spec(spec, SETTINGS, PROJECT, NETWORKS, job_id)


def _mutate(spec: LaunchSpec, **changes: Any) -> LaunchSpec:
    create = {**spec.create}
    for key, value in changes.items():
        if value is ...:
            create.pop(key, None)
        else:
            create[key] = value
    return replace(spec, create=create)


@pytest.mark.parametrize(
    ("name", "changes", "connect"),
    [
        ("image", {"image": "evil/image:latest"}, None),
        ("privileged", {"privileged": True}, None),
        ("added capability", {"cap_add": ["SYS_ADMIN"]}, None),
        ("fewer dropped capabilities", {"cap_drop": ["NET_RAW"]}, None),
        ("no no-new-privileges", {"security_opt": []}, None),
        ("root user", {"user": "0:0"}, None),
        ("writable root", {"read_only": False}, None),
        ("extra mount", {"volumes": {"/var/run/docker.sock": {"bind": "/s", "mode": "rw"}}}, None),
        ("mounts kwarg", {"mounts": ["/etc:/etc"]}, None),
        ("host network", {"network": "host"}, None),
        ("network mode", {"network_mode": "host"}, None),
        ("docker network", {"network": "heron-test_docker"}, None),
        ("extra network", {}, ("heron-test_egress", "heron-test_docker")),
        ("no egress", {}, ()),
        ("unknown kwarg", {"devices": ["/dev/kvm"]}, None),
        ("pid mode", {"pid_mode": "host"}, None),
        ("memory", {"mem_limit": MEMORY_LIMIT * 4}, None),
        ("no pids limit", {"pids_limit": ...}, None),
        ("auto remove", {"auto_remove": True}, None),
        ("tty", {"tty": True}, None),
        ("labels", {"labels": {"heron.managed": "true"}}, None),
        ("command", {"command": ["sh", "-c", "env"]}, None),
        ("extra env", {"environment": {"JWT_SECRET_KEY": JWT}}, None),
    ],
)
def test_validator_rejects_anything_outside_the_template(name, changes, connect) -> None:
    job_id = uuid4()
    spec = _mutate(_spec(job_id), **changes)
    if name == "extra env":
        spec = _mutate(
            spec, environment={**_spec(job_id).create["environment"], **changes["environment"]}
        )
    if connect is not None:
        spec = replace(spec, connect=connect)
    with pytest.raises(LaunchSpecError) as info:
        validate_launch_spec(spec, SETTINGS, PROJECT, NETWORKS, job_id)
    for secret in (INGEST, VENDOR, JWT):
        assert secret not in str(info.value)


def test_validator_rejects_coingecko_variables_for_yahoo() -> None:
    job_id = uuid4()
    spec = _spec(job_id, SourceName.YAHOO_FINANCE)
    env = {**spec.create["environment"], "COINGECKO_API_KEY": VENDOR}
    with pytest.raises(LaunchSpecError):
        validate_launch_spec(_mutate(spec, environment=env), SETTINGS, PROJECT, NETWORKS, job_id)


def _validate(spec: LaunchSpec, job_id: UUID) -> None:
    validate_launch_spec(spec, SETTINGS, PROJECT, NETWORKS, job_id)


def test_ingestion_workers_never_get_the_dbt_password() -> None:
    job_id = uuid4()
    for source in SourceName:
        spec = _spec(job_id, source)
        assert DBT not in spec.create["environment"].values()
        env = {**spec.create["environment"], "DBT_ENV_SECRET_TRANSFORMER_PASSWORD": DBT}
        with pytest.raises(LaunchSpecError):
            _validate(_mutate(spec, environment=env), job_id)
        # Smuggled under an allowed name: still refused.
        env = {**spec.create["environment"], "HOME": DBT}
        with pytest.raises(LaunchSpecError):
            _validate(_mutate(spec, environment=env), job_id)


# --- dbt workers (IP-0004) ------------------------------------------------------


def _dbt_spec(job_id: UUID, settings=SETTINGS) -> LaunchSpec:
    return build_dbt_launch_spec(settings, PROJECT, NETWORKS, job_id)


def _validate_dbt(spec: LaunchSpec, job_id: UUID, settings=SETTINGS) -> None:
    validate_launch_spec(spec, settings, PROJECT, NETWORKS, job_id, job_type="dbt")


def test_dbt_spec_is_data_only_with_its_own_credential() -> None:
    job_id = uuid4()
    spec = _dbt_spec(job_id)
    _validate_dbt(spec, job_id)
    create = spec.create
    assert spec.connect == ()  # never egress (D18)
    assert create["network"] == NETWORKS.data
    assert create["command"] == ["python", "-m", "src.worker", "dbt"]
    assert create["labels"]["heron.job_type"] == "dbt"
    assert create["environment"] == {
        "DB_HOST": "db",
        "DB_PORT": "5432",
        "DB_NAME": "heron",
        "DBT_ENV_SECRET_TRANSFORMER_PASSWORD": DBT,
        "HERON_JOB_RUN_ID": str(job_id),
        "DBT_PROFILES_DIR": "/app",
        "DBT_TARGET_PATH": "/tmp/dbt/target",  # noqa: S108 - the worker's tmpfs
        "DBT_LOG_PATH": "/tmp/dbt/logs",  # noqa: S108
        "HOME": "/tmp",  # noqa: S108
    }
    # Same hardening as an ingestion worker.
    for key in ("user", "cap_drop", "security_opt", "read_only", "tmpfs", "mem_limit"):
        assert create[key] == _spec(job_id).create[key]


@pytest.mark.parametrize(
    ("name", "env_change", "connect"),
    [
        ("egress", {}, ("heron-test_egress",)),
        ("ingestion password", {"INGEST_WRITER_PASSWORD": INGEST}, None),
        ("vendor key", {"COINGECKO_API_KEY": VENDOR}, None),
        ("vendor key under an allowed name", {"HOME": VENDOR}, None),
        ("ingestion password as dbt's", {"DBT_ENV_SECRET_TRANSFORMER_PASSWORD": INGEST}, None),
        ("debug", {"DBT_DEBUG": "true"}, None),
        ("target path", {"DBT_TARGET_PATH": "/app/target"}, None),
        ("missing password", {"DBT_ENV_SECRET_TRANSFORMER_PASSWORD": ...}, None),
    ],
)
def test_dbt_validator_refuses_ingestion_access(name, env_change, connect) -> None:
    job_id = uuid4()
    spec = _dbt_spec(job_id)
    env = {**spec.create["environment"]}
    for key, value in env_change.items():
        if value is ...:
            env.pop(key)
        else:
            env[key] = value
    spec = _mutate(spec, environment=env)
    if connect is not None:
        spec = replace(spec, connect=connect)
    with pytest.raises(LaunchSpecError) as info:
        _validate_dbt(spec, job_id)
    for secret in (INGEST, VENDOR, DBT):
        assert secret not in str(info.value)


def test_specs_are_checked_against_their_own_job_type() -> None:
    job_id = uuid4()
    with pytest.raises(LaunchSpecError):  # a dbt spec is not an ingestion spec
        validate_launch_spec(_dbt_spec(job_id), SETTINGS, PROJECT, NETWORKS, job_id)
    with pytest.raises(LaunchSpecError):  # nor the other way round
        _validate_dbt(_spec(job_id), job_id)
    with pytest.raises(LaunchSpecError):
        validate_launch_spec(_spec(job_id), SETTINGS, PROJECT, NETWORKS, job_id, job_type="x")


def test_dbt_spec_keeps_the_dev_workspace_mount() -> None:
    job_id = uuid4()
    dev = _settings(dev_workspace_path="/Users/dev/heron-dwh/backend")
    spec = _dbt_spec(job_id, settings=dev)
    assert spec.create["volumes"] == {
        "/Users/dev/heron-dwh/backend": {"bind": "/app", "mode": "ro"}
    }
    _validate_dbt(spec, job_id, settings=dev)


DBT_REDACTOR = Redactor([INGEST, VENDOR, DBT])


def _dbt_line(job_id: UUID, **changes: Any) -> str:
    body = {
        "heron_result": 1,
        "status": "failed",
        "job_run_id": str(job_id),
        "error": "dbt_failed",
        "build": {
            "counts": {"success": 3, "error": 1, "skipped": 2},
            "nodes": 6,
            "elapsed_seconds": 4.25,
            "failed": ["model.heron.fct_daily_ohlcv"],
            "failed_total": 1,
            "message": f"password={DBT}",
        },
        "logs": "select * from raw.x",
    }
    for key, value in changes.items():
        if key.startswith("build_"):
            body["build"][key.removeprefix("build_")] = value
        else:
            body[key] = value
    return json.dumps(body)


def test_dbt_result_keeps_only_the_contract() -> None:
    job_id = uuid4()
    parsed = parse_dbt_result(_dbt_line(job_id), job_id, DBT_REDACTOR)
    assert parsed == {
        "status": "failed",
        "error": "dbt_failed",
        "build": {
            "counts": {"error": 1, "skipped": 2, "success": 3},
            "nodes": 6,
            "elapsed_seconds": 4.25,
            "failed": ["model.heron.fct_daily_ohlcv"],
            "failed_total": 1,
        },
        "freshness": None,
    }
    assert DBT not in json.dumps(parsed)
    no_build = parse_dbt_result(_dbt_line(job_id, build=None), job_id, DBT_REDACTOR)
    assert no_build == {
        "status": "failed",
        "error": "dbt_failed",
        "build": None,
        "freshness": None,
    }


def test_dbt_result_keeps_the_freshness_counts_and_source_ids() -> None:
    job_id = uuid4()
    freshness = {
        "status": "checked",
        "counts": {"warn": 1, "pass": 2},
        "stale": ["source.heron.raw.yahoo_finance_ohlcv"],
        "message": f"password={DBT}",
    }
    line = _dbt_line(job_id, status="success", error=None, freshness=freshness)
    parsed = parse_dbt_result(line, job_id, DBT_REDACTOR)
    assert parsed["status"] == "success"
    assert parsed["freshness"] == {
        "status": "checked",
        "counts": {"pass": 2, "warn": 1},
        "stale": ["source.heron.raw.yahoo_finance_ohlcv"],
    }
    assert DBT not in json.dumps(parsed)


@pytest.mark.parametrize(
    "freshness",
    [
        "stale",
        {"status": "unavailable"},
        {"status": "checked", "counts": {"warn": -1}, "stale": []},
        {"status": "checked", "counts": {"message text": 1}, "stale": []},
        {"status": "checked", "counts": {"warn": 1}, "stale": "x"},
        {"status": "checked", "counts": {"warn": 1}, "stale": ["model.heron.not_a_source"]},
        {"status": "checked", "counts": {"warn": 1}, "stale": ["source.heron.raw.a b"]},
        {"status": "checked", "counts": {}, "stale": [f"source.heron.raw.t{n}" for n in range(51)]},
        {"status": "checked", "counts": {"pass": True}, "stale": []},
    ],
)
def test_bad_freshness_is_unavailable_and_never_invalidates_the_result(freshness) -> None:
    job_id = uuid4()
    line = _dbt_line(job_id, status="success", error=None, freshness=freshness)
    parsed = parse_dbt_result(line, job_id, DBT_REDACTOR)
    assert parsed is not None
    assert (parsed["status"], parsed["freshness"]) == ("success", {"status": "unavailable"})


def test_dbt_result_drops_stale_ids_holding_a_secret() -> None:
    job_id = uuid4()
    freshness = {
        "status": "checked",
        "counts": {"warn": 2},
        "stale": ["source.heron.raw.ok", f"source.heron.raw.{DBT}"],
    }
    line = _dbt_line(job_id, status="success", error=None, freshness=freshness)
    parsed = parse_dbt_result(line, job_id, DBT_REDACTOR)
    assert parsed["freshness"]["stale"] == ["source.heron.raw.ok"]


@pytest.mark.parametrize(
    "changes",
    [
        {"job_run_id": str(UUID(int=7))},
        {"status": "maybe"},
        {"status": "success", "build": None},
        {"build_counts": {"success": -1}},
        {"build_counts": {"message text": 1}},
        {"build_failed": [f"model.heron.x password={DBT}"]},
        {"build_failed": [f"model.heron.m{n}" for n in range(51)]},
        {"build_elapsed_seconds": "fast"},
        {"build_failed": ["fct_daily_ohlcv"]},  # no resource type and package
        {"build_failed": ["macro.heron.x"]},  # not a buildable resource type
        {"error": "Has Spaces"},
    ],
)
def test_invalid_dbt_results_are_refused(changes) -> None:
    job_id = uuid4()
    assert parse_dbt_result(_dbt_line(job_id, **changes), job_id, DBT_REDACTOR) is None


def test_dbt_result_refuses_infinite_elapsed_time() -> None:
    job_id = uuid4()
    line = _dbt_line(job_id).replace('"elapsed_seconds": 4.25', '"elapsed_seconds": 1e999')
    assert "1e999" in line
    assert parse_dbt_result(line, job_id, DBT_REDACTOR) is None


def test_dbt_result_drops_failed_ids_holding_a_secret() -> None:
    job_id = uuid4()
    leaked = f"model.heron.{DBT}"
    line = _dbt_line(job_id, build_failed=["model.heron.ok", leaked], build_failed_total=2)
    parsed = parse_dbt_result(line, job_id, DBT_REDACTOR)
    assert parsed["build"]["failed"] == ["model.heron.ok"]
    assert parsed["build"]["failed_total"] == 2
    assert DBT not in json.dumps(parsed)


@pytest.mark.parametrize(
    "change",
    [
        {"HOME": "/app"},
        {"XDG_CACHE_HOME": "/app"},
        {"DB_HOST": "elsewhere"},
        {"DB_NAME": "postgres"},
    ],
)
def test_validator_pins_fixed_environment_values(change) -> None:
    job_id = uuid4()
    for spec, job_type in ((_spec(job_id), "ingest"), (_dbt_spec(job_id), "dbt")):
        if set(change) - set(spec.create["environment"]):
            continue  # XDG_CACHE_HOME is not in a dbt environment
        env = {**spec.create["environment"], **change}
        with pytest.raises(LaunchSpecError):
            validate_launch_spec(
                _mutate(spec, environment=env), SETTINGS, PROJECT, NETWORKS, job_id, job_type
            )


def test_vendor_key_is_refused_in_a_yahoo_environment_under_any_name() -> None:
    job_id = uuid4()
    spec = _spec(job_id, SourceName.YAHOO_FINANCE)
    env = {**spec.create["environment"], "HERON_LOOKBACK_DAYS": VENDOR}
    with pytest.raises(LaunchSpecError):
        _validate(_mutate(spec, environment=env), job_id)


# --- Log capture and the result line -----------------------------------------------

redactor = Redactor([INGEST, VENDOR])


def test_lines_are_rebuilt_across_frames_and_streams() -> None:
    capture = LogCapture(redactor)
    capture.feed(STDERR, b"first err")
    capture.feed(STDOUT, b"out one\r\nout ")
    capture.feed(STDERR, b"or line\n")
    capture.feed(STDOUT, b"two\n")
    capture.feed(STDOUT, b"tail without newline")
    capture.close()
    assert [(line["seq"], line["stream"], line["line"]) for line in capture.take()] == [
        (1, "stdout", "out one"),
        (2, "stderr", "first error line"),
        (3, "stdout", "out two"),
        (4, "stdout", "tail without newline"),
    ]
    assert capture.last_stdout == "tail without newline"


def test_stored_lines_are_redacted_and_capped() -> None:
    capture = LogCapture(redactor)
    capture.feed(STDERR, f"key {VENDOR} pw {INGEST}\n".encode())
    capture.feed(STDERR, b"x" * 20_000 + b"\n")
    lines = capture.take()
    assert VENDOR not in lines[0]["line"] and INGEST not in lines[0]["line"]
    assert REDACTED in lines[0]["line"]
    assert len(lines[1]["line"]) == 8192


def test_log_cap_adds_one_marker_and_keeps_the_result_line() -> None:
    capture = LogCapture(redactor, max_lines=3)
    for n in range(10):
        capture.feed(STDERR, f"noise {n}\n".encode())
    capture.feed(STDOUT, b'{"heron_result":1}\n')
    lines = capture.take()
    assert [line["seq"] for line in lines] == [1, 2, 3, 4]
    assert lines[-1]["line"] == LOG_TRUNCATED_LINE
    assert capture.seq == 11
    assert capture.last_stdout == '{"heron_result":1}'


def test_reattach_skips_lines_already_stored() -> None:
    capture = LogCapture(redactor, skip_seq=2)
    capture.feed(STDERR, b"a\nb\nc\n")
    assert [(line["seq"], line["line"]) for line in capture.take()] == [(3, "c")]


def test_result_parsing_keeps_only_the_contract() -> None:
    job_id = uuid4()
    parsed = parse_result(_result(job_id, extra_field="dropped"), job_id, redactor)
    assert parsed is not None
    assert "extra_field" not in parsed
    assert parsed["rows_written"] == 1
    assert parsed["assets"][0] == {
        "symbol": "BTC",
        "external_id": "bitcoin",
        "status": "loaded",
        "points": 31,
        "nul_stripped": 0,
        "error": None,
    }
    secret_symbol = json.loads(_result(job_id))
    secret_symbol["assets"][0]["symbol"] = f"x {VENDOR}"
    cleaned = parse_result(json.dumps(secret_symbol), job_id, redactor)
    assert VENDOR not in json.dumps(cleaned)


def test_result_parsing_keeps_catalogue_outcomes() -> None:
    job_id = uuid4()
    body = json.loads(_result(job_id))
    body["assets"] = []
    body["catalogues"] = [
        {"table": "coingecko_coins", "status": "loaded", "rows": 17000, "extra": "x"},
        {"table": "coingecko_asset_platforms", "status": "failed", "error": "rate_limited"},
    ]
    parsed = parse_result(json.dumps(body), job_id, redactor)
    assert parsed["catalogues"] == [
        {
            "table": "coingecko_coins",
            "status": "loaded",
            "rows": 17000,
            "nul_stripped": 0,
            "error": None,
        },
        {
            "table": "coingecko_asset_platforms",
            "status": "failed",
            "rows": 0,
            "nul_stripped": 0,
            "error": "rate_limited",
        },
    ]
    assert parse_result(_result(job_id), job_id, redactor)["catalogues"] == []
    body["catalogues"][0]["status"] = "unknown"
    assert parse_result(json.dumps(body), job_id, redactor) is None


@pytest.mark.parametrize(
    "line",
    [
        None,
        "",
        "not json",
        "[1]",
        '{"status":"success"}',
        _result(UUID(int=0)),  # another job's result
        _result(UUID(int=1)).replace('"rows_written": 1', '"rows_written": NaN'),
        _result(UUID(int=1)).replace('"error": null}]', '"error": "Has Spaces"}]'),
        _result(UUID(int=1)).replace('"status": "success"', '"status": "maybe"'),
    ],
)
def test_invalid_result_lines_are_refused(line) -> None:
    assert parse_result(line, UUID(int=1), redactor) is None


@pytest.mark.parametrize(
    ("exit_code", "status", "timed_out", "expected"),
    [
        (0, "success", False, ("SUCCESS", None)),
        (1, "failed", False, ("FAILED", WORKER_FAILED)),
        (1, "success", False, ("FAILED", WORKER_FAILED)),
        (0, "failed", False, ("FAILED", INVALID_RESULT)),
        (0, None, False, ("FAILED", INVALID_RESULT)),
        (137, None, False, ("FAILED", INVALID_RESULT)),
        (137, "success", True, ("FAILED", TIMEOUT)),
    ],
)
def test_outcome_table(exit_code, status, timed_out, expected) -> None:
    result = {"status": status} if status else None
    assert decide(exit_code, result, timed_out) == expected


# --- Orchestrator flows with fakes ---------------------------------------------------


@dataclass
class Script:
    lines: list[tuple[int, bytes]] = field(default_factory=list)
    exit_code: int = 0
    block_until_killed: bool = False
    stream_error: bool = False
    cut_once: bool = False  # the stream ends once while the worker still runs


class FakeGateway:
    def __init__(self) -> None:
        self.scripts: dict[str, Script] = {}
        self.containers: dict[str, ContainerInfo] = {}
        self.created: list[dict] = []
        self.connected: list[tuple[str, str]] = []
        self.removed: list[str] = []
        self.killed: list[str] = []
        self.networks = {
            "data": NetworkInfo("heron-test_data", internal=True, gateway_isolated=True),
            "egress": NetworkInfo("heron-test_egress", internal=False, gateway_isolated=False),
        }
        self.created_networks: list[str] = []
        self.fail: set[str] = set()
        self._killed = threading.Event()
        self.follows: dict[str, int] = {}

    def _check(self, op: str) -> None:
        if op in self.fail:
            raise RuntimeError(f"docker said no; {INGEST}")

    def ping(self) -> bool:
        self._check("ping")
        return True

    def own_compose_project(self) -> str:
        return PROJECT

    def find_network(self, project: str, key: str):
        return self.networks.get(key)

    def create_network(self, project: str, key: str):
        self.created_networks.append(key)
        self.networks[key] = NetworkInfo(f"{project}_{key}", internal=False, gateway_isolated=False)
        return self.networks[key]

    def create_container(self, kwargs: dict) -> str:
        self._check("create")
        job = kwargs["labels"]["heron.job_run_id"]
        cid = f"c-{job}"
        self.created.append(kwargs)
        self.containers[cid] = ContainerInfo(cid, kwargs["name"], "created", None, job)
        return cid

    def connect_network(self, network: str, cid: str) -> None:
        self.connected.append((network, cid))

    def start(self, cid: str) -> None:
        self._check("start")
        info = self.containers[cid]
        self.containers[cid] = replace(info, status="running")

    def inspect(self, cid: str):
        return self.containers.get(cid)

    def list_managed(self, project: str) -> list[ContainerInfo]:
        self._check("list")
        return list(self.containers.values())

    def log_frames(self, cid: str):
        script = self.scripts.get(self.containers[cid].job_run_id, Script())
        self.follows[cid] = self.follows.get(cid, 0) + 1
        if script.cut_once and self.follows[cid] == 1:
            yield from script.lines[:1]
            yield (STDOUT, b"half a li")  # cut mid-line
            return
        yield from script.lines
        if script.stream_error:
            raise ConnectionError(f"stream broke {INGEST}")
        if script.block_until_killed:
            self._killed.wait(5)
        info = self.containers.get(cid)
        if info is not None:
            self.containers[cid] = replace(info, status="exited")

    def wait(self, cid: str) -> int:
        self._check("wait")
        script = self.scripts.get(self.containers[cid].job_run_id, Script())
        return 137 if cid in self.killed else script.exit_code

    def kill(self, cid: str) -> bool:
        if self.containers.get(cid) is None or self.containers[cid].status != "running":
            return False
        self.killed.append(cid)
        self._killed.set()
        return True

    def remove(self, cid: str) -> None:
        self.removed.append(cid)
        self.containers.pop(cid, None)

    def close(self) -> None:
        pass


class FakeStore:
    def __init__(self, mappings: int = 1) -> None:
        self.mappings = mappings
        self.jobs: dict[UUID, dict[str, Any]] = {}
        self.logs: dict[UUID, list[dict]] = {}

    async def create(self, source, trigger_type, triggered_by, days) -> UUID:
        if not self.mappings:
            raise NoActiveMappings
        if any(
            j["source"] == source and j["status"] in {"PENDING", "RUNNING"}
            for j in self.jobs.values()
        ):
            raise JobAlreadyActive
        job_id = uuid4()
        self.jobs[job_id] = {
            "source": source,
            "job_type": "ingest",
            "status": "PENDING",
            "started_at": None,
            "days": days,
        }
        return job_id

    async def mark_running(self, job_id, started_at, name) -> None:
        job = self.jobs[job_id]
        if job["status"] in {"PENDING", "RUNNING"}:
            job.update(
                status="RUNNING",
                started_at=job["started_at"] or started_at,
                name=job.get("name") or name,
            )

    def _dbt(self, status: str) -> list[UUID]:
        return [i for i, j in self.jobs.items() if j["job_type"] == "dbt" and j["status"] == status]

    async def enqueue_dbt(self, trigger_type, triggered_by) -> Enqueued:
        return self._enqueue({"user_id": str(triggered_by)}, trigger_type, triggered_by)

    def _enqueue(self, requester, trigger_type, triggered_by) -> Enqueued:
        for job_id in self._dbt("PENDING"):
            self.jobs[job_id]["requested_by"].append(requester)
            return Enqueued(job_id, coalesced=True)
        job_id = uuid4()
        self.jobs[job_id] = {
            "source": None,
            "job_type": "dbt",
            "status": "PENDING",
            "started_at": None,
            "trigger_type": trigger_type,
            "requested_by": [requester],
        }
        return Enqueued(job_id, coalesced=False)

    async def claim_dbt(self) -> UUID | None:
        if self._dbt("RUNNING"):
            return None
        for job_id in self._dbt("PENDING"):
            self.jobs[job_id].update(status="RUNNING", started_at=T0)
            return job_id
        return None

    async def append_logs(self, job_id, lines) -> None:
        self.logs.setdefault(job_id, []).extend(lines)

    async def finalize(self, job_id, status, reason, exit_code, metadata) -> None:
        job = self.jobs[job_id]
        if job["status"] in {"PENDING", "RUNNING"}:
            job.update(status=status, reason=reason, exit_code=exit_code, metadata=metadata)
            if job["job_type"] == "ingest" and status == "SUCCESS":
                self._enqueue({"job_id": str(job_id)}, "dag", None)

    async def active(self) -> list[ActiveJob]:
        return [
            ActiveJob(
                job_id,
                j["status"],
                j["started_at"],
                len(self.logs.get(job_id, [])),
                j["job_type"],
                j.get("name"),
            )
            for job_id, j in self.jobs.items()
            if j["status"] in {"PENDING", "RUNNING"}
        ]


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


def _orchestrator(gateway=None, store=None, leader=True, clock=None, settings=SETTINGS):
    gateway = gateway or FakeGateway()
    store = store or FakeStore()
    orch = Orchestrator(
        settings,
        store,
        is_leader=lambda: leader,
        gateway_factory=lambda: gateway,
        clock=clock or Clock(),
    )
    return orch, gateway, store


async def _settle(orch: Orchestrator) -> None:
    for _ in range(50):
        tasks = [*orch._monitors.values(), *orch._queue_checks]
        if not tasks:
            return
        await asyncio.gather(*tasks, return_exceptions=True)


async def _ready(orch) -> None:
    assert await orch.prepare()


async def test_success_stores_logs_result_and_removes_the_container(caplog) -> None:
    caplog.set_level(logging.DEBUG)
    orch, gateway, store = _orchestrator()
    await _ready(orch)
    job_id = uuid4()
    store.create = _fixed_id(store, job_id)
    gateway.scripts[str(job_id)] = Script(
        [
            (STDERR, f"connecting with {INGEST}\n".encode()),
            (STDOUT, _result(job_id).encode() + b"\n"),
        ]
    )
    assert await orch.submit(SourceName.COINGECKO, "manual", None) == job_id
    await _settle(orch)
    job = store.jobs[job_id]
    assert (job["status"], job.get("reason"), job["exit_code"]) == ("SUCCESS", None, 0)
    assert job["metadata"]["result"]["rows_written"] == 1
    assert job["name"] == f"heron-test-job-worker-{job_id}"
    assert gateway.connected == [("heron-test_egress", f"c-{job_id}")]
    assert _ingest_removed(gateway, store) == [f"c-{job_id}"]
    stored = [line["line"] for line in store.logs[job_id]]
    assert INGEST not in "".join(stored)
    assert INGEST not in caplog.text and VENDOR not in caplog.text


def _fixed_id(store: FakeStore, job_id: UUID):
    original = store.create

    async def create(*args):
        created = await original(*args)
        store.jobs[job_id] = store.jobs.pop(created)
        return job_id

    return create


def _ingest_removed(gateway: FakeGateway, store: FakeStore) -> list[str]:
    """Removed ingestion containers; a successful ingestion also runs a dbt build."""
    dbt = {f"c-{i}" for i, j in store.jobs.items() if j["job_type"] == "dbt"}
    return [cid for cid in gateway.removed if cid not in dbt]


def store_logs(gateway, job_id):
    return gateway.store.logs[job_id]


async def _run(script_for, **kwargs):
    orch, gateway, store = _orchestrator(**kwargs)
    gateway.store = store
    await _ready(orch)
    job_id = uuid4()
    store.create = _fixed_id(store, job_id)
    gateway.scripts[str(job_id)] = script_for(job_id)
    await orch.submit(SourceName.COINGECKO, "manual", None)
    await _settle(orch)
    return store.jobs[job_id], gateway, job_id


async def test_worker_failure() -> None:
    job, gateway, job_id = await _run(
        lambda j: Script([(STDOUT, _result(j, "failed").encode() + b"\n")], exit_code=1)
    )
    assert (job["status"], job["reason"], job["exit_code"]) == ("FAILED", WORKER_FAILED, 1)
    assert job["metadata"]["result"]["error"] == "rate_limited"
    assert gateway.removed == [f"c-{job_id}"]


async def test_invalid_result() -> None:
    job, gateway, job_id = await _run(lambda j: Script([(STDOUT, b"hello\n")], exit_code=0))
    assert (job["status"], job["reason"], job["metadata"]) == ("FAILED", INVALID_RESULT, {})
    assert gateway.removed == [f"c-{job_id}"]


async def test_timeout_kills_the_worker() -> None:
    class Advancing(Clock):
        calls = 0

        def __call__(self):
            self.calls += 1
            # started_at, then "now" is past the deadline
            return T0 if self.calls == 1 else T0 + timedelta(hours=2)

    job, gateway, job_id = await _run(
        lambda j: Script([(STDERR, b"working\n")], block_until_killed=True), clock=Advancing()
    )
    assert (job["status"], job["reason"], job["exit_code"]) == ("FAILED", TIMEOUT, 137)
    assert gateway.killed == [f"c-{job_id}"]
    assert gateway.removed == [f"c-{job_id}"]


@pytest.mark.parametrize("failing", ["create", "start"])
async def test_launch_failure_is_recorded_and_cleaned_up(failing, caplog) -> None:
    orch, gateway, store = _orchestrator()
    await _ready(orch)
    gateway.fail.add(failing)
    job_id = await orch.submit(SourceName.COINGECKO, "manual", None)
    job = store.jobs[job_id]
    assert (job["status"], job["reason"]) == ("FAILED", LAUNCH_FAILED)
    assert gateway.removed == ([] if failing == "create" else [f"c-{job_id}"])
    assert INGEST not in caplog.text


async def test_launch_fails_closed_on_a_spec_outside_the_template(monkeypatch) -> None:
    import src.core.orchestrator as orchestrator

    real = orchestrator.build_launch_spec

    def wider(*args, **kwargs):
        spec = real(*args, **kwargs)
        return _mutate(spec, privileged=True)

    monkeypatch.setattr(orchestrator, "build_launch_spec", wider)
    orch, gateway, store = _orchestrator()
    await _ready(orch)
    job_id = await orch.submit(SourceName.COINGECKO, "manual", None)
    assert store.jobs[job_id]["reason"] == LAUNCH_FAILED
    assert gateway.created == []


async def test_docker_stream_error_leaves_the_job_for_reconciliation() -> None:
    job, gateway, _ = await _run(lambda j: Script([(STDERR, b"partial\n")], stream_error=True))
    assert job["status"] == "RUNNING"
    assert gateway.removed == []


async def test_submit_refusals() -> None:
    orch, _, _ = _orchestrator(leader=False)
    await orch.prepare()
    with pytest.raises(OrchestratorUnavailable):
        await orch.submit(SourceName.COINGECKO, "manual", None)

    orch, gateway, _ = _orchestrator()
    with pytest.raises(OrchestratorUnavailable):  # not prepared yet
        await orch.submit(SourceName.COINGECKO, "manual", None)
    await _ready(orch)
    gateway.fail.add("ping")
    with pytest.raises(OrchestratorUnavailable):  # Docker stopped answering
        await orch.submit(SourceName.COINGECKO, "manual", None)

    orch, gateway, _ = _orchestrator(store=FakeStore(mappings=0))
    await _ready(orch)
    with pytest.raises(NoActiveMappings):
        await orch.submit(SourceName.COINGECKO, "manual", None)
    assert gateway.created == []


async def test_docker_unavailable_at_startup_is_not_fatal(caplog) -> None:
    def broken():
        raise ConnectionError(f"no docker {INGEST}")

    orch = Orchestrator(SETTINGS, FakeStore(), is_leader=lambda: True, gateway_factory=broken)
    assert not await orch.prepare()
    await orch.tick()
    assert not orch.available
    assert INGEST not in caplog.text


async def test_prepare_checks_data_and_creates_egress() -> None:
    orch, gateway, _ = _orchestrator()
    del gateway.networks["egress"]
    assert await orch.prepare()
    assert gateway.created_networks == ["egress"]

    orch, gateway, _ = _orchestrator()
    gateway.networks["data"] = NetworkInfo("heron-test_data", internal=False, gateway_isolated=True)
    assert not await orch.prepare()
    assert not orch.ready


# --- Reconciliation -------------------------------------------------------------


def _orphan_job(store: FakeStore, status: str = "RUNNING", logged: int = 0) -> UUID:
    job_id = uuid4()
    store.jobs[job_id] = {
        "source": SourceName.COINGECKO,
        "job_type": "ingest",
        "status": status,
        "started_at": T0 if status == "RUNNING" else None,
        "days": 30,
    }
    store.logs[job_id] = [{"seq": n + 1, "stream": "stderr", "line": "x"} for n in range(logged)]
    return job_id


def _container(gateway: FakeGateway, job_id: UUID, status: str) -> str:
    cid = f"c-{job_id}"
    gateway.containers[cid] = ContainerInfo(
        cid, f"heron-test-job-worker-{job_id}", status, None, str(job_id)
    )
    return cid


async def test_reconcile_reattaches_finalizes_and_fails_lost_jobs() -> None:
    orch, gateway, store = _orchestrator()
    await _ready(orch)
    running = _orphan_job(store, logged=1)
    exited = _orphan_job(store)
    pending_running = _orphan_job(store, status="PENDING")
    lost = _orphan_job(store)
    never_started = _orphan_job(store, status="PENDING")
    orphan_cid = _container(gateway, uuid4(), "exited")
    _container(gateway, running, "running")
    _container(gateway, exited, "exited")
    _container(gateway, pending_running, "running")
    _container(gateway, never_started, "created")
    gateway.scripts[str(running)] = Script(
        [
            (STDERR, b"already stored\n"),
            (STDERR, b"new line\n"),
            (STDOUT, _result(running).encode()),
        ]
    )
    gateway.scripts[str(exited)] = Script(
        [(STDOUT, _result(exited, "failed").encode())], exit_code=1
    )
    gateway.scripts[str(pending_running)] = Script([(STDOUT, _result(pending_running).encode())])

    assert await orch.reconcile()
    await _settle(orch)

    assert store.jobs[running]["status"] == "SUCCESS"
    assert [line["line"] for line in store.logs[running]] == ["x", "new line", _result(running)]
    assert (store.jobs[exited]["status"], store.jobs[exited]["reason"]) == ("FAILED", WORKER_FAILED)
    assert store.jobs[pending_running]["status"] == "SUCCESS"
    assert store.jobs[pending_running]["name"] == f"heron-test-job-worker-{pending_running}"
    for job_id in (lost, never_started):
        assert (store.jobs[job_id]["status"], store.jobs[job_id]["reason"]) == (
            "FAILED",
            CONTAINER_LOST,
        )
    assert orphan_cid in gateway.removed
    # Only the dbt build queued by the ingestion successes may remain.
    ingest_ids = {str(running), str(exited), str(pending_running)}
    assert all(c.job_run_id not in ingest_ids for c in gateway.containers.values())


async def test_reconcile_never_fails_a_job_on_a_docker_error() -> None:
    orch, gateway, store = _orchestrator()
    await _ready(orch)
    job_id = _orphan_job(store)
    gateway.fail.add("list")
    assert not await orch.reconcile()
    await orch.tick()  # still needed, retried on the next tick
    assert store.jobs[job_id]["status"] == "RUNNING"
    gateway.fail.clear()
    await orch.tick()
    assert store.jobs[job_id]["status"] == "FAILED"


async def test_reattached_job_past_its_deadline_times_out() -> None:
    clock = Clock()
    clock.now = T0 + timedelta(hours=2)
    orch, gateway, store = _orchestrator(clock=clock)
    await _ready(orch)
    job_id = _orphan_job(store)
    _container(gateway, job_id, "running")
    gateway.scripts[str(job_id)] = Script(block_until_killed=True)
    assert await orch.reconcile()
    await _settle(orch)
    assert (store.jobs[job_id]["status"], store.jobs[job_id]["reason"]) == ("FAILED", TIMEOUT)


async def test_stop_leaves_running_workers_alone() -> None:
    orch, gateway, store = _orchestrator()
    await _ready(orch)
    job_id = _orphan_job(store)
    _container(gateway, job_id, "running")
    gateway.scripts[str(job_id)] = Script(block_until_killed=True)
    assert await orch.reconcile()
    await asyncio.sleep(0)
    await orch.stop()
    gateway._killed.set()  # release the fake's blocked reader thread
    assert store.jobs[job_id]["status"] == "RUNNING"
    assert gateway.removed == []
    assert gateway.killed == []


# --- Review round 1 (T-0005) ---------------------------------------------------


async def test_a_failed_finalize_keeps_the_container_for_reconciliation() -> None:
    orch, gateway, store = _orchestrator()
    await _ready(orch)
    job_id = uuid4()
    store.create = _fixed_id(store, job_id)
    gateway.scripts[str(job_id)] = Script([(STDOUT, _result(job_id).encode() + b"\n")])
    real_finalize = store.finalize
    calls = 0

    async def flaky(*args):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ConnectionError("db blip")
        await real_finalize(*args)

    store.finalize = flaky
    await orch.submit(SourceName.COINGECKO, "manual", None)
    await _settle(orch)
    assert store.jobs[job_id]["status"] == "RUNNING"
    assert gateway.removed == []  # the outcome is still in the container
    await orch.tick()  # reconciliation was requested
    await _settle(orch)
    assert (store.jobs[job_id]["status"], store.jobs[job_id]["exit_code"]) == ("SUCCESS", 0)
    assert _ingest_removed(gateway, store) == [f"c-{job_id}"]


async def test_a_stream_cut_while_running_is_followed_again() -> None:
    job, gateway, job_id = await _run(
        lambda j: Script(
            [
                (STDERR, b"first\n"),
                (STDOUT, b"half a line\n"),
                (STDOUT, _result(j).encode() + b"\n"),
            ],
            cut_once=True,
        )
    )
    assert job["status"] == "SUCCESS"
    assert gateway.follows[f"c-{job_id}"] == 2
    stored = [line["line"] for line in store_logs(gateway, job_id)]
    assert "half a line" in stored  # read again whole, not stored as a fragment
    assert "half a li" not in stored


async def test_validator_ties_vendor_url_variables_to_the_setting() -> None:
    job_id = uuid4()
    allowed = _settings(heron_allow_vendor_url_override=True, coingecko_base_url="http://stub:8080")
    spec = _spec(job_id, settings=allowed)
    with pytest.raises(LaunchSpecError):
        validate_launch_spec(spec, SETTINGS, PROJECT, NETWORKS, job_id)


# --- The dbt queue (IP-0004 T-0009) ----------------------------------------------


def _dbt_success(job_id: UUID) -> bytes:
    body = {
        "heron_result": 1,
        "status": "success",
        "job_run_id": str(job_id),
        "error": None,
        "build": {
            "counts": {"success": 5, "pass": 9},
            "nodes": 14,
            "elapsed_seconds": 3.5,
            "failed": [],
            "failed_total": 0,
        },
    }
    return json.dumps(body).encode() + b"\n"


class DbtScripts(dict):
    """Gives every dbt job a successful dbt result line, unless set otherwise."""

    def get(self, key, default=None):
        if key in self:
            return self[key]
        return Script([(STDOUT, _dbt_success(UUID(key)))])


async def test_ingestion_success_queues_and_runs_one_dbt_build() -> None:
    orch, gateway, store = _orchestrator()
    gateway.scripts = DbtScripts()
    await _ready(orch)
    ingest_id = uuid4()
    store.create = _fixed_id(store, ingest_id)
    gateway.scripts[str(ingest_id)] = Script([(STDOUT, _result(ingest_id).encode() + b"\n")])
    await orch.submit(SourceName.COINGECKO, "manual", None)
    await _settle(orch)
    [dbt_id] = [i for i, j in store.jobs.items() if j["job_type"] == "dbt"]
    dbt = store.jobs[dbt_id]
    assert (dbt["status"], dbt["trigger_type"]) == ("SUCCESS", "dag")
    assert dbt["requested_by"] == [{"job_id": str(ingest_id)}]
    assert dbt["metadata"]["result"]["build"]["counts"] == {"pass": 9, "success": 5}
    created = gateway.created[-1]
    assert created["command"] == ["python", "-m", "src.worker", "dbt"]
    assert created["network"] == "heron-test_data"
    assert ("heron-test_egress", f"c-{dbt_id}") not in gateway.connected
    assert f"c-{dbt_id}" in gateway.removed


async def test_a_failed_ingestion_queues_nothing() -> None:
    orch, gateway, store = _orchestrator()
    await _ready(orch)
    ingest_id = uuid4()
    store.create = _fixed_id(store, ingest_id)
    gateway.scripts[str(ingest_id)] = Script(
        [(STDOUT, _result(ingest_id, status="failed").encode() + b"\n")], exit_code=1
    )
    await orch.submit(SourceName.COINGECKO, "manual", None)
    await _settle(orch)
    assert [j["job_type"] for j in store.jobs.values()] == ["ingest"]


async def test_a_build_is_not_claimed_while_another_runs() -> None:
    orch, gateway, store = _orchestrator()
    await _ready(orch)
    running = store._enqueue({"user_id": "a"}, "manual", None).job_id
    store.jobs[running].update(status="RUNNING", name="heron-test-job-worker-x")
    queued = store._enqueue({"user_id": "b"}, "manual", None).job_id
    assert await orch.check_dbt_queue() is None
    assert store.jobs[queued]["status"] == "PENDING"
    assert gateway.created == []


async def test_reconciliation_leaves_a_queued_build_alone_on_every_pass() -> None:
    orch, _, store = _orchestrator()
    await _ready(orch)
    queued = store._enqueue({"job_id": "x"}, "dag", None).job_id
    for _ in range(3):  # D34: passes can repeat
        assert await orch._reconcile()
        assert store.jobs[queued]["status"] == "PENDING"


async def test_after_a_restart_the_queued_build_is_launched() -> None:
    store = FakeStore()
    queued = store._enqueue({"job_id": "x"}, "dag", None).job_id
    orch, gateway, store = _orchestrator(store=store)
    gateway.scripts = DbtScripts()
    await orch.tick()  # prepare, reconcile, then check the queue
    await _settle(orch)
    assert store.jobs[queued]["status"] == "SUCCESS"


async def test_a_running_build_with_no_container_is_failed_and_not_retried() -> None:
    store = FakeStore()
    lost = store._enqueue({"job_id": "x"}, "dag", None).job_id
    store.jobs[lost].update(status="RUNNING", started_at=T0)
    orch, gateway, store = _orchestrator(store=store)
    await _ready(orch)
    assert await orch.reconcile()
    await _settle(orch)
    assert (store.jobs[lost]["status"], store.jobs[lost]["reason"]) == ("FAILED", CONTAINER_LOST)
    assert gateway.created == []  # never relaunched


async def test_a_dbt_launch_failure_is_final_and_the_next_build_still_runs() -> None:
    orch, gateway, store = _orchestrator()
    gateway.scripts = DbtScripts()
    await _ready(orch)
    first = store._enqueue({"user_id": "a"}, "manual", None).job_id
    original_create = gateway.create_container

    def create_once_failing(kwargs: dict) -> str:
        if kwargs["labels"]["heron.job_run_id"] == str(first):
            # A build is queued while the first one launches, then Docker refuses.
            store._enqueue({"user_id": "b"}, "manual", None)
            raise RuntimeError(f"docker said no; {DBT}")
        return original_create(kwargs)

    gateway.create_container = create_once_failing
    assert await orch.check_dbt_queue() == first
    await _settle(orch)
    assert (store.jobs[first]["status"], store.jobs[first]["reason"]) == ("FAILED", LAUNCH_FAILED)
    [second] = [i for i, j in store.jobs.items() if j["job_type"] == "dbt" and i != first]
    assert store.jobs[second]["status"] == "SUCCESS"  # launched after the failure


async def test_a_queued_build_waits_while_docker_is_down() -> None:
    orch, gateway, store = _orchestrator()
    await _ready(orch)
    queued = store._enqueue({"job_id": "x"}, "dag", None).job_id
    gateway.fail.add("ping")
    assert await orch.check_dbt_queue() is None
    assert store.jobs[queued]["status"] == "PENDING"


async def test_manual_enqueue_needs_the_launcher() -> None:
    orch, gateway, store = _orchestrator()
    with pytest.raises(OrchestratorUnavailable):
        await orch.enqueue_dbt(uuid4())
    await _ready(orch)
    gateway.scripts = DbtScripts()
    first = await orch.enqueue_dbt(uuid4())
    assert first.coalesced is False
    await _settle(orch)
    assert store.jobs[first.job_id]["status"] == "SUCCESS"


async def test_a_dbt_worker_secret_in_its_result_never_reaches_the_job() -> None:
    orch, gateway, store = _orchestrator()
    await _ready(orch)
    queued = store._enqueue({"job_id": "x"}, "dag", None).job_id
    line = json.loads(_dbt_success(queued))
    line["build"]["failed"] = [f"model.heron.{DBT}"]
    line["build"]["message"] = DBT
    gateway.scripts[str(queued)] = Script(
        [(STDERR, f"dbt says {DBT}\n".encode()), (STDOUT, json.dumps(line).encode() + b"\n")]
    )
    await orch.check_dbt_queue()
    await _settle(orch)
    job = store.jobs[queued]
    assert job["status"] == "SUCCESS"
    assert DBT not in json.dumps(job["metadata"])
    assert DBT not in "".join(entry["line"] for entry in store.logs[queued])


@pytest.mark.parametrize("state", ["running", "exited"])
async def test_a_reattached_dbt_job_is_parsed_as_dbt(state) -> None:
    store = FakeStore()
    job_id = store._enqueue({"job_id": "x"}, "dag", None).job_id
    name = f"heron-test-job-worker-{job_id}"
    store.jobs[job_id].update(status="RUNNING", started_at=T0, name=name)
    orch, gateway, store = _orchestrator(store=store)
    await _ready(orch)
    _container(gateway, job_id, state)
    gateway.scripts[str(job_id)] = Script([(STDOUT, _dbt_success(job_id))])
    assert await orch.reconcile()
    await _settle(orch)
    job = store.jobs[job_id]
    assert (job["status"], job["reason"]) == ("SUCCESS", None)  # not invalid_result
    assert job["metadata"]["result"]["build"]["nodes"] == 14


async def test_no_queue_check_starts_after_stop() -> None:
    orch, _, _ = _orchestrator()
    await _ready(orch)
    await orch.stop()
    orch._schedule_queue_check()
    assert orch._queue_checks == set()


def test_dbt_result_accepts_every_worker_status_key() -> None:
    job_id = uuid4()
    counts = {"no-op": 1, "partial success": 1, "other": 1, "success": 2}
    parsed = parse_dbt_result(_dbt_line(job_id, build_counts=counts), job_id, DBT_REDACTOR)
    assert parsed is not None and parsed["build"]["counts"] == counts
