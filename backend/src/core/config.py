"""Runtime settings for the backend (D15).

Secrets are held as ``SecretStr`` so ``repr()``, ``str()`` and validation
errors never show them. ``load_settings()`` fails fast when a required secret
is missing, empty, or still the ``.env.example`` placeholder, and its error
message names only the variable, never the value.

The runtime backend never reads ``MIGRATOR_PASSWORD`` (D19). Alembic reads its
own credentials in ``alembic/env.py``.

Worker settings (IP-0003): the backend holds ``INGEST_WRITER_PASSWORD`` and the
optional ``COINGECKO_API_KEY`` only to pass them to ingestion workers (D17); it
never connects as ``ingest_writer``. ``COINGECKO_BASE_URL`` is a test-only
override, refused unless ``HERON_ALLOW_VENDOR_URL_OVERRIDE`` is true.
Likewise (IP-0004) it holds ``DBT_TRANSFORMER_PASSWORD`` only to pass it to dbt
workers; it never connects as ``dbt_transformer``.

Seed accounts (spec 4.4): the super_admin pair is required. The data_engineer
and data_analyst pairs are optional: a pair is skipped when both values are
empty and refused when only one is set. Seed emails are stored normalized and
seed passwords follow the login password policy (12 to 128 characters).
"""

from pathlib import PurePosixPath
from typing import Final

from apscheduler.triggers.cron import CronTrigger
from pydantic import Field, SecretStr, ValidationError, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PLACEHOLDER_SECRET: Final = "change-me"  # noqa: S105 - the .env.example placeholder, not a secret
# HS256 signing key minimum (IP-0002). RFC 7518 asks for a key of at least
# the hash size, 256 bits.
JWT_SECRET_MIN_LENGTH: Final = 32

# Role names are fixed in code; only their passwords come from the environment.
APP_WRITER_ROLE: Final = "app_writer"
MCP_READER_ROLE: Final = "mcp_reader"
INGEST_WRITER_ROLE: Final = "ingest_writer"

DEFAULT_WORKER_IMAGE: Final = "heron-backend:latest"

