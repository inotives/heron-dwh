"""The market domain service and its read-only repositories (IP-0005 T-0004).

The service runs against fake repositories; the engine guard runs against real
engine objects that never connect.
"""

import ast
import math
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import create_async_engine

from src.api.v1.common import get_market_service
from src.domains import market_service as ms
from src.domains.assets.repository import AssetRepository
from src.domains.market_prices.repository import PriceRepository
from src.domains.reader import NotReaderEngineError

SRC = Path(__file__).resolve().parents[1] / "src"
BTC = UUID(int=1)
AAPL = UUID(int=2)
OLD = UUID(int=3)
EMPTY = UUID(int=4)


def _engine(user: str):
    url = URL.create(
        "postgresql+asyncpg", username=user, password="test-secret-not-real", host="db"
    )
    return create_async_engine(url)


def _asset(asset_id, symbol, asset_class="crypto", active=True) -> dict:
    return {
        "asset_id": asset_id,
        "symbol": symbol,
        "name": f"{symbol} name",
        "asset_class": asset_class,
        "base_currency": "USD",
        "is_active": active,
        "yahoo_ticker": f"{symbol}-T",
        "coingecko_id": None,
    }


ASSETS = {
    "BTC": _asset(BTC, "BTC"),
    "AAPL": _asset(AAPL, "AAPL", "equity"),
    "OLD": _asset(OLD, "OLD", "equity", active=False),
    "EMPTY": _asset(EMPTY, "EMPTY", "etf"),
}


def _price(asset_id, day: date, price: float) -> dict:
    return {
        "asset_id": asset_id,
        "price_date": day,
        "open": None,
        "high": Decimal("1.5"),
        "low": None,
        "close": Decimal(str(price)),
        "adj_close": None,
        "adjusted_close": Decimal(str(price)),
        "volume": Decimal("10"),
        "source_name": "yahoo_finance",
        "source_count": 1,
    }


class FakeAssets:
    def __init__(self) -> None:
        self.list_calls: list[tuple] = []

    async def list(self, asset_class, include_inactive):
        self.list_calls.append((asset_class, include_inactive))
        return [a for a in ASSETS.values() if include_inactive or a["is_active"]]

    async def by_symbols(self, symbols):
        return {s: ASSETS[s] for s in symbols if s in ASSETS}


class FakePrices:
    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows
        self.history_calls: list[tuple] = []
        self.summary_calls: list[tuple] = []

    async def latest_dates(self, asset_ids):
        latest: dict[UUID, date] = {}
        for row in self.rows:
            if row["asset_id"] in asset_ids:
                latest[row["asset_id"]] = max(
                    latest.get(row["asset_id"], date.min), row["price_date"]
                )
        return latest

    async def history(self, asset_ids, start, end):
        self.history_calls.append((list(asset_ids), start, end))
        rows = [
            r for r in self.rows if r["asset_id"] in asset_ids and start <= r["price_date"] <= end
        ]
        return sorted(rows, key=lambda r: (r["asset_id"], r["price_date"]))  # as the SQL

    async def summaries(self, symbols, asset_class):
        self.summary_calls.append((symbols, asset_class))
        row = {
            **{k: ASSETS["BTC"][k] for k in ("asset_id", "symbol", "name", "asset_class")},
            "base_currency": "USD",
            "last_price_date": date(2026, 1, 10),
            "last_close": Decimal("11.5"),
            "last_adjusted_close": Decimal("110"),
            "last_source_name": "yahoo_finance",
            "days_since_last_price": 3,
            "return_1d": Decimal("0.1"),
            "return_7d": None,
            "return_30d": None,
            "return_90d": None,
            "return_ytd": None,
            "volatility_30d": None,
            "high_52w": Decimal("110"),
            "low_52w": Decimal("50"),
            "avg_volume_30d": Decimal("25"),
        }
        return date(2026, 1, 13), [row]


def _service(rows: list[dict] | None = None) -> tuple[ms.MarketService, FakePrices]:
    prices = FakePrices(rows or [])
    return ms.MarketService(FakeAssets(), prices), prices


# --- input rules ----------------------------------------------------------------


def test_symbols_are_normalized_and_bad_ones_are_not_echoed() -> None:
    assert ms.normalize_symbol("  brk.b ") == "BRK.B"
    assert ms.normalize_symbols(["btc", "BTC", " eth"]) == ["BTC", "ETH"]
    for bad in ("", "BTC;DROP TABLE", "-BTC", "A" * 33, "BT C"):
        with pytest.raises(ms.InvalidInputError) as caught:
            ms.normalize_symbol(bad)
        assert str(caught.value) == "invalid symbol"


def test_asset_class_must_be_known() -> None:
    assert ms.check_asset_class(None) is None
    assert ms.check_asset_class("commodity") == "commodity"
    with pytest.raises(ms.InvalidInputError, match="invalid asset_class"):
        ms.check_asset_class("stock")


