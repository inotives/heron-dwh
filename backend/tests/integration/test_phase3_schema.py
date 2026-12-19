"""Phase 3 schema: dbt jobs, the dbt queue indexes, catalogue raw tables (IP-0004 T-0001).

Revisions 0006 and 0007 add no grants. These tests prove:

- audit.job_runs accepts dbt jobs and the `dag` trigger, refuses a dbt job with
  a source, and holds at most one PENDING and one RUNNING dbt job.
- raw.coingecko_coins and raw.coingecko_asset_platforms get the raw grant
  pattern from the default privileges, keep one row per batch, and accept
  only an object as request_params and an array as payload.
- config.tracked_assets accepts the `commodity` asset class.
- Each downgrade guard refuses while rows it would invalidate exist.

The session fixture already ran downgrade to the baseline and upgrade to head.
Every write runs in a transaction that is rolled back. Other test files share
the stack and may leave dbt jobs or commodity assets behind, so the queue and
guard tests first clear those rows inside their own rolled-back transaction.
"""

from collections.abc import Iterator

import psycopg
import pytest
from psycopg import errors

from tests.integration.conftest import ComposeStack
from tests.integration.test_roles import allowed

pytestmark = pytest.mark.integration

ROLES = ("app_writer", "ingest_writer", "dbt_transformer", "mcp_reader")
DML = ("select", "insert", "update", "delete")
CATALOGUES = ("raw.coingecko_coins", "raw.coingecko_asset_platforms")
EXPECTED = {
    "app_writer": frozenset(),
    "ingest_writer": frozenset({"select", "insert"}),
    "dbt_transformer": frozenset({"select"}),
    "mcp_reader": frozenset(),
}
JOB_COLUMNS = "INSERT INTO audit.job_runs (job_type, source_name, status, trigger_type"


@pytest.fixture(scope="module")
def conns(stack: ComposeStack) -> Iterator[dict[str, psycopg.Connection]]:
    opened = {role: stack.connect(role, autocommit=True) for role in ("migrator", *ROLES)}
    try:
        yield opened
    finally:
        for conn in opened.values():
            conn.close()


def _fails(conn: psycopg.Connection, sql: str, error: type[Exception]) -> bool:
    try:
        with conn.transaction(force_rollback=True):
            conn.execute(sql)
    except error:
        return True
    return False


def _clear_active_jobs(conn: psycopg.Connection, *, dbt_only: bool = True) -> None:
    # Inside the caller's rolled-back transaction. Clear only what the test
    # inserts, so the row locks taken here stay as few as possible.
    scope = "job_type = 'dbt' AND " if dbt_only else ""
    conn.execute(f"DELETE FROM audit.job_runs WHERE {scope}status IN ('PENDING', 'RUNNING')")  # noqa: S608


def _catalogue_sql(operation: str, table: str) -> str:
    # Table names are the fixed constants above, never input.
    return {
        "select": f"SELECT count(*) FROM {table}",  # noqa: S608
        "insert": (
            f"INSERT INTO {table} (id, batch_id, request_params, payload) "  # noqa: S608
            "VALUES (-1, gen_random_uuid(), '{}', '[]')"
        ),
        "update": f"UPDATE {table} SET payload = payload",  # noqa: S608
        "delete": f"DELETE FROM {table} WHERE false",  # noqa: S608
    }[operation]


# --- Catalogue raw tables ---------------------------------------------------


@pytest.mark.parametrize("operation", DML)
@pytest.mark.parametrize("table", CATALOGUES)
@pytest.mark.parametrize("role", ROLES)
def test_catalogue_grant_matrix(conns, role: str, table: str, operation: str) -> None:
    expected = operation in EXPECTED[role]
    assert allowed(conns[role], _catalogue_sql(operation, table)) is expected


