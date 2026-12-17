"""dbt models on fixed raw rows (IP-0004 T-0005, T-0006).

The module inserts known raw rows as ingest_writer, runs `dbt build` from the
host as dbt_transformer (after waiting until no job of the test stack is active), and
reads the results as dbt_transformer.

- Catalogue staging keeps only the latest batch (`ingested_at`, then `id`).
- Yahoo staging unpacks every batch, keeps the latest batch per
  (asset_id, external_id, price_date), drops null closes and casts prices to
  NUMERIC(24,8).
- `int__asset_daily_ohlcv` keeps only active assets fetched with the ticker
  of their active yahoo_finance mapping; `fct_daily_ohlcv` also drops the
  current UTC day and has one row per (asset_id, price_date).
- `dim_assets` lists every tracked asset with its active vendor ids and CSV id;
  the CoinGecko dims hold the latest catalogue.
- mcp_reader reads every mart and nothing in raw, staging or intermediate.
- Every data test passes (the full build exits 0).

Raw is append-only and shared with other modules. The newest catalogue rows
use `ingested_at = now()`, so they are the latest at build time (no worker runs
meanwhile), and Yahoo rows use fresh random asset ids (no foreign key to
config).
"""

import json
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import psycopg
import pytest

from tests.integration.conftest import ComposeStack

pytestmark = pytest.mark.integration

MARTS = (
    "dim_assets",
    "dim_coingecko_coins",
    "dim_coingecko_asset_platforms",
    "fct_daily_ohlcv",
    # IP-0005
    "dim_dates",
    "dim_sources",
    "fct_daily_prices",
    "obt_agent_market_summary",
    "snp_asset_metadata",
)
TODAY = datetime.now(UTC).date()


def _days_ago(n: int) -> str:
    return (TODAY - timedelta(days=n)).isoformat()


def _config_asset(conn, symbol: str, active: bool, ticker: str, mapping_active: bool) -> UUID:
    asset_id = conn.execute(
        "INSERT INTO config.tracked_assets (symbol, name, asset_class, is_active, metadata)"
        " VALUES (%s, 'dbt probe', 'equity', %s, %s::jsonb) RETURNING id",
        (symbol, active, json.dumps({"csv_id": symbol.lower()})),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO config.asset_source_mappings (asset_id, source_name, external_id, is_active)"
        " VALUES (%s, 'yahoo_finance', %s, %s)",
        (asset_id, ticker, mapping_active),
    )
    return asset_id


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
    tag = f"IT{uuid4().hex[:6].upper()}"
    with stack.connect("app_writer") as conn:
        tracked = {
            # Active, remapped from {tag}-OLD to {tag}-NEW.
            "remapped": _config_asset(conn, f"{tag}A", True, f"{tag}-NEW", True),
            "inactive_asset": _config_asset(conn, f"{tag}B", False, f"{tag}-B", True),
            "inactive_mapping": _config_asset(conn, f"{tag}C", True, f"{tag}-C", False),
        }
        conn.commit()
    with stack.connect("ingest_writer") as conn:
        remapped = tracked["remapped"]
        _insert_yahoo(conn, remapped, f"{tag}-OLD", [_day(_days_ago(3), 30.0)], 90)
        _insert_yahoo(
            conn,
            remapped,
            f"{tag}-NEW",
            [_day(_days_ago(2), 2.0), _day(_days_ago(1), 1.0), _day(TODAY.isoformat(), 0.5)],
            80,
        )
        _insert_yahoo(conn, tracked["inactive_asset"], f"{tag}-B", [_day(_days_ago(2), 9.0)], 80)
        _insert_yahoo(conn, tracked["inactive_mapping"], f"{tag}-C", [_day(_days_ago(2), 9.0)], 80)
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
    result = stack.dbt("build")
    try:
        yield {
            "result": result,
            "asset": asset,
            "tag": tag,
            "tracked": tracked,
            "newest_coins": newest_coins,
            "batches": {"older": older, "newer": newer, "old_ticker": old_ticker},
        }
    finally:
        with stack.connect("app_writer") as conn:
            ids = list(tracked.values())
            conn.execute(
                "UPDATE config.asset_source_mappings SET is_active = false"
                " WHERE asset_id = ANY(%s)",
                (ids,),
            )
            conn.execute(
                "UPDATE config.tracked_assets SET is_active = false WHERE id = ANY(%s)", (ids,)
            )
            conn.commit()


