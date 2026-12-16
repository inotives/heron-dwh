"""Idempotent user seed (spec 4.4) in the disposable test project.

The module starts the real `backend` service with this run's fake seed
variables, so the startup seed runs as `app_writer` inside the container.
Rows are read as `app_writer`. Snapshots carry a SHA-256 fingerprint of each
password hash, not the hash, so a failed assertion never prints one.
"""

import hashlib
from collections.abc import Iterator
from uuid import uuid4

import pytest

from src.core.auth import Role
from src.core.config import APP_WRITER_ROLE, Settings
from src.core.db import _create_engine
from src.core.security import hash_password, verify_password
from src.core.seed import seed_users
from tests.integration.conftest import DB_NAME, SEED_ACCOUNTS, ComposeStack

pytestmark = pytest.mark.integration

SEED_EMAILS = [email for _, _, email in SEED_ACCOUNTS.values()]
SEED_LOG_LINE = "user seed: 0 created, 3 already present, 0 not configured"

SNAPSHOT_QUERY = """
    SELECT u.email, u.id, u.role::text, u.is_active, u.created_at, u.updated_at,
           a.id, a.provider, a.provider_subject, a.password_hash, a.updated_at
    FROM auth.users u JOIN auth.auth_accounts a ON a.user_id = u.id
    WHERE u.email = ANY(%s)
    ORDER BY u.email, a.id
"""


def _fingerprint(password_hash: str) -> str:
    return hashlib.sha256(password_hash.encode()).hexdigest()


def _snapshot(stack: ComposeStack) -> list[tuple]:
    with stack.connect("app_writer") as conn:
        rows = conn.execute(SNAPSHOT_QUERY, (SEED_EMAILS,)).fetchall()
    return [(*row[:9], _fingerprint(row[9]), row[10]) for row in rows]


def _stored_hash(stack: ComposeStack, email: str) -> str:
    with stack.connect("app_writer") as conn:
        return conn.execute(
            "SELECT password_hash FROM auth.auth_accounts "
            "WHERE provider = 'local' AND provider_subject = %s",
            (email,),
        ).fetchone()[0]


def _delete_users(stack: ComposeStack, emails: list[str]) -> None:
    with stack.connect("app_writer", autocommit=True) as conn:
        ids = [
            row[0]
            for row in conn.execute(
                "SELECT id FROM auth.users WHERE email = ANY(%s)", (emails,)
            ).fetchall()
        ]
        conn.execute("DELETE FROM auth.personal_access_tokens WHERE user_id = ANY(%s)", (ids,))
        conn.execute("DELETE FROM auth.auth_accounts WHERE user_id = ANY(%s)", (ids,))
        conn.execute("DELETE FROM auth.users WHERE id = ANY(%s)", (ids,))


def _wait_backend(stack: ComposeStack) -> None:
    stack.compose("up", "--detach", "--wait", "--wait-timeout", "120", "backend", timeout=300)


def _backend_logs(stack: ComposeStack) -> str:
    result = stack.compose("logs", "--no-color", "backend")
    return result.stdout + result.stderr


def _restart_backend(stack: ComposeStack) -> None:
    before = _backend_logs(stack).count(SEED_LOG_LINE)
    stack.compose("restart", "backend", timeout=120)
    _wait_backend(stack)
    # The restarted backend ran the seed again and found every account.
    assert _backend_logs(stack).count(SEED_LOG_LINE) == before + 1


def _assert_no_secret(stack: ComposeStack, text: str) -> None:
    leaked = [i for i, value in enumerate(stack.secret_values) if value in text]
    assert leaked == []
    holds_hash = "$argon2" in text
    assert not holds_hash


@pytest.fixture(scope="module")
def backend(stack: ComposeStack) -> Iterator[ComposeStack]:
    # Earlier in-process tests may have seeded the same emails; start clean so
    # the container's first startup is the first seed run. A running backend
    # would not start again, so remove it first.
    stack.compose("rm", "--stop", "--force", "backend", check=False, timeout=120)
    _delete_users(stack, SEED_EMAILS)
    try:
        _wait_backend(stack)
        yield stack
    finally:
        # Later modules (test_phase1_exit_criteria) start the backend themselves.
        stack.compose("rm", "--stop", "--force", "backend", check=False, timeout=120)


def test_first_startup_creates_configured_accounts(backend: ComposeStack) -> None:
    rows = {row[0]: row for row in _snapshot(backend)}
    assert sorted(rows) == sorted(SEED_EMAILS)
    for role, (_, _, email) in SEED_ACCOUNTS.items():
        _, _, db_role, is_active, _, _, _, provider, subject, _, _ = rows[email]
        assert (db_role, is_active, provider, subject) == (role, True, "local", email)
        password_hash = _stored_hash(backend, email)
        is_argon2id = password_hash.startswith("$argon2id$")
        assert is_argon2id
        assert verify_password(backend.seed_passwords[role], password_hash)
    first_run = "user seed: 3 created, 0 already present, 0 not configured"
    assert first_run in backend.redact(_backend_logs(backend))


