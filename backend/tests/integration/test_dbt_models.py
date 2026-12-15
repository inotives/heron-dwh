"""dbt models on fixed raw rows (IP-0004 T-0005, T-0006).

The module inserts known raw rows as ingest_writer, runs `dbt build` from the
host as dbt_transformer (after waiting until no job of the test stack is active), and
reads the results as dbt_transformer.

- Catalogue staging keeps only the latest batch (`ingested_at`, then `id`).
- Yahoo staging unpacks every batch, keeps the latest batch per
  (asset_id, external_id, price_date), drops null closes and casts prices to
  NUMERIC(24,8).
- Every staging data test passes (the build exits 0).

Raw is append-only and shared with other modules. The newest catalogue rows
use `ingested_at = now()`, so they are the latest at build time (no worker runs
meanwhile), and Yahoo rows use fresh random asset ids (no foreign key to
config).
"""

import json
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from tests.integration.conftest import ComposeStack

pytestmark = pytest.mark.integration

STAGING = ("stg_coingecko__coins", "stg_coingecko__asset_platforms", "stg_yahoo_finance__ohlcv")


def _insert_catalogue(conn, table: str, payload: list, age_seconds: int) -> UUID:
    batch_id = uuid4()
    conn.execute(
        f"INSERT INTO raw.{table} (batch_id, request_params, payload, ingested_at)"  # noqa: S608
        " VALUES (%s, '{}'::jsonb, %s::jsonb, now() - %s * interval '1 second')",
        (batch_id, json.dumps(payload), age_seconds),
    )
    return batch_id


def _insert_yahoo(conn, asset_id: UUID, ticker: str, rows: list, age_seconds: int) -> UUID:
    batch_id = uuid4()
    conn.execute(
        "INSERT INTO raw.yahoo_finance_ohlcv"
        " (batch_id, asset_id, external_id, request_params, payload, ingested_at)"
        " VALUES (%s, %s, %s, '{}'::jsonb, %s::jsonb,"
        " now() - %s * interval '1 second')",
        (
            batch_id,
            asset_id,
            ticker,
            json.dumps({"interval": "1d", "metadata": {"currency": "USD"}, "rows": rows}),
            age_seconds,
        ),
    )
    return batch_id


def _day(day: str, close, **values) -> dict:
    return {"date": day, "open": 1.0, "high": 2.0, "low": 0.5, "close": close, **values}


@pytest.fixture(scope="module")
def built(stack: ComposeStack) -> Iterator[dict]:
    asset = uuid4()
    with stack.connect("ingest_writer") as conn:
        _insert_catalogue(
            conn, "coingecko_coins", [{"id": "old-coin", "symbol": "old", "name": "Old"}], 60
        )
        newest_coins = _insert_catalogue(
            conn,
            "coingecko_coins",
            [
                {"id": "bitcoin", "symbol": "btc", "name": "Bitcoin", "platforms": {}},
                {
                    "id": "usd-coin",
                    "symbol": "usdc",
                    "name": "USDC",
                    "platforms": {"ethereum": "0xa0b8"},
                },
                {"id": "no-platforms", "symbol": "np", "name": "No platforms"},
            ],
            0,
        )
        _insert_catalogue(conn, "coingecko_asset_platforms", [{"id": "old-chain"}], 60)
        _insert_catalogue(
            conn,
            "coingecko_asset_platforms",
            [
                {
                    "id": "ethereum",
                    "name": "Ethereum",
                    "shortname": "",
                    "chain_identifier": 1,
                    "native_coin_id": "ethereum",
                },
                {"id": "solana", "name": "Solana", "chain_identifier": None},
                {"id": "huge", "name": "Huge", "chain_identifier": 1e30},
                {"id": "fraction", "name": "Fraction", "chain_identifier": 1.5},
            ],
            0,
        )
        older = _insert_yahoo(
            conn,
            asset,
            "IT-TICKER",
            [_day("2026-12-01", 1.0), _day("2026-12-02", 2.0, volume=1000)],
            120,
        )
        newer = _insert_yahoo(
            conn,
            asset,
            "IT-TICKER",
            [
                _day("2026-12-02", 7.0),  # repeated date: the later row of a payload wins
                _day("2026-12-02", 2.123456789, volume=12345678901234),
                _day("2026-12-03", None),
            ],
            60,
        )
        old_ticker = _insert_yahoo(conn, asset, "IT-OLD-TICKER", [_day("2026-12-01", 9.0)], 30)
        conn.commit()
    stack.wait_jobs_idle()
    result = stack.dbt("build", "--select", *STAGING)
    yield {
        "result": result,
        "asset": asset,
        "newest_coins": newest_coins,
        "batches": {"older": older, "newer": newer, "old_ticker": old_ticker},
    }


def _query(stack: ComposeStack, sql: str, params=()) -> list[tuple]:
    with stack.connect("dbt_transformer") as conn:
        return conn.execute(sql, params).fetchall()


def test_staging_builds_and_its_tests_pass(built) -> None:
    result = built["result"]
    assert result.returncode == 0, result.stdout[-4000:]


def test_coins_keep_only_the_latest_batch(stack, built) -> None:
    rows = _query(
        stack,
        "SELECT coin_id, symbol, name, platforms, batch_id"
        " FROM staging.stg_coingecko__coins ORDER BY coin_id",
    )
    assert [row[:4] for row in rows] == [
        ("bitcoin", "btc", "Bitcoin", {}),
        ("no-platforms", "np", "No platforms", {}),
        ("usd-coin", "usdc", "USDC", {"ethereum": "0xa0b8"}),
    ]
    assert {row[4] for row in rows} == {built["newest_coins"]}


def test_platforms_keep_only_the_latest_batch(stack, built) -> None:
    rows = _query(
        stack,
        "SELECT platform_id, name, shortname, chain_identifier, native_coin_id"
        " FROM staging.stg_coingecko__asset_platforms ORDER BY platform_id",
    )
    assert rows == [
        ("ethereum", "Ethereum", None, 1, "ethereum"),
        ("fraction", "Fraction", None, None, None),
        ("huge", "Huge", None, None, None),
        ("solana", "Solana", None, None, None),
    ]


def test_yahoo_keeps_the_latest_batch_per_day_and_casts(stack, built) -> None:
    rows = _query(
        stack,
        "SELECT external_id, price_date, close, volume, currency, batch_id"
        " FROM staging.stg_yahoo_finance__ohlcv WHERE asset_id = %s"
        " ORDER BY external_id, price_date",
        (built["asset"],),
    )
    batches = built["batches"]
    assert rows == [
        ("IT-OLD-TICKER", date(2026, 12, 1), Decimal("9"), None, "USD", batches["old_ticker"]),
        ("IT-TICKER", date(2026, 12, 1), Decimal("1"), None, "USD", batches["older"]),
        # The newer batch wins the shared day; NUMERIC(24,8) rounds the close.
        (
            "IT-TICKER",
            date(2026, 12, 2),
            Decimal("2.12345679"),
            Decimal("12345678901234"),
            "USD",
            batches["newer"],
        ),
        # 2026-12-03 has a null close and is dropped.
    ]
    [(precision, scale)] = _query(
        stack,
        "SELECT numeric_precision, numeric_scale FROM information_schema.columns"
        " WHERE table_schema = 'staging' AND table_name = 'stg_yahoo_finance__ohlcv'"
        " AND column_name = 'close'",
    )
    assert (precision, scale) == (24, 8)
