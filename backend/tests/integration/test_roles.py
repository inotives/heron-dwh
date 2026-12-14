"""Role and grant matrix (spec 5.1, D8, D17, D19; Phase 0 exit criteria).

Each role connects over TCP with its own password to the disposable
`heron-test` database and tries allowed and forbidden statements. The probe
tables were created after init as `migrator` and `dbt_transformer`, so every
allowed statement also proves the default privileges in init-roles.sql.
Every attempted write runs in a transaction that is rolled back.
"""

from collections.abc import Iterator

import psycopg
import pytest
from psycopg import errors

from tests.integration.conftest import (
    APP_ROLES,
    APP_SCHEMAS,
    DBT_SCHEMAS,
    HEAD_REVISION,
    MIGRATOR_SCHEMAS,
    PROBE_TABLE,
    SUPERUSER,
    ComposeStack,
)

pytestmark = pytest.mark.integration

# allowed() opens every transaction READ WRITE, so a denial is always a
# missing privilege. The mcp_reader read-only default is tested separately.
DENIED = errors.InsufficientPrivilege
DML = frozenset({"select", "insert", "update", "delete"})
OPERATIONS = ("select", "insert", "update", "delete", "create")

# Spec 5.1. Anything not listed is denied.
EXPECTED: dict[str, dict[str, frozenset[str]]] = {
    "migrator": {schema: DML | {"create"} for schema in MIGRATOR_SCHEMAS},
    "app_writer": {schema: DML for schema in ("auth", "config", "audit")},
    "ingest_writer": {"raw": frozenset({"select", "insert"}), "config": frozenset({"select"})},
    "dbt_transformer": {
        "raw": frozenset({"select"}),
        "config": frozenset({"select"}),
        **{schema: DML | {"create"} for schema in DBT_SCHEMAS},
    },
    "mcp_reader": {"mart": frozenset({"select"})},
}


def _sql(operation: str, schema: str) -> str:
    # schema and table names are fixed constants from conftest, never input.
    table = f"{schema}.{PROBE_TABLE}"
    return {
        "select": f"SELECT count(*) FROM {table}",  # noqa: S608
        # Explicit id: needs only the table INSERT privilege, not the sequence.
        "insert": f"INSERT INTO {table} (id, v) VALUES (-1, 'probe')",  # noqa: S608
        # Uses the bigserial default: also needs USAGE on the sequence.
        "insert_default": f"INSERT INTO {table} DEFAULT VALUES",
        "update": f"UPDATE {table} SET v = 'changed'",  # noqa: S608
        "delete": f"DELETE FROM {table}",  # noqa: S608
        "create": f"CREATE TABLE {schema}.it_probe_created (id int)",
    }[operation]


def allowed(conn: psycopg.Connection, sql: str) -> bool:
    """Run sql in a rolled-back READ WRITE transaction. False only on a privilege error.

    SET TRANSACTION READ WRITE overrides mcp_reader's default_transaction_read_only,
    which is only a session default, so every check tests grants.
    """
    try:
        with conn.transaction(force_rollback=True):
            conn.execute("SET TRANSACTION READ WRITE")
            conn.execute(sql)
    except DENIED:
        return False
    return True


@pytest.fixture(scope="session")
def conns(stack: ComposeStack) -> Iterator[dict[str, psycopg.Connection]]:
    opened = {role: stack.connect(role, autocommit=True) for role in APP_ROLES}
    try:
        yield opened
    finally:
        for conn in opened.values():
            conn.close()


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("schema", APP_SCHEMAS)
@pytest.mark.parametrize("role", APP_ROLES)
def test_privilege_matrix(conns, role: str, schema: str, operation: str) -> None:
    expected = operation in EXPECTED[role].get(schema, frozenset())
    assert allowed(conns[role], _sql(operation, schema)) is expected


# --- Phase 0 exit-criteria negatives, one named assertion each -------------


def test_mcp_reader_cannot_insert_into_mart(conns) -> None:
    assert not allowed(conns["mcp_reader"], _sql("insert", "mart"))


def test_mcp_reader_cannot_update_mart(conns) -> None:
    assert not allowed(conns["mcp_reader"], _sql("update", "mart"))


def test_mcp_reader_cannot_delete_from_mart(conns) -> None:
    assert not allowed(conns["mcp_reader"], _sql("delete", "mart"))


def test_mcp_reader_cannot_create_in_mart(conns) -> None:
    assert not allowed(conns["mcp_reader"], _sql("create", "mart"))


def test_mcp_reader_cannot_read_raw(conns) -> None:
    assert not allowed(conns["mcp_reader"], _sql("select", "raw"))


def test_mcp_reader_cannot_read_auth(conns) -> None:
    assert not allowed(conns["mcp_reader"], _sql("select", "auth"))


def test_ingest_writer_cannot_read_auth(conns) -> None:
    assert not allowed(conns["ingest_writer"], _sql("select", "auth"))


def test_ingest_writer_cannot_read_audit(conns) -> None:
    assert not allowed(conns["ingest_writer"], _sql("select", "audit"))


def test_ingest_writer_cannot_insert_into_config(conns) -> None:
    assert not allowed(conns["ingest_writer"], _sql("insert", "config"))


def test_ingest_writer_cannot_update_config(conns) -> None:
    assert not allowed(conns["ingest_writer"], _sql("update", "config"))


