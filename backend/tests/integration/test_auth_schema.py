"""Auth schema (spec 4.1, D17, D19; IP-0002 T-0001).

Revision 0002_auth_schema creates the auth tables as `migrator` and adds no
grants. These tests prove the structure, the constraints, and that the only
access comes from the default privileges in init-roles.sql: `app_writer` gets
SELECT/INSERT/UPDATE/DELETE, every other role is denied. Every write runs in
a transaction that is rolled back.
"""

import uuid
from collections.abc import Iterator

import psycopg
import pytest
from psycopg import errors

from tests.integration.conftest import ComposeStack
from tests.integration.test_roles import allowed

pytestmark = pytest.mark.integration

AUTH_TABLES = ("users", "auth_accounts", "personal_access_tokens")
DML = ("select", "insert", "update", "delete")
DENIED_ROLES = ("mcp_reader", "ingest_writer", "dbt_transformer")

# Fixed id of the user the migrator seeds. Every INSERT probe gives an
# explicit id (...00ff), so it needs only the table privilege.
SEED_USER_ID = uuid.UUID("00000000-0000-4000-8000-000000000001")

INSERTS = {
    "users": (
        "INSERT INTO auth.users (id, email, role) "
        "VALUES ('00000000-0000-4000-8000-0000000000ff', 'probe@example.test', 'data_analyst')"
    ),
    "auth_accounts": (
        "INSERT INTO auth.auth_accounts (id, user_id, provider, provider_subject) "
        "VALUES ('00000000-0000-4000-8000-0000000000ff', "
        "'00000000-0000-4000-8000-000000000001', 'local', 'probe@example.test')"
    ),
    "personal_access_tokens": (
        "INSERT INTO auth.personal_access_tokens "
        "(id, user_id, name, token_prefix, token_hash, expires_at) "
        "VALUES ('00000000-0000-4000-8000-0000000000ff', "
        "'00000000-0000-4000-8000-000000000001', 'probe', 'abcdefgh', 'probe-hash', "
        "now() + interval '1 day')"
    ),
}
UPDATE_COLUMN = {
    "users": "display_name = 'changed'",
    "auth_accounts": "metadata = '{\"k\": 1}'",
    "personal_access_tokens": "last_used_at = now()",
}

# Deleting the seeded user would fail its foreign keys, not its grants.
DELETES = {"users": "DELETE FROM auth.users WHERE email = 'nobody@example.test'"}


def _sql(operation: str, table: str) -> str:
    # Table names are fixed constants above, never input.
    name = f"auth.{table}"
    return {
        "select": f"SELECT count(*) FROM {name}",  # noqa: S608
        "insert": INSERTS[table],
        "update": f"UPDATE {name} SET {UPDATE_COLUMN[table]}",  # noqa: S608
        "delete": DELETES.get(table, f"DELETE FROM {name}"),  # noqa: S608
    }[operation]


@pytest.fixture(scope="module")
def conns(stack: ComposeStack) -> Iterator[dict[str, psycopg.Connection]]:
    roles = ("migrator", "app_writer", *DENIED_ROLES)
    opened = {role: stack.connect(role, autocommit=True) for role in roles}
    try:
        yield opened
    finally:
        for conn in opened.values():
            conn.close()


@pytest.fixture(scope="module", autouse=True)
def seed_rows(conns) -> Iterator[None]:
    """One user with an account and a PAT, so UPDATE and DELETE touch real rows."""
    migrator = conns["migrator"]
    migrator.execute(
        "INSERT INTO auth.users (id, email, role) VALUES (%s, 'seed@example.test', 'super_admin')",
        (SEED_USER_ID,),
    )
    migrator.execute(
        "INSERT INTO auth.auth_accounts (user_id, provider, provider_subject) "
        "VALUES (%s, 'local', 'seed@example.test')",
        (SEED_USER_ID,),
    )
    migrator.execute(
        "INSERT INTO auth.personal_access_tokens "
        "(user_id, name, token_prefix, token_hash, expires_at) "
        "VALUES (%s, 'seed', 'seedpref', 'seed-hash', now() + interval '1 day')",
        (SEED_USER_ID,),
    )
    try:
        yield
    finally:
        migrator.execute("DELETE FROM auth.personal_access_tokens")
        migrator.execute("DELETE FROM auth.auth_accounts")
        migrator.execute("DELETE FROM auth.users")