@pytest.mark.parametrize("table", CATALOGUES)
def test_ingest_writer_inserts_with_sequence_default(conns, table: str) -> None:
    sql = (
        f"INSERT INTO {table} (batch_id, request_params, payload) "  # noqa: S608
        "VALUES (gen_random_uuid(), '{}', '[{\"id\": \"x\"}]')"
    )
    assert allowed(conns["ingest_writer"], sql)


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("table", CATALOGUES)
def test_no_role_can_alter_or_drop_catalogues(conns, role: str, table: str) -> None:
    assert not allowed(conns[role], f"ALTER TABLE {table} ADD COLUMN it_probe int")
    assert not allowed(conns[role], f"DROP TABLE {table}")


@pytest.mark.parametrize("table", CATALOGUES)
@pytest.mark.parametrize(
    ("params", "payload"),
    [("'[]'", "'[]'"), ("'{}'", "'{}'"), ("'{}'", "'\"text\"'")],
)
def test_catalogue_shape_checks(conns, table: str, params: str, payload: str) -> None:
    sql = (
        f"INSERT INTO {table} (batch_id, request_params, payload) "  # noqa: S608
        f"VALUES (gen_random_uuid(), {params}, {payload})"
    )
    assert _fails(conns["ingest_writer"], sql, errors.CheckViolation)


@pytest.mark.parametrize("table", CATALOGUES)
def test_catalogue_one_row_per_batch(conns, table: str) -> None:
    conn = conns["ingest_writer"]
    insert = (
        f"INSERT INTO {table} (batch_id, request_params, payload) "  # noqa: S608
        "VALUES (%s, '{}', '[]')"
    )
    with conn.transaction(force_rollback=True):
        batch = conn.execute("SELECT gen_random_uuid()").fetchone()[0]
        conn.execute(insert, (batch,))
        with pytest.raises(errors.UniqueViolation), conn.transaction():
            conn.execute(insert, (batch,))


# --- Asset class --------------------------------------------------------------


def test_commodity_asset_class_is_accepted(conns) -> None:
    sql = (
        "INSERT INTO config.tracked_assets (symbol, name, asset_class) "
        "VALUES ('IT-GOLD', 'Gold probe', 'commodity')"
    )
    assert not _fails(conns["app_writer"], sql, Exception)
    assert _fails(
        conns["app_writer"],
        "INSERT INTO config.tracked_assets (symbol, name, asset_class) "
        "VALUES ('IT-BOND', 'Bond probe', 'bond')",
        errors.CheckViolation,
    )


# --- dbt jobs -----------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        f"{JOB_COLUMNS}) VALUES ('dbt', NULL, 'PENDING', 'dag')",
        f"{JOB_COLUMNS}) VALUES ('dbt', NULL, 'PENDING', 'manual')",
        f"{JOB_COLUMNS}, started_at) VALUES ('dbt', NULL, 'RUNNING', 'dag', now())",
    ],
)
def test_dbt_job_is_accepted(conns, sql: str) -> None:
    conn = conns["app_writer"]
    with conn.transaction(force_rollback=True):
        _clear_active_jobs(conn)
        conn.execute(sql)


@pytest.mark.parametrize(
    "sql",
    [
        f"{JOB_COLUMNS}) VALUES ('dbt', 'coingecko', 'PENDING', 'dag')",
        f"{JOB_COLUMNS}) VALUES ('dbt', NULL, 'PENDING', 'api')",
        f"{JOB_COLUMNS}) VALUES ('report', NULL, 'PENDING', 'manual')",
    ],
)
def test_dbt_job_constraints(conns, sql: str) -> None:
    assert _fails(conns["app_writer"], sql, errors.CheckViolation)


