"""Ephemeral worker orchestration (D4, D7, D11, D14, D17, D18).

The orchestrator turns a job request into one hardened worker container and
follows it to a final status:

1. ``submit()`` checks that this backend holds the coordinator lock and Docker
   is ready, that the source has an active mapping, and inserts a ``PENDING``
   row in ``audit.job_runs`` (a partial unique index refuses a second active
   job per source).
2. ``_launch()`` builds the container from the fixed template, checks it with
   ``validate_launch_spec()`` (fail closed), creates it on ``data``, connects
   ``egress``, starts it, and marks the job ``RUNNING``.
3. ``_monitor()`` follows the container's logs, writes redacted, capped lines
   to ``audit.job_logs``, kills the container at the timeout, reads the exit
   code and the last stdout line (the worker's result), finalizes the job, and
   removes the container.

Startup reconciliation re-attaches running containers, finalizes exited ones
from their logs, and fails jobs whose container Docker confirms is gone. A
Docker error never marks a job ``FAILED``: the step is retried.

dbt jobs (IP-0004 D-a, D-b) form a coalescing queue in ``audit.job_runs``: at
most one ``PENDING`` and one ``RUNNING`` dbt job. An ingestion ``SUCCESS`` and
its dbt enqueue are one transaction; a manual trigger enqueues too. Enqueue
and claim serialize on a transaction-scoped advisory lock. ``check_dbt_queue()``
moves the ``PENDING`` job to ``RUNNING`` before it creates the container, so a
later ingestion queues a new build instead of joining one that may already
have read its data. A queued dbt job (``PENDING``, no container) is never
failed by reconciliation. Launch failures and lost dbt containers are not
retried.

Nothing here logs or returns a container's environment, the launch spec, or
exception text from Docker or the database; only exception type names.
"""

import asyncio
import contextlib
import json
import logging
import math
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from src.core.config import Settings
from src.core.docker_gateway import (
    JOB_RUN_LABEL,
    JOB_TYPE_LABEL,
    MANAGED_LABEL,
    PROJECT_LABEL,
    STDERR,
    STDOUT,
    ContainerInfo,
    DockerGateway,
)
from src.core.redaction import Redactor
from src.sources import CATALOGUE_SOURCES, SourceName

logger = logging.getLogger(__name__)

JOB_TYPE_INGEST: Final = "ingest"
JOB_TYPE_DBT: Final = "dbt"
WORKER_USER: Final = "10001:10001"
WORKER_COMMAND: Final = ("python", "-m", "src.worker", "ingest")
DBT_WORKER_COMMAND: Final = ("python", "-m", "src.worker", "dbt")
TMPFS: Final = {"/tmp": "rw,noexec,nosuid,nodev,size=64m"}  # noqa: S108 - container path
MEMORY_LIMIT: Final = 512 * 1024 * 1024
NANO_CPUS: Final = 1_000_000_000
PIDS_LIMIT: Final = 256
WORKSPACE_MOUNT: Final = "/app"

MAX_LOG_LINES: Final = 50_000
LOG_TRUNCATED_LINE: Final = f"[log truncated: more than {MAX_LOG_LINES} lines]"
MAX_PARTIAL_LINE_BYTES: Final = 1024 * 1024  # a longer line is cut into pieces
MAX_RESULT_CHARS: Final = 1024 * 1024
MAX_RESULT_ASSETS: Final = 1000
MAX_RESULT_TEXT: Final = 200
LOG_BATCH_LINES: Final = 500
LOG_FLUSH_SECONDS: Final = 1.0
MAINTENANCE_INTERVAL_SECONDS: Final = 30.0
DOCKER_PING_TIMEOUT_SECONDS: Final = 5.0
KILL_RETRY_SECONDS: Final = 30.0
REFOLLOW_DELAY_SECONDS: Final = 1.0

# The only variables a worker may receive (D17). COINGECKO_* only for coingecko.
WORKER_ENV_BASE: Final = frozenset(
    {
        "DB_HOST",
        "DB_PORT",
        "DB_NAME",
        "INGEST_WRITER_PASSWORD",
        "HERON_JOB_RUN_ID",
        "HERON_SOURCE",
        "HERON_LOOKBACK_DAYS",
        "HOME",
        "XDG_CACHE_HOME",
    }
)
WORKER_ENV_COINGECKO: Final = frozenset(
    {"COINGECKO_API_KEY", "COINGECKO_BASE_URL", "HERON_ALLOW_VENDOR_URL_OVERRIDE"}
)
# A dbt worker's whole environment (IP-0004): dbt_transformer only, no vendor key.
WORKER_ENV_DBT: Final = frozenset(
    {
        "DB_HOST",
        "DB_PORT",
        "DB_NAME",
        "DBT_ENV_SECRET_TRANSFORMER_PASSWORD",
        "HERON_JOB_RUN_ID",
        "DBT_PROFILES_DIR",
        "DBT_TARGET_PATH",
        "DBT_LOG_PATH",
        "HOME",
    }
)
DBT_PATHS: Final = {
    "DBT_PROFILES_DIR": WORKSPACE_MOUNT,
    "DBT_TARGET_PATH": "/tmp/dbt/target",  # noqa: S108 - the worker's tmpfs
    "DBT_LOG_PATH": "/tmp/dbt/logs",  # noqa: S108
}
CREATE_KWARGS: Final = frozenset(
    {
        "image",
        "command",
        "name",
        "environment",
        "labels",
        "user",
        "privileged",
        "cap_drop",
        "security_opt",
        "read_only",
        "tmpfs",
        "mem_limit",
        "memswap_limit",
        "nano_cpus",
        "pids_limit",
        "auto_remove",
        "network",
        "detach",
        "tty",
        "stdin_open",
        "volumes",
    }
)

PENDING: Final = "PENDING"
RUNNING: Final = "RUNNING"
SUCCESS: Final = "SUCCESS"
FAILED: Final = "FAILED"
WORKER_FAILED: Final = "worker_failed"
INVALID_RESULT: Final = "invalid_result"
TIMEOUT: Final = "timeout"
LAUNCH_FAILED: Final = "launch_failed"
CONTAINER_LOST: Final = "orchestrator_restarted_or_container_lost"
ONE_ACTIVE_INDEX: Final = "job_runs_one_active_per_source"
# pg_advisory_xact_lock key of the dbt queue: "herondbt" as a bigint.
DBT_QUEUE_LOCK_KEY: Final = int.from_bytes(b"herondbt", "big")
MAX_DBT_REQUESTERS: Final = 100


class OrchestratorUnavailable(RuntimeError):
    """Docker, the networks, or the coordinator lock are not ready (503)."""


