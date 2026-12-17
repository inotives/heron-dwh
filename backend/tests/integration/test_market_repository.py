"""The market service on a real mcp_reader engine after a dbt build (IP-0005 T-0004).

Fixed Yahoo raw rows for two tracked assets (one crypto, one equity whose
close and adj_close part ways) and an inactive asset go through `dbt build`; the service then
reads `mart.*` through the read-only repositories:

- every query runs and returns the documented models;
- the summary's returns and volatility match values computed here;
- `days_since_last_price` is the age at read time;
- the mcp_reader engine refuses writes.
"""

import math
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import URL, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from src.domains import market_service as ms
from tests.integration.conftest import DB_NAME, ComposeStack
from tests.integration.test_dbt_models import _day, _insert_yahoo

pytestmark = pytest.mark.integration

TODAY = datetime.now(UTC).date()
DAYS = 40  # completed days of history, ending yesterday


def _asset(conn, symbol: str, asset_class: str, active: bool = True) -> UUID:
    asset_id = conn.execute(
        "INSERT INTO config.tracked_assets (symbol, name, asset_class, is_active)"
        " VALUES (%s, 'market probe', %s, %s) RETURNING id",
        (symbol, asset_class, active),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO config.asset_source_mappings (asset_id, source_name, external_id)"
        " VALUES (%s, 'yahoo_finance', %s)",
        (asset_id, f"{symbol}-T"),
    )
    return asset_id


def _crypto_close(i: int) -> float:
    return 100.0 + i + (i % 3) * 2  # i days after the first day


def _equity_rows() -> list[dict]:
    """Weekday rows; close drops 10x half way while adj_close stays smooth.

    Not how Yahoo behaves (its close is split-adjusted too); it proves that
    analytics use adjusted_close, not close.
    """
    rows = []
    for i in range(DAYS):
        day = TODAY - timedelta(days=DAYS - i)
        if day.weekday() >= 5:
            continue
        adjusted = 50.0 + i
        close = adjusted if i < DAYS // 2 else adjusted / 10
        rows.append(_day(day.isoformat(), close, adj_close=adjusted, volume=100 + i))
    return rows


@pytest.fixture(scope="module")
def market(stack: ComposeStack) -> Iterator[dict]:
    tag = f"ITMK{uuid4().hex[:6].upper()}"
    symbols = {"crypto": f"{tag}C", "equity": f"{tag}E", "inactive": f"{tag}X", "empty": f"{tag}N"}
    with stack.connect("app_writer") as conn:
        ids = {
            "crypto": _asset(conn, symbols["crypto"], "crypto"),
            "equity": _asset(conn, symbols["equity"], "equity"),
            "inactive": _asset(conn, symbols["inactive"], "equity", active=False),
            "empty": _asset(conn, symbols["empty"], "etf"),
        }
        conn.commit()
    crypto_rows = [
        _day((TODAY - timedelta(days=DAYS - i)).isoformat(), _crypto_close(i)) for i in range(DAYS)
    ]
    crypto_rows.append(_day(TODAY.isoformat(), 999.0))  # current UTC day: left out
    with stack.connect("ingest_writer") as conn:
        _insert_yahoo(conn, ids["crypto"], f"{symbols['crypto']}-T", crypto_rows, 30)
        _insert_yahoo(conn, ids["equity"], f"{symbols['equity']}-T", _equity_rows(), 30)
        _insert_yahoo(conn, ids["inactive"], f"{symbols['inactive']}-T", crypto_rows, 30)
        conn.commit()
    stack.wait_jobs_idle()
    result = stack.dbt("build")
    assert result.returncode == 0, result.stdout[-4000:]
    try:
        yield {"symbols": symbols, "ids": ids, "crypto_rows": crypto_rows}
    finally:
        with stack.connect("app_writer") as conn:
            conn.execute(
                "UPDATE config.tracked_assets SET is_active = false WHERE id = ANY(%s)",
                (list(ids.values()),),
            )
            conn.commit()


@pytest.fixture
async def reader(stack: ComposeStack) -> AsyncIterator[AsyncEngine]:
    url = URL.create(
        "postgresql+asyncpg",
        username="mcp_reader",
        password=stack.passwords["mcp_reader"],
        host=stack.host,
        port=stack.port,
        database=DB_NAME,
    )
    engine = create_async_engine(url, connect_args={"ssl": False})
    try:
        yield engine
    finally:
        await engine.dispose()


