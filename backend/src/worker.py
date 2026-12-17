"""Ephemeral worker entrypoint: ``python -m src.worker ingest|dbt`` (spec 6, D17).

``dbt`` (IP-0004) runs one ``dbt build`` as ``dbt_transformer`` and, after a
successful build, ``dbt source freshness`` (IP-0005, warn only); see
``run_dbt``. The rest of this text describes ``ingest``.

The orchestrator starts this in a worker container with an explicit
environment and nothing else:

- ``DB_HOST``, ``DB_PORT``, ``DB_NAME``, ``INGEST_WRITER_PASSWORD``: the worker
  connects only as ``ingest_writer`` (``SELECT`` on ``config``, ``INSERT`` and
  ``SELECT`` on ``raw``).
- ``HERON_JOB_RUN_ID`` (the raw ``batch_id``), ``HERON_SOURCE``,
  ``HERON_LOOKBACK_DAYS``.
- ``COINGECKO_API_KEY`` for ``coingecko`` only; the test-only
  ``COINGECKO_BASE_URL`` with ``HERON_ALLOW_VENDOR_URL_OVERRIDE=true``.

A run is all-or-nothing (IP-0003): the worker fetches and validates every
active asset first, stops at the first failure, and inserts all rows in one
transaction only when every asset succeeded. A source with no active mappings
ends ``success`` with 0 rows. A catalogue source (``coingecko``, IP-0004 D-o)
fetches its fixed endpoints instead of assets, under the same rule, and
reports one outcome per raw table under ``catalogues``.

Output contract: logs go to stderr, and only from the project's own loggers.
The last stdout line is the result, one JSON object with ``"heron_result": 1``;
Python-level prints to stdout during the run are discarded (native code
writing to fd 1 is not; none does today). Exit code 0
means success, 1 failure.
Nothing the worker prints holds a credential, a URL with a key, a DSN, or
vendor or driver error text: only fixed codes and exception type names.
"""

import asyncio
import contextlib
import json
import logging
import math
import os
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Final, Protocol, TextIO
from uuid import UUID

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from src.core.config import INGEST_WRITER_ROLE, PLACEHOLDER_SECRET
from src.sources import SourceName
from src.sources.base import (
    AssetTarget,
    BaseSource,
    CatalogueRecord,
    CatalogueSource,
    FetchWindow,
    RawRecord,
    SourceError,
)
from src.sources.registry import SourceOptions, SourceRegistry

logger = logging.getLogger("heron.worker")

RESULT_MARKER: Final = "heron_result"
INVALID_CONFIG: Final = "invalid_config"
DATABASE_ERROR: Final = "database_error"
LOAD_FAILED: Final = "load_failed"
UNEXPECTED_ERROR: Final = "unexpected_error"
CONNECT_TIMEOUT_SECONDS: Final = 10.0
STATEMENT_TIMEOUT_MS: Final = "60000"

ACTIVE_TARGETS_SQL: Final = """
    SELECT a.id AS asset_id, a.symbol, m.external_id, a.base_currency
    FROM config.asset_source_mappings m
    JOIN config.tracked_assets a ON a.id = m.asset_id
    WHERE m.source_name = :source AND m.is_active AND a.is_active
    ORDER BY a.symbol
"""


class WorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(
        case_sensitive=False, extra="ignore", hide_input_in_errors=True
    )

    db_host: str = Field(min_length=1)
    db_port: int = Field(ge=1, le=65535)
    db_name: str = Field(min_length=1)
    ingest_writer_password: SecretStr
    heron_job_run_id: UUID
    heron_source: SourceName
    heron_lookback_days: int = Field(ge=1, le=365)
    coingecko_api_key: SecretStr = SecretStr("")
    heron_allow_vendor_url_override: bool = False
    coingecko_base_url: str = ""

    @field_validator("ingest_writer_password")
    @classmethod
    def _password_set(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value().strip()
        if not raw or raw == PLACEHOLDER_SECRET:
            raise ValueError("is empty or the change-me placeholder")
        return value

    def source_options(self) -> SourceOptions:
        if self.heron_source is not SourceName.COINGECKO:
            return SourceOptions()
        base_url = self.coingecko_base_url.strip() if self.heron_allow_vendor_url_override else ""
        return SourceOptions(
            coingecko_api_key=self.coingecko_api_key.get_secret_value().strip(),
            coingecko_base_url=base_url,
        )


@dataclass
class AssetOutcome:
    symbol: str
    external_id: str
    status: str  # loaded | fetched | failed | not_run
    points: int = 0
    nul_stripped: int = 0
    error: str | None = None


@dataclass
class CatalogueOutcome:
    table: str
    status: str  # loaded | fetched | failed | not_run
    rows: int = 0
    nul_stripped: int = 0
    error: str | None = None


@dataclass
class IngestionResult:
    source: str | None
    job_run_id: str | None
    window: dict[str, Any] | None
    status: str = "failed"
    rows_written: int = 0
    error: str | None = None
    assets: list[AssetOutcome] = field(default_factory=list)
    catalogues: list[CatalogueOutcome] = field(default_factory=list)

    def to_json(self) -> str:
        body = {
            RESULT_MARKER: 1,
            "status": self.status,
            "source": self.source,
            "job_run_id": self.job_run_id,
            "window": self.window,
            "rows_written": self.rows_written,
            "error": self.error,
            "assets": [outcome.__dict__ for outcome in self.assets],
            "catalogues": [outcome.__dict__ for outcome in self.catalogues],
        }
        return json.dumps(body, separators=(",", ":"), allow_nan=False)


class Repository:
    """The worker's database access, as ``ingest_writer``."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    async def active_targets(self, source: SourceName) -> list[AssetTarget]:
        async with self.engine.connect() as conn:
            rows = await conn.execute(text(ACTIVE_TARGETS_SQL), {"source": source.value})
            return [AssetTarget(**row._asdict()) for row in rows]

    async def load(self, source: BaseSource, batch_id: UUID, records: Sequence[RawRecord]) -> int:
        async with self.engine.begin() as conn:
            return await source.load_raw(conn, batch_id, records)

    async def load_catalogues(
        self, source: CatalogueSource, batch_id: UUID, records: Sequence[CatalogueRecord]
    ) -> int:
        async with self.engine.begin() as conn:
            return await source.load_catalogues(conn, batch_id, records)


def _engine(settings: WorkerSettings) -> AsyncEngine:
    url = URL.create(
        "postgresql+asyncpg",
        username=INGEST_WRITER_ROLE,
        password=settings.ingest_writer_password.get_secret_value(),
        host=settings.db_host,
        port=settings.db_port,
        database=settings.db_name,
    )
    return create_async_engine(
        url,
        hide_parameters=True,
        pool_size=1,
        max_overflow=0,
        connect_args={
            "timeout": CONNECT_TIMEOUT_SECONDS,
            "server_settings": {
                "application_name": "heron-worker-ingest",
                "statement_timeout": STATEMENT_TIMEOUT_MS,
            },
        },
    )


async def run_catalogues(
    settings: WorkerSettings, repository: Repository, source: CatalogueSource
) -> IngestionResult:
    """Fetch, validate and load every catalogue of one source, all or nothing."""
    result = IngestionResult(
        source=settings.heron_source.value,
        job_run_id=str(settings.heron_job_run_id),
        window=None,
    )
    result.catalogues = [CatalogueOutcome(table, "not_run") for table in source.raw_tables]
    outcomes = {outcome.table: outcome for outcome in result.catalogues}
    logger.info("ingest %s: %d catalogue(s)", settings.heron_source.value, len(outcomes))
    try:
        records = [source.validate_catalogue(r) for r in source.fetch_catalogues()]
    except SourceError as exc:
        result.error = exc.code
        pending = next((o for o in result.catalogues if o.status == "not_run"), None)
        if pending is not None:
            pending.status, pending.error = "failed", exc.code
        logger.error("catalogue fetch failed: %s; nothing is loaded", exc.code)
        return result
    for record in records:
        outcome = outcomes[record.raw_table]
        outcome.status, outcome.rows = "fetched", record.rows
        outcome.nul_stripped = record.nul_stripped
        if record.nul_stripped:
            logger.warning(
                "catalogue %s: removed %d NUL character(s)", record.raw_table, record.nul_stripped
            )
        logger.info("catalogue %s: %d entr(ies)", record.raw_table, record.rows)
    try:
        result.rows_written = await repository.load_catalogues(
            source, settings.heron_job_run_id, records
        )
    except Exception as exc:
        logger.error("loading raw rows failed (%s); nothing is loaded", type(exc).__name__)
        result.error = LOAD_FAILED
        return result
    for outcome in result.catalogues:
        outcome.status = "loaded"
    result.status = "success"
    logger.info(
        "ingest %s: %d raw row(s) written", settings.heron_source.value, result.rows_written
    )
    return result


async def run_ingest(
    settings: WorkerSettings,
    repository: Repository,
    source: BaseSource,
    now: datetime | None = None,
) -> IngestionResult:
    """Fetch, validate and load every active asset of one source, all or nothing."""
    window = FetchWindow.trailing(settings.heron_lookback_days, now)
    result = IngestionResult(
        source=settings.heron_source.value,
        job_run_id=str(settings.heron_job_run_id),
        window=window.describe(),
    )
    try:
        targets = await repository.active_targets(settings.heron_source)
    except Exception as exc:
        logger.error("reading active mappings failed (%s)", type(exc).__name__)
        result.error = DATABASE_ERROR
        return result
    result.assets = [AssetOutcome(t.symbol, t.external_id, "not_run") for t in targets]
    logger.info(
        "ingest %s: %d active asset(s), %d day(s) from %s",
        settings.heron_source.value,
        len(targets),
        window.days,
        window.start.isoformat(),
    )
    records: list[RawRecord] = []
    for target, outcome in zip(targets, result.assets, strict=True):
        try:
            record = source.validate(source.fetch(target, window))
        except SourceError as exc:
            outcome.status, outcome.error = "failed", exc.code
            result.error = exc.code
            logger.error("asset %s failed: %s; nothing is loaded", target.symbol, exc.code)
            return result
        outcome.status, outcome.points = "fetched", record.points
        outcome.nul_stripped = record.nul_stripped
        if record.nul_stripped:
            logger.warning(
                "asset %s: removed %d NUL character(s)", target.symbol, record.nul_stripped
            )
        logger.info("asset %s: %d daily point(s)", target.symbol, record.points)
        records.append(record)
    try:
        result.rows_written = await repository.load(source, settings.heron_job_run_id, records)
    except Exception as exc:
        logger.error("loading raw rows failed (%s); nothing is loaded", type(exc).__name__)
        result.error = LOAD_FAILED
        return result
    for outcome in result.assets:
        outcome.status = "loaded"
    result.status = "success"
    logger.info(
        "ingest %s: %d raw row(s) written", settings.heron_source.value, result.rows_written
    )
    return result


# Only the project's own loggers reach the worker's output. Third-party
# libraries (yfinance, curl_cffi, httpx, asyncpg, SQLAlchemy and others) can
# log vendor or driver text, request URLs or tracebacks at WARNING and above,
# and worker output is stored in audit.job_logs (AGENTS.md).
OWN_LOGGER_PREFIXES: Final = ("heron.", "src.")
QUIET_LOGGERS: Final = (
    "httpx",
    "httpcore",
    "asyncpg",
    "sqlalchemy",
    "yfinance",
    "curl_cffi",
    "urllib3",
    "peewee",
    "asyncio",
    "py.warnings",
)


class OwnLogsOnly(logging.Filter):
    """Pass records from the project's own loggers only."""

    def filter(self, record: logging.LogRecord) -> bool:
        return record.name.startswith(OWN_LOGGER_PREFIXES)


def _configure_logging(stream: TextIO | None = None) -> logging.Handler:
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(OwnLogsOnly())
    handler.set_name("heron-worker")
    root = logging.getLogger()
    for existing in list(root.handlers):
        if existing.get_name() == "heron-worker":
            root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    logging.captureWarnings(True)  # library warnings become py.warnings records
    for name in QUIET_LOGGERS:  # defense in depth behind the filter
        logging.getLogger(name).setLevel(logging.CRITICAL)
    return handler


def _prepare_yfinance_cache() -> None:
    """Keep yfinance's caches in the writable tmpfs of a read-only worker."""
    cache_dir = os.path.join(os.environ.get("XDG_CACHE_HOME") or "/tmp", "py-yfinance")  # noqa: S108
    try:
        import yfinance

        yfinance.cache.set_cache_location(cache_dir)
        yfinance.set_tz_cache_location(cache_dir)
    except Exception as exc:
        logger.warning("could not set the yfinance cache location (%s)", type(exc).__name__)


async def _main_ingest(
    settings: WorkerSettings,
    source_factory: Callable[[SourceName, SourceOptions], BaseSource | CatalogueSource],
) -> IngestionResult:
    if settings.heron_source is SourceName.YAHOO_FINANCE:
        _prepare_yfinance_cache()
    source = source_factory(settings.heron_source, settings.source_options())
    engine = _engine(settings)
    try:
        if isinstance(source, CatalogueSource):
            return await run_catalogues(settings, Repository(engine), source)
        return await run_ingest(settings, Repository(engine), source)
    finally:
        source.close()
        await engine.dispose()


# --- dbt build (IP-0004 dbt worker contract) ----------------------------------

DBT_FAILED: Final = "dbt_failed"
DBT_ERROR: Final = "dbt_error"
MISSING_RUN_RESULTS: Final = "missing_run_results"
MAX_FAILED_IDS: Final = 50
PROJECT_DIR: Final = Path(__file__).resolve().parents[1]
# dbt node statuses counted in the result; anything else counts as "other"
# and as failed (fail closed). "no-op" is a node with nothing to do.
DBT_STATUSES: Final = frozenset(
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
    }
)
FAILED_STATUSES: Final = frozenset({"error", "fail", "runtime error", "partial success"})
# `dbt source freshness` statuses; anything else counts as "other" (IP-0005 D-e).
FRESHNESS_STATUSES: Final = frozenset({"pass", "warn", "error", "runtime error"})
FRESHNESS_UNAVAILABLE: Final = {"status": "unavailable"}
# A hung freshness check must end before the job timeout turns a successful
# build into a FAILED job; a check that runs out of time is "unavailable".
FRESHNESS_TIMEOUT_SECONDS: Final = 120.0
# A dbt unique_id: resource type, package and dotted names. Never message text.
UNIQUE_ID: Final = re.compile(
    r"(?:model|test|seed|snapshot|source|unit_test|operation|analysis|exposure|metric"
    r"|semantic_model|saved_query)\.[A-Za-z0-9_]{1,128}\.[A-Za-z0-9_.\-]{1,255}"
)


