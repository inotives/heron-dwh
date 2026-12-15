"""The ingestion source contracts (D13, D17).

Two kinds of source:

- ``BaseSource`` (per asset): ``fetch()``, ``validate()``, ``load_raw()``. It
  fetches one asset's daily history and appends one raw row per asset per run
  (IP-0003). ``yahoo_finance`` is one.
- ``CatalogueSource`` (per endpoint): ``fetch_catalogues()``,
  ``validate_catalogue()``, ``load_catalogues()``. It fetches whole vendor
  catalogues that do not depend on tracked assets and appends one raw row per
  endpoint per run (IP-0004 D-o). ``coingecko`` is one.

The worker fetches and validates everything before it loads any row, and it
loads all rows of a run in one transaction (all-or-nothing).

Errors carry a fixed ``code`` and never the vendor's error text, a URL or a
header: worker output lands in ``audit.job_logs`` and the job API.
"""

import json
import math
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, ClassVar, Final
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from src.sources import SourceName

# Fixed error codes, shown in job results and logs.
VENDOR_HTTP_ERROR: Final = "vendor_http_error"
VENDOR_UNAVAILABLE: Final = "vendor_unavailable"
RATE_LIMITED: Final = "rate_limited"
INVALID_RESPONSE: Final = "invalid_response"
EMPTY_RESPONSE: Final = "empty_response"
NOT_FOUND: Final = "vendor_not_found"


class SourceError(Exception):
    """A fetch or validation failure with a fixed, non-secret code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class AssetTarget:
    """One active asset mapping for a source, as the worker read it."""

    asset_id: UUID
    symbol: str
    external_id: str
    base_currency: str


@dataclass(frozen=True)
class FetchWindow:
    """A trailing window of ``days`` daily points ending today (UTC)."""

    days: int
    today: date

    @classmethod
    def trailing(cls, days: int, now: datetime | None = None) -> FetchWindow:
        return cls(days=days, today=(now or datetime.now(UTC)).date())

    @property
    def start(self) -> date:
        return self.today - timedelta(days=self.days)

    @property
    def end_exclusive(self) -> date:
        return self.today + timedelta(days=1)

    def describe(self) -> dict[str, Any]:
        return {
            "days": self.days,
            "start": self.start.isoformat(),
            "end_exclusive": self.end_exclusive.isoformat(),
        }


@dataclass(frozen=True)
class RawRecord:
    """One raw row: the vendor's response for one asset in this run."""

    asset_id: UUID
    external_id: str
    request_params: dict[str, Any]
    payload: dict[str, Any]
    points: int = 0
    nul_stripped: int = 0


def _clean_text(value: str) -> tuple[str, int]:
    count = value.count("\x00")
    if count:
        value = value.replace("\x00", "")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:  # lone UTF-16 surrogates
        fixed = "".join("\ufffd" if 0xD800 <= ord(ch) <= 0xDFFF else ch for ch in value)
        count += sum(1 for a, b in zip(value, fixed, strict=True) if a != b)
        value = fixed
    return value, count


def strip_nul(value: Any) -> tuple[Any, int]:
    """Clean every string for ``jsonb``: drop NUL, replace lone surrogates.

    ``jsonb`` refuses ``\\u0000`` and unpaired surrogates. Returns the cleaned
    value and how many characters changed, so the run reports it instead of
    failing on one bad character.
    """
    if isinstance(value, str):
        return _clean_text(value)
    if isinstance(value, dict):
        total = 0
        cleaned = {}
        for key, item in value.items():
            new_key, key_count = strip_nul(key)
            new_item, item_count = strip_nul(item)
            cleaned[new_key] = new_item
            total += key_count + item_count
        return cleaned, total
    if isinstance(value, list):
        total = 0
        items = []
        for item in value:
            new_item, count = strip_nul(item)
            items.append(new_item)
            total += count
        return items, total
    return value, 0


def is_finite_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _reject_constant(name: str) -> None:
    raise ValueError(f"non-finite JSON constant {name}")


