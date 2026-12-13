import pytest

from src.core.config import Settings, SettingsError, load_settings

FAKE_WRITER = "test-secret-not-real-writer"
FAKE_READER = "test-secret-not-real-reader"

VALID_ENV = {
    "DB_HOST": "db",
    "DB_PORT": "5432",
    "DB_NAME": "heron",
    "APP_WRITER_PASSWORD": FAKE_WRITER,
    "MCP_READER_PASSWORD": FAKE_READER,
}
SECRET_VARS = ["APP_WRITER_PASSWORD", "MCP_READER_PASSWORD"]


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch):
    for key in [*VALID_ENV, "MIGRATOR_PASSWORD"]:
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
    # The other secret is valid and must not be named or leaked.
    other = next(v for v in SECRET_VARS if v != var)
    assert other not in message
    assert FAKE_WRITER not in message
    assert FAKE_READER not in message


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
        assert FAKE_WRITER not in rendered
        assert FAKE_READER not in rendered