class DbtSettings(BaseSettings):
    model_config = SettingsConfigDict(
        case_sensitive=False, extra="ignore", hide_input_in_errors=True
    )

    db_host: str = Field(min_length=1)
    db_port: int = Field(ge=1, le=65535)
    db_name: str = Field(min_length=1)
    dbt_env_secret_transformer_password: SecretStr
    heron_job_run_id: UUID
    dbt_profiles_dir: str = Field(min_length=1)
    dbt_target_path: str = Field(min_length=1)
    dbt_log_path: str = Field(min_length=1)

    @field_validator("dbt_env_secret_transformer_password")
    @classmethod
    def _password_set(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value().strip()
        if not raw or raw == PLACEHOLDER_SECRET:
            raise ValueError("is empty or the change-me placeholder")
        return value


@dataclass
class DbtResult:
    job_run_id: str | None
    status: str = "failed"
    error: str | None = None
    build: dict[str, Any] | None = None
    # Only after a successful build; never changes the status (IP-0005 D-e).
    freshness: dict[str, Any] | None = None

    def to_json(self) -> str:
        return json.dumps(
            {
                RESULT_MARKER: 1,
                "status": self.status,
                "job_run_id": self.job_run_id,
                "error": self.error,
                "build": self.build,
                "freshness": self.freshness,
            },
            separators=(",", ":"),
            allow_nan=False,
        )


def summarize_run_results(path: Path) -> dict[str, Any] | None:
    """Counts, elapsed time and failed node ids from run_results.json; no messages."""
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    results = body.get("results") if isinstance(body, dict) else None
    if not isinstance(results, list):
        return None
    counts: dict[str, int] = {}
    failed: list[str] = []
    failed_total = 0
    for node in results:
        if not isinstance(node, dict):
            return None
        status = node.get("status")
        key = status if status in DBT_STATUSES else "other"
        counts[key] = counts.get(key, 0) + 1
        if status in FAILED_STATUSES or key == "other":
            failed_total += 1
            unique_id = node.get("unique_id")
            if (
                len(failed) < MAX_FAILED_IDS
                and isinstance(unique_id, str)
                and UNIQUE_ID.fullmatch(unique_id)
            ):
                failed.append(unique_id)
    elapsed = body.get("elapsed_time")
    if (
        isinstance(elapsed, bool)
        or not isinstance(elapsed, (int, float))
        or not math.isfinite(elapsed)
    ):
        elapsed = None
    return {
        "counts": dict(sorted(counts.items())),
        "nodes": len(results),
        "elapsed_seconds": None if elapsed is None else round(float(elapsed), 3),
        "failed": failed,
        "failed_total": failed_total,
    }


def summarize_freshness(path: Path) -> dict[str, Any]:
    """Counts per status and up to 50 non-passing source ids from sources.json.

    Never dbt messages or timings that could carry text. An unreadable or
    malformed file gives ``{"status": "unavailable"}``.
    """
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return dict(FRESHNESS_UNAVAILABLE)
    results = body.get("results") if isinstance(body, dict) else None
    if not isinstance(results, list):
        return dict(FRESHNESS_UNAVAILABLE)
    counts: dict[str, int] = {}
    stale: list[str] = []
    for source in results:
        if not isinstance(source, dict):
            return dict(FRESHNESS_UNAVAILABLE)
        status = source.get("status")
        key = status if status in FRESHNESS_STATUSES else "other"
        counts[key] = counts.get(key, 0) + 1
        unique_id = source.get("unique_id")
        if (
            key != "pass"
            and len(stale) < MAX_FAILED_IDS
            and isinstance(unique_id, str)
            and unique_id.startswith("source.")
            and UNIQUE_ID.fullmatch(unique_id)
        ):
            stale.append(unique_id)
    return {"status": "checked", "counts": dict(sorted(counts.items())), "stale": stale}


class DbtRunner(Protocol):
    def __call__(
        self, argv: list[str], env: dict[str, str], timeout: float | None = None
    ) -> int: ...


def _run_dbt_process(argv: list[str], env: dict[str, str], timeout: float | None = None) -> int:
    """Run dbt with its output on stderr, so stdout keeps only the result line.

    With a ``timeout`` the process is killed when it runs out and
    ``subprocess.TimeoutExpired`` is raised.
    """
    completed = subprocess.run(  # noqa: S603 - fixed argv, the image's own dbt
        argv,
        cwd=PROJECT_DIR,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=sys.stderr.fileno(),
        stderr=sys.stderr.fileno(),
        check=False,
        timeout=timeout,
    )
    return completed.returncode


def run_dbt(settings: DbtSettings, runner: DbtRunner = _run_dbt_process) -> DbtResult:
    """One full ``dbt build``; exit 0 and readable run results mean success."""
    result = DbtResult(job_run_id=str(settings.heron_job_run_id))
    run_results = Path(settings.dbt_target_path) / "run_results.json"
    with contextlib.suppress(FileNotFoundError):
        run_results.unlink()  # never report an earlier build
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", "/tmp"),  # noqa: S108 - tmpfs in the worker
        "DB_HOST": settings.db_host,
        "DB_PORT": str(settings.db_port),
        "DB_NAME": settings.db_name,
        "DBT_ENV_SECRET_TRANSFORMER_PASSWORD": (
            settings.dbt_env_secret_transformer_password.get_secret_value()
        ),
        "DBT_PROFILES_DIR": settings.dbt_profiles_dir,
        "DBT_TARGET_PATH": settings.dbt_target_path,
        "DBT_LOG_PATH": settings.dbt_log_path,
        "DBT_SEND_ANONYMOUS_USAGE_STATS": "false",
        "DBT_USE_COLORS": "false",
    }
    dbt = str(Path(sys.executable).parent / "dbt")
    argv = [dbt, "build", "--project-dir", str(PROJECT_DIR), "--log-format", "text"]
    logger.info("dbt build: starting")
    exit_code = runner(argv, env)
    result.build = summarize_run_results(run_results)
    if result.build is None:
        result.error = MISSING_RUN_RESULTS if exit_code in (0, 1) else DBT_ERROR
    elif exit_code == 0:
        result.status = "success"
    else:
        result.error = DBT_FAILED if exit_code == 1 else DBT_ERROR
    logger.info("dbt build: exit code %d, status %s", exit_code, result.status)
    if result.status == "success":
        result.freshness = check_freshness(settings, env, runner)
    return result


