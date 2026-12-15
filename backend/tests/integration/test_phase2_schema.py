"""Phase 2 schema: config registry, audit job tables, raw tables (IP-0003 T-0001).

Revisions 0003-0005 create the tables as `migrator` and add no grants. These
tests prove the starter seed and its idempotency, the constraints, and the
grant matrix that comes only from the default privileges in init-roles.sql:

- config: app_writer DML; ingest_writer and dbt_transformer SELECT.
- audit:  app_writer DML; no other role.
- raw:    ingest_writer INSERT and SELECT (with the sequence); dbt_transformer
          SELECT; nobody else, and nobody can UPDATE or DELETE.

The session fixture already ran downgrade to the baseline and upgrade to head,
so every check also covers a re-created schema. Every write runs in a
transaction that is rolled back.
"""

import importlib.util
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg import errors
from sqlalchemy import URL, create_engine

from tests.integration.conftest import DB_NAME, ComposeStack
from tests.integration.test_roles import allowed

pytestmark = pytest.mark.integration

MIGRATIONS = Path(__file__).resolve().parents[2] / "alembic" / "versions"
ROLES = ("app_writer", "ingest_writer", "dbt_transformer", "mcp_reader")
DML = ("select", "insert", "update", "delete")

ASSET_ID = "00000000-0000-4000-8000-0000000000a1"
BATCH_ID = "00000000-0000-4000-8000-0000000000c1"

# Every insert gives an explicit id where the table has one, so it needs only
# the table privilege. "insert_default" also uses the bigserial sequence.
INSERTS = {
    "config.tracked_assets": (
        "INSERT INTO config.tracked_assets (id, symbol, name, asset_class) "
        "VALUES ('00000000-0000-4000-8000-0000000000a1', 'PROBE', 'Probe', 'crypto')"
    ),
    "config.asset_source_mappings": (
        "INSERT INTO config.asset_source_mappings (id, asset_id, source_name, external_id) "
        "SELECT '00000000-0000-4000-8000-0000000000a2', id, 'coingecko', 'probe-coin' "
        "FROM config.tracked_assets WHERE symbol = 'AAPL'"
    ),
    "audit.job_runs": (
        "INSERT INTO audit.job_runs (id, job_type, source_name, status, trigger_type, "
        "finished_at) VALUES ('00000000-0000-4000-8000-0000000000b1', "
        "'ingest', 'coingecko', 'SUCCESS', 'manual', now())"
    ),
    "audit.job_logs": (
        "INSERT INTO audit.job_logs (id, job_run_id, seq, stream, line) "
        "SELECT -1, id, 1000000, 'stdout', 'probe' FROM audit.job_runs LIMIT 1"
    ),
    "raw.coingecko_market_chart": (
        "INSERT INTO raw.coingecko_market_chart "
        "(id, batch_id, asset_id, external_id, request_params, payload) "
        "VALUES (-1, '00000000-0000-4000-8000-0000000000c1', "
        "'00000000-0000-4000-8000-0000000000a1', 'bitcoin', '{}', '{}')"
    ),
    "raw.yahoo_finance_ohlcv": (
        "INSERT INTO raw.yahoo_finance_ohlcv "
        "(id, batch_id, asset_id, external_id, request_params, payload) "
        "VALUES (-1, '00000000-0000-4000-8000-0000000000c1', "
        "'00000000-0000-4000-8000-0000000000a1', 'AAPL', '{}', '{}')"
    ),
}
UPDATE_COLUMN = {
    "config.tracked_assets": "name = name",
    "config.asset_source_mappings": "priority = priority",
    "audit.job_runs": "metadata = metadata",
    "audit.job_logs": "line = line",
    "raw.coingecko_market_chart": "payload = payload",
    "raw.yahoo_finance_ohlcv": "payload = payload",
}
TABLES = tuple(INSERTS)

