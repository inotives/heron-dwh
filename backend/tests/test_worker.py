"""Worker entrypoint and the all-or-nothing ingest run (IP-0003 T-0004).

The database and the vendors are fakes here; the live path is covered by the
end-to-end integration test (T-0007).
"""

import io
import json
import logging
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest

import src.worker as worker
from src.sources import CATALOGUE_SOURCES, SourceName
from src.sources.base import (
    AssetTarget,
    BaseSource,
    CatalogueRecord,
    CatalogueSource,
    FetchWindow,
    RawRecord,
    SourceError,
    parse_json_strict,
    strip_nul,
)
from src.sources.registry import SourceOptions, SourceRegistry
from src.worker import IngestionResult, WorkerSettings, run_catalogues, run_ingest

FAKE_PASSWORD = "test-secret-not-real-ingest"
FAKE_KEY = "test-secret-not-real-coingecko"
JOB_ID = uuid4()
NOW = datetime(2026, 12, 15, 12, tzinfo=UTC)

BASE_ENV = {
    "DB_HOST": "db",
    "DB_PORT": "5432",
    "DB_NAME": "heron",
    "INGEST_WRITER_PASSWORD": FAKE_PASSWORD,
    "HERON_JOB_RUN_ID": str(JOB_ID),
    "HERON_SOURCE": "coingecko",
    "HERON_LOOKBACK_DAYS": "30",
}
WORKER_VARS = [
    *BASE_ENV,
    "COINGECKO_API_KEY",
    "COINGECKO_BASE_URL",
    "HERON_ALLOW_VENDOR_URL_OVERRIDE",
]


def _target(symbol: str) -> AssetTarget:
    return AssetTarget(uuid4(), symbol, symbol.lower(), "USD")


class FakeSource(BaseSource):
    name = SourceName.COINGECKO
    raw_table = "coingecko_market_chart"

    def __init__(self, fail_on: dict[str, str] | None = None) -> None:
        self.fail_on = fail_on or {}
        self.fetched: list[str] = []
        self.closed = False

    def fetch(self, asset: AssetTarget, window: FetchWindow) -> RawRecord:
        self.fetched.append(asset.symbol)
        if asset.symbol in self.fail_on:
            raise SourceError(self.fail_on[asset.symbol])
        return RawRecord(asset.asset_id, asset.external_id, window.describe(), {"prices": [1]})

    def validate(self, record: RawRecord) -> RawRecord:
        return RawRecord(**{**record.__dict__, "points": 1})

    def close(self) -> None:
        self.closed = True


class FakeCatalogueSource(CatalogueSource):
    name = SourceName.COINGECKO
    raw_tables = ("coingecko_coins", "coingecko_asset_platforms")

    def __init__(self, error: str | None = None, invalid: str | None = None) -> None:
        self.error = error
        self.invalid = invalid
        self.closed = False

    def fetch_catalogues(self) -> list[CatalogueRecord]:
        if self.error:
            raise SourceError(self.error)
        return [
            CatalogueRecord(table, {"path": f"/{table}"}, [{"id": "a"}, {"id": "b"}], 0, 1)
            for table in self.raw_tables
        ]

    def validate_catalogue(self, record: CatalogueRecord) -> CatalogueRecord:
        if record.raw_table == self.invalid:
            raise SourceError("invalid_response")
        return CatalogueRecord(**{**record.__dict__, "rows": len(record.payload)})

    def close(self) -> None:
        self.closed = True


class FakeRepository:
    def __init__(self, targets, read_error=None, load_error=None) -> None:
        self.targets = targets
        self.read_error = read_error
        self.load_error = load_error
        self.loaded: list[tuple[UUID, list[RawRecord]]] = []

    async def active_targets(self, source: SourceName) -> list[AssetTarget]:
        if self.read_error:
            raise self.read_error
        return self.targets

    async def load(self, source, batch_id, records) -> int:
        if self.load_error:
            raise self.load_error
        self.loaded.append((batch_id, list(records)))
        return len(records)

    async def load_catalogues(self, source, batch_id, records) -> int:
        return await self.load(source, batch_id, records)


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch):
    for key in WORKER_VARS:
        monkeypatch.delenv(key, raising=False)

    def apply(**overrides: str | None) -> None:
        for key, value in {**BASE_ENV, **overrides}.items():
            if value is None:
                monkeypatch.delenv(key, raising=False)
            else:
                monkeypatch.setenv(key, value)

    return apply