class NoActiveMappings(RuntimeError):
    """The source has no active asset mapping (409)."""


class JobAlreadyActive(RuntimeError):
    """The source already has a PENDING or RUNNING job (409)."""


class LaunchSpecError(ValueError):
    """The built launch spec is outside the fixed template (fail closed)."""


class DockerStreamError(RuntimeError):
    """Docker failed while following a container; the job is left for reconciliation."""


# --- Launch template ---------------------------------------------------------


@dataclass(frozen=True)
class Networks:
    data: str
    egress: str


@dataclass(frozen=True)
class LaunchSpec:
    """docker-py ``containers.create`` kwargs plus networks connected before start."""

    create: dict[str, Any]
    connect: tuple[str, ...]


def container_name(project: str, job_id: UUID) -> str:
    return f"{project}-job-worker-{job_id}"


def worker_environment(
    settings: Settings, source: SourceName, job_id: UUID, days: int
) -> dict[str, str]:
    """The worker's whole environment, from an explicit list (D17)."""
    env = {
        "DB_HOST": settings.db_host,
        "DB_PORT": str(settings.db_port),
        "DB_NAME": settings.db_name,
        "INGEST_WRITER_PASSWORD": settings.ingest_writer_password.get_secret_value(),
        "HERON_JOB_RUN_ID": str(job_id),
        "HERON_SOURCE": source.value,
        "HERON_LOOKBACK_DAYS": str(days),
        "HOME": "/tmp",  # noqa: S108 - the worker's tmpfs
        "XDG_CACHE_HOME": "/tmp",  # noqa: S108
    }
    if source is SourceName.COINGECKO:
        key = settings.coingecko_api_key.get_secret_value()
        if key:
            env["COINGECKO_API_KEY"] = key
        if settings.heron_allow_vendor_url_override and settings.coingecko_base_url:
            env["HERON_ALLOW_VENDOR_URL_OVERRIDE"] = "true"
            env["COINGECKO_BASE_URL"] = settings.coingecko_base_url
    return env


def dbt_worker_environment(settings: Settings, job_id: UUID) -> dict[str, str]:
    """A dbt worker's whole environment, from an explicit list (IP-0004)."""
    return {
        "DB_HOST": settings.db_host,
        "DB_PORT": str(settings.db_port),
        "DB_NAME": settings.db_name,
        "DBT_ENV_SECRET_TRANSFORMER_PASSWORD": settings.dbt_transformer_password.get_secret_value(),
        "HERON_JOB_RUN_ID": str(job_id),
        **DBT_PATHS,
        "HOME": "/tmp",  # noqa: S108 - the worker's tmpfs
    }


def worker_labels(project: str, job_id: UUID, job_type: str = JOB_TYPE_INGEST) -> dict[str, str]:
    return {
        MANAGED_LABEL: "true",
        JOB_RUN_LABEL: str(job_id),
        JOB_TYPE_LABEL: job_type,
        PROJECT_LABEL: project,
    }


def build_launch_spec(
    settings: Settings,
    project: str,
    networks: Networks,
    job_id: UUID,
    source: SourceName,
    days: int,
) -> LaunchSpec:
    """An ingestion worker: data, then egress for the vendor (D18)."""
    create = _create_kwargs(
        settings,
        project,
        networks,
        job_id,
        WORKER_COMMAND,
        worker_environment(settings, source, job_id, days),
        JOB_TYPE_INGEST,
    )
    return LaunchSpec(create=create, connect=(networks.egress,))


def build_dbt_launch_spec(
    settings: Settings, project: str, networks: Networks, job_id: UUID
) -> LaunchSpec:
    """A dbt worker: the data network only, never egress (D18, IP-0004)."""
    create = _create_kwargs(
        settings,
        project,
        networks,
        job_id,
        DBT_WORKER_COMMAND,
        dbt_worker_environment(settings, job_id),
        JOB_TYPE_DBT,
    )
    return LaunchSpec(create=create, connect=())


def _create_kwargs(
    settings: Settings,
    project: str,
    networks: Networks,
    job_id: UUID,
    command: tuple[str, ...],
    environment: dict[str, str],
    job_type: str,
) -> dict[str, Any]:
    create: dict[str, Any] = {
        "image": settings.worker_image_name,
        "command": list(command),
        "name": container_name(project, job_id),
        "environment": environment,
        "labels": worker_labels(project, job_id, job_type),
        "user": WORKER_USER,
        "privileged": False,
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges"],
        "read_only": True,
        "tmpfs": dict(TMPFS),
        "mem_limit": MEMORY_LIMIT,
        "memswap_limit": MEMORY_LIMIT,
        "nano_cpus": NANO_CPUS,
        "pids_limit": PIDS_LIMIT,
        "auto_remove": False,
        "network": networks.data,
        "detach": True,
        "tty": False,  # a TTY would merge stdout and stderr
        "stdin_open": False,
    }
    if settings.dev_workspace_path:
        create["volumes"] = {settings.dev_workspace_path: {"bind": WORKSPACE_MOUNT, "mode": "ro"}}
    return create


def _require(condition: bool, what: str) -> None:
    if not condition:
        raise LaunchSpecError(what)


