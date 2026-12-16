"""Session fixture for the Docker-based integration tests (IP-0001 decision 1).

Run from backend/:  uv run pytest -m integration

The fixture builds heron-backend:latest, then brings up db and docker-proxy
in the disposable Compose project `heron-test` (base file plus
docker/compose.test.yml), runs `migrate`, downgrades to the baseline and
upgrades to head again, and creates probe tables as
`migrator` and `dbt_transformer`. It always runs `down -v` for `heron-test`
in teardown, also when setup fails.

Safety rules (AGENTS.md):
- The project name must be `heron-test` or start with `heron-test-`; `heron`
  (the dev project and its pgdata) is refused.
- Every password, the JWT signing key, every seed password and the
  CoinGecko key is a fresh fake value
  (`test-secret-not-real-...`). The dev .env is never read: Compose gets an
  empty --env-file, and inherited variables that Compose would interpolate
  are removed from its environment.
- Nothing prints a password, the resolved Compose config, or `docker inspect`
  output. Command failures report stderr with every fake secret redacted.
"""

import asyncio
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

import psycopg
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"
DBT = Path(sys.executable).parent / "dbt"
BASE_COMPOSE = REPO_ROOT / "docker-compose.yml"
TEST_COMPOSE = REPO_ROOT / "docker" / "compose.test.yml"

DEFAULT_PROJECT = "heron-test"
DB_NAME = "heron_test"
SUPERUSER = "postgres"

ROLE_PASSWORD_VARS = {
    "migrator": "MIGRATOR_PASSWORD",
    "app_writer": "APP_WRITER_PASSWORD",
    "ingest_writer": "INGEST_WRITER_PASSWORD",
    "dbt_transformer": "DBT_TRANSFORMER_PASSWORD",
    "mcp_reader": "MCP_READER_PASSWORD",
}
APP_ROLES = tuple(ROLE_PASSWORD_VARS)

MIGRATOR_SCHEMAS = ("auth", "config", "audit", "raw")
DBT_SCHEMAS = ("staging", "intermediate", "mart")
APP_SCHEMAS = MIGRATOR_SCHEMAS + DBT_SCHEMAS
PROBE_TABLE = "it_probe"
BASELINE_REVISION = "0001_baseline"
HEAD_REVISION = "0007_reference_catalogues"

# Variables Compose would interpolate from the caller's shell, where a shell
# value beats --env-file. They are removed so only the fake values apply.
_SCRUBBED_PREFIXES = (
    "COMPOSE_",
    "DB_",
    "POSTGRES_",
    "JWT_",
    "SEED_",
    "COINGECKO_",
    "WORKER_",
    "DEV_",
    "INGEST_",
    "JOB_",
    "HERON_ALLOW_",
    "TRACKED_",
)

# Seed accounts (spec 4.4): role -> (email variable, password variable, email).
SEED_ACCOUNTS = {
    "super_admin": (
        "SEED_SUPERADMIN_EMAIL",
        "SEED_SUPERADMIN_PASSWORD",
        "it-superadmin@example.com",
    ),
    "data_engineer": (
        "SEED_DATA_ENGINEER_EMAIL",
        "SEED_DATA_ENGINEER_PASSWORD",
        "it-engineer@example.com",
    ),
    "data_analyst": (
        "SEED_DATA_ANALYST_EMAIL",
        "SEED_DATA_ANALYST_PASSWORD",
        "it-analyst@example.com",
    ),
}
_SCRUBBED_SUFFIXES = ("_PASSWORD",)


def project_name() -> str:
    name = os.environ.get("HERON_TEST_PROJECT", DEFAULT_PROJECT)
    if name != DEFAULT_PROJECT and not name.startswith(DEFAULT_PROJECT + "-"):
        raise pytest.UsageError(
            f"refusing project {name!r}: integration tests run only in {DEFAULT_PROJECT!r} "
            f"or '{DEFAULT_PROJECT}-*', never in the dev project 'heron'"
        )
    return name


# In-process app tests run on the host. Point the orchestrator at a closed
# port so they never touch the host's Docker; health details then report
# Docker as down, as they would in a real outage.
UNREACHABLE_DOCKER_HOST = "tcp://127.0.0.1:9"


def _fake_secret(label: str) -> str:
    return f"test-secret-not-real-{label}-{secrets.token_hex(8)}"