def _settings(env, **overrides) -> WorkerSettings:
    env(**overrides)
    return WorkerSettings()


# --- run_ingest ---------------------------------------------------------------


async def test_success_loads_every_asset_in_one_batch(env) -> None:
    targets = [_target("BTC"), _target("ETH")]
    repo = FakeRepository(targets)
    result = await run_ingest(_settings(env), repo, FakeSource(), now=NOW)
    assert result.status == "success"
    assert result.rows_written == 2
    assert result.error is None
    assert [a.status for a in result.assets] == ["loaded", "loaded"]
    assert len(repo.loaded) == 1
    batch_id, records = repo.loaded[0]
    assert batch_id == JOB_ID
    assert [r.asset_id for r in records] == [t.asset_id for t in targets]
    assert result.window == {"days": 30, "start": "2026-11-15", "end_exclusive": "2026-12-16"}


async def test_one_failure_loads_nothing_and_stops(env) -> None:
    source = FakeSource(fail_on={"ETH": "rate_limited"})
    repo = FakeRepository([_target("BTC"), _target("ETH"), _target("SOL")])
    result = await run_ingest(_settings(env), repo, source, now=NOW)
    assert result.status == "failed"
    assert result.error == "rate_limited"
    assert result.rows_written == 0
    assert repo.loaded == []
    assert source.fetched == ["BTC", "ETH"]  # stops at the first failure
    assert [(a.symbol, a.status, a.error) for a in result.assets] == [
        ("BTC", "fetched", None),
        ("ETH", "failed", "rate_limited"),
        ("SOL", "not_run", None),
    ]


async def test_no_active_assets_is_a_success_with_zero_rows(env) -> None:
    repo = FakeRepository([])
    result = await run_ingest(_settings(env), repo, FakeSource(), now=NOW)
    assert result.status == "success"
    assert result.rows_written == 0
    assert result.assets == []


