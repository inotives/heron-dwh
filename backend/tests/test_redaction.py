"""Redaction of worker log lines before audit.job_logs (IP-0003 T-0005)."""

import pytest

from src.core.redaction import MAX_LINE_CHARS, REDACTED, TRUNCATED_MARKER, Redactor

WRITER = "test-secret-not-real-writer"
INGEST = "test-secret-not-real-ingest"
JWT = "test-secret-not-real-jwt-signing-key-0123456789"
VENDOR = "test-secret-not-real-coingecko"

redactor = Redactor([WRITER, INGEST, JWT, VENDOR, "", "abc"])


@pytest.mark.parametrize("secret", [WRITER, INGEST, JWT, VENDOR])
def test_known_secret_values_are_replaced(secret: str) -> None:
    line = redactor.clean(f"connect failed for {secret} at host db")
    assert secret not in line
    assert REDACTED in line
    assert line.endswith("at host db")


def test_a_secret_containing_another_is_replaced_whole() -> None:
    outer = f"{WRITER}-extended"
    line = Redactor([WRITER, outer]).clean(f"value {outer} end")
    assert line == f"value {REDACTED} end"


def test_short_values_are_not_treated_as_secrets() -> None:
    assert redactor.clean("abc def") == "abc def"


@pytest.mark.parametrize(
    ("line", "leaked"),
    [
        ("Authorization: Bearer opaque-token-value-123", "opaque-token-value-123"),
        ("headers={'authorization': 'Basic dXNlcjpwYXNz'}", "dXNlcjpwYXNz"),
        ("sent bearer abcdefghijklmnop to the API", "abcdefghijklmnop"),
        ("created heron_pat_abcdef0123456789 for user", "heron_pat_abcdef0123456789"),
        ("password=hunter2-not-real", "hunter2-not-real"),
        ('{"api_key": "vendor-key-not-real"}', "vendor-key-not-real"),
        ("x-cg-demo-api-key: header-key-not-real", "header-key-not-real"),
        ("token=tok-not-real&next=1", "tok-not-real"),
        ("client_secret: shh-not-real", "shh-not-real"),
        ("key=k-not-real", "k-not-real"),
        ("postgresql+asyncpg://ingest_writer:pw-not-real@db:5432/heron", "pw-not-real"),
    ],
)
def test_secret_patterns_are_masked(line: str, leaked: str) -> None:
    cleaned = redactor.clean(line)
    assert leaked not in cleaned
    assert REDACTED in cleaned


def test_ordinary_lines_are_unchanged() -> None:
    line = "2026-12-15 INFO src.worker: coingecko bitcoin: 31 points, monkey=1"
    assert redactor.clean(line) == line


def test_nul_is_removed_and_long_lines_are_capped_with_the_marker() -> None:
    assert redactor.clean("a\x00b") == "ab"
    capped = redactor.clean("x" * (MAX_LINE_CHARS * 2))
    assert len(capped) == MAX_LINE_CHARS
    assert capped.endswith(TRUNCATED_MARKER)
    assert len(redactor.clean("y" * MAX_LINE_CHARS)) == MAX_LINE_CHARS