def parse_json_strict(raw: bytes) -> Any:
    """Parse vendor JSON, refusing NaN and Infinity, which ``jsonb`` cannot store."""
    return json.loads(raw, parse_constant=_reject_constant)


Sleep = Callable[[float], None]


class BaseSource(ABC):
    """One vendor. Subclasses set ``name`` and ``raw_table`` and implement
    ``fetch()`` and ``validate()``; ``load_raw()`` is shared."""

    name: ClassVar[SourceName]
    raw_table: ClassVar[str]

    @abstractmethod
    def fetch(self, asset: AssetTarget, window: FetchWindow) -> RawRecord:
        """Fetch one asset's daily history. Raise ``SourceError`` on failure."""

    @abstractmethod
    def validate(self, record: RawRecord) -> RawRecord:
        """Check the payload shape; return the record with ``points`` set.

        Raise ``SourceError(INVALID_RESPONSE)`` or ``SourceError(EMPTY_RESPONSE)``.
        """

    def close(self) -> None:  # noqa: B027 - optional hook
        """Release vendor clients."""

    async def load_raw(
        self, conn: AsyncConnection, batch_id: UUID, records: Sequence[RawRecord]
    ) -> int:
        """Append the records to ``raw.<raw_table>`` in the caller's transaction."""
        if not records:
            return 0
        # raw_table is a class constant, never input.
        statement = text(
            f"INSERT INTO raw.{self.raw_table}"  # noqa: S608
            " (batch_id, asset_id, external_id, request_params, payload)"
            " VALUES (:batch_id, :asset_id, :external_id,"
            " CAST(:request_params AS jsonb), CAST(:payload AS jsonb))"
        )
        await conn.execute(
            statement,
            [
                {
                    "batch_id": batch_id,
                    "asset_id": record.asset_id,
                    "external_id": record.external_id,
                    "request_params": json.dumps(record.request_params, allow_nan=False),
                    "payload": json.dumps(record.payload, allow_nan=False),
                }
                for record in records
            ],
        )
        return len(records)


@dataclass(frozen=True)
class CatalogueRecord:
    """One raw row: one endpoint's whole response in this run."""

    raw_table: str
    request_params: dict[str, Any]
    payload: list[Any]
    rows: int = 0
    nul_stripped: int = 0


class CatalogueSource(ABC):
    """One vendor whose run fetches fixed catalogue endpoints, not assets.

    Subclasses set ``name`` and ``raw_tables`` (every table a record may name)
    and implement ``fetch_catalogues()`` and ``validate_catalogue()``;
    ``load_catalogues()`` is shared.
    """

    name: ClassVar[SourceName]
    raw_tables: ClassVar[tuple[str, ...]]

    @abstractmethod
    def fetch_catalogues(self) -> list[CatalogueRecord]:
        """Fetch every catalogue of the source. Raise ``SourceError`` on failure."""

    @abstractmethod
    def validate_catalogue(self, record: CatalogueRecord) -> CatalogueRecord:
        """Check one payload; return the record with ``rows`` set."""

    def close(self) -> None:  # noqa: B027 - optional hook
        """Release vendor clients."""

    async def load_catalogues(
        self, conn: AsyncConnection, batch_id: UUID, records: Sequence[CatalogueRecord]
    ) -> int:
        """Append one row per record to ``raw.<raw_table>`` in the caller's transaction."""
        for record in records:
            if record.raw_table not in self.raw_tables:
                raise ValueError("unknown catalogue table")
            # raw_table is one of the class's constants (checked above), never input.
            await conn.execute(
                text(
                    f"INSERT INTO raw.{record.raw_table}"  # noqa: S608
                    " (batch_id, request_params, payload)"
                    " VALUES (:batch_id, CAST(:request_params AS jsonb), CAST(:payload AS jsonb))"
                ),
                {
                    "batch_id": batch_id,
                    "request_params": json.dumps(record.request_params, allow_nan=False),
                    "payload": json.dumps(record.payload, allow_nan=False),
                },
            )
        return len(records)