# Spec 5.1 through the default privileges. Anything not listed is denied.
EXPECTED: dict[str, dict[str, frozenset[str]]] = {
    "app_writer": {table: frozenset(DML) for table in TABLES if not table.startswith("raw.")},
    "ingest_writer": {
        **{table: frozenset({"select"}) for table in TABLES if table.startswith("config.")},
        **{table: frozenset({"select", "insert"}) for table in TABLES if table.startswith("raw.")},
    },
    "dbt_transformer": {
        table: frozenset({"select"}) for table in TABLES if table.startswith(("config.", "raw."))
    },
    "mcp_reader": {},
}


def _sql(operation: str, table: str) -> str:
    # Table names are the fixed constants above, never input.
    return {
        "select": f"SELECT count(*) FROM {table}",  # noqa: S608
        "insert": INSERTS[table],
        "update": f"UPDATE {table} SET {UPDATE_COLUMN[table]}",  # noqa: S608
        "delete": f"DELETE FROM {table} WHERE false",  # noqa: S608
    }[operation]


@pytest.fixture(scope="module")
def conns(stack: ComposeStack) -> Iterator[dict[str, psycopg.Connection]]:
    opened = {role: stack.connect(role, autocommit=True) for role in ("migrator", *ROLES)}
    try:
        yield opened
    finally:
        for conn in opened.values():
            conn.close()


@pytest.fixture(scope="module", autouse=True)
def one_job_row(conns) -> Iterator[None]:
    """A job row, so the job_logs insert probe has a parent to reference."""
    migrator = conns["migrator"]
    migrator.execute(
        "INSERT INTO audit.job_runs (id, job_type, source_name, status, trigger_type, "
        "failure_reason, finished_at) VALUES "
        "('00000000-0000-4000-8000-0000000000b0', 'ingest', 'yahoo_finance', 'FAILED', "
        "'schedule', 'worker_failed', now())"
    )
    try:
        yield
    finally:
        migrator.execute(
            "DELETE FROM audit.job_runs WHERE id = '00000000-0000-4000-8000-0000000000b0'"
        )


def _fails(conn: psycopg.Connection, sql: str, error: type[Exception]) -> bool:
    try:
        with conn.transaction(force_rollback=True):
            conn.execute(sql)
    except error:
        return True
    return False


# --- Grants -----------------------------------------------------------------


@pytest.mark.parametrize("operation", DML)
@pytest.mark.parametrize("table", TABLES)
@pytest.mark.parametrize("role", ROLES)
def test_grant_matrix(conns, role: str, table: str, operation: str) -> None:
    expected = operation in EXPECTED[role].get(table, frozenset())
    assert allowed(conns[role], _sql(operation, table)) is expected


@pytest.mark.parametrize("table", ("raw.coingecko_market_chart", "raw.yahoo_finance_ohlcv"))
def test_ingest_writer_can_insert_with_sequence_default(conns, table: str) -> None:
    sql = (
        f"INSERT INTO {table} (batch_id, asset_id, external_id, request_params, payload) "  # noqa: S608
        f"VALUES ('{BATCH_ID}', '{ASSET_ID}', 'x', '{{}}', '{{}}')"
    )
    assert allowed(conns["ingest_writer"], sql)


def test_app_writer_can_insert_job_log_with_sequence_default(conns) -> None:
    sql = (
        "INSERT INTO audit.job_logs (job_run_id, seq, stream, line) "
        "SELECT id, 1000001, 'stderr', 'probe' FROM audit.job_runs LIMIT 1"
    )
    assert allowed(conns["app_writer"], sql)


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("table", TABLES)
def test_no_role_can_alter_or_drop(conns, role: str, table: str) -> None:
    assert not allowed(conns[role], f"ALTER TABLE {table} ADD COLUMN it_probe int")
    assert not allowed(conns[role], f"DROP TABLE {table}")


# --- Starter seed -----------------------------------------------------------


def _seed_rows(conn: psycopg.Connection) -> set[tuple]:
    rows = conn.execute(
        "SELECT a.symbol, a.asset_class, m.source_name, m.external_id, m.priority "
        "FROM config.tracked_assets a JOIN config.asset_source_mappings m ON m.asset_id = a.id "
        "WHERE a.is_active AND m.is_active"
    ).fetchall()
    return set(rows)