def _query(stack: ComposeStack, sql: str, params=()) -> list[tuple]:
    with stack.connect("dbt_transformer") as conn:
        return conn.execute(sql, params).fetchall()


def test_full_build_and_every_data_test_pass(built) -> None:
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


def test_intermediate_keeps_active_assets_on_their_current_ticker(stack, built) -> None:
    tracked = built["tracked"]
    rows = _query(
        stack,
        "SELECT asset_id, yahoo_ticker, price_date FROM intermediate.int__asset_daily_ohlcv"
        " WHERE asset_id = ANY(%s) ORDER BY price_date",
        (list(tracked.values()),),
    )
    tag = built["tag"]
    assert rows == [
        (tracked["remapped"], f"{tag}-NEW", TODAY - timedelta(days=2)),
        (tracked["remapped"], f"{tag}-NEW", TODAY - timedelta(days=1)),
        (tracked["remapped"], f"{tag}-NEW", TODAY),  # the current day is still here
    ]


def test_fact_holds_completed_days_only(stack, built) -> None:
    tracked = built["tracked"]
    rows = _query(
        stack,
        "SELECT asset_id, price_date, close, source_name, external_id FROM mart.fct_daily_ohlcv"
        " WHERE asset_id = ANY(%s) ORDER BY price_date",
        (list(tracked.values()),),
    )
    tag = built["tag"]
    assert rows == [
        (tracked["remapped"], TODAY - timedelta(days=2), Decimal(2), "yahoo_finance", f"{tag}-NEW"),
        (tracked["remapped"], TODAY - timedelta(days=1), Decimal(1), "yahoo_finance", f"{tag}-NEW"),
    ]
    [(duplicates,)] = _query(
        stack,
        "SELECT count(*) FROM (SELECT 1 FROM mart.fct_daily_ohlcv"
        " GROUP BY asset_id, price_date HAVING count(*) > 1) AS d",
    )
    assert duplicates == 0
    [(future,)] = _query(
        stack,
        "SELECT count(*) FROM mart.fct_daily_ohlcv"
        " WHERE price_date >= (now() AT TIME ZONE 'UTC')::date",
    )
    assert future == 0


def test_dim_assets_lists_every_asset_with_active_ids(stack, built) -> None:
    tracked = built["tracked"]
    tag = built["tag"]
    rows = _query(
        stack,
        "SELECT symbol, is_active, asset_class, yahoo_ticker, coingecko_id, csv_id"
        " FROM mart.dim_assets WHERE asset_id = ANY(%s) ORDER BY symbol",
        (list(tracked.values()),),
    )
    assert rows == [
        (f"{tag}A", True, "equity", f"{tag}-NEW", None, f"{tag}A".lower()),
        (f"{tag}B", False, "equity", f"{tag}-B", None, f"{tag}B".lower()),
        (f"{tag}C", True, "equity", None, None, f"{tag}C".lower()),
    ]
    seeded = _query(stack, "SELECT coingecko_id FROM mart.dim_assets WHERE symbol = 'BTC'")
    assert seeded == [("bitcoin",)]


def test_coingecko_dims_hold_the_latest_catalogue(stack, built) -> None:
    coins = _query(stack, "SELECT coin_id, snapshot_batch_id FROM mart.dim_coingecko_coins")
    assert sorted(coin for coin, _ in coins) == ["bitcoin", "no-platforms", "usd-coin"]
    assert {batch for _, batch in coins} == {built["newest_coins"]}
    platforms = _query(
        stack, "SELECT platform_id FROM mart.dim_coingecko_asset_platforms ORDER BY 1"
    )
    assert [row[0] for row in platforms] == ["ethereum", "fraction", "huge", "solana"]


