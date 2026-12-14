import pytest

from src.core.config import Settings, SettingsError, load_settings

FAKE_WRITER = "test-secret-not-real-writer"
FAKE_READER = "test-secret-not-real-reader"
FAKE_JWT_KEY = "test-secret-not-real-jwt-signing-key-0123456789"
FAKE_SEED_ADMIN = "test-secret-not-real-seed-admin"
FAKE_SEED_ENGINEER = "test-secret-not-real-seed-engineer"
FAKE_SEED_ANALYST = "test-secret-not-real-seed-analyst"

VALID_ENV = {
    "DB_HOST": "db",
    "DB_PORT": "5432",
    "DB_NAME": "heron",
    "APP_WRITER_PASSWORD": FAKE_WRITER,
    "MCP_READER_PASSWORD": FAKE_READER,
    "JWT_SECRET_KEY": FAKE_JWT_KEY,
    "SEED_SUPERADMIN_EMAIL": "admin@example.com",
    "SEED_SUPERADMIN_PASSWORD": FAKE_SEED_ADMIN,
}
OPTIONAL_SEED_ENV = {
    "SEED_DATA_ENGINEER_EMAIL": "engineer@example.com",
    "SEED_DATA_ENGINEER_PASSWORD": FAKE_SEED_ENGINEER,
    "SEED_DATA_ANALYST_EMAIL": "analyst@example.com",
    "SEED_DATA_ANALYST_PASSWORD": FAKE_SEED_ANALYST,
}
SECRET_VARS = ["APP_WRITER_PASSWORD", "MCP_READER_PASSWORD", "JWT_SECRET_KEY"]
FAKE_SECRETS = [
    FAKE_WRITER,
    FAKE_READER,
    FAKE_JWT_KEY,
    FAKE_SEED_ADMIN,
    FAKE_SEED_ENGINEER,
    FAKE_SEED_ANALYST,
]


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch):
    for key in [*VALID_ENV, *OPTIONAL_SEED_ENV, "MIGRATOR_PASSWORD", "JWT_TTL_MINUTES"]:
        monkeypatch.delenv(key, raising=False)

    def apply(**overrides: str | None) -> None:
        for key, value in {**VALID_ENV, **overrides}.items():
            if value is None:
                monkeypatch.delenv(key, raising=False)
            else:
                monkeypatch.setenv(key, value)

    return apply


def test_valid_settings_load(env) -> None:
    env()
    settings = load_settings()
    assert settings.db_host == "db"
    assert settings.db_port == 5432
    assert settings.app_writer_password.get_secret_value() == FAKE_WRITER
    assert settings.jwt_secret_key.get_secret_value() == FAKE_JWT_KEY
    assert settings.jwt_ttl_minutes == 60


def test_runtime_settings_do_not_need_migrator_password(env) -> None:
    env()
    assert "migrator_password" not in Settings.model_fields
    load_settings()


@pytest.mark.parametrize("var", SECRET_VARS)
@pytest.mark.parametrize(
    ("value", "reason"),
    [
        (None, "is missing"),
        ("", "is empty"),
        ("   ", "is empty"),
        ("change-me", "is still the change-me placeholder"),
    ],
)
def test_bad_secret_fails_and_names_variable(env, var: str, value: str | None, reason) -> None:
    env(**{var: value})
    with pytest.raises(SettingsError) as info:
        load_settings()
    message = str(info.value)
    assert f"{var} {reason}" in message
    # The other secrets are valid and must not be named or leaked.
    for other in SECRET_VARS:
        if other != var:
            assert other not in message
    for fake in FAKE_SECRETS:
        assert fake not in message


def test_all_problems_reported_without_values(env) -> None:
    env(APP_WRITER_PASSWORD="change-me", MCP_READER_PASSWORD=None, DB_HOST=None)
    with pytest.raises(SettingsError) as info:
        load_settings()
    message = str(info.value)
    assert "APP_WRITER_PASSWORD" in message
    assert "MCP_READER_PASSWORD is missing" in message
    assert "DB_HOST is missing" in message
    assert info.value.__cause__ is None


def test_invalid_port_does_not_echo_input(env) -> None:
    env(DB_PORT="not-a-port-test-secret-not-real")
    with pytest.raises(SettingsError) as info:
        load_settings()
    assert "DB_PORT is invalid" in str(info.value)
    assert "not-a-port" not in str(info.value)


def test_secrets_never_in_repr_or_str(env) -> None:
    env()
    settings = load_settings()
    for rendered in (repr(settings), str(settings), str(settings.model_dump())):
        for fake in FAKE_SECRETS:
            assert fake not in rendered


@pytest.mark.parametrize(
    "value",
    ["test-secret-not-real-31-chars-x", "  test-secret-not-real-short  ", "x" * 31],
)
def test_short_jwt_key_fails_without_value(env, value: str) -> None:
    env(JWT_SECRET_KEY=value)
    with pytest.raises(SettingsError) as info:
        load_settings()
    message = str(info.value)
    assert "JWT_SECRET_KEY is shorter than 32 characters" in message
    assert value.strip() not in message


def test_jwt_key_of_32_characters_loads(env) -> None:
    env(JWT_SECRET_KEY="test-secret-not-real-32-chars-xx")
    assert len(load_settings().jwt_secret_key.get_secret_value()) == 32