# --- Grants: only the default privileges apply ------------------------------


@pytest.mark.parametrize("operation", DML)
@pytest.mark.parametrize("table", AUTH_TABLES)
def test_app_writer_has_dml(conns, table: str, operation: str) -> None:
    assert allowed(conns["app_writer"], _sql(operation, table))


@pytest.mark.parametrize("operation", DML)
@pytest.mark.parametrize("table", AUTH_TABLES)
@pytest.mark.parametrize("role", DENIED_ROLES)
def test_other_roles_are_denied(conns, role: str, table: str, operation: str) -> None:
    assert not allowed(conns[role], _sql(operation, table))


@pytest.mark.parametrize("table", AUTH_TABLES)
def test_app_writer_cannot_alter_table(conns, table: str) -> None:
    assert not allowed(conns["app_writer"], f"ALTER TABLE auth.{table} ADD COLUMN it_probe int")


@pytest.mark.parametrize("table", AUTH_TABLES)
def test_app_writer_cannot_drop_table(conns, table: str) -> None:
    assert not allowed(conns["app_writer"], f"DROP TABLE auth.{table}")


def test_app_writer_cannot_alter_or_drop_enum(conns) -> None:
    assert not allowed(conns["app_writer"], "ALTER TYPE auth.user_role ADD VALUE 'it_probe'")
    assert not allowed(conns["app_writer"], "DROP TYPE auth.user_role")


@pytest.mark.parametrize("table", AUTH_TABLES)
def test_table_acl_is_owner_plus_app_writer_dml(conns, table: str) -> None:
    """The full ACL: nothing beyond the init-roles.sql default privileges."""
    rows = (
        conns["app_writer"]
        .execute(
            "SELECT owner.rolname, grantee.rolname, acl.privilege_type "
            "FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_roles owner ON owner.oid = c.relowner "
            "CROSS JOIN LATERAL aclexplode(c.relacl) acl "
            "LEFT JOIN pg_roles grantee ON grantee.oid = acl.grantee "
            "WHERE n.nspname = 'auth' AND c.relname = %s",
            (table,),
        )
        .fetchall()
    )
    assert {row[0] for row in rows} == {"migrator"}
    grants = {(grantee, privilege) for _, grantee, privilege in rows}
    non_owner = {grant for grant in grants if grant[0] != "migrator"}
    assert non_owner == {("app_writer", p) for p in ("SELECT", "INSERT", "UPDATE", "DELETE")}


# --- Structure and constraints ---------------------------------------------


def test_user_role_enum_labels(conns) -> None:
    rows = (
        conns["app_writer"]
        .execute(
            "SELECT e.enumlabel FROM pg_enum e "
            "JOIN pg_type t ON t.oid = e.enumtypid "
            "JOIN pg_namespace n ON n.oid = t.typnamespace "
            "WHERE n.nspname = 'auth' AND t.typname = 'user_role' ORDER BY e.enumsortorder"
        )
        .fetchall()
    )
    assert rows == [("super_admin",), ("data_engineer",), ("data_analyst",)]