def test_restart_and_cli_change_no_row(backend: ComposeStack) -> None:
    before = _snapshot(backend)
    _restart_backend(backend)
    result = backend.compose("exec", "-T", "backend", "python", "-m", "src.cli", "seed")
    after = _snapshot(backend)
    assert len(before) == 3
    assert after == before
    output = result.stdout + result.stderr
    _assert_no_secret(backend, output)
    lines = result.stdout.splitlines()
    assert lines[0] == "seed: 0 created, 3 already present, 0 not configured"
    assert sorted(lines[1:]) == sorted(
        f"already present {role} {email}" for role, (_, _, email) in SEED_ACCOUNTS.items()
    )


def test_changed_password_survives_restart(backend: ComposeStack) -> None:
    email = SEED_ACCOUNTS["data_analyst"][2]
    new_password = f"test-secret-not-real-changed-{uuid4().hex}"
    new_hash = hash_password(new_password)
    with backend.connect("app_writer", autocommit=True) as conn:
        conn.execute(
            "UPDATE auth.auth_accounts SET password_hash = %s, updated_at = now() "
            "WHERE provider = 'local' AND provider_subject = %s",
            (new_hash, email),
        )
    before = _snapshot(backend)
    _restart_backend(backend)
    assert _snapshot(backend) == before
    stored = _stored_hash(backend, email)
    kept = stored == new_hash
    assert kept
    assert verify_password(new_password, stored)
    assert not verify_password(backend.seed_passwords["data_analyst"], stored)


async def test_unset_optional_pairs_are_skipped(backend: ComposeStack) -> None:
    email = f"it-only-admin-{uuid4().hex[:12]}@example.com"
    settings = Settings(
        db_host=backend.host,
        db_port=backend.port,
        db_name=DB_NAME,
        app_writer_password=backend.passwords["app_writer"],
        mcp_reader_password=backend.passwords["mcp_reader"],
        ingest_writer_password=backend.passwords["ingest_writer"],
        dbt_transformer_password=backend.passwords["dbt_transformer"],
        jwt_secret_key=backend.jwt_secret_key,
        seed_superadmin_email=email,
        seed_superadmin_password=backend.seed_passwords["super_admin"],
    )
    with backend.connect("app_writer") as conn:
        users_before = conn.execute("SELECT count(*) FROM auth.users").fetchone()[0]
    engine = _create_engine(settings, APP_WRITER_ROLE)
    try:
        result = await seed_users(engine, settings)
    finally:
        await engine.dispose()
    try:
        assert [(a.role, a.email) for a in result.created] == [(Role.SUPER_ADMIN, email)]
        assert result.existing == []
        assert result.skipped == [Role.DATA_ENGINEER, Role.DATA_ANALYST]
        with backend.connect("app_writer") as conn:
            users_after = conn.execute("SELECT count(*) FROM auth.users").fetchone()[0]
            role = conn.execute(
                "SELECT role::text FROM auth.users WHERE email = %s", (email,)
            ).fetchone()[0]
        assert users_after == users_before + 1
        assert role == "super_admin"
    finally:
        _delete_users(backend, [email])


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"SEED_DATA_ANALYST_PASSWORD": ""}, "SEED_DATA_ANALYST_PASSWORD is empty"),
        (
            {"SEED_DATA_ENGINEER_EMAIL": ""},
            "SEED_DATA_ENGINEER_PASSWORD is set but SEED_DATA_ENGINEER_EMAIL is empty",
        ),
        (
            {"SEED_SUPERADMIN_PASSWORD": "change-me"},
            "SEED_SUPERADMIN_PASSWORD is still the change-me placeholder",
        ),
        (
            {"SEED_DATA_ENGINEER_PASSWORD": "short-pass1"},
            "SEED_DATA_ENGINEER_PASSWORD is shorter than 12 characters",
        ),
    ],
)
def test_bad_seed_config_stops_startup(
    backend: ComposeStack, overrides: dict[str, str], message: str
) -> None:
    env_args = [arg for key, value in overrides.items() for arg in ("-e", f"{key}={value}")]
    result = backend.compose(
        "run", "--rm", "--no-deps", "--no-TTY", *env_args, "backend", check=False, timeout=120
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert message in backend.redact(output)
    assert "short-pass1" not in output
    _assert_no_secret(backend, output)


def test_backend_logs_hold_no_password_or_hash(backend: ComposeStack) -> None:
    _assert_no_secret(backend, _backend_logs(backend))
