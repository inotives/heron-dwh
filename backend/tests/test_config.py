import pytest

from src.core.config import Settings, SettingsError, load_settings

FAKE_WRITER = "test-secret-not-real-writer"
FAKE_READER = "test-secret-not-real-reader"
FAKE_JWT_KEY = "test-secret-not-real-jwt-signing-key-0123456789"

VALID_ENV = {
    "DB_HOST": "db",
    "DB_PORT": "5432",
    "DB_NAME": "heron",
    "APP_WRITER_PASSWORD": FAKE_WRITER,
    "MCP_READER_PASSWORD": FAKE_READER,
    "JWT_SECRET_KEY": FAKE_JWT_KEY,
}
SECRET_VARS = ["APP_WRITER_PASSWORD", "MCP_READER_PASSWORD", "JWT_SECRET_KEY"]
FAKE_SECRETS = [FAKE_WRITER, FAKE_READER, FAKE_JWT_KEY]


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch):
    for key in [*VALID_ENV, "MIGRATOR_PASSWORD", "JWT_TTL_MINUTES"]:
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