EXPECTED_SEED = {
    ("BTC", "crypto", "coingecko", "bitcoin", 1),
    ("BTC", "crypto", "yahoo_finance", "BTC-USD", 2),
    ("ETH", "crypto", "coingecko", "ethereum", 1),
    ("ETH", "crypto", "yahoo_finance", "ETH-USD", 2),
    ("AAPL", "equity", "yahoo_finance", "AAPL", 1),
    ("SPY", "etf", "yahoo_finance", "SPY", 1),
}


# Other modules share the stack and leave their own assets behind, deactivated
# (config rows are not deleted); they all use symbols starting with IT.
NOT_TEST_ASSET = "symbol NOT LIKE 'IT%'"


def test_starter_seed_content(conns) -> None:
    assert _seed_rows(conns["migrator"]) == EXPECTED_SEED
    count = (
        conns["migrator"]
        .execute(f"SELECT count(*) FROM config.tracked_assets WHERE {NOT_TEST_ASSET}")  # noqa: S608
        .fetchone()
    )
    assert count == (4,)


def test_starter_seed_is_idempotent(stack: ComposeStack, conns) -> None:
    spec = importlib.util.spec_from_file_location(
        "migration_0003", MIGRATIONS / "0003_config_registry.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    url = URL.create(
        "postgresql+psycopg",
        username="migrator",
        password=stack.passwords["migrator"],
        host=stack.host,
        port=stack.port,
        database=DB_NAME,
        query={"sslmode": "disable"},
    )
    engine = create_engine(url, hide_parameters=True)
    try:
        with engine.begin() as connection:
            module.seed(connection)
            module.seed(connection)
    finally:
        engine.dispose()
    assert _seed_rows(conns["migrator"]) == EXPECTED_SEED
    counts = (
        conns["migrator"]
        .execute(
            f"SELECT (SELECT count(*) FROM config.tracked_assets WHERE {NOT_TEST_ASSET}), "  # noqa: S608
            "(SELECT count(*) FROM config.asset_source_mappings m"
            " JOIN config.tracked_assets a ON a.id = m.asset_id"
            f" WHERE a.{NOT_TEST_ASSET})"
        )
        .fetchone()
    )
    assert counts == (4, 6)


# --- Constraints ------------------------------------------------------------

ASSET_COLUMNS = "INSERT INTO config.tracked_assets (symbol, name, asset_class"


@pytest.mark.parametrize(
    ("sql", "error"),
    [
        (f"{ASSET_COLUMNS}) VALUES ('BTC', 'Dup', 'crypto')", errors.UniqueViolation),
        (f"{ASSET_COLUMNS}) VALUES ('btc2', 'Lower', 'crypto')", errors.CheckViolation),
        (f"{ASSET_COLUMNS}) VALUES (' X ', 'Spaces', 'crypto')", errors.CheckViolation),
        (f"{ASSET_COLUMNS}) VALUES ('', 'Empty', 'crypto')", errors.CheckViolation),
        (f"{ASSET_COLUMNS}) VALUES ('X1', ' ', 'crypto')", errors.CheckViolation),
        (f"{ASSET_COLUMNS}) VALUES ('X1', 'Bond', 'bond')", errors.CheckViolation),
        (
            f"{ASSET_COLUMNS}, base_currency) VALUES ('X1', 'Cur', 'crypto', 'usd')",
            errors.CheckViolation,
        ),
        (
            f"{ASSET_COLUMNS}, metadata) VALUES ('X1', 'Meta', 'crypto', '[]')",
            errors.CheckViolation,
        ),
    ],
)
def test_asset_constraints(conns, sql: str, error: type[Exception]) -> None:
    assert _fails(conns["app_writer"], sql, error)


def _mapping(symbol: str, source: str, external_id: str, priority: int = 1) -> str:
    return (
        "INSERT INTO config.asset_source_mappings "  # noqa: S608 - test constants
        "(asset_id, source_name, external_id, priority) "
        f"SELECT id, '{source}', '{external_id}', {priority} "
        f"FROM config.tracked_assets WHERE symbol = '{symbol}'"
    )


