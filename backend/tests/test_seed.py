from src.cli import _report
from src.core.auth import Role
from src.core.config import Settings
from src.core.seed import SeedResult, configured_accounts

FAKE_ADMIN = "test-secret-not-real-seed-admin"
FAKE_ANALYST = "test-secret-not-real-seed-analyst"


def _settings(**seed: str) -> Settings:
    return Settings(
        db_host="db",
        db_port=5432,
        db_name="heron",
        app_writer_password="test-secret-not-real-writer",
        mcp_reader_password="test-secret-not-real-reader",
        jwt_secret_key="test-secret-not-real-jwt-signing-key-0123456789",
        seed_superadmin_email="Admin@Example.com",
        seed_superadmin_password=FAKE_ADMIN,
        **seed,
    )


def test_only_configured_pairs_are_seeded() -> None:
    accounts, skipped = configured_accounts(
        _settings(
            seed_data_analyst_email="analyst@example.com", seed_data_analyst_password=FAKE_ANALYST
        )
    )
    assert [(a.role, a.email) for a in accounts] == [
        (Role.SUPER_ADMIN, "admin@example.com"),
        (Role.DATA_ANALYST, "analyst@example.com"),
    ]
    assert skipped == [Role.DATA_ENGINEER]


def test_cli_report_shows_counts_and_emails_only() -> None:
    accounts, skipped = configured_accounts(
        _settings(
            seed_data_analyst_email="analyst@example.com", seed_data_analyst_password=FAKE_ANALYST
        )
    )
    result = SeedResult(created=accounts[:1], existing=accounts[1:], skipped=skipped)
    report = _report(result)
    assert report.splitlines() == [
        "seed: 1 created, 1 already present, 1 not configured",
        "created super_admin admin@example.com",
        "already present data_analyst analyst@example.com",
        "not configured data_engineer",
    ]
    for rendered in (report, repr(result), repr(accounts)):
        assert FAKE_ADMIN not in rendered
        assert FAKE_ANALYST not in rendered