def test_marts_have_their_unique_indexes(stack, built) -> None:
    rows = _query(
        stack,
        "SELECT tablename, indexdef FROM pg_indexes WHERE schemaname = 'mart'"
        " AND indexdef LIKE 'CREATE UNIQUE INDEX%%'",
    )
    unique = {(table, definition.split("(", 1)[1]) for table, definition in rows}
    assert {
        ("dim_assets", "asset_id)"),
        ("dim_assets", "symbol)"),
        ("dim_coingecko_coins", "coin_id)"),
        ("dim_coingecko_asset_platforms", "platform_id)"),
        ("fct_daily_ohlcv", "asset_id, price_date)"),
        ("dim_dates", "date_day)"),
        ("dim_sources", "source_name)"),
        ("fct_daily_prices", "asset_id, price_date)"),
        ("obt_agent_market_summary", "asset_id)"),
        ("obt_agent_market_summary", "symbol)"),
    } <= unique


@pytest.mark.parametrize("mart", MARTS)
def test_mcp_reader_reads_every_mart(stack, built, mart: str) -> None:
    with stack.connect("mcp_reader") as conn:
        conn.execute(f"SELECT * FROM mart.{mart} LIMIT 1").fetchall()  # noqa: S608


@pytest.mark.parametrize(
    "relation",
    [
        "raw.yahoo_finance_ohlcv",
        "raw.coingecko_coins",
        "staging.stg_yahoo_finance__ohlcv",
        "staging.stg_coingecko__coins",
        "intermediate.int__asset_daily_ohlcv",
        "intermediate.int__asset_daily_prices_by_source",
        "intermediate.int__unified_asset_prices",
        "staging.sources",
        "config.tracked_assets",
        "auth.users",
    ],
)
def test_mcp_reader_cannot_read_below_mart(stack, built, relation: str) -> None:
    with stack.connect("mcp_reader") as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute(f"SELECT 1 FROM {relation} LIMIT 1")  # noqa: S608


def test_reference_marts_and_prices(stack, built) -> None:
    """dim_dates spans 2000-01-01 to today (UTC); dim_sources lists both
    sources; fct_daily_prices keeps the fct_daily_ohlcv days with
    adjusted_close and its source (IP-0005)."""
    [(first, last, days)] = _query(
        stack, "SELECT min(date_day), max(date_day), count(*) FROM mart.dim_dates"
    )
    assert (first, last, days) == (date(2000, 1, 1), TODAY, (TODAY - date(2000, 1, 1)).days + 1)
    sources = _query(
        stack, "SELECT source_name, is_best_effort FROM mart.dim_sources ORDER BY source_name"
    )
    assert sources == [("coingecko", False), ("yahoo_finance", True)]
    remapped = built["tracked"]["remapped"]
    rows = _query(
        stack,
        "SELECT price_date, close, adjusted_close, source_name, source_count"
        " FROM mart.fct_daily_prices WHERE asset_id = %s ORDER BY price_date",
        (remapped,),
    )
    assert rows == [
        (
            TODAY - timedelta(days=2),
            Decimal("2.00000000"),
            Decimal("2.00000000"),
            "yahoo_finance",
            1,
        ),
        (
            TODAY - timedelta(days=1),
            Decimal("1.00000000"),
            Decimal("1.00000000"),
            "yahoo_finance",
            1,
        ),
    ]


def test_asset_metadata_snapshot_tracks_the_registry(stack, built) -> None:
    remapped = built["tracked"]["remapped"]
    rows = _query(
        stack,
        "SELECT symbol, is_active, dbt_valid_to FROM mart.snp_asset_metadata WHERE id = %s",
        (remapped,),
    )
    assert rows == [(f"{built['tag']}A", True, None)]
