"""Worker entrypoint and the all-or-nothing ingest run (IP-0003 T-0004).

The database and the vendors are fakes here; the live path is covered by the
end-to-end integration test (T-0007).
"""

import io
import json
import logging
from datetime import UTC, datetime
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


@pytest.mark.parametrize("argv", [[], ["dbt"], ["ingest", "--extra"]])
def test_main_accepts_only_the_ingest_command(env, monkeypatch, argv) -> None:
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