def validate_launch_spec(
    spec: LaunchSpec,
    settings: Settings,
    project: str,
    networks: Networks,
    job_id: UUID,
    job_type: str = JOB_TYPE_INGEST,
) -> None:
    """Check the built spec against its job type's fixed template; raise on any difference.

    The error names the failed rule only, never a value from the spec.
    """
    _require(job_type in (JOB_TYPE_INGEST, JOB_TYPE_DBT), "job type not allowed")
    dbt = job_type == JOB_TYPE_DBT
    create = spec.create
    _require(set(create) <= CREATE_KWARGS, "unknown docker argument")
    _require(set(CREATE_KWARGS - {"volumes"}) <= set(create), "missing docker argument")
    _require(create["image"] == settings.worker_image_name, "image not allowed")
    command = DBT_WORKER_COMMAND if dbt else WORKER_COMMAND
    _require(create["command"] == list(command), "command not allowed")
    _require(create["name"] == container_name(project, job_id), "name not allowed")
    _require(create["labels"] == worker_labels(project, job_id, job_type), "labels not allowed")
    _require(create["user"] == WORKER_USER, "user not allowed")
    _require(create["privileged"] is False, "privileged not allowed")
    _require(create["cap_drop"] == ["ALL"], "capabilities not allowed")
    _require(create["security_opt"] == ["no-new-privileges"], "security options not allowed")
    _require(create["read_only"] is True, "writable root filesystem not allowed")
    _require(create["tmpfs"] == TMPFS, "tmpfs not allowed")
    _require(create["mem_limit"] == MEMORY_LIMIT, "memory limit not allowed")
    _require(create["memswap_limit"] == MEMORY_LIMIT, "swap limit not allowed")
    _require(create["nano_cpus"] == NANO_CPUS, "cpu limit not allowed")
    _require(create["pids_limit"] == PIDS_LIMIT, "pids limit not allowed")
    _require(create["auto_remove"] is False, "auto remove not allowed")
    _require(create["detach"] is True, "attached run not allowed")
    _require(create["tty"] is False and create["stdin_open"] is False, "tty not allowed")
    _require(create["network"] == networks.data, "network not allowed")
    connect = () if dbt else (networks.egress,)
    _require(tuple(spec.connect) == connect, "networks not allowed")
    expected_volumes = (
        {settings.dev_workspace_path: {"bind": WORKSPACE_MOUNT, "mode": "ro"}}
        if settings.dev_workspace_path
        else None
    )
    _require(create.get("volumes") == expected_volumes, "mounts not allowed")
    env = create["environment"]
    _require(isinstance(env, dict), "environment not allowed")
    _require(all(isinstance(v, str) for v in env.values()), "environment not allowed")
    for name, value in (
        ("DB_HOST", settings.db_host),
        ("DB_PORT", str(settings.db_port)),
        ("DB_NAME", settings.db_name),
        ("HOME", "/tmp"),  # noqa: S108 - the worker's tmpfs
        ("XDG_CACHE_HOME", "/tmp"),  # noqa: S108
    ):
        _require(env.get(name, value) == value, "environment not allowed")
    if dbt:
        # Exactly the dbt list: no ingestion password, no vendor key (D17).
        _require(set(env) == WORKER_ENV_DBT, "environment not allowed")
        _require(env["HERON_JOB_RUN_ID"] == str(job_id), "environment not allowed")
        _require(all(env[k] == v for k, v in DBT_PATHS.items()), "environment not allowed")
        _require(
            env["DBT_ENV_SECRET_TRANSFORMER_PASSWORD"]
            == settings.dbt_transformer_password.get_secret_value(),
            "environment not allowed",
        )
        _require(
            not set(env.values()) & _other_secrets(settings, keep="dbt"),
            "environment not allowed",
        )
        return
    keep = "coingecko" if env.get("HERON_SOURCE") == SourceName.COINGECKO.value else "ingest"
    _require(
        not set(env.values()) & _other_secrets(settings, keep=keep),
        "environment not allowed",
    )
    allowed_env = WORKER_ENV_BASE
    if env.get("HERON_SOURCE") == SourceName.COINGECKO.value:
        allowed_env = allowed_env | {"COINGECKO_API_KEY"}
        if settings.heron_allow_vendor_url_override:
            allowed_env = allowed_env | WORKER_ENV_COINGECKO
    _require(set(env) <= allowed_env, "environment not allowed")
    _require(WORKER_ENV_BASE - {"HOME", "XDG_CACHE_HOME"} <= set(env), "environment incomplete")
    _require(env["HERON_JOB_RUN_ID"] == str(job_id), "environment not allowed")


def _other_secrets(settings: Settings, keep: str) -> set[str]:
    """Every secret the backend holds except the worker's own credentials.

    ``keep``: ``ingest`` (any ingestion worker), ``coingecko`` (adds the vendor
    key) or ``dbt``.
    """
    ingest = settings.ingest_writer_password.get_secret_value()
    own = {
        "ingest": {ingest},
        "coingecko": {ingest, settings.coingecko_api_key.get_secret_value()},
        "dbt": {settings.dbt_transformer_password.get_secret_value()},
    }[keep]
    return {value for value in _secret_values(settings) if value} - own


# --- Log capture and the result line -----------------------------------------


@dataclass
class LogCapture:
    """Turns multiplexed frames into numbered, redacted, capped log lines.

    Lines are numbered from 1 in arrival order across both streams. Lines up to
    ``skip_seq`` are already stored (re-attach) and are not queued again. After
    ``MAX_LOG_LINES`` one truncation marker is stored and later lines are only
    counted. The last non-empty stdout line is always kept, unredacted and
    uncapped by the line limit, because it is the worker's result.
    """

    redactor: Redactor
    skip_seq: int = 0
    max_lines: int = MAX_LOG_LINES
    seq: int = 0
    last_stdout: str | None = None
    pending: list[dict[str, Any]] = field(default_factory=list)
    _buffers: dict[int, bytearray] = field(default_factory=dict)

    def feed(self, stream: int, data: bytes) -> None:
        stream = STDOUT if stream == STDOUT else STDERR
        buffer = self._buffers.setdefault(stream, bytearray())
        buffer.extend(data)
        while (end := buffer.find(b"\n")) >= 0:
            line = bytes(buffer[:end])
            del buffer[: end + 1]
            self._line(stream, line)
        if len(buffer) > MAX_PARTIAL_LINE_BYTES:
            line = bytes(buffer)
            buffer.clear()
            self._line(stream, line)

    def close(self) -> None:
        for stream, buffer in self._buffers.items():
            if buffer:
                line = bytes(buffer)
                buffer.clear()
                self._line(stream, line)

    def _line(self, stream: int, raw: bytes) -> None:
        line = raw.decode("utf-8", errors="replace").rstrip("\r")
        if stream == STDOUT and line.strip():
            self.last_stdout = line
        self.seq += 1
        if self.seq <= self.skip_seq:
            return
        name = "stdout" if stream == STDOUT else "stderr"
        if self.seq <= self.max_lines:
            self.pending.append(
                {"seq": self.seq, "stream": name, "line": self.redactor.clean(line)}
            )
        elif self.seq == self.max_lines + 1:
            self.pending.append({"seq": self.seq, "stream": "stderr", "line": LOG_TRUNCATED_LINE})

    def take(self) -> list[dict[str, Any]]:
        lines, self.pending = self.pending, []
        return lines


_ASSET_STATUSES: Final = frozenset({"loaded", "fetched", "failed", "not_run"})
_CODE: Final = re.compile(r"[a-z][a-z0-9_]{0,63}")


def _reject_constant(name: str) -> Any:
    raise ValueError(name)  # NaN and Infinity are not valid JSON


def _text(value: Any, redactor: Redactor) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError
    # Lone surrogates cannot be stored in jsonb.
    value = value.encode("utf-8", errors="replace").decode("utf-8")
    return redactor.clean(value)[:MAX_RESULT_TEXT]


