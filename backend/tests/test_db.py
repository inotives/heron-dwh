from src.core.config import APP_WRITER_ROLE, MCP_READER_ROLE, Settings
from src.core.db import _create_engine, build_url

FAKE = "test-secret-not-real"


def _settings() -> Settings:
    return Settings(
        db_host="db",
        db_port=5432,
        db_name="heron",
        app_writer_password=FAKE + "-writer",
        mcp_reader_password=FAKE + "-reader",
        ingest_writer_password="test-secret-not-real-ingest",
        dbt_transformer_password="test-secret-not-real-dbt",
        seed_superadmin_email="admin@example.com",
        seed_superadmin_password=FAKE + "-seed",
        jwt_secret_key=FAKE + "-jwt-signing-key-0123456789",
    )


def test_urls_use_fixed_roles_and_hide_password() -> None:
    settings = _settings()
    for role in (APP_WRITER_ROLE, MCP_READER_ROLE):
        url = build_url(settings, role)
        assert url.username == role
        rendered = url.render_as_string(hide_password=True)
        assert FAKE not in rendered
        assert FAKE not in str(url)
        assert FAKE not in repr(url)


async def test_engines_hide_bound_parameters_in_errors() -> None:
    for role in (APP_WRITER_ROLE, MCP_READER_ROLE):
        engine = _create_engine(_settings(), role)
        try:
            assert engine.sync_engine.hide_parameters is True
        finally:
            await engine.dispose()