EXPECTED_COLUMNS = {
    "users": {
        "id": ("uuid", "NO"),
        "email": ("text", "NO"),
        "display_name": ("text", "YES"),
        "role": ("USER-DEFINED", "NO"),
        "is_active": ("boolean", "NO"),
        "sessions_valid_after": ("timestamp with time zone", "YES"),
        "created_at": ("timestamp with time zone", "NO"),
        "updated_at": ("timestamp with time zone", "NO"),
    },
    "auth_accounts": {
        "id": ("uuid", "NO"),
        "user_id": ("uuid", "NO"),
        "provider": ("text", "NO"),
        "provider_subject": ("text", "NO"),
        "password_hash": ("text", "YES"),
        "metadata": ("jsonb", "NO"),
        "created_at": ("timestamp with time zone", "NO"),
        "updated_at": ("timestamp with time zone", "NO"),
    },
    "personal_access_tokens": {
        "id": ("uuid", "NO"),
        "user_id": ("uuid", "NO"),
        "name": ("text", "NO"),
        "token_prefix": ("text", "NO"),
        "token_hash": ("text", "NO"),
        "expires_at": ("timestamp with time zone", "YES"),  # NULL: never expires
        "last_used_at": ("timestamp with time zone", "YES"),
        "revoked_at": ("timestamp with time zone", "YES"),
        "created_at": ("timestamp with time zone", "NO"),
    },
}


@pytest.mark.parametrize("table", AUTH_TABLES)
def test_columns(conns, table: str) -> None:
    rows = (
        conns["migrator"]
        .execute(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
            "WHERE table_schema = 'auth' AND table_name = %s",
            (table,),
        )
        .fetchall()
    )
    assert {name: (dtype, nullable) for name, dtype, nullable in rows} == EXPECTED_COLUMNS[table]


def test_indexes(conns) -> None:
    rows = (
        conns["migrator"]
        .execute(
            "SELECT tablename, indexname, indexdef FROM pg_indexes "
            "WHERE schemaname = 'auth' AND tablename = ANY(%s)",
            (list(AUTH_TABLES),),
        )
        .fetchall()
    )
    indexes = {(table, name): definition for table, name, definition in rows}
    expected = {
        ("users", "users_pkey"): "UNIQUE INDEX users_pkey ON auth.users USING btree (id)",
        ("users", "users_email_key"): "UNIQUE INDEX users_email_key ON auth.users "
        "USING btree (email)",
        ("auth_accounts", "auth_accounts_pkey"): "UNIQUE INDEX auth_accounts_pkey "
        "ON auth.auth_accounts USING btree (id)",
        ("auth_accounts", "auth_accounts_provider_subject_key"): "UNIQUE INDEX "
        "auth_accounts_provider_subject_key ON auth.auth_accounts "
        "USING btree (provider, provider_subject)",
        ("auth_accounts", "auth_accounts_user_id_idx"): "INDEX auth_accounts_user_id_idx "
        "ON auth.auth_accounts USING btree (user_id)",
        ("personal_access_tokens", "personal_access_tokens_pkey"): "UNIQUE INDEX "
        "personal_access_tokens_pkey ON auth.personal_access_tokens USING btree (id)",
        ("personal_access_tokens", "personal_access_tokens_token_hash_key"): "UNIQUE INDEX "
        "personal_access_tokens_token_hash_key ON auth.personal_access_tokens "
        "USING btree (token_hash)",
        ("personal_access_tokens", "personal_access_tokens_user_id_idx"): "INDEX "
        "personal_access_tokens_user_id_idx ON auth.personal_access_tokens USING btree (user_id)",
        ("personal_access_tokens", "personal_access_tokens_token_prefix_idx"): "INDEX "
        "personal_access_tokens_token_prefix_idx ON auth.personal_access_tokens "
        "USING btree (token_prefix)",
    }
    assert {key: value.removeprefix("CREATE ") for key, value in indexes.items()} == expected


def test_foreign_keys_reference_users(conns) -> None:
    rows = (
        conns["migrator"]
        .execute(
            "SELECT conrelid::regclass::text, confrelid::regclass::text, "
            "pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE contype = 'f' AND connamespace = 'auth'::regnamespace"
        )
        .fetchall()
    )
    assert sorted(rows) == [
        (
            "auth.auth_accounts",
            "auth.users",
            "FOREIGN KEY (user_id) REFERENCES auth.users(id)",
        ),
        (
            "auth.personal_access_tokens",
            "auth.users",
            "FOREIGN KEY (user_id) REFERENCES auth.users(id)",
        ),
    ]