def test_window_defaults_and_limits() -> None:
    latest = date(2026, 1, 31)
    assert ms.resolve_window(None, None, latest) == (date(2025, 11, 3), latest)
    assert ms.resolve_window(None, date(2026, 1, 10), latest) == (
        date(2025, 10, 13),
        date(2026, 1, 10),
    )
    # Only a start: up to the latest price.
    assert ms.resolve_window(date(2026, 1, 1), None, latest) == (date(2026, 1, 1), latest)
    # A start after the latest price stays a one-day window, not an error.
    assert ms.resolve_window(date(2026, 3, 1), None, latest) == (date(2026, 3, 1), date(2026, 3, 1))
    today = datetime.now(UTC).date()
    assert ms.resolve_window(None, None, None) == (today - timedelta(days=89), today)
    start = date(2020, 1, 1)
    assert ms.resolve_window(start, start + timedelta(days=1829), None)[1] == date(2025, 1, 3)
    with pytest.raises(ms.InvalidInputError, match="at most 1830 days"):
        ms.resolve_window(start, start + timedelta(days=1830), None)
    with pytest.raises(ms.InvalidInputError, match="must not be after"):
        ms.resolve_window(date(2026, 1, 2), date(2026, 1, 1), None)
    # Dates at the edge of the calendar are invalid input, never an overflow.
    for start, end in ((date.max, None), (None, date(1, 1, 2)), (None, date(1, 1, 1))):
        with pytest.raises(ms.InvalidInputError, match="invalid date range"):
            ms.resolve_window(start, end, None)


def test_symbol_lists_must_be_lists_of_bounded_length() -> None:
    with pytest.raises(ms.InvalidInputError, match="must be a list"):
        ms.normalize_symbols("BTCETH")
    with pytest.raises(ms.InvalidInputError, match="at most 200"):
        ms.normalize_symbols(["BTC"] * 201)


# --- math ------------------------------------------------------------------------


def test_volatility_needs_ten_returns_and_annualizes_by_class() -> None:
    prices = [100 * (1.01 if i % 2 else 0.99) ** i for i in range(11)]
    returns = ms.log_returns(prices)
    mean = sum(returns) / len(returns)
    sd = math.sqrt(sum((r - mean) ** 2 for r in returns) / (len(returns) - 1))
    assert ms.volatility(prices, "crypto") == pytest.approx(sd * math.sqrt(365))
    assert ms.volatility(prices, "equity") == pytest.approx(sd * math.sqrt(252))
    assert ms.volatility(prices[:10], "crypto") is None


def test_max_drawdown_and_pearson() -> None:
    assert ms.max_drawdown([100, 120, 60, 90, 130]) == pytest.approx(-0.5)
    assert ms.max_drawdown([1, 2, 3]) == 0
    assert ms.max_drawdown([]) is None
    xs = [float(i % 3) for i in range(12)]
    assert ms.pearson(xs, [2 * x + 1 for x in xs]) == pytest.approx(1.0)
    assert ms.pearson(xs, [-x for x in xs]) == pytest.approx(-1.0)
    assert ms.pearson(xs[:9], xs[:9]) is None
    assert ms.pearson([1.0] * 12, xs) is None


def test_compare_uses_shared_dates_for_correlation_and_rebasing() -> None:
    start = date(2026, 1, 5)  # a Monday
    days = [start + timedelta(days=i) for i in range(21)]
    crypto = [(d, 100 + i + (i % 3)) for i, d in enumerate(days)]
    weekdays = [d for d in days if d.weekday() < 5]
    equity = [(d, 50 + 2 * i) for i, d in enumerate(weekdays)]
    assets = [ASSETS["BTC"], ASSETS["AAPL"]]
    perf, shared, correlations, rebased = ms.compare_series(assets, {BTC: crypto, AAPL: equity})
    assert [p.observations for p in perf] == [21, 15]
    assert perf[0].total_return == pytest.approx(crypto[-1][1] / crypto[0][1] - 1)
    assert perf[1].volatility == pytest.approx(ms.volatility([p for _, p in equity], "equity"))
    assert shared == 15
    [corr] = correlations
    assert (corr.symbol_a, corr.symbol_b, corr.observations) == ("BTC", "AAPL", 14)
    assert corr.correlation is not None
    assert [p.date for p in rebased] == weekdays
    assert rebased[0].values == {"BTC": 100.0, "AAPL": 100.0}
    assert rebased[-1].values["AAPL"] == pytest.approx(equity[-1][1] / equity[0][1] * 100)


def test_compare_with_a_symbol_without_prices() -> None:
    perf, shared, correlations, rebased = ms.compare_series(
        [ASSETS["BTC"], ASSETS["EMPTY"]], {BTC: [(date(2026, 1, 1), 1.0)], EMPTY: []}
    )
    assert perf[1].observations == 0 and perf[1].total_return is None
    assert (shared, rebased) == (0, [])
    assert correlations[0].correlation is None


# --- service --------------------------------------------------------------------