@pytest.mark.parametrize(
    ("sql", "error"),
    [
        # A vendor id maps to one asset only.
        (_mapping("AAPL", "coingecko", "bitcoin"), errors.UniqueViolation),
        # An asset has one mapping per source.
        (_mapping("BTC", "coingecko", "bitcoin-two"), errors.UniqueViolation),
        (_mapping("AAPL", "binance", "AAPL"), errors.CheckViolation),
        (_mapping("AAPL", "coingecko", " apple "), errors.CheckViolation),
        (_mapping("AAPL", "coingecko", ""), errors.CheckViolation),
        (_mapping("AAPL", "coingecko", "apple", 0), errors.CheckViolation),
        (
            "INSERT INTO config.asset_source_mappings (asset_id, source_name, external_id) "
            "VALUES ('00000000-0000-4000-8000-00000000dead', 'coingecko', 'ghost')",
            errors.ForeignKeyViolation,
        ),
    ],
)
def test_mapping_constraints(conns, sql: str, error: type[Exception]) -> None:
    assert _fails(conns["app_writer"], sql, error)


def test_mapping_accepts_valid_row(conns) -> None:
    assert not _fails(conns["app_writer"], _mapping("AAPL", "coingecko", "apple-x", 2), Exception)


JOB_COLUMNS = "INSERT INTO audit.job_runs (job_type, source_name, status, trigger_type"
CHECK = errors.CheckViolation


@pytest.mark.parametrize(
    ("sql", "error"),
    [
        (f"{JOB_COLUMNS}) VALUES ('report', NULL, 'PENDING', 'manual')", CHECK),
        (f"{JOB_COLUMNS}) VALUES ('ingest', 'binance', 'PENDING', 'manual')", CHECK),
        (f"{JOB_COLUMNS}) VALUES ('ingest', NULL, 'PENDING', 'manual')", CHECK),
        (f"{JOB_COLUMNS}) VALUES ('ingest', 'coingecko', 'DONE', 'manual')", CHECK),
        (f"{JOB_COLUMNS}) VALUES ('ingest', 'coingecko', 'PENDING', 'api')", CHECK),
        # FAILED needs a reason, and only FAILED may have one.
        (
            f"{JOB_COLUMNS}, finished_at) "
            "VALUES ('ingest', 'coingecko', 'FAILED', 'manual', now())",
            CHECK,
        ),
        (
            f"{JOB_COLUMNS}, failure_reason) "
            "VALUES ('ingest', 'coingecko', 'RUNNING', 'manual', 'timeout')",
            CHECK,
        ),
        (
            f"{JOB_COLUMNS}, failure_reason, finished_at) "
            "VALUES ('ingest', 'coingecko', 'FAILED', 'manual', 'oops', now())",
            CHECK,
        ),
        # A finished job has finished_at; an unfinished one has not.
        (f"{JOB_COLUMNS}) VALUES ('ingest', 'coingecko', 'SUCCESS', 'manual')", CHECK),
        (
            f"{JOB_COLUMNS}, finished_at) "
            "VALUES ('ingest', 'coingecko', 'RUNNING', 'manual', now())",
            CHECK,
        ),
        # A RUNNING job has started_at.
        (f"{JOB_COLUMNS}) VALUES ('ingest', 'coingecko', 'RUNNING', 'manual')", CHECK),
        (
            f"{JOB_COLUMNS}, triggered_by) VALUES "
            "('ingest', 'coingecko', 'PENDING', 'manual', '00000000-0000-4000-8000-00000000dead')",
            errors.ForeignKeyViolation,
        ),
    ],
)
def test_job_run_constraints(conns, sql: str, error: type[Exception]) -> None:
    assert _fails(conns["app_writer"], sql, error)


