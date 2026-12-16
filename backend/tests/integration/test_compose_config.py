"""Credential placement in the resolved Compose config (D17, D19).

The config is parsed in memory and never printed: assertions compare only
variable names, so a failure shows names, not values.
"""

import json

import pytest

from tests.integration.conftest import ROLE_PASSWORD_VARS, ComposeStack

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def environments(stack: ComposeStack) -> dict[str, dict[str, str]]:
    config = json.loads(stack.compose("--profile", "*", "config", "--format", "json").stdout)
    return {
        name: {key: str(value) for key, value in (service.get("environment") or {}).items()}
        for name, service in config["services"].items()
    }


def _names_holding(env: dict[str, str], values: set[str]) -> list[str]:
    return sorted(key for key, value in env.items() if value in values)


def test_dbt_holds_no_migrator_credentials(stack, environments) -> None:
    env = environments["dbt"]
    assert sorted(key for key in env if key.startswith("MIGRATOR")) == []
    assert _names_holding(env, {stack.passwords["migrator"]}) == []


def test_backend_holds_no_migrator_credentials(stack, environments) -> None:
    env = environments["backend"]
    assert sorted(key for key in env if key.startswith("MIGRATOR")) == []
    assert _names_holding(env, {stack.passwords["migrator"], stack.superuser_password}) == []


def test_backend_holds_only_its_own_role_passwords(stack, environments) -> None:
    env = environments["backend"]
    assert sorted(key for key in env if key.endswith("_PASSWORD")) == [
        "APP_WRITER_PASSWORD",
        "DBT_TRANSFORMER_PASSWORD",
        "INGEST_WRITER_PASSWORD",
        "MCP_READER_PASSWORD",
        "SEED_DATA_ANALYST_PASSWORD",
        "SEED_DATA_ENGINEER_PASSWORD",
        "SEED_SUPERADMIN_PASSWORD",
    ]


def test_only_backend_holds_the_seed_passwords(stack, environments) -> None:
    seed_values = set(stack.seed_passwords.values())
    holders = sorted(
        name
        for name, env in environments.items()
        if any(key.startswith("SEED_") for key in env) or _names_holding(env, seed_values)
    )
    assert holders == ["backend"]
    mismatched = sorted(
        key for key, value in stack.seed_env().items() if environments["backend"].get(key) != value
    )
    assert mismatched == []


def test_dbt_holds_only_dbt_transformer_password(stack, environments) -> None:
    env = environments["dbt"]
    # profiles.yml reads the DBT_ENV_SECRET_ name, which dbt scrubs from logs.
    assert sorted(key for key in env if key.endswith("_PASSWORD")) == [
        "DBT_ENV_SECRET_TRANSFORMER_PASSWORD"
    ]
    assert env["DBT_ENV_SECRET_TRANSFORMER_PASSWORD"] == stack.passwords["dbt_transformer"]
    others = {pw for role, pw in stack.passwords.items() if role != "dbt_transformer"}
    assert _names_holding(env, others | {stack.superuser_password}) == []


def test_migrate_holds_no_other_role_password(stack, environments) -> None:
    env = environments["migrate"]
    assert sorted(key for key in env if key.endswith("_PASSWORD")) == ["MIGRATOR_PASSWORD"]
    others = {pw for role, pw in stack.passwords.items() if role != "migrator"}
    assert _names_holding(env, others | {stack.superuser_password}) == []


@pytest.mark.parametrize(
    "service",
    ["docker-proxy", "frontend", "dbt-probe", "ingest-probe", "edge-probe", "stub-vendor"],
)
def test_service_holds_no_database_password(stack, environments, service: str) -> None:
    env = environments[service]
    assert sorted(key for key in env if key.endswith("_PASSWORD")) == []
    assert _names_holding(env, set(stack.secret_values)) == []


def test_config_uses_fake_test_values_not_dev_env(stack, environments) -> None:
    """The dev .env is not read: db receives exactly this run's fake passwords."""
    env = environments["db"]
    mismatched = sorted(
        var for role, var in ROLE_PASSWORD_VARS.items() if env.get(var) != stack.passwords[role]
    )
    assert mismatched == []
    superuser_matches = env.get("POSTGRES_PASSWORD") == stack.superuser_password
    assert superuser_matches


def test_only_backend_holds_the_jwt_signing_key(stack, environments) -> None:
    holders = sorted(
        name
        for name, env in environments.items()
        if "JWT_SECRET_KEY" in env or stack.jwt_secret_key in env.values()
    )
    assert holders == ["backend"]
    key_matches = environments["backend"]["JWT_SECRET_KEY"] == stack.jwt_secret_key
    assert key_matches


def test_only_backend_holds_the_vendor_key(stack, environments) -> None:
    """The backend passes COINGECKO_API_KEY to coingecko workers only (IP-0003)."""
    holders = sorted(
        name
        for name, env in environments.items()
        if "COINGECKO_API_KEY" in env or _names_holding(env, {stack.coingecko_api_key})
    )
    assert holders == ["backend"]
    assert environments["backend"]["COINGECKO_API_KEY"] == stack.coingecko_api_key


def test_only_db_and_backend_hold_the_ingest_writer_password(stack, environments) -> None:
    holders = sorted(
        name
        for name, env in environments.items()
        if _names_holding(env, {stack.passwords["ingest_writer"]})
    )
    assert holders == ["backend", "db"]


def test_backend_waits_for_a_healthy_docker_proxy(stack) -> None:
    config = json.loads(stack.compose("config", "--format", "json").stdout)
    assert config["services"]["backend"]["depends_on"]["docker-proxy"]["condition"] == (
        "service_healthy"
    )
    assert "healthcheck" in config["services"]["docker-proxy"]


def test_import_assets_holds_only_app_writer_password(stack, environments) -> None:
    env = environments["import-assets"]
    assert sorted(key for key in env if key.endswith("_PASSWORD")) == ["APP_WRITER_PASSWORD"]
    assert env["APP_WRITER_PASSWORD"] == stack.passwords["app_writer"]
    others = {pw for role, pw in stack.passwords.items() if role != "app_writer"}
    assert _names_holding(env, others | {stack.superuser_password, stack.jwt_secret_key}) == []


def test_import_assets_is_isolated(stack) -> None:
    config = json.loads(stack.compose("--profile", "*", "config", "--format", "json").stdout)
    service = config["services"]["import-assets"]
    assert sorted(service["networks"]) == ["data"]
    assert service["read_only"] is True
    assert service["cap_drop"] == ["ALL"]
    mounts = service["volumes"]
    assert [(m["type"], m["target"], m.get("read_only")) for m in mounts] == [
        ("bind", "/data", True)
    ]
    assert "docker.sock" not in json.dumps(service)