# Optional seed pairs: email field -> password field.
_OPTIONAL_SEED_PAIRS: Final = {
    "seed_data_engineer_email": "seed_data_engineer_password",
    "seed_data_analyst_email": "seed_data_analyst_password",
}
_SEED_EMAIL_FIELDS: Final = ("seed_superadmin_email", *_OPTIONAL_SEED_PAIRS)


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
    # Passed only to ingestion workers (D17); the backend never connects with it.
    ingest_writer_password: SecretStr
    # Passed only to dbt workers (IP-0004); the backend never connects with it.
    dbt_transformer_password: SecretStr

    # Login JWT signing key (HS256) and lifetime (spec 4.2).
    jwt_secret_key: SecretStr
    jwt_ttl_minutes: int = Field(default=60, ge=1, le=1440)

    # Seed accounts (spec 4.4). Field order matters: each password validator
    # reads its email, and each email validator the emails before it.
    seed_superadmin_email: str
    seed_superadmin_password: SecretStr
    seed_data_engineer_email: str = ""
    seed_data_engineer_password: SecretStr = Field(default=SecretStr(""), validate_default=True)
    seed_data_analyst_email: str = ""
    seed_data_analyst_password: SecretStr = Field(default=SecretStr(""), validate_default=True)

    # Ingestion workers (IP-0003). An empty key runs CoinGecko keyless.
    coingecko_api_key: SecretStr = SecretStr("")
    worker_image_name: str = DEFAULT_WORKER_IMAGE
    # Docker host path of backend/, bind-mounted read-only at /app (dev only, D6).
    dev_workspace_path: str = ""
    ingest_schedule_enabled: bool = False
    ingest_schedule_coingecko: str = "0 1 * * *"
    ingest_schedule_yahoo_finance: str = "15 1 * * *"
    ingest_lookback_days: int = Field(default=30, ge=1, le=365)
    job_log_retention_days: int = Field(default=30, ge=1, le=3650)
    job_timeout_seconds: int = Field(default=900, ge=60, le=86400)
    # Test-only vendor URL override. Field order matters: the URL validator
    # reads the flag.
    heron_allow_vendor_url_override: bool = False
    coingecko_base_url: str = ""

    @field_validator(
        "app_writer_password",
        "mcp_reader_password",
        "ingest_writer_password",
        "dbt_transformer_password",
        "jwt_secret_key",
    )
    @classmethod
    def _reject_empty_or_placeholder(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value().strip()
        if not raw:
            raise ValueError("is empty")
        if raw == PLACEHOLDER_SECRET:
            raise ValueError("is still the change-me placeholder")
        return value

    @field_validator("coingecko_api_key")
    @classmethod
    def _optional_key_not_placeholder(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value().strip()
        if raw == PLACEHOLDER_SECRET:
            raise ValueError("is still the change-me placeholder; set a key or leave it empty")
        if any(ch.isspace() or not ch.isprintable() for ch in raw):
            raise ValueError("contains whitespace or control characters")
        return SecretStr(raw)

    @field_validator("worker_image_name")
    @classmethod
    def _check_image_name(cls, value: str) -> str:
        value = value.strip()
        if not value or any(ch.isspace() for ch in value):
            raise ValueError("must be a non-empty image reference without spaces")
        return value

    @field_validator("dev_workspace_path")
    @classmethod
    def _check_dev_workspace_path(cls, value: str) -> str:
        value = value.strip()
        if not value:
            return ""
        path = PurePosixPath(value)
        if not path.is_absolute() or ".." in path.parts or ":" in value or "," in value:
            raise ValueError("must be an absolute path without '..', ':' or ','")
        # Only the repository's backend/ folder may be mounted into workers;
        # never "/" or a folder that could hold the Docker socket (D7).
        if path.name != "backend":
            raise ValueError("must be the absolute path of the repository's backend/ folder")
        return str(path)

    @field_validator("ingest_schedule_coingecko", "ingest_schedule_yahoo_finance")
    @classmethod
    def _check_cron(cls, value: str) -> str:
        value = " ".join(value.split())
        try:
            CronTrigger.from_crontab(value, timezone="UTC")
        except ValueError:
            raise ValueError("is not a valid 5-field cron expression") from None
        return value

    @field_validator("coingecko_base_url")
    @classmethod
    def _check_vendor_url_override(cls, value: str, info: ValidationInfo) -> str:
        value = value.strip()
        if not value:
            return ""
        if not info.data.get("heron_allow_vendor_url_override"):
            raise ValueError("is set but HERON_ALLOW_VENDOR_URL_OVERRIDE is not true")
        if not value.startswith(("http://", "https://")) or any(ch.isspace() for ch in value):
            raise ValueError("must be an http:// or https:// URL")
        return value.rstrip("/")

    @field_validator("jwt_secret_key")
    @classmethod
    def _require_long_signing_key(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value().strip()) < JWT_SECRET_MIN_LENGTH:
            raise ValueError(f"is shorter than {JWT_SECRET_MIN_LENGTH} characters")
        return value

    @field_validator(*_SEED_EMAIL_FIELDS)
    @classmethod
    def _normalize_seed_email(cls, value: str, info: ValidationInfo) -> str:
        # Imported here: src.core.security imports this module.
        from src.core.security import InvalidEmailError, normalize_email

        if not value.strip():
            if info.field_name == "seed_superadmin_email":
                raise ValueError("is empty")
            return ""  # an optional pair; the password validator checks the pair
        try:
            email = normalize_email(value)
        except InvalidEmailError:
            raise ValueError("is not a valid email address") from None
        for earlier in _SEED_EMAIL_FIELDS[: _SEED_EMAIL_FIELDS.index(info.field_name)]:
            if info.data.get(earlier) == email:
                raise ValueError(f"repeats {earlier.upper()}")
        return email

    @field_validator(
        "seed_superadmin_password", "seed_data_engineer_password", "seed_data_analyst_password"
    )
    @classmethod
    def _check_seed_password(cls, value: SecretStr, info: ValidationInfo) -> SecretStr:
        from src.core.security import PASSWORD_MAX_LENGTH, PASSWORD_MIN_LENGTH

        raw = value.get_secret_value()
        email_field = info.field_name.removesuffix("_password") + "_email"
        optional = info.field_name in _OPTIONAL_SEED_PAIRS.values()
        if not raw.strip():
            # An optional pair with both values empty is skipped. A failed
            # email is already reported, so it is not reported again here.
            if optional and info.data.get(email_field, "") == "":
                return SecretStr("")
            raise ValueError("is empty")
        if optional and info.data.get(email_field) == "":
            raise ValueError(f"is set but {email_field.upper()} is empty")
        if raw.strip() == PLACEHOLDER_SECRET:
            raise ValueError("is still the change-me placeholder")
        if len(raw) < PASSWORD_MIN_LENGTH:
            raise ValueError(f"is shorter than {PASSWORD_MIN_LENGTH} characters")
        if len(raw) > PASSWORD_MAX_LENGTH:
            raise ValueError(f"is longer than {PASSWORD_MAX_LENGTH} characters")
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