async def test_database_errors_fail_with_fixed_codes(env, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    secret_error = RuntimeError(f"password={FAKE_PASSWORD}")
    read = await run_ingest(
        _settings(env), FakeRepository([], read_error=secret_error), FakeSource(), now=NOW
    )
    assert (read.status, read.error) == ("failed", "database_error")
    load = await run_ingest(
        _settings(env),
        FakeRepository([_target("BTC")], load_error=secret_error),
        FakeSource(),
        now=NOW,
    )
    assert (load.status, load.error, load.rows_written) == ("failed", "load_failed", 0)
    assert FAKE_PASSWORD not in caplog.text
    assert "RuntimeError" in caplog.text


# --- Settings and vendor options ---------------------------------------------


def test_source_options_give_coingecko_options_only_to_coingecko(env) -> None:
    coingecko = _settings(env, COINGECKO_API_KEY=FAKE_KEY).source_options()
    assert coingecko == SourceOptions(coingecko_api_key=FAKE_KEY, coingecko_base_url="")
    yahoo = _settings(env, HERON_SOURCE="yahoo_finance", COINGECKO_API_KEY=FAKE_KEY)
    assert yahoo.source_options() == SourceOptions()


def test_base_url_override_needs_the_flag(env) -> None:
    allowed = _settings(
        env, COINGECKO_BASE_URL="http://stub:8080", HERON_ALLOW_VENDOR_URL_OVERRIDE="true"
    )
    assert allowed.source_options().coingecko_base_url == "http://stub:8080"
    refused = _settings(
        env, COINGECKO_BASE_URL="http://stub:8080", HERON_ALLOW_VENDOR_URL_OVERRIDE=None
    )
    assert refused.source_options().coingecko_base_url == ""


def test_catalogue_sources_match_the_connectors() -> None:
    catalogues = {n for n in SourceName if issubclass(SourceRegistry.connector(n), CatalogueSource)}
    assert catalogues == CATALOGUE_SOURCES


def test_registry_builds_each_source() -> None:
    assert set(SourceRegistry.names()) == set(SourceName)
    for name in SourceName:
        source = SourceRegistry.create(name, SourceOptions())
        assert source.name is name
        assert isinstance(source, SourceRegistry.connector(name))
        source.close()


# --- run_catalogues -------------------------------------------------------------


async def test_catalogues_load_one_row_per_endpoint(env) -> None:
    repo = FakeRepository([])
    result = await run_catalogues(_settings(env), repo, FakeCatalogueSource())
    assert (result.status, result.rows_written, result.error) == ("success", 2, None)
    assert result.window is None
    assert [(c.table, c.status, c.rows, c.nul_stripped) for c in result.catalogues] == [
        ("coingecko_coins", "loaded", 2, 1),
        ("coingecko_asset_platforms", "loaded", 2, 1),
    ]
    batch_id, records = repo.loaded[0]
    assert batch_id == JOB_ID
    assert [r.raw_table for r in records] == ["coingecko_coins", "coingecko_asset_platforms"]


async def test_catalogue_fetch_failure_loads_nothing(env) -> None:
    repo = FakeRepository([])
    result = await run_catalogues(
        _settings(env), repo, FakeCatalogueSource(error="vendor_unavailable")
    )
    assert (result.status, result.error, result.rows_written) == (
        "failed",
        "vendor_unavailable",
        0,
    )
    assert repo.loaded == []
    assert [(c.status, c.error) for c in result.catalogues] == [
        ("failed", "vendor_unavailable"),
        ("not_run", None),
    ]


async def test_catalogue_validation_failure_loads_nothing(env) -> None:
    repo = FakeRepository([])
    source = FakeCatalogueSource(invalid="coingecko_asset_platforms")
    result = await run_catalogues(_settings(env), repo, source)
    assert (result.status, result.error) == ("failed", "invalid_response")
    assert repo.loaded == []


async def test_catalogue_load_error_is_a_fixed_code(env, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    repo = FakeRepository([], load_error=RuntimeError(f"password={FAKE_PASSWORD}"))
    result = await run_catalogues(_settings(env), repo, FakeCatalogueSource())
    assert (result.status, result.error) == ("failed", "load_failed")
    assert FAKE_PASSWORD not in caplog.text


def test_main_runs_a_catalogue_source_without_reading_mappings(env, monkeypatch) -> None:
    env()
    repo = FakeRepository([], read_error=AssertionError("mappings read"))
    source = FakeCatalogueSource()
    code, lines = _run_main(monkeypatch, ["ingest"], repo, source)
    assert code == 0
    result = json.loads(lines[-1])
    assert result["status"] == "success"
    assert result["assets"] == []
    assert [c["table"] for c in result["catalogues"]] == list(source.raw_tables)
    assert source.closed


# --- main(): the output contract ----------------------------------------------


def _run_main(monkeypatch, argv, repo=None, source=None) -> tuple[int, list[str]]:
    monkeypatch.setattr(worker, "Repository", lambda engine: repo or FakeRepository([]))
    out = io.StringIO()
    code = worker.main(argv, out=out, source_factory=lambda name, options: source or FakeSource())
    return code, out.getvalue().splitlines()


def test_main_prints_one_result_line_and_exits_zero(env, monkeypatch, caplog) -> None:
    env(COINGECKO_API_KEY=FAKE_KEY)
    source = FakeSource()
    code, lines = _run_main(monkeypatch, ["ingest"], FakeRepository([_target("BTC")]), source)
    assert code == 0
    assert len(lines) == 1
    result = json.loads(lines[-1])
    assert result["heron_result"] == 1
    assert result["status"] == "success"
    assert result["source"] == "coingecko"
    assert result["job_run_id"] == str(JOB_ID)
    assert result["rows_written"] == 1
    assert result["assets"][0]["symbol"] == "BTC"
    assert source.closed
    for secret in (FAKE_PASSWORD, FAKE_KEY):
        assert secret not in lines[-1]
        assert secret not in caplog.text


def test_main_exits_one_on_a_failed_run(env, monkeypatch) -> None:
    env()
    code, lines = _run_main(
        monkeypatch,
        ["ingest"],
        FakeRepository([_target("BTC")]),
        FakeSource(fail_on={"BTC": "vendor_unavailable"}),
    )
    assert code == 1
    result = json.loads(lines[-1])
    assert (result["status"], result["error"]) == ("failed", "vendor_unavailable")


@pytest.mark.parametrize(
    "overrides",
    [
        {"INGEST_WRITER_PASSWORD": None},
        {"INGEST_WRITER_PASSWORD": "change-me"},
        {"HERON_JOB_RUN_ID": "not-a-uuid"},
        {"HERON_SOURCE": "binance"},
        {"HERON_LOOKBACK_DAYS": "366"},
        {"DB_PORT": "x"},
    ],
)
def test_main_refuses_bad_configuration_without_values(env, monkeypatch, caplog, overrides) -> None:
    env(**overrides)
    code, lines = _run_main(monkeypatch, ["ingest"])
    assert code == 1
    assert json.loads(lines[-1])["error"] == "invalid_config"
    assert FAKE_PASSWORD not in caplog.text
    assert "not-a-uuid" not in caplog.text


def test_main_refuses_a_base_url_without_the_flag(env, monkeypatch) -> None:
    env(COINGECKO_BASE_URL="http://stub:8080")
    code, lines = _run_main(monkeypatch, ["ingest"])
    assert code == 1
    assert json.loads(lines[-1])["error"] == "invalid_config"


@pytest.mark.parametrize("argv", [[], ["report"], ["ingest", "--extra"], ["dbt", "--debug"]])
def test_main_accepts_only_the_ingest_and_dbt_commands(env, monkeypatch, argv) -> None:
    env()
    code, lines = _run_main(monkeypatch, argv)
    assert code == 1
    assert json.loads(lines[-1])["error"] == "invalid_config"


def test_unexpected_errors_fail_with_a_fixed_code(env, monkeypatch, caplog) -> None:
    env()

    class Exploding(FakeSource):
        def fetch(self, asset, window):
            raise KeyError(FAKE_PASSWORD)

    code, lines = _run_main(monkeypatch, ["ingest"], FakeRepository([_target("BTC")]), Exploding())
    assert code == 1
    assert json.loads(lines[-1])["error"] == "unexpected_error"
    assert FAKE_PASSWORD not in caplog.text
    assert FAKE_PASSWORD not in lines[-1]


# --- Shared helpers -------------------------------------------------------------


def test_result_json_is_strict() -> None:
    body = json.loads(IngestionResult("coingecko", None, None).to_json())
    assert body["status"] == "failed"


def test_strip_nul_and_strict_json() -> None:
    assert strip_nul({"a\x00": ["x\x00y", 1, None]}) == ({"a": ["xy", 1, None]}, 2)
    with pytest.raises(ValueError):
        parse_json_strict(b"[Infinity]")


async def test_load_raw_inserts_one_row_per_record() -> None:
    class Conn:
        def __init__(self) -> None:
            self.calls = []

        async def execute(self, statement, params):
            self.calls.append((str(statement), params))

    conn = Conn()
    records = [RawRecord(uuid4(), "bitcoin", {"days": 30}, {"prices": [[1, 2.5]]})]
    assert await FakeSource().load_raw(conn, JOB_ID, records) == 1
    sql, params = conn.calls[0]
    assert sql.startswith("INSERT INTO raw.coingecko_market_chart")
    assert params[0]["batch_id"] == JOB_ID
    assert json.loads(params[0]["payload"]) == {"prices": [[1, 2.5]]}
    assert await FakeSource().load_raw(conn, JOB_ID, []) == 0


# --- Output hygiene (T-0004 review) ------------------------------------------


def test_only_project_loggers_reach_the_worker_output() -> None:
    stream = io.StringIO()
    handler = worker._configure_logging(stream)
    try:
        secret = "test-secret-not-real-vendor-text"
        for name in ("yfinance", "curl_cffi", "httpx", "asyncpg", "sqlalchemy.pool", "peewee"):
            logger = logging.getLogger(name)
            logger.error("%s from %s", secret, name)
            logger.critical("%s from %s", secret, name)
            # Even a library that resets its own level is filtered at the handler.
            logger.setLevel(logging.DEBUG)
            logger.warning("%s from %s", secret, name)
        logging.getLogger("some.other.library").error(secret)
        logging.getLogger("src.sources.coingecko.connector").warning("own connector line")
        logging.getLogger("heron.worker").info("own worker line")
    finally:
        logging.getLogger().removeHandler(handler)
    output = stream.getvalue()
    assert secret not in output
    assert "own connector line" in output
    assert "own worker line" in output


def test_library_stdout_is_discarded(env, monkeypatch) -> None:
    env()

    class Chatty(FakeSource):
        def fetch(self, asset, window):
            print("library noise on stdout")
            return super().fetch(asset, window)

    code, lines = _run_main(monkeypatch, ["ingest"], FakeRepository([_target("BTC")]), Chatty())
    assert code == 0
    assert len(lines) == 1
    assert json.loads(lines[0])["status"] == "success"


def test_strip_nul_replaces_lone_surrogates() -> None:
    cleaned, count = strip_nul({"a": "x\ud800y", "b": "ok"})
    assert cleaned == {"a": "x\ufffdy", "b": "ok"}
    assert count == 1
    json.dumps(cleaned).encode("utf-8")


# --- dbt build ------------------------------------------------------------------

DBT_PASSWORD = "test-secret-not-real-dbt"
DBT_ENV = {
    "DB_HOST": "db",
    "DB_PORT": "5432",
    "DB_NAME": "heron",
    "DBT_ENV_SECRET_TRANSFORMER_PASSWORD": DBT_PASSWORD,
    "HERON_JOB_RUN_ID": str(JOB_ID),
    "DBT_PROFILES_DIR": "/app",
}
SECRET_MESSAGE = f"relation failed: password={DBT_PASSWORD} select from raw.x"


def _source(unique_id: str, status: str) -> dict:
    return {
        "unique_id": unique_id,
        "status": status,
        "max_loaded_at": "2026-01-01T00:00:00Z",
        "criteria": {"warn_after": {"count": 36, "period": "hour"}},
        "error": SECRET_MESSAGE,
    }


def _node(unique_id: str, status: str) -> dict:
    return {
        "unique_id": unique_id,
        "status": status,
        "message": SECRET_MESSAGE,
        "compiled_code": "select 1",
        "adapter_response": {"_message": SECRET_MESSAGE},
    }


@pytest.fixture
def dbt_env(monkeypatch: pytest.MonkeyPatch, tmp_path):
    for key in [*WORKER_VARS, *DBT_ENV, "DBT_TARGET_PATH", "DBT_LOG_PATH"]:
        monkeypatch.delenv(key, raising=False)
    target = tmp_path / "target"
    target.mkdir()

    def apply(**overrides: str | None):
        values = {
            **DBT_ENV,
            "DBT_TARGET_PATH": str(target),
            "DBT_LOG_PATH": str(tmp_path / "logs"),
            **overrides,
        }
        for key, value in values.items():
            if value is None:
                monkeypatch.delenv(key, raising=False)
            else:
                monkeypatch.setenv(key, value)
        return target

    return apply


class FakeDbt:
    """Stands in for the dbt process.

    ``dbt build`` writes run_results.json and returns ``exit_code``; ``dbt source
    freshness`` writes ``sources`` (when not None) to its ``--output`` path and
    returns ``freshness_exit``.
    """

    def __init__(
        self,
        target,
        exit_code: int,
        nodes: list[dict] | None,
        elapsed=12.3456,
        sources: list[dict] | None = None,
        freshness_exit: int = 0,
    ):
        self.target = target
        self.exit_code = exit_code
        self.nodes = nodes
        self.elapsed = elapsed
        self.sources = sources
        self.freshness_exit = freshness_exit
        self.calls: list[tuple[list[str], dict[str, str]]] = []
        self.timeouts: list[float | None] = []

    def __call__(self, argv: list[str], env: dict[str, str], timeout: float | None = None) -> int:
        self.calls.append((argv, env))
        self.timeouts.append(timeout)
        if argv[1:3] == ["source", "freshness"]:
            if self.sources is not None:
                output = Path(argv[argv.index("--output") + 1])
                body = {"results": self.sources, "elapsed_time": 1.0}
                output.write_text(json.dumps(body))
            return self.freshness_exit
        if self.nodes is not None:
            body = {"results": self.nodes, "elapsed_time": self.elapsed, "args": {"x": 1}}
            (self.target / "run_results.json").write_text(json.dumps(body))
        return self.exit_code


def _run_dbt_main(monkeypatch, runner) -> tuple[int, dict]:
    out = io.StringIO()
    monkeypatch.setattr(worker, "Repository", None)  # the dbt command never touches it
    code = worker.main(["dbt"], out=out, dbt_runner=runner)
    lines = out.getvalue().splitlines()
    assert len(lines) == 1
    return code, json.loads(lines[0])


def test_dbt_success_reports_counts_and_exits_zero(dbt_env, monkeypatch) -> None:
    target = dbt_env()
    nodes = [_node("model.heron.a", "success"), _node("test.heron.t", "pass")]
    sources = [_source("source.heron.raw.yahoo_finance_ohlcv", "pass")]
    runner = FakeDbt(target, 0, nodes, sources=sources)
    code, result = _run_dbt_main(monkeypatch, runner)
    assert code == 0
    assert result == {
        "heron_result": 1,
        "status": "success",
        "job_run_id": str(JOB_ID),
        "error": None,
        "build": {
            "counts": {"pass": 1, "success": 1},
            "nodes": 2,
            "elapsed_seconds": 12.346,
            "failed": [],
            "failed_total": 0,
        },
        "freshness": {"status": "checked", "counts": {"pass": 1}, "stale": []},
    }
    [(argv, env), (fresh_argv, fresh_env)] = runner.calls
    assert argv[1:] == ["build", "--project-dir", str(worker.PROJECT_DIR), "--log-format", "text"]
    assert fresh_argv[1:] == [
        "source",
        "freshness",
        "--project-dir",
        str(worker.PROJECT_DIR),
        "--log-format",
        "text",
        "--output",
        str(target / "sources.json"),
    ]
    assert fresh_env == env
    assert runner.timeouts == [None, worker.FRESHNESS_TIMEOUT_SECONDS]
    for call in (argv, fresh_argv):
        assert "--debug" not in call and "--log-level" not in call
    assert env["DBT_ENV_SECRET_TRANSFORMER_PASSWORD"] == DBT_PASSWORD
    assert env["DBT_TARGET_PATH"] == str(target)
    assert not {k for k in env if "INGEST" in k or "COINGECKO" in k}


def test_dbt_failing_build_lists_failed_nodes(dbt_env, monkeypatch, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    target = dbt_env()
    nodes = [
        _node("model.heron.ok", "success"),
        _node("model.heron.broken", "error"),
        _node("test.heron.not_null_x", "fail"),
        _node("model.heron.later", "skipped"),
        _node("has spaces; drop table", "error"),  # not a unique_id shape: not listed
    ]
    code, result = _run_dbt_main(monkeypatch, FakeDbt(target, 1, nodes))
    assert code == 1
    assert (result["status"], result["error"]) == ("failed", "dbt_failed")
    assert result["build"]["failed"] == ["model.heron.broken", "test.heron.not_null_x"]
    assert result["build"]["failed_total"] == 3
    assert result["build"]["counts"] == {"error": 2, "fail": 1, "skipped": 1, "success": 1}
    text = json.dumps(result)
    for leak in (DBT_PASSWORD, "relation failed", "select", "drop table"):
        assert leak not in text
    assert DBT_PASSWORD not in caplog.text


def test_dbt_failed_build_runs_no_freshness_check(dbt_env, monkeypatch) -> None:
    target = dbt_env()
    runner = FakeDbt(target, 1, [_node("model.heron.broken", "error")], sources=[])
    code, result = _run_dbt_main(monkeypatch, runner)
    assert (code, result["freshness"]) == (1, None)
    assert [argv[1] for argv, _ in runner.calls] == ["build"]


def test_dbt_stale_sources_warn_and_the_build_still_succeeds(dbt_env, monkeypatch) -> None:
    target = dbt_env()
    sources = [
        _source("source.heron.raw.yahoo_finance_ohlcv", "warn"),
        _source("source.heron.raw.coingecko_coins", "pass"),
        _source("source.heron.raw.coingecko_asset_platforms", "runtime error"),
        _source("source.heron.raw.x", "brand new status"),
        _source("not a; unique id", "warn"),  # wrong shape: counted, not listed
        _source("model.heron.not_a_source", "warn"),  # not a source id: not listed
    ]
    nodes = [_node("model.heron.a", "success")]
    code, result = _run_dbt_main(monkeypatch, FakeDbt(target, 0, nodes, sources=sources))
    assert (code, result["status"], result["error"]) == (0, "success", None)
    assert result["freshness"] == {
        "status": "checked",
        "counts": {"other": 1, "pass": 1, "runtime error": 1, "warn": 3},
        "stale": [
            "source.heron.raw.yahoo_finance_ohlcv",
            "source.heron.raw.coingecko_asset_platforms",
            "source.heron.raw.x",
        ],
    }
    text = json.dumps(result)
    for leak in (DBT_PASSWORD, SECRET_MESSAGE, "max_loaded_at"):
        assert leak not in text


def test_dbt_stale_ids_are_capped_at_fifty(dbt_env, monkeypatch) -> None:
    target = dbt_env()
    sources = [_source(f"source.heron.raw.t{n}", "warn") for n in range(80)]
    nodes = [_node("model.heron.a", "success")]
    _, result = _run_dbt_main(monkeypatch, FakeDbt(target, 0, nodes, sources=sources))
    assert result["freshness"]["counts"] == {"warn": 80}
    assert len(result["freshness"]["stale"]) == 50


@pytest.mark.parametrize("freshness_exit", [0, 1, 2])
def test_dbt_freshness_without_output_is_unavailable(dbt_env, monkeypatch, freshness_exit) -> None:
    target = dbt_env()
    (target / "sources.json").write_text('{"results": []}')  # stale: must not be read
    nodes = [_node("model.heron.a", "success")]
    runner = FakeDbt(target, 0, nodes, sources=None, freshness_exit=freshness_exit)
    code, result = _run_dbt_main(monkeypatch, runner)
    assert (code, result["status"]) == (0, "success")
    assert result["freshness"] == {"status": "unavailable"}


@pytest.mark.parametrize(
    "body",
    [
        "{not json",
        '{"results": "x"}',
        '{"results": [1]}',
        '{"results": [{"status": [], "unique_id": "source.heron.raw.a"}]}',  # unhashable
        "[" * 100_000 + "]" * 100_000,  # too deep for the JSON parser
    ],
)
def test_dbt_unreadable_freshness_is_unavailable(dbt_env, monkeypatch, body) -> None:
    target = dbt_env()
    nodes = [_node("model.heron.a", "success")]
    build = FakeDbt(target, 0, nodes)

    def runner(argv, env, timeout=None) -> int:
        if argv[1] == "source":
            Path(argv[argv.index("--output") + 1]).write_text(body)
            return 0
        return build(argv, env)

    code, result = _run_dbt_main(monkeypatch, runner)
    assert (code, result["freshness"]) == (0, {"status": "unavailable"})


def test_dbt_freshness_crash_keeps_the_build_success(dbt_env, monkeypatch, caplog) -> None:
    target = dbt_env()
    build = FakeDbt(target, 0, [_node("model.heron.a", "success")])

    def runner(argv, env, timeout=None) -> int:
        if argv[1] == "source":
            raise OSError(f"exec failed {DBT_PASSWORD}")
        return build(argv, env)

    code, result = _run_dbt_main(monkeypatch, runner)
    assert (code, result["status"], result["freshness"]) == (
        0,
        "success",
        {"status": "unavailable"},
    )
    assert DBT_PASSWORD not in caplog.text


def test_dbt_freshness_timeout_keeps_the_build_success(dbt_env, monkeypatch) -> None:
    target = dbt_env()
    build = FakeDbt(target, 0, [_node("model.heron.a", "success")])

    def runner(argv, env, timeout=None) -> int:
        if argv[1] == "source":
            raise subprocess.TimeoutExpired(argv, timeout)
        return build(argv, env)

    code, result = _run_dbt_main(monkeypatch, runner)
    assert (code, result["status"]) == (0, "success")
    assert result["freshness"] == {"status": "unavailable"}


def test_dbt_failed_ids_are_capped_at_fifty(dbt_env, monkeypatch) -> None:
    target = dbt_env()
    nodes = [_node(f"model.heron.m{n}", "error") for n in range(80)]
    _, result = _run_dbt_main(monkeypatch, FakeDbt(target, 1, nodes))
    assert len(result["build"]["failed"]) == 50
    assert result["build"]["failed_total"] == 80


@pytest.mark.parametrize(("exit_code", "error"), [(0, "missing_run_results"), (2, "dbt_error")])
def test_dbt_missing_run_results_fails(dbt_env, monkeypatch, exit_code, error) -> None:
    target = dbt_env()
    (target / "run_results.json").write_text('{"results": [], "elapsed_time": 1}')  # stale
    code, result = _run_dbt_main(monkeypatch, FakeDbt(target, exit_code, None))
    assert code == 1
    assert (result["status"], result["error"], result["build"]) == ("failed", error, None)


def test_dbt_unreadable_run_results_fail(dbt_env, monkeypatch) -> None:
    target = dbt_env()

    def runner(argv, env) -> int:
        (target / "run_results.json").write_text("{not json")
        return 0

    code, result = _run_dbt_main(monkeypatch, runner)
    assert (code, result["error"]) == (1, "missing_run_results")


def test_dbt_no_op_is_counted_and_not_failed(dbt_env, monkeypatch) -> None:
    target = dbt_env()
    nodes = [_node("model.heron.a", "success"), _node("operation.heron.hook", "no-op")]
    _, result = _run_dbt_main(monkeypatch, FakeDbt(target, 0, nodes))
    assert result["status"] == "success"
    assert result["build"]["counts"] == {"no-op": 1, "success": 1}
    assert (result["build"]["failed"], result["build"]["failed_total"]) == ([], 0)


def test_dbt_unknown_status_counts_as_other_and_failed(dbt_env, monkeypatch) -> None:
    target = dbt_env()
    nodes = [_node("model.heron.a", "something new")]
    _, result = _run_dbt_main(monkeypatch, FakeDbt(target, 0, nodes, elapsed="NaN"))
    assert result["build"]["counts"] == {"other": 1}
    assert result["build"]["failed"] == ["model.heron.a"]
    assert result["build"]["elapsed_seconds"] is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"DBT_ENV_SECRET_TRANSFORMER_PASSWORD": None},
        {"DBT_ENV_SECRET_TRANSFORMER_PASSWORD": "change-me"},
        {"HERON_JOB_RUN_ID": "not-a-uuid"},
        {"DBT_TARGET_PATH": None},
    ],
)
def test_dbt_invalid_config_names_fields_only(dbt_env, monkeypatch, caplog, overrides) -> None:
    dbt_env(**overrides)
    runner = FakeDbt(None, 0, None)
    code, result = _run_dbt_main(monkeypatch, runner)
    assert (code, result["error"], runner.calls) == (1, "invalid_config", [])
    assert DBT_PASSWORD not in caplog.text


def test_dbt_runner_crash_is_a_fixed_code(dbt_env, monkeypatch, caplog) -> None:
    dbt_env()

    def runner(argv, env) -> int:
        raise OSError(f"exec failed {DBT_PASSWORD}")

    code, result = _run_dbt_main(monkeypatch, runner)
    assert (code, result["error"]) == (1, "unexpected_error")
    assert DBT_PASSWORD not in caplog.text


def test_dbt_infinite_elapsed_time_is_dropped(dbt_env, monkeypatch) -> None:
    target = dbt_env()
    nodes = [_node("model.heron.a", "success")]
    code, result = _run_dbt_main(monkeypatch, FakeDbt(target, 0, nodes, elapsed=float("inf")))
    assert code == 0
    assert result["build"]["elapsed_seconds"] is None