@dataclass
class ComposeStack:
    project: str
    passwords: dict[str, str]
    superuser_password: str
    jwt_secret_key: str
    seed_passwords: dict[str, str]
    coingecko_api_key: str
    env_file: Path
    host: str = "127.0.0.1"
    port: int = 0
    _compose_env: dict[str, str] = field(default_factory=dict, repr=False)

    def __repr__(self) -> str:  # never show passwords in pytest output
        return f"ComposeStack(project={self.project!r}, port={self.port})"

    @property
    def secret_values(self) -> list[str]:
        return [
            *self.passwords.values(),
            self.superuser_password,
            self.jwt_secret_key,
            *self.seed_passwords.values(),
            self.coingecko_api_key,
        ]

    def seed_env(self) -> dict[str, str]:
        """The seed variables, as the backend service receives them."""
        env = {}
        for role, (email_var, password_var, email) in SEED_ACCOUNTS.items():
            env[email_var] = email
            env[password_var] = self.seed_passwords[role]
        return env

    def network(self, key: str) -> str:
        return f"{self.project}_{key}"

    def redact(self, text: str) -> str:
        for value in self.secret_values:
            text = text.replace(value, "[REDACTED]")
        return text

    def compose(
        self,
        *args: str,
        check: bool = True,
        timeout: float = 600,
        extra_env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        cmd = [
            "docker",
            "compose",
            "--project-name",
            self.project,
            "--project-directory",
            str(REPO_ROOT),
            "--env-file",
            str(self.env_file),
            "-f",
            str(BASE_COMPOSE),
            "-f",
            str(TEST_COMPOSE),
            *args,
        ]
        result = subprocess.run(  # noqa: S603 - fixed argv, no shell
            cmd,
            cwd=REPO_ROOT,
            env={**self._compose_env, **(extra_env or {})},
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if check and result.returncode != 0:
            raise RuntimeError(
                f"docker compose {args[0]} failed with exit code {result.returncode}:\n"
                + self.redact(result.stderr[-4000:])
            )
        return result

    def container_networks(self, service: str) -> dict[str, str]:
        """Map network name -> IP address for a running service container."""
        container_id = self.compose("ps", "-q", service).stdout.strip()
        if not container_id:
            raise RuntimeError(f"service {service} is not running")
        result = subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["docker", "inspect", "--format", "{{json .NetworkSettings.Networks}}", container_id],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        networks = json.loads(result.stdout)
        return {name: data["IPAddress"] for name, data in networks.items()}

    def dbt(self, *args: str, timeout: float = 600) -> subprocess.CompletedProcess[str]:
        """Run the venv's dbt from the host as dbt_transformer on the published port.

        Call `wait_jobs_idle()` first: a dbt worker of the test stack may be
        building the same relations. Output is redacted; dbt never sees another
        role's password.
        """
        with tempfile.TemporaryDirectory(prefix="heron-dbt-") as tmp:
            return self._dbt_in(Path(tmp), args, timeout)

    def _dbt_in(
        self, work: Path, args: tuple[str, ...], timeout: float
    ) -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(work),
            "DB_HOST": self.host,
            "DB_PORT": str(self.port),
            "DB_NAME": DB_NAME,
            "DBT_ENV_SECRET_TRANSFORMER_PASSWORD": self.passwords["dbt_transformer"],
            "DBT_PROFILES_DIR": str(BACKEND_DIR),
            "DBT_TARGET_PATH": str(work / "target"),
            "DBT_LOG_PATH": str(work / "logs"),
            "DBT_SEND_ANONYMOUS_USAGE_STATS": "false",
        }
        result = subprocess.run(  # noqa: S603 - fixed argv, venv's own dbt
            [str(DBT), *args, "--project-dir", str(BACKEND_DIR)],
            cwd=BACKEND_DIR,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        result.stdout = self.redact(result.stdout)
        result.stderr = self.redact(result.stderr)
        return result

    def wait_jobs_idle(self, timeout: float = 600) -> None:
        """Wait until no job of the test stack (dbt or ingestion) is PENDING or RUNNING.

        A running dbt job may build the same relations; a running ingestion
        job may add a newer raw batch that the staging views would read.
        """
        deadline = time.monotonic() + timeout
        while True:
            with self.connect("app_writer") as conn:
                active = conn.execute(
                    "SELECT count(*) FROM audit.job_runs WHERE status IN ('PENDING', 'RUNNING')"
                ).fetchone()[0]
            if not active:
                return
            if time.monotonic() > deadline:
                raise AssertionError("a job stayed active")
            time.sleep(2)

    def connect(self, role: str, password: str | None = None, **kwargs) -> psycopg.Connection:
        if password is None:
            password = self.superuser_password if role == SUPERUSER else self.passwords[role]
        return psycopg.connect(
            host=self.host,
            port=self.port,
            dbname=DB_NAME,
            user=role,
            password=password,
            connect_timeout=5,
            sslmode="disable",
            **kwargs,
        )


@asynccontextmanager
async def running_lifespan[T](
    lifespan: Callable[[T], AbstractAsyncContextManager[None]], app: T
) -> AsyncIterator[None]:
    """Run an app lifespan in its own task for the length of the block.

    pytest-asyncio runs an async fixture's setup and teardown in different
    tasks. The FastMCP lifespan holds anyio cancel scopes, which must exit in
    the task that entered them, so a fixture cannot enter it directly.
    """
    started = asyncio.Event()
    stop = asyncio.Event()

    async def run() -> None:
        async with lifespan(app):
            started.set()
            await stop.wait()

    task = asyncio.create_task(run())
    waiter = asyncio.create_task(started.wait())
    await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
    waiter.cancel()
    if task.done():
        task.result()  # re-raise a startup failure
        raise RuntimeError("lifespan exited during startup")
    try:
        yield
    finally:
        stop.set()
        await task


def _compose_environment(stack: ComposeStack) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(_SCRUBBED_PREFIXES) and not key.endswith(_SCRUBBED_SUFFIXES)
    }
    env.update(
        {
            "POSTGRES_USER": SUPERUSER,
            "POSTGRES_PASSWORD": stack.superuser_password,
            "DB_HOST": "db",
            "DB_PORT": "5432",
            "DB_NAME": DB_NAME,
            "JWT_SECRET_KEY": stack.jwt_secret_key,
            "COINGECKO_API_KEY": stack.coingecko_api_key,
        }
    )
    for role, var in ROLE_PASSWORD_VARS.items():
        env[var] = stack.passwords[role]
    env.update(stack.seed_env())
    return env


def _create_probe_tables(stack: ComposeStack) -> None:
    """Create tables after init, as their owners, so default privileges apply."""
    for owner, schemas in (("migrator", MIGRATOR_SCHEMAS), ("dbt_transformer", DBT_SCHEMAS)):
        with stack.connect(owner) as conn:
            for schema in schemas:
                conn.execute(
                    f"CREATE TABLE {schema}.{PROBE_TABLE} "
                    "(id bigserial PRIMARY KEY, v text NOT NULL DEFAULT 'seed')"
                )
                conn.execute(f"INSERT INTO {schema}.{PROBE_TABLE} DEFAULT VALUES")


def _migration_round_trip(stack: ComposeStack) -> None:
    """Prove every downgrade works: go back to the baseline, then to head again.

    Both steps run as `migrator` in the `migrate` service. The tests then see
    the objects as recreated, so the grant tests also cover a re-upgrade.
    """
    for args in (("downgrade", BASELINE_REVISION), ("upgrade", "head")):
        stack.compose("run", "--rm", "--no-TTY", "migrate", "alembic", *args, timeout=180)


@pytest.fixture(scope="session")
def stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ComposeStack]:
    name = project_name()
    env_file = tmp_path_factory.mktemp("compose") / "empty.env"
    env_file.write_text("")
    env_file.chmod(0o600)
    test_stack = ComposeStack(
        project=name,
        passwords={role: _fake_secret(role) for role in APP_ROLES},
        superuser_password=_fake_secret("postgres"),
        jwt_secret_key=_fake_secret("jwt"),
        seed_passwords={role: _fake_secret(f"seed-{role}") for role in SEED_ACCOUNTS},
        coingecko_api_key=_fake_secret("coingecko"),
        env_file=env_file,
    )
    test_stack._compose_env = _compose_environment(test_stack)

    def down() -> None:
        test_stack.compose(
            "--profile", "*", "down", "--volumes", "--remove-orphans", "--timeout", "5"
        )

    try:
        down()  # clean up a leftover run of this project only
        test_stack.compose("build", "backend")
        test_stack.compose(
            "up", "--detach", "--wait", "--wait-timeout", "120", "db", "docker-proxy"
        )
        test_stack.compose("run", "--rm", "--no-TTY", "migrate", timeout=180)
        _migration_round_trip(test_stack)
        published = test_stack.compose("port", "db", "5432").stdout.strip()
        host, _, port = published.rpartition(":")
        if host != "127.0.0.1" or not port.isdigit():
            raise RuntimeError(f"db is not published on 127.0.0.1 (got {published!r})")
        test_stack.port = int(port)
        _create_probe_tables(test_stack)
        yield test_stack
    finally:
        down()