@pytest.mark.parametrize("value", ["1", "60", "1440"])
def test_jwt_ttl_minutes_in_range(env, value: str) -> None:
    env(JWT_TTL_MINUTES=value)
    assert load_settings().jwt_ttl_minutes == int(value)


@pytest.mark.parametrize("value", ["0", "-5", "1441", "soon"])
def test_jwt_ttl_minutes_out_of_range_fails(env, value: str) -> None:
    env(JWT_TTL_MINUTES=value)
    with pytest.raises(SettingsError) as info:
        load_settings()
    assert "JWT_TTL_MINUTES is invalid" in str(info.value)


# --- Seed accounts (spec 4.4) -----------------------------------------------


def _seed_error() -> str:
    with pytest.raises(SettingsError) as info:
        load_settings()
    message = str(info.value)
    for fake in FAKE_SECRETS:
        assert fake not in message
    return message


def test_seed_optional_pairs_default_to_empty(env) -> None:
    env()
    settings = load_settings()
    assert settings.seed_superadmin_email == "admin@example.com"
    assert settings.seed_superadmin_password.get_secret_value() == FAKE_SEED_ADMIN
    assert settings.seed_data_engineer_email == ""
    assert settings.seed_data_engineer_password.get_secret_value() == ""
    assert settings.seed_data_analyst_email == ""
    assert settings.seed_data_analyst_password.get_secret_value() == ""


def test_seed_all_pairs_load_and_emails_are_normalized(env) -> None:
    env(**OPTIONAL_SEED_ENV, SEED_SUPERADMIN_EMAIL="  Admin@Example.COM ")
    settings = load_settings()
    assert settings.seed_superadmin_email == "admin@example.com"
    assert settings.seed_data_engineer_email == "engineer@example.com"
    assert settings.seed_data_analyst_password.get_secret_value() == FAKE_SEED_ANALYST


def test_seed_explicitly_empty_optional_pairs_are_skipped(env) -> None:
    env(**dict.fromkeys(OPTIONAL_SEED_ENV, ""))
    assert load_settings().seed_data_engineer_email == ""


@pytest.mark.parametrize("var", ["SEED_SUPERADMIN_EMAIL", "SEED_SUPERADMIN_PASSWORD"])
@pytest.mark.parametrize(
    ("value", "reason"),
    [(None, "is missing"), ("", "is empty"), ("   ", "is empty")],
)
def test_seed_superadmin_is_required(env, var: str, value: str | None, reason: str) -> None:
    env(**{var: value})
    message = _seed_error()
    assert f"{var} {reason}" in message


@pytest.mark.parametrize(
    "var", ["SEED_SUPERADMIN_PASSWORD", "SEED_DATA_ENGINEER_PASSWORD", "SEED_DATA_ANALYST_PASSWORD"]
)
@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("change-me", "is still the change-me placeholder"),
        ("short-pass1", "is shorter than 12 characters"),
        ("long-pass1" * 13, "is longer than 128 characters"),
    ],
)
def test_seed_bad_password_names_only_the_variable(env, var: str, value: str, reason) -> None:
    env(**{**OPTIONAL_SEED_ENV, var: value})
    message = _seed_error()
    assert f"{var} {reason}" in message
    assert "short-pass1" not in message
    assert "long-pass1" not in message
    assert message.count("SEED_") == 1


def test_seed_password_of_12_characters_loads(env) -> None:
    env(SEED_SUPERADMIN_PASSWORD="x" * 12)
    assert len(load_settings().seed_superadmin_password.get_secret_value()) == 12


@pytest.mark.parametrize("role", ["DATA_ENGINEER", "DATA_ANALYST"])
def test_seed_half_set_pair_is_refused(env, role: str) -> None:
    env(**{f"SEED_{role}_EMAIL": f"{role.lower()}@example.com"})
    assert f"SEED_{role}_PASSWORD is empty" in _seed_error()

    env(**{f"SEED_{role}_EMAIL": None, f"SEED_{role}_PASSWORD": FAKE_SEED_ENGINEER})
    message = _seed_error()
    assert f"SEED_{role}_PASSWORD is set but SEED_{role}_EMAIL is empty" in message


@pytest.mark.parametrize(
    "var", ["SEED_SUPERADMIN_EMAIL", "SEED_DATA_ENGINEER_EMAIL", "SEED_DATA_ANALYST_EMAIL"]
)
@pytest.mark.parametrize("value", ["not-an-email", "a b@example.com", "@example.com"])
def test_seed_invalid_email_is_refused(env, var: str, value: str) -> None:
    env(**{**OPTIONAL_SEED_ENV, var: value})
    message = _seed_error()
    assert f"{var} is not a valid email address" in message
    # The pair's password is not reported a second time.
    assert message.count("SEED_") == 1


def test_seed_repeated_email_is_refused(env) -> None:
    env(**{**OPTIONAL_SEED_ENV, "SEED_DATA_ANALYST_EMAIL": "ADMIN@example.com"})
    assert "SEED_DATA_ANALYST_EMAIL repeats SEED_SUPERADMIN_EMAIL" in _seed_error()


def test_seed_passwords_never_in_repr_or_str(env) -> None:
    env(**OPTIONAL_SEED_ENV)
    settings = load_settings()
    for rendered in (repr(settings), str(settings), str(settings.model_dump())):
        for fake in FAKE_SECRETS:
            assert fake not in rendered