def test_ingest_writer_cannot_delete_from_config(conns) -> None:
    assert not allowed(conns["ingest_writer"], _sql("delete", "config"))


def test_app_writer_cannot_read_raw(conns) -> None:
    assert not allowed(conns["app_writer"], _sql("select", "raw"))


def test_app_writer_cannot_insert_into_raw(conns) -> None:
    assert not allowed(conns["app_writer"], _sql("insert", "raw"))


def test_app_writer_cannot_update_raw(conns) -> None:
    assert not allowed(conns["app_writer"], _sql("update", "raw"))


def test_app_writer_cannot_delete_from_raw(conns) -> None:
    assert not allowed(conns["app_writer"], _sql("delete", "raw"))


def test_app_writer_cannot_create_in_raw(conns) -> None:
    assert not allowed(conns["app_writer"], _sql("create", "raw"))


# --- Default privileges, mcp_reader hardening, and role invariants ---------


def test_default_privileges_apply_to_later_tables(conns) -> None:
    """The probe tables (and their bigserial sequences) were created after init."""
    assert allowed(conns["app_writer"], _sql("insert_default", "auth"))
    assert allowed(conns["app_writer"], _sql("insert_default", "config"))
    assert allowed(conns["app_writer"], _sql("insert_default", "audit"))
    assert allowed(conns["ingest_writer"], _sql("insert_default", "raw"))
    assert allowed(conns["ingest_writer"], _sql("select", "config"))
    assert allowed(conns["dbt_transformer"], _sql("select", "raw"))
    assert allowed(conns["dbt_transformer"], _sql("select", "config"))
    assert allowed(conns["mcp_reader"], _sql("select", "mart"))


def test_mcp_reader_session_is_read_only_with_statement_timeout(conns) -> None:
    conn = conns["mcp_reader"]
    assert conn.execute("SHOW default_transaction_read_only").fetchone() == ("on",)
    assert conn.execute("SHOW statement_timeout").fetchone() == ("15s",)


def test_mcp_reader_write_fails_as_read_only(conns) -> None:
    conn = conns["mcp_reader"]
    with pytest.raises(errors.ReadOnlySqlTransaction), conn.transaction(force_rollback=True):
        conn.execute(_sql("insert", "mart"))


@pytest.mark.parametrize("operation", ["select", "insert", "update", "delete"])
def test_app_writer_cannot_touch_alembic_version(conns, operation: str) -> None:
    sql = {
        "select": "SELECT version_num FROM audit.alembic_version",
        "insert": "INSERT INTO audit.alembic_version VALUES ('x')",
        "update": "UPDATE audit.alembic_version SET version_num = 'x'",
        "delete": "DELETE FROM audit.alembic_version",
    }[operation]
    assert not allowed(conns["app_writer"], sql)


def test_migrations_are_at_head(conns) -> None:
    rows = conns["migrator"].execute("SELECT version_num FROM audit.alembic_version").fetchall()
    assert rows == [(HEAD_REVISION,)]


@pytest.mark.parametrize("role", [role for role in APP_ROLES if role != "dbt_transformer"])
def test_role_cannot_create_schema(conns, role: str) -> None:
    assert not allowed(conns[role], "CREATE SCHEMA it_probe_schema")


def test_dbt_transformer_cannot_create_schema(conns) -> None:
    assert not allowed(conns["dbt_transformer"], "CREATE SCHEMA it_probe_schema")


@pytest.mark.parametrize("role", APP_ROLES)
def test_role_cannot_create_in_public(conns, role: str) -> None:
    assert not allowed(conns[role], "CREATE TABLE public.it_probe_public (id int)")


def test_schema_owners(stack: ComposeStack) -> None:
    with stack.connect("app_writer") as conn:
        rows = conn.execute(
            "SELECT n.nspname, r.rolname FROM pg_namespace n "
            "JOIN pg_roles r ON r.oid = n.nspowner WHERE n.nspname = ANY(%s)",
            (list(APP_SCHEMAS),),
        ).fetchall()
    owners = dict(rows)
    assert owners == {
        **dict.fromkeys(MIGRATOR_SCHEMAS, "migrator"),
        **dict.fromkeys(DBT_SCHEMAS, "dbt_transformer"),
    }


def test_role_attributes_are_least_privilege(stack: ComposeStack) -> None:
    with stack.connect("app_writer") as conn:
        rows = conn.execute(
            "SELECT rolname, rolcanlogin, rolsuper, rolcreaterole, rolcreatedb, "
            "rolreplication, rolbypassrls FROM pg_roles WHERE rolname = ANY(%s)",
            (list(APP_ROLES),),
        ).fetchall()
    attributes = {row[0]: row[1:] for row in rows}
    assert attributes == dict.fromkeys(APP_ROLES, (True, False, False, False, False, False))


def test_superuser_is_only_bootstrap_superuser(stack: ComposeStack) -> None:
    with stack.connect("app_writer") as conn:
        rows = conn.execute("SELECT rolname FROM pg_roles WHERE rolsuper").fetchall()
    assert rows == [(SUPERUSER,)]


@pytest.mark.parametrize("role", APP_ROLES)
def test_wrong_password_is_rejected_over_tcp(stack: ComposeStack, role: str) -> None:
    """Proves TCP connections use password auth, not trust."""
    with pytest.raises(psycopg.OperationalError):
        stack.connect(role, password="test-secret-not-real-wrong-password").close()