@pytest.mark.parametrize(
    "status_columns",
    [
        ("PENDING", "", ""),
        ("RUNNING", ", started_at", ", now()"),
    ],
)
def test_at_most_one_dbt_job_per_status(conns, status_columns) -> None:
    status, extra_columns, extra_values = status_columns
    insert = f"{JOB_COLUMNS}{extra_columns}) VALUES ('dbt', NULL, '{status}', 'dag'{extra_values})"
    conn = conns["app_writer"]
    with conn.transaction(force_rollback=True):
        _clear_active_jobs(conn)
        conn.execute(insert)
        with pytest.raises(errors.UniqueViolation), conn.transaction():
            conn.execute(insert)


def test_queue_holds_one_pending_and_one_running_and_finished_history(conns) -> None:
    conn = conns["app_writer"]
    with conn.transaction(force_rollback=True):
        _clear_active_jobs(conn, dbt_only=False)
        conn.execute(f"{JOB_COLUMNS}) VALUES ('dbt', NULL, 'PENDING', 'dag')")
        conn.execute(f"{JOB_COLUMNS}, started_at) VALUES ('dbt', NULL, 'RUNNING', 'dag', now())")
        for _ in range(2):
            conn.execute(
                f"{JOB_COLUMNS}, finished_at) VALUES ('dbt', NULL, 'SUCCESS', 'dag', now())"
            )
        # Ingestion jobs keep their own per-source limit alongside the queue.
        conn.execute(f"{JOB_COLUMNS}) VALUES ('ingest', 'coingecko', 'PENDING', 'manual')")
        conn.execute(f"{JOB_COLUMNS}) VALUES ('ingest', 'yahoo_finance', 'PENDING', 'schedule')")


# --- Downgrade guards ---------------------------------------------------------


def _guard(module_name: str) -> str:
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "alembic" / "versions" / f"{module_name}.py"
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.GUARD


def test_dbt_downgrade_guard_refuses_with_dbt_rows(conns) -> None:
    conn = conns["migrator"]
    with conn.transaction(force_rollback=True):
        conn.execute("DELETE FROM audit.job_runs WHERE job_type = 'dbt' OR trigger_type = 'dag'")
        conn.execute(_guard("0006_dbt_jobs"))  # no dbt rows: passes
        conn.execute(f"{JOB_COLUMNS}) VALUES ('dbt', NULL, 'PENDING', 'dag')")
        with pytest.raises(errors.RaiseException), conn.transaction():
            conn.execute(_guard("0006_dbt_jobs"))


def test_catalogue_downgrade_guard_refuses_with_commodity(conns) -> None:
    conn = conns["migrator"]
    with conn.transaction(force_rollback=True):
        conn.execute(
            "UPDATE config.tracked_assets SET asset_class = 'crypto' "
            "WHERE asset_class = 'commodity'"
        )
        conn.execute(_guard("0007_reference_catalogues"))  # no commodity: passes
        conn.execute(
            "INSERT INTO config.tracked_assets (symbol, name, asset_class) "
            "VALUES ('IT-SILVER', 'Silver probe', 'commodity')"
        )
        with pytest.raises(errors.RaiseException), conn.transaction():
            conn.execute(_guard("0007_reference_catalogues"))


def test_pat_expiry_downgrade_guard_refuses_with_never_expiring_pat(conns) -> None:
    """IP-0006: 0008 cannot be undone while a never-expiring PAT exists."""
    conn = conns["migrator"]
    with conn.transaction(force_rollback=True):
        conn.execute("DELETE FROM auth.personal_access_tokens WHERE expires_at IS NULL")
        conn.execute(_guard("0008_pat_optional_expiry"))  # none: passes
        user_id = conn.execute(
            "INSERT INTO auth.users (email, role)"
            " VALUES ('it-never-guard@example.com', 'data_analyst') RETURNING id"
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO auth.personal_access_tokens"
            " (user_id, name, token_prefix, token_hash, expires_at)"
            " VALUES (%s, 'it-never', 'itnever0', 'it-never-hash-not-real', NULL)",
            (user_id,),
        )
        with pytest.raises(errors.RaiseException), conn.transaction():
            conn.execute(_guard("0008_pat_optional_expiry"))