async def test_assets_list_and_detail() -> None:
    service, _ = _service()
    listed = await service.list_assets()
    assert [a.symbol for a in listed.assets] == ["BTC", "AAPL", "EMPTY"]
    everything = await service.list_assets("equity", include_inactive=True)
    assert "OLD" in [a.symbol for a in everything.assets]
    # Detail returns an inactive asset too.
    assert (await service.get_asset("old")).is_active is False
    with pytest.raises(ms.UnknownSymbolError, match="unknown symbol: NOPE"):
        await service.get_asset("nope")
    with pytest.raises(ms.InvalidInputError):
        await service.list_assets("stock")


async def test_price_history_default_window_and_conversions() -> None:
    last = date(2026, 1, 31)
    service, prices = _service([_price(BTC, last - timedelta(days=i), 100 + i) for i in range(120)])
    history = await service.price_history("btc")
    assert (history.symbol, history.start_date, history.end_date) == (
        "BTC",
        date(2025, 11, 3),
        last,
    )
    assert prices.history_calls == [([BTC], date(2025, 11, 3), last)]
    assert len(history.prices) == 90
    point = history.prices[0]
    assert (point.date, point.close, point.high, point.open, point.volume) == (
        date(2025, 11, 3),
        189.0,
        1.5,
        None,
        10.0,
    )
    assert isinstance(point.adjusted_close, float)


async def test_price_history_needs_an_active_asset() -> None:
    service, _ = _service()
    for symbol in ("OLD", "NOPE"):
        with pytest.raises(ms.UnknownSymbolError):
            await service.price_history(symbol)
    # Active without prices: an empty series, not an error.
    empty = await service.price_history("EMPTY")
    assert empty.prices == []


async def test_summary_rules() -> None:
    service, prices = _service()
    result = await service.market_summary()
    assert result.as_of == date(2026, 1, 13)
    [row] = result.assets
    assert (row.return_1d, row.last_close, row.days_since_last_price) == (0.1, 11.5, 3)
    await service.market_summary(["btc", "BTC"], "crypto")
    assert prices.summary_calls[-1] == (["BTC"], "crypto")
    with pytest.raises(ms.UnknownSymbolError, match="OLD"):
        await service.market_summary(["BTC", "OLD"])
    with pytest.raises(ms.InvalidInputError, match="at most 50"):
        await service.market_summary([f"S{n}" for n in range(51)])
    with pytest.raises(ms.InvalidInputError, match="must not be empty"):
        await service.market_summary([])


async def test_compare_rules() -> None:
    day = date(2026, 1, 10)
    service, _ = _service([_price(BTC, day, 1), _price(AAPL, day - timedelta(days=3), 2)])
    result = await service.compare(["btc", "aapl"])
    # The window ends at the latest price of any compared symbol.
    assert (result.start_date, result.end_date) == (day - timedelta(days=89), day)
    assert [a.symbol for a in result.assets] == ["BTC", "AAPL"]
    for bad in (["BTC"], ["BTC", "btc"], [f"S{n}" for n in range(11)]):
        with pytest.raises(ms.InvalidInputError, match="2 to 10 distinct symbols"):
            await service.compare(bad)
    with pytest.raises(ms.UnknownSymbolError, match="OLD"):
        await service.compare(["BTC", "OLD"])


# --- the read-only boundary (D8, D-i) -------------------------------------------


def test_repositories_refuse_any_engine_but_mcp_reader() -> None:
    for user in ("app_writer", "migrator", "dbt_transformer"):
        engine = _engine(user)
        for repository in (AssetRepository, PriceRepository):
            with pytest.raises(NotReaderEngineError):
                repository(engine)
    reader = _engine("mcp_reader")
    AssetRepository(reader)
    PriceRepository(reader)


def test_market_service_dependency_uses_the_mcp_reader_engine() -> None:
    databases = SimpleNamespace(mcp_reader=_engine("mcp_reader"), app_writer=_engine("app_writer"))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(databases=databases)))
    service = get_market_service(request)
    assert service._assets._engine is databases.mcp_reader
    assert service._prices._engine is databases.mcp_reader


# Other roles' engines, pools and passwords, and building an engine at all:
# domain modules get the mcp_reader engine only through their caller.
FORBIDDEN_NAMES = {
    "app_writer",
    "appwriter",
    "get_app_writer",
    "migrator",
    "ingest_writer",
    "dbt_transformer",
    "create_async_engine",
    "create_engine",
    "databases",
}


def test_no_domain_module_names_another_engine() -> None:
    offenders = []
    for path in sorted((SRC / "domains").rglob("*.py")):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            name = (
                node.id
                if isinstance(node, ast.Name)
                else node.attr
                if isinstance(node, ast.Attribute)
                else node.name
                if isinstance(node, ast.alias)
                else None
            )
            if name and name.lower() in FORBIDDEN_NAMES:
                offenders.append(f"{path.relative_to(SRC)}:{node.lineno}")
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and node.value.lower() in FORBIDDEN_NAMES
            ):
                offenders.append(f"{path.relative_to(SRC)}:{node.lineno}")
    assert offenders == []