def _count(value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise TypeError
    return value


def _code(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _CODE.fullmatch(value):
        raise TypeError
    return value


def parse_result(line: str | None, job_id: UUID, redactor: Redactor) -> dict[str, Any] | None:
    """The worker's result as a fixed-shape dict, or None if the line is invalid.

    Only known keys are kept, so the stored metadata can never carry anything
    the worker contract does not define.
    """
    if not line or len(line) > MAX_RESULT_CHARS:
        return None
    try:
        body = json.loads(line, parse_constant=_reject_constant)
        if not isinstance(body, dict) or body.get("heron_result") != 1:
            return None
        if body.get("status") not in {"success", "failed"}:
            return None
        if body.get("job_run_id") != str(job_id):
            return None
        window = body.get("window")
        if window is not None:
            if not isinstance(window, dict):
                return None
            window = {
                "days": _count(window.get("days")),
                "start": _text(window.get("start"), redactor),
                "end_exclusive": _text(window.get("end_exclusive"), redactor),
            }
        assets = body.get("assets")
        if not isinstance(assets, list) or len(assets) > MAX_RESULT_ASSETS:
            return None
        clean_assets = []
        for asset in assets:
            if not isinstance(asset, dict) or asset.get("status") not in _ASSET_STATUSES:
                return None
            clean_assets.append(
                {
                    "symbol": _text(asset.get("symbol"), redactor),
                    "external_id": _text(asset.get("external_id"), redactor),
                    "status": asset["status"],
                    "points": _count(asset.get("points", 0)),
                    "nul_stripped": _count(asset.get("nul_stripped", 0)),
                    "error": _code(asset.get("error")),
                }
            )
        catalogues = body.get("catalogues", [])
        if not isinstance(catalogues, list) or len(catalogues) > MAX_RESULT_ASSETS:
            return None
        clean_catalogues = []
        for catalogue in catalogues:
            if not isinstance(catalogue, dict) or catalogue.get("status") not in _ASSET_STATUSES:
                return None
            clean_catalogues.append(
                {
                    "table": _text(catalogue.get("table"), redactor),
                    "status": catalogue["status"],
                    "rows": _count(catalogue.get("rows", 0)),
                    "nul_stripped": _count(catalogue.get("nul_stripped", 0)),
                    "error": _code(catalogue.get("error")),
                }
            )
        return {
            "status": body["status"],
            "source": _text(body.get("source"), redactor),
            "window": window,
            "rows_written": _count(body.get("rows_written")),
            "error": _code(body.get("error")),
            "assets": clean_assets,
            "catalogues": clean_catalogues,
        }
    except TypeError, ValueError:
        return None


_DBT_COUNT_KEYS: Final = frozenset(
    {
        "success",
        "error",
        "fail",
        "warn",
        "pass",
        "skipped",
        "runtime error",
        "no-op",
        "partial success",
        "other",
    }
)
# A dbt unique_id: resource type, package, dotted name (same rule as src.worker).
_UNIQUE_ID: Final = re.compile(
    r"(?:model|test|seed|snapshot|source|unit_test|operation|analysis|exposure|metric"
    r"|semantic_model|saved_query)\.[A-Za-z0-9_]{1,128}\.[A-Za-z0-9_.\-]{1,255}"
)
MAX_DBT_FAILED_IDS: Final = 50
_FRESHNESS_COUNT_KEYS: Final = frozenset({"pass", "warn", "error", "runtime error", "other"})
FRESHNESS_UNAVAILABLE: Final = {"status": "unavailable"}


def parse_freshness(freshness: Any, redactor: Redactor) -> dict[str, Any] | None:
    """The worker's freshness report in its fixed shape (IP-0005 D-e).

    ``None`` stays ``None`` (no check ran). Anything that does not fit the
    shape becomes ``{"status": "unavailable"}``: freshness is warn only and must
    never turn a valid result into an invalid one.
    """
    if freshness is None:
        return None
    if not isinstance(freshness, dict) or freshness.get("status") != "checked":
        return dict(FRESHNESS_UNAVAILABLE)
    counts = freshness.get("counts")
    stale = freshness.get("stale")
    if (
        not isinstance(counts, dict)
        or set(counts) - _FRESHNESS_COUNT_KEYS
        or not isinstance(stale, list)
        or len(stale) > MAX_DBT_FAILED_IDS
        or not all(
            isinstance(i, str) and i.startswith("source.") and _UNIQUE_ID.fullmatch(i)
            for i in stale
        )
    ):
        return dict(FRESHNESS_UNAVAILABLE)
    try:
        clean_counts = {key: _count(value) for key, value in sorted(counts.items())}
    except TypeError, ValueError:
        return dict(FRESHNESS_UNAVAILABLE)
    return {
        "status": "checked",
        "counts": clean_counts,
        # Defense in depth: an id that holds a known secret is dropped.
        "stale": [i for i in stale if redactor.redact(i) == i],
    }


def parse_dbt_result(line: str | None, job_id: UUID, redactor: Redactor) -> dict[str, Any] | None:
    """A dbt worker's result as a fixed-shape dict, or None if the line is invalid.

    Only counts, the elapsed time and failed node ids (unique_id shape, at most
    50) are kept: never dbt messages or SQL (IP-0004 dbt worker contract).
    The freshness report (IP-0005) keeps only counts and source ids.
    """
    if not line or len(line) > MAX_RESULT_CHARS:
        return None
    try:
        body = json.loads(line, parse_constant=_reject_constant)
        if not isinstance(body, dict) or body.get("heron_result") != 1:
            return None
        if body.get("status") not in {"success", "failed"}:
            return None
        if body.get("job_run_id") != str(job_id):
            return None
        build = body.get("build")
        clean_build = None
        if build is not None:
            if not isinstance(build, dict):
                return None
            counts = build.get("counts")
            failed = build.get("failed")
            if not isinstance(counts, dict) or set(counts) - _DBT_COUNT_KEYS:
                return None
            if not isinstance(failed, list) or len(failed) > MAX_DBT_FAILED_IDS:
                return None
            if not all(isinstance(i, str) and _UNIQUE_ID.fullmatch(i) for i in failed):
                return None
            # Defense in depth: an id that holds a known secret is dropped.
            failed = [i for i in failed if redactor.redact(i) == i]
            elapsed = build.get("elapsed_seconds")
            if elapsed is not None and (
                isinstance(elapsed, bool)
                or not isinstance(elapsed, (int, float))
                or not math.isfinite(elapsed)
                or elapsed < 0
            ):
                return None
            clean_build = {
                "counts": {key: _count(value) for key, value in sorted(counts.items())},
                "nodes": _count(build.get("nodes", 0)),
                "elapsed_seconds": elapsed,
                "failed": list(failed),
                "failed_total": _count(build.get("failed_total", 0)),
            }
        if body["status"] == "success" and clean_build is None:
            return None
        return {
            "status": body["status"],
            "error": _code(body.get("error")),
            "build": clean_build,
            "freshness": parse_freshness(body.get("freshness"), redactor),
        }
    except ValueError, TypeError:
        return None


def decide(exit_code: int | None, result: dict | None, timed_out: bool) -> tuple[str, str | None]:
    """Final (status, failure_reason). SUCCESS only on exit 0 with a success result."""
    if timed_out:
        return FAILED, TIMEOUT
    if result is None:
        return FAILED, INVALID_RESULT
    if exit_code == 0 and result["status"] == "success":
        return SUCCESS, None
    if exit_code == 0:  # exit 0 with a failed result breaks the contract
        return FAILED, INVALID_RESULT
    return FAILED, WORKER_FAILED


# --- Job records ------------------------------------------------------------


@dataclass(frozen=True)
class ActiveJob:
    id: UUID
    status: str
    started_at: datetime | None
    max_seq: int
    job_type: str = JOB_TYPE_INGEST
    container_name: str | None = None

    @property
    def queued_dbt(self) -> bool:
        """A dbt job waiting in the queue: never launched, so it has no container."""
        return self.job_type == JOB_TYPE_DBT and self.status == PENDING and not self.container_name


@dataclass(frozen=True)
class Enqueued:
    job_id: UUID
    coalesced: bool  # joined the existing PENDING dbt job


class JobStore:
    """``audit.job_runs`` and ``audit.job_logs`` access, as ``app_writer``."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def create(
        self, source: SourceName, trigger_type: str, triggered_by: UUID | None, days: int
    ) -> UUID:
        try:
            async with self._engine.begin() as conn:
                if source not in CATALOGUE_SOURCES:
                    mappings = await conn.scalar(
                        text(
                            "SELECT count(*) FROM config.asset_source_mappings m "
                            "JOIN config.tracked_assets a ON a.id = m.asset_id "
                            "WHERE m.source_name = :source AND m.is_active AND a.is_active"
                        ),
                        {"source": source.value},
                    )
                    if not mappings:
                        raise NoActiveMappings
                return await conn.scalar(
                    text(
                        "INSERT INTO audit.job_runs "
                        "(job_type, source_name, status, trigger_type, triggered_by, args) "
                        "VALUES ('ingest', :source, 'PENDING', :trigger, :user, "
                        "CAST(:args AS jsonb)) RETURNING id"
                    ),
                    {
                        "source": source.value,
                        "trigger": trigger_type,
                        "user": triggered_by,
                        "args": json.dumps({"days": days}),
                    },
                )
        except IntegrityError as exc:
            if ONE_ACTIVE_INDEX in str(exc.orig):
                raise JobAlreadyActive from None
            raise

    async def mark_running(self, job_id: UUID, started_at: datetime, name: str) -> None:
        """Record the container; a claimed dbt job is already RUNNING."""
        async with self._engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE audit.job_runs SET status = 'RUNNING', "
                    "started_at = coalesce(started_at, :now), "
                    "container_name = coalesce(container_name, :name) "
                    "WHERE id = :id AND status IN ('PENDING', 'RUNNING')"
                ),
                {"now": started_at, "name": name, "id": job_id},
            )

    async def enqueue_dbt(self, trigger_type: str, triggered_by: UUID | None) -> Enqueued:
        """Queue a dbt build for a manual trigger (D-e)."""
        requester = {"user_id": str(triggered_by)} if triggered_by else {"trigger": trigger_type}
        async with self._engine.begin() as conn:
            return await _enqueue_dbt(conn, requester, trigger_type, triggered_by)

    async def claim_dbt(self) -> UUID | None:
        """Move the PENDING dbt job to RUNNING when no dbt job runs (D-b)."""
        async with self._engine.begin() as conn:
            await _lock_dbt_queue(conn)
            running = await conn.scalar(
                text(
                    "SELECT count(*) FROM audit.job_runs "
                    "WHERE job_type = 'dbt' AND status = 'RUNNING'"
                )
            )
            if running:
                return None
            return await conn.scalar(
                text(
                    "UPDATE audit.job_runs SET status = 'RUNNING', started_at = now() "
                    "WHERE job_type = 'dbt' AND status = 'PENDING' RETURNING id"
                )
            )

    async def append_logs(self, job_id: UUID, lines: list[dict[str, Any]]) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO audit.job_logs (job_run_id, seq, stream, line) "
                    "VALUES (:job, :seq, :stream, :line) "
                    "ON CONFLICT (job_run_id, seq) DO NOTHING"
                ),
                [{"job": job_id, **line} for line in lines],
            )

    async def finalize(
        self,
        job_id: UUID,
        status: str,
        reason: str | None,
        exit_code: int | None,
        metadata: dict[str, Any],
    ) -> None:
        """Store the final status. An ingestion SUCCESS enqueues a dbt build in
        the same transaction (D-a), whether the job ends live or in
        reconciliation."""
        async with self._engine.begin() as conn:
            job_type = await conn.scalar(
                text(
                    "UPDATE audit.job_runs SET status = :status, failure_reason = :reason, "
                    "exit_code = :exit_code, metadata = metadata || CAST(:metadata AS jsonb), "
                    "finished_at = now() "
                    "WHERE id = :id AND status IN ('PENDING', 'RUNNING') RETURNING job_type"
                ),
                {
                    "status": status,
                    "reason": reason,
                    "exit_code": exit_code,
                    "metadata": json.dumps(metadata, allow_nan=False),
                    "id": job_id,
                },
            )
            if job_type == JOB_TYPE_INGEST and status == SUCCESS:
                await _enqueue_dbt(conn, {"job_id": str(job_id)}, "dag", None)

    async def active(self) -> list[ActiveJob]:
        async with self._engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT j.id, j.status, j.started_at, "
                        "coalesce((SELECT max(seq) FROM audit.job_logs l "
                        "WHERE l.job_run_id = j.id), 0), j.job_type, j.container_name "
                        "FROM audit.job_runs j WHERE j.status IN ('PENDING', 'RUNNING')"
                    )
                )
            ).all()
        return [ActiveJob(*row) for row in rows]


async def _lock_dbt_queue(conn: Any) -> None:
    """Serialize enqueue and claim until the caller's transaction ends."""
    await conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": DBT_QUEUE_LOCK_KEY})


async def _enqueue_dbt(
    conn: Any, requester: dict[str, str], trigger_type: str, triggered_by: UUID | None
) -> Enqueued:
    """Join the PENDING dbt job or create one, in the caller's transaction (D-a).

    The first requester sets the row's trigger_type and triggered_by. Up to
    MAX_DBT_REQUESTERS requesters are listed; requested_count counts them all.
    """
    await _lock_dbt_queue(conn)
    pending = await conn.scalar(
        text(
            "UPDATE audit.job_runs SET args = jsonb_set("
            "  CASE WHEN jsonb_array_length(coalesce(args -> 'requested_by', '[]'::jsonb)) < :cap"
            "    THEN jsonb_set(args, '{requested_by}',"
            "      coalesce(args -> 'requested_by', '[]'::jsonb) || CAST(:requester AS jsonb))"
            "    ELSE args END,"
            "  '{requested_count}',"
            "  to_jsonb(coalesce((args ->> 'requested_count')::int, 0) + 1)) "
            "WHERE job_type = 'dbt' AND status = 'PENDING' RETURNING id"
        ),
        {"cap": MAX_DBT_REQUESTERS, "requester": json.dumps([requester])},
    )
    if pending is not None:
        return Enqueued(pending, coalesced=True)
    created = await conn.scalar(
        text(
            "INSERT INTO audit.job_runs "
            "(job_type, source_name, status, trigger_type, triggered_by, args) "
            "VALUES ('dbt', NULL, 'PENDING', :trigger, :user, CAST(:args AS jsonb)) RETURNING id"
        ),
        {
            "trigger": trigger_type,
            "user": triggered_by,
            "args": json.dumps({"requested_by": [requester], "requested_count": 1}),
        },
    )
    return Enqueued(created, coalesced=False)


# --- The orchestrator --------------------------------------------------------


_END: Final = object()


@dataclass
class _Monitor:
    job_id: UUID
    container_id: str
    skip_seq: int
    deadline: datetime | None  # None: the container has already exited
    job_type: str = JOB_TYPE_INGEST
    timed_out: bool = False
    kill_started: bool = False


class Orchestrator:
    def __init__(
        self,
        settings: Settings,
        store: JobStore,
        is_leader: Callable[[], bool],
        gateway_factory: Callable[[], DockerGateway] = DockerGateway,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._settings = settings
        self._store = store
        self._is_leader = is_leader
        self._gateway_factory = gateway_factory
        self._clock = clock
        self._gateway: DockerGateway | None = None
        self._project: str | None = None
        self._networks: Networks | None = None
        self._monitors: dict[UUID, asyncio.Task] = {}
        self._launching: set[UUID] = set()
        self._reconcile_needed = True
        self._maintenance: asyncio.Task | None = None
        self._reconcile_lock = asyncio.Lock()
        self._queue_checks: set[asyncio.Task] = set()
        self._stopping = False
        self.redactor = Redactor(_secret_values(settings))

    # -- readiness ---------------------------------------------------------

    @property
    def ready(self) -> bool:
        return self._gateway is not None and self._networks is not None

    @property
    def available(self) -> bool:
        return self._is_leader() and self.ready

    def request_reconcile(self) -> None:
        self._reconcile_needed = True

    async def _call(self, func: Callable, *args: Any) -> Any:
        return await asyncio.to_thread(func, *args)

    async def prepare(self) -> bool:
        """Connect to Docker, find the project and its networks; create egress."""
        try:
            gateway = self._gateway or await self._call(self._gateway_factory)
            self._gateway = gateway
            project = self._project or await self._call(gateway.own_compose_project)
            self._project = project
            data = await self._call(gateway.find_network, project, "data")
            if data is None or not (data.internal and data.gateway_isolated):
                logger.error("orchestrator: the data network is missing or not internal/isolated")
                self._networks = None
                return False
            egress = await self._call(gateway.find_network, project, "egress")
            if egress is None:
                egress = await self._call(gateway.create_network, project, "egress")
                logger.info("orchestrator: created the egress network")
            self._networks = Networks(data=data.name, egress=egress.name)
        except Exception as exc:
            logger.warning("orchestrator: Docker not ready (%s)", type(exc).__name__)
            self._networks = None
            return False
        logger.info("orchestrator: ready (project %s)", self._project)
        return True

    async def ping(self) -> bool:
        if self._gateway is None:
            return False
        try:
            async with asyncio.timeout(DOCKER_PING_TIMEOUT_SECONDS):
                return bool(await self._call(self._gateway.ping))
        except Exception as exc:
            logger.warning("orchestrator: Docker ping failed (%s)", type(exc).__name__)
            return False

    async def tick(self) -> None:
        """One maintenance step: get ready, then reconcile when needed."""
        if not self._is_leader():
            return
        if not self.ready and not await self.prepare():
            return
        if self._reconcile_needed and await self.reconcile():
            self._reconcile_needed = False
        await self.check_dbt_queue()  # e.g. a job queued while Docker was down

    async def _maintain(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception as exc:
                logger.error("orchestrator: maintenance failed (%s)", type(exc).__name__)
            await asyncio.sleep(MAINTENANCE_INTERVAL_SECONDS)

    def start(self) -> None:
        self._maintenance = asyncio.create_task(self._maintain(), name="heron-orchestrator")

    async def stop(self) -> None:
        """Stop following containers. Running workers keep running; the next
        backend start re-attaches them (reconciliation)."""
        self._stopping = True  # no new queue checks from here on
        tasks = [
            t
            for t in (self._maintenance, *self._monitors.values(), *self._queue_checks)
            if t is not None
        ]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        if self._gateway is not None:
            with contextlib.suppress(Exception):
                self._gateway.close()

    # -- submit and launch -------------------------------------------------

    async def submit(
        self,
        source: SourceName,
        trigger_type: str,
        triggered_by: UUID | None,
        days: int | None = None,
    ) -> UUID:
        """Create a PENDING job and launch its worker; returns the job id.

        Raises OrchestratorUnavailable (503), NoActiveMappings or
        JobAlreadyActive (409). A launch failure is recorded on the job
        (``launch_failed``), not raised.
        """
        if not self.available or not await self.ping():
            raise OrchestratorUnavailable
        days = days or self._settings.ingest_lookback_days
        job_id = await self._store.create(source, trigger_type, triggered_by, days)
        self._launching.add(job_id)
        try:
            await self._launch(job_id, source, days)
        except asyncio.CancelledError:
            # Cancelled mid-launch (request cancelled, shutdown): the next
            # reconciliation settles the job from what Docker shows.
            self.request_reconcile()
            raise
        finally:
            self._launching.discard(job_id)
        return job_id

    async def _launch(self, job_id: UUID, source: SourceName, days: int) -> None:
        gateway, project, networks = self._gateway, self._project, self._networks
        container_id: str | None = None
        try:
            if gateway is None or project is None or networks is None:
                raise OrchestratorUnavailable
            spec = build_launch_spec(self._settings, project, networks, job_id, source, days)
            validate_launch_spec(spec, self._settings, project, networks, job_id)
            container_id = await self._call(gateway.create_container, spec.create)
            for network in spec.connect:
                await self._call(gateway.connect_network, network, container_id)
            await self._call(gateway.start, container_id)
        except Exception as exc:
            logger.error("job %s: launch failed (%s)", job_id, type(exc).__name__)
            if container_id is not None and gateway is not None:
                await self._remove(container_id)
            if not await self._finalize(job_id, FAILED, LAUNCH_FAILED, None, None):
                self.request_reconcile()
            return
        started_at = self._clock()
        try:
            await self._store.mark_running(job_id, started_at, spec.create["name"])
        except Exception as exc:
            # The monitor still finalizes the job from PENDING.
            logger.error("job %s: could not mark RUNNING (%s)", job_id, type(exc).__name__)
        logger.info("job %s: started %s", job_id, spec.create["name"])
        deadline = started_at + timedelta(seconds=self._settings.job_timeout_seconds)
        self._watch(_Monitor(job_id, container_id, 0, deadline))

    # -- the dbt queue -----------------------------------------------------

    async def enqueue_dbt(self, triggered_by: UUID) -> Enqueued:
        """Queue a manual dbt build (D-e); 503 while the launcher is not ready."""
        if not self.available or not await self.ping():
            raise OrchestratorUnavailable
        enqueued = await self._store.enqueue_dbt("manual", triggered_by)
        self._schedule_queue_check()
        return enqueued

    def _schedule_queue_check(self) -> None:
        if self._stopping:
            return
        task = asyncio.create_task(self.check_dbt_queue(), name="heron-dbt-queue")
        self._queue_checks.add(task)
        task.add_done_callback(self._queue_checks.discard)

    async def check_dbt_queue(self) -> UUID | None:
        """Claim and launch the queued dbt job, if any and none runs (D-b).

        The claim and its registration as launching happen under the
        reconciliation lock, so no pass sees the claimed RUNNING job without
        its container. Returns the launched job id.
        """
        if not self.available or not await self.ping():
            return None
        async with self._reconcile_lock:
            try:
                job_id = await self._store.claim_dbt()
            except Exception as exc:
                logger.error("orchestrator: dbt queue check failed (%s)", type(exc).__name__)
                return None
            if job_id is None:
                return None
            self._launching.add(job_id)
        try:
            await self._launch_dbt(job_id)
        except asyncio.CancelledError:
            # Cancelled mid-launch (shutdown): the claimed job is RUNNING; the
            # next reconciliation re-attaches its container or fails it as lost.
            self.request_reconcile()
            raise
        finally:
            self._launching.discard(job_id)
        return job_id

    async def _launch_dbt(self, job_id: UUID) -> None:
        gateway, project, networks = self._gateway, self._project, self._networks
        container_id: str | None = None
        try:
            if gateway is None or project is None or networks is None:
                raise OrchestratorUnavailable
            spec = build_dbt_launch_spec(self._settings, project, networks, job_id)
            validate_launch_spec(spec, self._settings, project, networks, job_id, JOB_TYPE_DBT)
            container_id = await self._call(gateway.create_container, spec.create)
            for network in spec.connect:  # none: data only
                await self._call(gateway.connect_network, network, container_id)
            await self._call(gateway.start, container_id)
        except Exception as exc:
            logger.error("job %s: dbt launch failed (%s)", job_id, type(exc).__name__)
            if container_id is not None and gateway is not None:
                await self._remove(container_id)
            if not await self._finalize(job_id, FAILED, LAUNCH_FAILED, None, None):
                self.request_reconcile()
            self._schedule_queue_check()  # a build queued meanwhile still runs
            return
        started_at = self._clock()
        await self._mark_running(job_id, started_at, spec.create["name"])
        logger.info("job %s: started %s", job_id, spec.create["name"])
        deadline = started_at + timedelta(seconds=self._settings.job_timeout_seconds)
        self._watch(_Monitor(job_id, container_id, 0, deadline, JOB_TYPE_DBT))

    # -- monitoring --------------------------------------------------------

    def _watch(self, monitor: _Monitor) -> None:
        task = asyncio.create_task(self._monitor(monitor), name=f"heron-job-{monitor.job_id}")
        self._monitors[monitor.job_id] = task
        task.add_done_callback(lambda _: self._monitors.pop(monitor.job_id, None))

    async def _kill_at_deadline(self, monitor: _Monitor) -> None:
        assert monitor.deadline is not None  # noqa: S101 - set for running containers
        delay = (monitor.deadline - self._clock()).total_seconds()
        if delay > 0:
            await asyncio.sleep(delay)
        monitor.kill_started = True
        while True:
            try:
                monitor.timed_out = bool(await self._call(self._gateway.kill, monitor.container_id))
                if monitor.timed_out:
                    logger.warning("job %s: timed out, worker killed", monitor.job_id)
                return
            except Exception as exc:
                logger.warning("job %s: kill failed (%s)", monitor.job_id, type(exc).__name__)
                await asyncio.sleep(KILL_RETRY_SECONDS)

    def _start_pump(self, container_id: str, queue: asyncio.Queue) -> None:
        """Read frames in a daemon thread: a blocked read never holds up shutdown."""
        loop = asyncio.get_running_loop()
        gateway = self._gateway

        def pump() -> None:
            try:
                for frame in gateway.log_frames(container_id):
                    loop.call_soon_threadsafe(queue.put_nowait, frame)
                loop.call_soon_threadsafe(queue.put_nowait, _END)
            except BaseException as exc:
                with contextlib.suppress(RuntimeError):  # loop closed at shutdown
                    loop.call_soon_threadsafe(queue.put_nowait, exc)

        threading.Thread(target=pump, name=f"heron-logs-{container_id[:12]}", daemon=True).start()

    async def _follow(self, monitor: _Monitor, capture: LogCapture) -> None:
        queue: asyncio.Queue = asyncio.Queue()
        self._start_pump(monitor.container_id, queue)
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), LOG_FLUSH_SECONDS)
            except TimeoutError:
                await self._flush(monitor.job_id, capture)
                continue
            if item is _END:
                break
            if isinstance(item, BaseException):
                await self._flush(monitor.job_id, capture)
                raise DockerStreamError from item
            capture.feed(*item)
            if len(capture.pending) >= LOG_BATCH_LINES:
                await self._flush(monitor.job_id, capture)
        # An unfinished last line stays buffered: the caller stores it with
        # close() only once the worker has stopped.
        await self._flush(monitor.job_id, capture)

    async def _flush(self, job_id: UUID, capture: LogCapture) -> None:
        lines = capture.take()
        if not lines:
            return
        try:
            await self._store.append_logs(job_id, lines)
        except Exception as exc:
            logger.error(
                "job %s: could not store %d log lines (%s)", job_id, len(lines), type(exc).__name__
            )

    async def _monitor(self, monitor: _Monitor) -> None:
        capture = LogCapture(self.redactor, skip_seq=monitor.skip_seq)
        killer = (
            asyncio.create_task(self._kill_at_deadline(monitor))
            if monitor.deadline is not None
            else None
        )
        try:
            while True:
                await self._follow(monitor, capture)
                info = await self._call(self._gateway.inspect, monitor.container_id)
                if info is None or not info.running:
                    capture.close()
                    await self._flush(monitor.job_id, capture)
                    break
                # The stream ended while the worker still runs (docker-proxy
                # cuts idle connections after 10 minutes): follow again. Docker
                # replays the whole log (json-file driver, no rotation), so
                # skip the complete lines already seen; a half-read line is
                # read again whole.
                capture = LogCapture(self.redactor, skip_seq=capture.seq)
                await asyncio.sleep(REFOLLOW_DELAY_SECONDS)
            exit_code = await self._call(self._gateway.wait, monitor.container_id)
        except asyncio.CancelledError:
            if killer is not None:
                killer.cancel()
            raise  # backend shutdown: the worker keeps running; reconcile re-attaches
        except Exception as exc:
            if killer is not None:
                killer.cancel()
            # A Docker error never fails the job: leave it and the container
            # for reconciliation.
            logger.error(
                "job %s: lost the container stream (%s)", monitor.job_id, type(exc).__name__
            )
            self.request_reconcile()
            return
        if killer is not None:
            if monitor.kill_started and not killer.done():
                # The kill is in flight: let it report whether it stopped the worker.
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(asyncio.shield(killer), KILL_RETRY_SECONDS)
            killer.cancel()
        parser = parse_dbt_result if monitor.job_type == JOB_TYPE_DBT else parse_result
        result = parser(capture.last_stdout, monitor.job_id, self.redactor)
        status, reason = decide(exit_code, result, monitor.timed_out)
        if await self._finalize(monitor.job_id, status, reason, exit_code, result):
            await self._remove(monitor.container_id)
            # A dbt job ended, or an ingestion success queued one.
            self._schedule_queue_check()
        else:
            # Keep the exited container: the next reconciliation finalizes the
            # job from it with its real outcome.
            self.request_reconcile()

    async def _remove(self, container_id: str) -> None:
        try:
            await self._call(self._gateway.remove, container_id)
        except Exception as exc:
            # Reconciliation removes labeled containers with no active job.
            logger.warning("could not remove a worker container (%s)", type(exc).__name__)
            self.request_reconcile()

    async def _finalize(
        self,
        job_id: UUID,
        status: str,
        reason: str | None,
        exit_code: int | None,
        result: dict | None,
    ) -> bool:
        """Store the final status; False when the database write failed."""
        metadata = {"result": result} if result is not None else {}
        try:
            await self._store.finalize(job_id, status, reason, exit_code, metadata)
        except Exception as exc:
            logger.error("job %s: could not finalize (%s)", job_id, type(exc).__name__)
            return False
        logger.info("job %s: %s%s", job_id, status, f" ({reason})" if reason else "")
        return True

    # -- reconciliation ----------------------------------------------------

    async def reconcile(self) -> bool:
        """Settle PENDING and RUNNING jobs left by an earlier backend process.

        Returns False when Docker or the database did not answer; nothing is
        failed then, and the caller retries. Passes never overlap.
        """
        async with self._reconcile_lock:
            done = await self._reconcile()
        if done:
            self._schedule_queue_check()
        return done

    async def _reconcile(self) -> bool:
        gateway, project = self._gateway, self._project
        if gateway is None or project is None:
            return False
        try:
            jobs = await self._store.active()
            containers: list[ContainerInfo] = await self._call(gateway.list_managed, project)
        except Exception as exc:
            logger.warning("orchestrator: reconciliation deferred (%s)", type(exc).__name__)
            return False
        by_job = {c.job_run_id: c for c in containers}
        active = {str(job.id) for job in jobs}
        for job in jobs:
            job_id, started_at, max_seq = job.id, job.started_at, job.max_seq
            if job_id in self._monitors or job_id in self._launching:
                continue
            if job.queued_dbt:
                continue  # waiting in the queue, not lost (D-b)
            container = by_job.get(str(job_id))
            if container is None or container.status == "created":
                if container is not None:
                    await self._remove(container.id)
                logger.warning("job %s: container lost", job_id)
                if not await self._finalize(job_id, FAILED, CONTAINER_LOST, None, None):
                    return False
                continue
            if container.running:
                started = started_at or self._clock()
                await self._mark_running(job_id, started, container.name)
                deadline = started + timedelta(seconds=self._settings.job_timeout_seconds)
                logger.info("job %s: re-attached", job_id)
                self._watch(_Monitor(job_id, container.id, max_seq or 0, deadline, job.job_type))
            else:
                logger.info("job %s: finalizing an exited worker", job_id)
                self._watch(_Monitor(job_id, container.id, max_seq or 0, None, job.job_type))
        for container in containers:
            if container.job_run_id not in active and not self._is_tracked(container.job_run_id):
                logger.info("orchestrator: removing an orphan worker container")
                await self._remove(container.id)
        return True

    def _is_tracked(self, job_run_id: str | None) -> bool:
        return any(str(job_id) == job_run_id for job_id in (*self._monitors, *self._launching))

    async def _mark_running(self, job_id: UUID, started_at: datetime, name: str) -> None:
        try:
            await self._store.mark_running(job_id, started_at, name)
        except Exception as exc:
            logger.error("job %s: could not mark RUNNING (%s)", job_id, type(exc).__name__)


def _secret_values(settings: Settings) -> list[str]:
    secrets = [
        settings.app_writer_password,
        settings.mcp_reader_password,
        settings.ingest_writer_password,
        settings.dbt_transformer_password,
        settings.jwt_secret_key,
        settings.coingecko_api_key,
        settings.seed_superadmin_password,
        settings.seed_data_engineer_password,
        settings.seed_data_analyst_password,
    ]
    return [secret.get_secret_value() for secret in secrets]