def check_freshness(settings: DbtSettings, env: dict[str, str], runner: DbtRunner) -> dict:
    """Run ``dbt source freshness`` after a build; warn only (IP-0005 D-e).

    Its exit code and any error never change the job status: a stale source is
    reported as ``warn``, and a run that fails or leaves no readable output is
    ``{"status": "unavailable"}``.
    """
    output = Path(settings.dbt_target_path) / "sources.json"
    argv = [
        str(Path(sys.executable).parent / "dbt"),
        "source",
        "freshness",
        "--project-dir",
        str(PROJECT_DIR),
        "--log-format",
        "text",
        "--output",
        str(output),
    ]
    try:
        with contextlib.suppress(FileNotFoundError):
            output.unlink()  # never report an earlier check
        logger.info("dbt source freshness: starting")
        exit_code = runner(argv, env, timeout=FRESHNESS_TIMEOUT_SECONDS)
        freshness = summarize_freshness(output)
    except Exception as exc:
        # Anything here, a timeout or a malformed report included, must not
        # reach main_dbt and fail a successful build.
        logger.warning("dbt source freshness: could not run (%s)", type(exc).__name__)
        return dict(FRESHNESS_UNAVAILABLE)
    logger.info("dbt source freshness: exit code %d, %s", exit_code, freshness["status"])
    return freshness