def test_one_active_job_per_source(conns) -> None:
    conn = conns["app_writer"]
    with conn.transaction(force_rollback=True):
        conn.execute(f"{JOB_COLUMNS}) VALUES ('ingest', 'coingecko', 'PENDING', 'manual')")
        # The other source and a finished job of the same source are fine.
        conn.execute(
            f"{JOB_COLUMNS}, started_at) "
            "VALUES ('ingest', 'yahoo_finance', 'RUNNING', 'schedule', now())"
        )
        conn.execute(
            f"{JOB_COLUMNS}, finished_at) "
            "VALUES ('ingest', 'coingecko', 'SUCCESS', 'manual', now())"
        )
        with pytest.raises(errors.UniqueViolation), conn.transaction():
            conn.execute(
                f"{JOB_COLUMNS}, started_at) "
                "VALUES ('ingest', 'coingecko', 'RUNNING', 'schedule', now())"
            )


@pytest.mark.parametrize(
    ("values", "error"),
    [
        ("1, 'stdout', 'dup'", errors.UniqueViolation),
        ("0, 'stdout', 'zero'", errors.CheckViolation),
        ("2, 'console', 'bad stream'", errors.CheckViolation),
        ("3, 'stdout', repeat('x', 8193)", errors.CheckViolation),
    ],
)
def test_job_log_constraints(conns, values: str, error: type[Exception]) -> None:
    conn = conns["app_writer"]
    with conn.transaction(force_rollback=True):
        job = conn.execute(
            f"{JOB_COLUMNS}) VALUES ('ingest', 'coingecko', 'PENDING', 'manual') RETURNING id"
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO audit.job_logs (job_run_id, seq, stream, line) "
            "VALUES (%s, 1, 'stdout', 'first')",
            (job,),
        )
        with pytest.raises(error), conn.transaction():
            conn.execute(
                f"INSERT INTO audit.job_logs (job_run_id, seq, stream, line) SELECT %s, {values}",
                (job,),
            )


def test_job_logs_are_deleted_with_their_job(conns) -> None:
    conn = conns["app_writer"]
    with conn.transaction(force_rollback=True):
        job = conn.execute(
            f"{JOB_COLUMNS}) VALUES ('ingest', 'coingecko', 'PENDING', 'manual') RETURNING id"
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO audit.job_logs (job_run_id, seq, stream, line) "
            "VALUES (%s, 1, 'stdout', 'line')",
            (job,),
        )
        conn.execute("DELETE FROM audit.job_runs WHERE id = %s", (job,))
        left = conn.execute(
            "SELECT count(*) FROM audit.job_logs WHERE job_run_id = %s", (job,)
        ).fetchone()
        assert left == (0,)


def test_raw_request_params_must_be_object(conns) -> None:
    sql = (
        "INSERT INTO raw.coingecko_market_chart "
        "(batch_id, asset_id, external_id, request_params, payload) "
        "VALUES ('00000000-0000-4000-8000-0000000000c1', "
        "'00000000-0000-4000-8000-0000000000a1', 'bitcoin', '[]', '{}')"
    )
    assert _fails(conns["ingest_writer"], sql, errors.CheckViolation)


@pytest.mark.parametrize("table", ("raw.coingecko_market_chart", "raw.yahoo_finance_ohlcv"))
def test_raw_one_row_per_asset_per_batch(conns, table: str) -> None:
    conn = conns["ingest_writer"]
    insert = (
        f"INSERT INTO {table} (batch_id, asset_id, external_id, request_params, payload) "
        "SELECT gen_random_uuid(), %s, 'x', '{}', '{}' RETURNING batch_id"
    )
    with conn.transaction(force_rollback=True):
        batch = conn.execute(insert, (ASSET_ID,)).fetchone()[0]
        # Another asset in the same batch is fine; the same asset again is not.
        conn.execute(
            f"INSERT INTO {table} (batch_id, asset_id, external_id, request_params, payload) "  # noqa: S608
            "VALUES (%s, gen_random_uuid(), 'y', '{}', '{}')",
            (batch,),
        )
        with pytest.raises(errors.UniqueViolation), conn.transaction():
            conn.execute(
                f"INSERT INTO {table} (batch_id, asset_id, external_id, request_params, payload) "  # noqa: S608
                "VALUES (%s, %s, 'x', '{}', '{}')",
                (batch, ASSET_ID),
            )
