"""Runtime settings for the backend (D15).

Secrets are held as ``SecretStr`` so ``repr()``, ``str()`` and validation
errors never show them. ``load_settings()`` fails fast when a required secret
is missing, empty, or still the ``.env.example`` placeholder, and its error
message names only the variable, never the value.

The runtime backend never reads ``MIGRATOR_PASSWORD`` (D19). Alembic reads its
own credentials in ``alembic/env.py``.
"""

from typing import Final

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PLACEHOLDER_SECRET: Final = "change-me"  # noqa: S105 - the .env.example placeholder, not a secret
# HS256 signing key minimum (IP-0002). RFC 7518 asks for a key of at least
# the hash size, 256 bits.
JWT_SECRET_MIN_LENGTH: Final = 32

# Role names are fixed in code; only their passwords come from the environment.
APP_WRITER_ROLE: Final = "app_writer"
MCP_READER_ROLE: Final = "mcp_reader"


class SettingsError(RuntimeError):
    """Raised when the environment does not hold a valid configuration.

    The message names the offending variables only, never their values.
    """


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    db_host: str = Field(min_length=1)
    db_port: int = Field(ge=1, le=65535)
    db_name: str = Field(min_length=1)

    app_writer_password: SecretStr
    mcp_reader_password: SecretStr

    # Login JWT signing key (HS256) and lifetime (spec 4.2).
    jwt_secret_key: SecretStr
    jwt_ttl_minutes: int = Field(default=60, ge=1, le=1440)

    @field_validator("app_writer_password", "mcp_reader_password", "jwt_secret_key")
    @classmethod
    def _reject_empty_or_placeholder(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value().strip()
        if not raw:
            raise ValueError("is empty")
        if raw == PLACEHOLDER_SECRET:
            raise ValueError("is still the change-me placeholder")
        return value

    @field_validator("jwt_secret_key")
    @classmethod
    def _require_long_signing_key(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value().strip()) < JWT_SECRET_MIN_LENGTH:
            raise ValueError(f"is shorter than {JWT_SECRET_MIN_LENGTH} characters")
        return value


def _describe(error: dict) -> str:
    """Render one validation error as '<VARIABLE> (<reason>)' with no input value."""
    variable = str(error["loc"][0]).upper() if error.get("loc") else "<unknown>"
    if error.get("type") == "missing":
        reason = "is missing"
    elif error.get("type") == "value_error":
        # Our own validator messages carry no input; strip pydantic's prefix.
        reason = str(error.get("msg", "")).removeprefix("Value error, ")
    else:
        reason = "is invalid"
    return f"{variable} {reason}"


def load_settings() -> Settings:
    """Load settings from the environment or raise ``SettingsError``."""
    try:
        return Settings()  # type: ignore[call-arg]
    except ValidationError as exc:
        problems = sorted({_describe(err) for err in exc.errors(include_input=False)})
        raise SettingsError(
            "invalid configuration: " + "; ".join(problems) + ". Set these variables in .env."
        ) from None