def main_dbt(out: TextIO, runner: DbtRunner = _run_dbt_process) -> int:
    try:
        settings = DbtSettings()  # type: ignore[call-arg]
    except ValidationError as exc:
        names = sorted({str(err["loc"][0]).upper() for err in exc.errors() if err.get("loc")})
        logger.error("invalid worker configuration: %s", ", ".join(names))
        print(DbtResult(None, error=INVALID_CONFIG).to_json(), file=out)
        return 1
    try:
        result = run_dbt(settings, runner)
    except Exception as exc:
        logger.error("worker failed (%s)", type(exc).__name__)
        result = DbtResult(str(settings.heron_job_run_id), error=UNEXPECTED_ERROR)
    out.flush()
    print(result.to_json(), file=out, flush=True)
    return 0 if result.status == "success" else 1


def main(
    argv: Sequence[str] | None = None,
    out: TextIO | None = None,
    source_factory: Callable[
        [SourceName, SourceOptions], BaseSource | CatalogueSource
    ] = SourceRegistry.create,
    dbt_runner: DbtRunner = _run_dbt_process,
) -> int:
    out = out or sys.stdout
    args = list(sys.argv[1:] if argv is None else argv)
    _configure_logging()
    if args == ["dbt"]:
        return main_dbt(out, dbt_runner)
    if args != ["ingest"]:
        logger.error("usage: python -m src.worker ingest|dbt")
        print(IngestionResult(None, None, None, error=INVALID_CONFIG).to_json(), file=out)
        return 1
    try:
        settings = WorkerSettings()  # type: ignore[call-arg]
    except ValidationError as exc:
        names = sorted({str(err["loc"][0]).upper() for err in exc.errors() if err.get("loc")})
        logger.error("invalid worker configuration: %s", ", ".join(names))
        print(IngestionResult(None, None, None, error=INVALID_CONFIG).to_json(), file=out)
        return 1
    if settings.coingecko_base_url and not settings.heron_allow_vendor_url_override:
        logger.error("COINGECKO_BASE_URL is set but HERON_ALLOW_VENDOR_URL_OVERRIDE is not true")
        result = IngestionResult(
            settings.heron_source.value, str(settings.heron_job_run_id), None, error=INVALID_CONFIG
        )
        print(result.to_json(), file=out)
        return 1
    try:
        # Only the result line may reach stdout: Python-level prints during
        # the run are discarded (native writes to fd 1 are not; none do today).
        with open(os.devnull, "w") as devnull, contextlib.redirect_stdout(devnull):
            result = asyncio.run(_main_ingest(settings, source_factory))
    except Exception as exc:
        logger.error("worker failed (%s)", type(exc).__name__)
        result = IngestionResult(
            settings.heron_source.value,
            str(settings.heron_job_run_id),
            None,
            error=UNEXPECTED_ERROR,
        )
    out.flush()
    print(result.to_json(), file=out, flush=True)
    return 0 if result.status == "success" else 1


if __name__ == "__main__":
    sys.exit(main())