def _insert_user(conn: psycopg.Connection, email: str) -> None:
    with conn.transaction(force_rollback=True):
        conn.execute(
            "INSERT INTO auth.users (email, role) VALUES (%s, 'data_analyst')",
            (email,),
        )


@pytest.mark.parametrize("email", ["Probe@example.test", " probe@example.test", "probe@x.test "])
def test_non_normalized_email_fails_check(conns, email: str) -> None:
    with pytest.raises(errors.CheckViolation):
        _insert_user(conns["app_writer"], email)


def test_normalized_email_is_accepted_with_defaults(conns) -> None:
    conn = conns["app_writer"]
    with conn.transaction(force_rollback=True):
        row = conn.execute(
            "INSERT INTO auth.users (email, role) VALUES ('new@example.test', 'data_engineer') "
            "RETURNING id IS NOT NULL, is_active, sessions_valid_after, "
            "created_at IS NOT NULL, updated_at IS NOT NULL"
        ).fetchone()
    assert row == (True, True, None, True, True)


def test_duplicate_email_fails(conns) -> None:
    with pytest.raises(errors.UniqueViolation):
        _insert_user(conns["app_writer"], "seed@example.test")


def test_unknown_role_fails(conns) -> None:
    conn = conns["app_writer"]
    with pytest.raises(errors.InvalidTextRepresentation), conn.transaction(force_rollback=True):
        conn.execute("INSERT INTO auth.users (email, role) VALUES ('r@example.test', 'root')")


def test_duplicate_provider_subject_fails(conns) -> None:
    conn = conns["app_writer"]
    with pytest.raises(errors.UniqueViolation), conn.transaction(force_rollback=True):
        conn.execute(
            "INSERT INTO auth.auth_accounts (user_id, provider, provider_subject) "
            "VALUES (%s, 'local', 'seed@example.test')",
            (SEED_USER_ID,),
        )


def test_account_metadata_defaults_to_empty_object(conns) -> None:
    conn = conns["app_writer"]
    with conn.transaction(force_rollback=True):
        row = conn.execute(
            "INSERT INTO auth.auth_accounts (user_id, provider, provider_subject) "
            "VALUES (%s, 'oidc', 'sub-1') RETURNING metadata, password_hash",
            (SEED_USER_ID,),
        ).fetchone()
    assert row == ({}, None)


def test_duplicate_token_hash_fails_but_prefix_may_repeat(conns) -> None:
    conn = conns["app_writer"]
    sql = (
        "INSERT INTO auth.personal_access_tokens "
        "(user_id, name, token_prefix, token_hash, expires_at) "
        "VALUES (%s, 'p', 'seedpref', %s, now() + interval '1 day')"
    )
    with conn.transaction(force_rollback=True):
        conn.execute(sql, (SEED_USER_ID, "other-hash"))  # same prefix: allowed
    with pytest.raises(errors.UniqueViolation), conn.transaction(force_rollback=True):
        conn.execute(sql, (SEED_USER_ID, "seed-hash"))


def test_token_expiry_may_be_null(conns) -> None:
    """D22 as amended in IP-0006: NULL ``expires_at`` is a PAT that never expires."""
    conn = conns["app_writer"]
    with conn.transaction(force_rollback=True):
        conn.execute(
            "INSERT INTO auth.personal_access_tokens (user_id, name, token_prefix, token_hash) "
            "VALUES (%s, 'p', 'abcdefgh', 'no-expiry-hash')",
            (SEED_USER_ID,),
        )


@pytest.mark.parametrize("table", ["auth_accounts", "personal_access_tokens"])
def test_child_row_requires_existing_user(conns, table: str) -> None:
    conn = conns["app_writer"]
    missing = uuid.UUID("00000000-0000-4000-8000-00000000dead")
    with pytest.raises(errors.ForeignKeyViolation), conn.transaction(force_rollback=True):
        conn.execute(INSERTS[table].replace(str(SEED_USER_ID), str(missing)))