async def test_assets_and_price_history(market, reader) -> None:
    service = ms.MarketService.for_engine(reader)
    s = market["symbols"]
    listed = {a.symbol for a in (await service.list_assets()).assets}
    assert {s["crypto"], s["equity"], s["empty"]} <= listed
    assert s["inactive"] not in listed
    everything = await service.list_assets(include_inactive=True)
    assert s["inactive"] in {a.symbol for a in everything.assets}
    crypto_only = {a.asset_class for a in (await service.list_assets("crypto")).assets}
    assert crypto_only == {"crypto"}
    etfs = await service.market_summary(asset_class="etf")
    assert {row.asset_class for row in etfs.assets} == {"etf"}
    assert s["empty"] in {row.symbol for row in etfs.assets}
    detail = await service.get_asset(s["inactive"].lower())
    assert (detail.is_active, detail.yahoo_ticker) == (False, f"{s['inactive']}-T")

    history = await service.price_history(s["crypto"])
    yesterday = TODAY - timedelta(days=1)
    assert history.end_date == yesterday  # the current UTC day is not in the mart
    assert len(history.prices) == DAYS
    assert history.prices[-1].close == _crypto_close(DAYS - 1)
    assert {p.source_name for p in history.prices} == {"yahoo_finance"}

    equity = await service.price_history(s["equity"], start_date=TODAY - timedelta(days=DAYS))
    split = [p for p in equity.prices if p.close != p.adjusted_close]
    assert split and all(p.adjusted_close == p.adj_close for p in split)

    assert (await service.price_history(s["empty"])).prices == []
    with pytest.raises(ms.UnknownSymbolError):
        await service.price_history(s["inactive"])


async def test_summary_matches_the_math(market, reader) -> None:
    service = ms.MarketService.for_engine(reader)
    s = market["symbols"]
    summary = await service.market_summary([s["crypto"], s["equity"], s["empty"]])
    assert summary.as_of == TODAY
    rows = {row.symbol: row for row in summary.assets}
    crypto = rows[s["crypto"]]
    closes = [_crypto_close(i) for i in range(DAYS)]
    assert crypto.last_price_date == TODAY - timedelta(days=1)
    assert crypto.days_since_last_price == 1
    assert crypto.return_1d == pytest.approx(closes[-1] / closes[-2] - 1)
    assert crypto.return_7d == pytest.approx(closes[-1] / closes[-8] - 1)
    assert crypto.return_30d == pytest.approx(closes[-1] / closes[-31] - 1)
    assert crypto.return_90d is None  # no price 90 days back
    assert crypto.volatility_30d == pytest.approx(ms.volatility(closes[-30:], "crypto"))
    assert crypto.high_52w == max(closes) and crypto.low_52w == min(closes)

    equity = rows[s["equity"]]
    # Returns use adjusted_close: the close drop is not a -90% move.
    assert equity.return_1d is not None and equity.return_1d > 0
    assert equity.last_close == pytest.approx(equity.last_adjusted_close / 10)

    empty = rows[s["empty"]]
    assert (empty.last_price_date, empty.days_since_last_price, empty.return_1d) == (
        None,
        None,
        None,
    )


async def test_compare_on_real_rows(market, reader) -> None:
    service = ms.MarketService.for_engine(reader)
    s = market["symbols"]
    result = await service.compare([s["crypto"], s["equity"]])
    weekdays = sum(1 for p in (await service.price_history(s["equity"])).prices)
    assert result.shared_dates == weekdays
    assert result.rebased[0].values == {s["crypto"]: 100.0, s["equity"]: 100.0}
    assert result.correlations[0].correlation is not None
    assert all(math.isfinite(a.volatility) for a in result.assets)


async def test_the_reader_engine_cannot_write(market, reader) -> None:
    async with reader.connect() as conn:
        for statement in (
            "CREATE TABLE mart.it_write_probe (x int)",
            "DELETE FROM mart.dim_assets",
        ):
            with pytest.raises(DBAPIError, match="read-only"):
                await conn.execute(text(statement))
            await conn.rollback()
