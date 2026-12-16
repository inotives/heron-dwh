"""One-off import of the tracked-asset CSV files into the registry (IP-0004 D-l, D-m, D-n).

Usage (dev stack, from the repository root):
    docker compose --profile tools run --rm import-assets

The `import-assets` tools service mounts the host folder `TRACKED_ASSETS_DIR`
read-only at /data and runs this module as `app_writer`. It reads:

- `tracked-assets.csv` (required): `id,symbol,name,category`. Each row upserts
  one `config.tracked_assets` row by symbol. `category` `stock` becomes
  `equity`; `crypto` and `commodity` stay; anything else is an error. The CSV
  `id` is kept in `metadata.csv_id`.
- `yahoo-finance-params.csv` (optional): `symbol,ticker,is_active`. Each row
  upserts the asset's `yahoo_finance` mapping in `config.asset_source_mappings`
  (priority 1 on insert, kept on update).

Rules:
- All or nothing: the files are checked first, then written in one
  transaction. Any invalid row stops the import with its line number and a
  fixed reason, and nothing is written.
- New assets are active. An update changes only `name`, `asset_class` and
  `metadata.csv_id`. Rows missing from the files are never touched.
- The import is not a job: no `audit.job_runs` row and no dbt run.

It reads only DB_HOST, DB_PORT, DB_NAME and APP_WRITER_PASSWORD (least
privilege, D15) and prints counts, never a connection string or password.
"""

import argparse
import asyncio
import csv
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from src.api.v1.assets import _external_id, _name, _symbol
from src.core.config import APP_WRITER_ROLE, PLACEHOLDER_SECRET

ASSETS_FILE: Final = "tracked-assets.csv"
PARAMS_FILE: Final = "yahoo-finance-params.csv"
ASSET_COLUMNS: Final = ("id", "symbol", "name", "category")
PARAM_COLUMNS: Final = ("symbol", "ticker", "is_active")
CATEGORIES: Final = {"stock": "equity", "crypto": "crypto", "commodity": "commodity"}
BOOLEANS: Final = {"true": True, "false": False}
MAX_CSV_ID: Final = 64
MAX_ROWS: Final = 10_000
MAX_FILE_BYTES: Final = 2 * 1024 * 1024
MAX_REPORTED_ERRORS: Final = 50
CONNECT_TIMEOUT_SECONDS: Final = 10.0
YAHOO: Final = "yahoo_finance"
# A vendor id maps to one asset only (0003_config_registry).
TICKER_TAKEN: Final = "asset_source_mappings_source_external_key"

UPSERT_ASSET: Final = """
    INSERT INTO config.tracked_assets (symbol, name, asset_class, metadata)
    VALUES (:symbol, :name, :asset_class, jsonb_build_object('csv_id', CAST(:csv_id AS text)))
    ON CONFLICT (symbol) DO UPDATE
        SET name = EXCLUDED.name,
            asset_class = EXCLUDED.asset_class,
            metadata = config.tracked_assets.metadata
                || jsonb_build_object('csv_id', CAST(:csv_id AS text)),
            updated_at = now()
        WHERE (config.tracked_assets.name, config.tracked_assets.asset_class,
               config.tracked_assets.metadata ->> 'csv_id')
              IS DISTINCT FROM (EXCLUDED.name, EXCLUDED.asset_class, CAST(:csv_id AS text))
    RETURNING (xmax = 0) AS inserted
"""

UPSERT_MAPPING: Final = """
    INSERT INTO config.asset_source_mappings
        (asset_id, source_name, external_id, priority, is_active)
    SELECT id, :source, :ticker, 1, :is_active FROM config.tracked_assets WHERE symbol = :symbol
    ON CONFLICT (asset_id, source_name) DO UPDATE
        SET external_id = EXCLUDED.external_id,
            is_active = EXCLUDED.is_active,
            updated_at = now()
        WHERE (config.asset_source_mappings.external_id, config.asset_source_mappings.is_active)
              IS DISTINCT FROM (EXCLUDED.external_id, EXCLUDED.is_active)
    RETURNING (xmax = 0) AS inserted
"""


