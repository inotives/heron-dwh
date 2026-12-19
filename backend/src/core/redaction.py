"""Redaction for worker log lines before they reach ``audit.job_logs`` (D15).

Defense in depth: workers never print credentials, but the orchestrator still
replaces every known secret value with ``[REDACTED]`` and masks common secret
patterns (``Authorization`` headers, Bearer tokens, PATs, ``key=value`` pairs
whose key names a token, password, secret or key, and passwords in database
URLs). It then removes NUL, which ``text`` columns refuse, and caps the line at
``MAX_LINE_CHARS`` characters, marker included, to fit the database ``CHECK``.
"""

import re
from collections.abc import Iterable
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from src.core.config import Settings

REDACTED: Final = "[REDACTED]"
MAX_LINE_CHARS: Final = 8192
TRUNCATED_MARKER: Final = " [truncated]"
# Shorter values are too likely to match ordinary text; no real secret here is
# this short (passwords need 12 characters, the JWT key 32).
MIN_SECRET_LENGTH: Final = 6

_PATTERNS: Final = (
    # Authorization: Bearer xyz / authorization=xyz
    (
        re.compile(
            r"(?i)(\bauthorization\b[\"']?\s*[:=]\s*[\"']?)(?:bearer\s+|basic\s+)?[^\s\"',;]+"
        ),
        rf"\1{REDACTED}",
    ),
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), rf"\1{REDACTED}"),
    (re.compile(r"heron_pat_[A-Za-z0-9_-]{8,}"), REDACTED),
    # password=..., "api_key": "...", x-cg-demo-api-key: ..., token=...
    (
        re.compile(
            r"(?i)([\"']?[\w-]*(?:token|password|passwd|secret|api[_-]?key|\bkey)[\"']?"
            r"\s*[:=]\s*[\"']?)[^\s\"',;&}]+"
        ),
        rf"\1{REDACTED}",
    ),
    # postgresql+asyncpg://user:password@host
    (re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://[^:/@\s]+:)[^@\s]+@"), rf"\1{REDACTED}@"),
)


class Redactor:
    """Masks known secret values and secret-looking patterns in one line."""

    def __init__(self, secrets: Iterable[str]) -> None:
        values = {value for value in secrets if value and len(value) >= MIN_SECRET_LENGTH}
        # Longest first, so a secret that contains another is replaced whole.
        self._secrets = sorted(values, key=len, reverse=True)

    def redact(self, line: str) -> str:
        for value in self._secrets:
            if value in line:
                line = line.replace(value, REDACTED)
        for pattern, replacement in _PATTERNS:
            line = pattern.sub(replacement, line)
        return line

    def clean(self, line: str) -> str:
        """Redact, drop NUL, and cap the line for ``audit.job_logs``."""
        line = self.redact(line.replace("\x00", ""))
        if len(line) > MAX_LINE_CHARS:
            line = line[: MAX_LINE_CHARS - len(TRUNCATED_MARKER)] + TRUNCATED_MARKER
        return line


def settings_secret_values(settings: Settings) -> list[str]:
    """Every secret value the backend holds, for a ``Redactor`` (D15)."""
    secrets = [
        settings.app_writer_password,
        settings.mcp_reader_password,
        settings.ingest_writer_password,
        settings.dbt_transformer_password,
        settings.jwt_secret_key,
        settings.coingecko_api_key,
        settings.seed_superadmin_password,
        settings.seed_data_engineer_password,
        settings.seed_data_analyst_password,
    ]
    return [secret.get_secret_value() for secret in secrets]