class ImportSettings(BaseSettings):
    model_config = SettingsConfigDict(
        case_sensitive=False, extra="ignore", hide_input_in_errors=True
    )

    db_host: str = Field(min_length=1)
    db_port: int = Field(ge=1, le=65535)
    db_name: str = Field(min_length=1)
    app_writer_password: SecretStr

    @field_validator("app_writer_password")
    @classmethod
    def _password_set(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value().strip()
        if not raw or raw == PLACEHOLDER_SECRET:
            raise ValueError("is empty or the change-me placeholder")
        return value


class ImportError_(Exception):
    """The files are invalid or the write failed; nothing was written."""

    def __init__(self, errors: list[str]) -> None:
        super().__init__(f"{len(errors)} error(s)")
        self.errors = errors


@dataclass(frozen=True)
class AssetRow:
    line: int
    csv_id: str
    symbol: str
    name: str
    asset_class: str


@dataclass(frozen=True)
class ParamRow:
    line: int
    symbol: str
    ticker: str
    is_active: bool


@dataclass
class Counts:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0

    def __str__(self) -> str:
        return f"{self.inserted} inserted, {self.updated} updated, {self.unchanged} unchanged"


@dataclass
class ImportResult:
    assets: Counts = field(default_factory=Counts)
    mappings: Counts = field(default_factory=Counts)
    params_file: bool = False


def _rows(path: Path, columns: tuple[str, ...], errors: list[str]) -> Iterable[tuple[int, dict]]:
    """Yield (line number, row) for each data row; record header problems."""
    name = path.name
    if path.stat().st_size > MAX_FILE_BYTES:
        errors.append(f"{name}: file is larger than {MAX_FILE_BYTES} bytes")
        return
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.reader(handle, strict=True)
        try:
            header = next(reader, None)
            if header is None or tuple(cell.strip().lower() for cell in header) != columns:
                errors.append(f"{name}:1: header must be {','.join(columns)}")
                return
            for index, cells in enumerate(reader, start=2):
                if index - 1 > MAX_ROWS:
                    errors.append(f"{name}: more than {MAX_ROWS} rows")
                    return
                if not any(cell.strip() for cell in cells):
                    continue  # blank line
                if len(cells) != len(columns):
                    errors.append(f"{name}:{index}: expected {len(columns)} columns")
                    continue
                yield index, dict(zip(columns, cells, strict=True))
        except csv.Error:
            errors.append(f"{name}: not a valid CSV file")
        except UnicodeDecodeError:
            errors.append(f"{name}: not UTF-8 text")


def _check(value: str, check, label: str, where: str, errors: list[str]) -> str | None:
    try:
        return check(value)
    except ValueError:
        errors.append(f"{where}: invalid {label}")
        return None


def parse_assets(path: Path, errors: list[str]) -> list[AssetRow]:
    rows: list[AssetRow] = []
    seen: dict[str, int] = {}
    for line, row in _rows(path, ASSET_COLUMNS, errors):
        where = f"{path.name}:{line}"
        csv_id = row["id"].strip()
        if not csv_id or len(csv_id) > MAX_CSV_ID or not csv_id.isprintable():
            errors.append(f"{where}: invalid id")
            csv_id = None
        symbol = _check(row["symbol"], _symbol, "symbol", where, errors)
        name = _check(row["name"], _name, "name", where, errors)
        asset_class = CATEGORIES.get(row["category"].strip().lower())
        if asset_class is None:
            errors.append(f"{where}: category must be one of {', '.join(CATEGORIES)}")
        if symbol is not None:
            if symbol in seen:
                errors.append(f"{where}: duplicate symbol (first on line {seen[symbol]})")
                continue
            seen[symbol] = line
        if None not in (csv_id, symbol, name, asset_class):
            rows.append(AssetRow(line, csv_id, symbol, name, asset_class))
    return rows


def parse_params(path: Path, errors: list[str]) -> list[ParamRow]:
    rows: list[ParamRow] = []
    symbols: dict[str, int] = {}
    tickers: dict[str, int] = {}
    for line, row in _rows(path, PARAM_COLUMNS, errors):
        where = f"{path.name}:{line}"
        symbol = _check(row["symbol"], _symbol, "symbol", where, errors)
        ticker = _check(row["ticker"], _external_id, "ticker", where, errors)
        is_active = BOOLEANS.get(row["is_active"].strip().lower())
        if is_active is None:
            errors.append(f"{where}: is_active must be true or false")
        duplicate = False
        if symbol is not None:
            if symbol in symbols:
                errors.append(f"{where}: duplicate symbol (first on line {symbols[symbol]})")
                duplicate = True
            symbols.setdefault(symbol, line)
        if ticker is not None:
            if ticker in tickers:
                errors.append(f"{where}: duplicate ticker (first on line {tickers[ticker]})")
                duplicate = True
            tickers.setdefault(ticker, line)
        if not duplicate and None not in (symbol, ticker, is_active):
            rows.append(ParamRow(line, symbol, ticker, is_active))
    return rows


def read_files(directory: Path) -> tuple[list[AssetRow], list[ParamRow] | None]:
    """Parse and check both files. Raise ImportError_ with every problem found."""
    errors: list[str] = []
    assets_path = directory / ASSETS_FILE
    params_path = directory / PARAMS_FILE
    if not assets_path.is_file():
        raise ImportError_([f"{ASSETS_FILE}: not found in the import folder"])
    assets = parse_assets(assets_path, errors)
    params = parse_params(params_path, errors) if params_path.is_file() else None
    if errors:
        raise ImportError_(errors)
    return assets, params


def _count(counts: Counts, returned: list) -> None:
    if not returned:
        counts.unchanged += 1
    elif returned[0].inserted:
        counts.inserted += 1
    else:
        counts.updated += 1


async def write(
    conn: AsyncConnection, assets: list[AssetRow], params: list[ParamRow] | None
) -> ImportResult:
    """Upsert inside the caller's transaction."""
    result = ImportResult(params_file=params is not None)
    for row in assets:
        returned = (
            await conn.execute(
                text(UPSERT_ASSET),
                {
                    "symbol": row.symbol,
                    "name": row.name,
                    "asset_class": row.asset_class,
                    "csv_id": row.csv_id,
                },
            )
        ).all()
        _count(result.assets, returned)
    if params:
        known = {
            symbol
            for (symbol,) in await conn.execute(
                text("SELECT symbol FROM config.tracked_assets WHERE symbol = ANY(:symbols)"),
                {"symbols": [row.symbol for row in params]},
            )
        }
        missing = [
            f"{PARAMS_FILE}:{row.line}: symbol is not a tracked asset"
            for row in params
            if row.symbol not in known
        ]
        if missing:
            raise ImportError_(missing)
        for row in params:
            try:
                async with conn.begin_nested():
                    returned = (
                        await conn.execute(
                            text(UPSERT_MAPPING),
                            {
                                "source": YAHOO,
                                "ticker": row.ticker,
                                "is_active": row.is_active,
                                "symbol": row.symbol,
                            },
                        )
                    ).all()
            except IntegrityError as exc:
                if TICKER_TAKEN not in str(exc.orig):
                    raise ImportError_(
                        [f"{PARAMS_FILE}:{row.line}: rejected by the database"]
                    ) from None
                raise ImportError_(
                    [f"{PARAMS_FILE}:{row.line}: ticker is already mapped to another asset"]
                ) from None
            _count(result.mappings, returned)
    return result


def _engine(settings: ImportSettings):
    url = URL.create(
        "postgresql+asyncpg",
        username=APP_WRITER_ROLE,
        password=settings.app_writer_password.get_secret_value(),
        host=settings.db_host,
        port=settings.db_port,
        database=settings.db_name,
    )
    return create_async_engine(
        url,
        hide_parameters=True,
        pool_size=1,
        max_overflow=0,
        connect_args={
            "timeout": CONNECT_TIMEOUT_SECONDS,
            "server_settings": {"application_name": "heron-import-assets"},
        },
    )


async def run_import(directory: Path, settings: ImportSettings) -> ImportResult:
    assets, params = read_files(directory)
    engine = _engine(settings)
    try:
        async with engine.begin() as conn:
            return await write(conn, assets, params)
    finally:
        await engine.dispose()


def _report(result: ImportResult) -> str:
    lines = [f"tracked assets: {result.assets}"]
    if result.params_file:
        lines.append(f"yahoo_finance mappings: {result.mappings}")
    else:
        lines.append(f"yahoo_finance mappings: skipped ({PARAMS_FILE} not found)")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.import_assets")
    parser.add_argument("--dir", default="/data", help="folder holding the CSV files")
    args = parser.parse_args(argv)
    try:
        settings = ImportSettings()
    except ValidationError as exc:
        names = sorted({str(error["loc"][0]).upper() for error in exc.errors() if error["loc"]})
        print(f"import aborted: missing or invalid {', '.join(names)}", file=sys.stderr)
        return 2
    try:
        result = asyncio.run(run_import(Path(args.dir), settings))
    except ImportError_ as exc:
        shown = exc.errors[:MAX_REPORTED_ERRORS]
        print("import failed, nothing was written:", file=sys.stderr)
        for line in shown:
            print(f"  {line}", file=sys.stderr)
        if len(exc.errors) > len(shown):
            print(f"  ... and {len(exc.errors) - len(shown)} more", file=sys.stderr)
        return 1
    except Exception as exc:
        # Only the exception type: driver messages can carry connection detail.
        print(f"import failed, nothing was written: {type(exc).__name__}", file=sys.stderr)
        return 1
    print(_report(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
