"""The market domain service shared by REST and MCP (IP-0005 D-i, D-j).

It validates input, applies the limits, reads through the ``mcp_reader``
repositories and computes the comparison. Callers map the two errors:
``InvalidInputError`` to ``422`` or a tool error, ``UnknownSymbolError`` to
``404`` or a tool error.

Rules (D-j):
- Symbols are trimmed and upper-cased and must match the registry rule (D37).
  A symbol that breaks it is refused without being echoed.
- Asset detail returns any registered asset. Prices, summaries and compare
  need an active asset; an unknown or inactive symbol is unknown.
- A date range holds at most ``MAX_RANGE_DAYS`` days and defaults to the last
  ``DEFAULT_WINDOW_DAYS`` days up to the latest price.
- Every return and risk figure uses ``adjusted_close`` (D-n). Volatility is
  annualized with 365 days for crypto and 252 otherwise and needs at least
  ``MIN_RETURNS`` log returns.
"""

import math
import re
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import combinations, pairwise
from typing import Any, Final, get_args
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncEngine

from src.domains.assets.repository import AssetRepository
from src.domains.market_prices.repository import PriceRepository
from src.domains.models import (
    AssetClass,
    AssetList,
    AssetPerformance,
    Comparison,
    Correlation,
    MarketAsset,
    MarketSummary,
    MarketSummaryList,
    PriceHistory,
    PricePoint,
    RebasedPoint,
)

SYMBOL_PATTERN: Final = re.compile(r"[A-Z0-9][A-Z0-9.\-]{0,31}")  # D37
ASSET_CLASSES: Final = frozenset(get_args(AssetClass))
MAX_RANGE_DAYS: Final = 1830
DEFAULT_WINDOW_DAYS: Final = 90
MAX_SUMMARY_SYMBOLS: Final = 50
MIN_COMPARE_SYMBOLS: Final = 2
MAX_COMPARE_SYMBOLS: Final = 10
MIN_RETURNS: Final = 10
# A raw symbol list longer than this is refused before any symbol is parsed.
MAX_RAW_SYMBOLS: Final = 200


class InvalidInputError(ValueError):
    """Input that breaks a rule; the message is fixed text, never the input."""


class UnknownSymbolError(LookupError):
    """No active (or, for asset detail, no registered) asset has this symbol."""

    def __init__(self, symbol: str) -> None:
        super().__init__(f"unknown symbol: {symbol}")
        self.symbol = symbol


def normalize_symbol(raw: str) -> str:
    symbol = raw.strip().upper() if isinstance(raw, str) else ""
    if not SYMBOL_PATTERN.fullmatch(symbol):
        raise InvalidInputError("invalid symbol")
    return symbol


def normalize_symbols(raw: Iterable[str]) -> list[str]:
    """Normalized symbols in input order, duplicates removed.

    A bare string is refused: it is iterable, but it is one symbol, not a list.
    """
    if isinstance(raw, str):
        raise InvalidInputError("symbols must be a list")
    items = list(raw)
    if len(items) > MAX_RAW_SYMBOLS:
        raise InvalidInputError(f"at most {MAX_RAW_SYMBOLS} symbols")
    return list(dict.fromkeys(normalize_symbol(item) for item in items))


def check_asset_class(asset_class: str | None) -> str | None:
    if asset_class is not None and asset_class not in ASSET_CLASSES:
        raise InvalidInputError("invalid asset_class")
    return asset_class


def resolve_window(start: date | None, end: date | None, latest: date | None) -> tuple[date, date]:
    """The requested range, or the last DEFAULT_WINDOW_DAYS days up to ``latest``.

    Dates near ``date.min`` or ``date.max`` make the default arithmetic leave
    the calendar; that is invalid input, not a server error.
    """
    try:
        return _resolve_window(start, end, latest)
    except OverflowError:
        raise InvalidInputError("invalid date range") from None


def _resolve_window(start: date | None, end: date | None, latest: date | None) -> tuple[date, date]:
    if end is None:
        if start is not None:
            end = min(start + timedelta(days=MAX_RANGE_DAYS - 1), latest or start)
            end = max(end, start)
        else:
            end = latest or datetime.now(UTC).date()
    if start is None:
        start = end - timedelta(days=DEFAULT_WINDOW_DAYS - 1)
    if start > end:
        raise InvalidInputError("start_date must not be after end_date")
    if (end - start).days + 1 > MAX_RANGE_DAYS:
        raise InvalidInputError(f"the date range must be at most {MAX_RANGE_DAYS} days")
    return start, end


def annualization(asset_class: str) -> float:
    return math.sqrt(365 if asset_class == "crypto" else 252)


def _number(value: Decimal | float | int | None) -> float | None:
    return None if value is None else float(value)


def log_returns(prices: Sequence[float]) -> list[float]:
    return [
        math.log(current / previous)
        for previous, current in pairwise(prices)
        if previous > 0 and current > 0
    ]


def volatility(prices: Sequence[float], asset_class: str) -> float | None:
    returns = log_returns(prices)
    if len(returns) < MIN_RETURNS:
        return None
    mean = sum(returns) / len(returns)
    variance = sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)
    return math.sqrt(variance) * annualization(asset_class)


def max_drawdown(prices: Sequence[float]) -> float | None:
    if not prices:
        return None
    peak = prices[0]
    worst = 0.0
    for price in prices:
        peak = max(peak, price)
        if peak > 0:
            worst = min(worst, price / peak - 1)
    return worst


def pearson(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    if len(xs) < MIN_RETURNS:
        return None
    mean_x, mean_y = sum(xs) / len(xs), sum(ys) / len(ys)
    cov = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=True))
    var_x = sum((x - mean_x) ** 2 for x in xs)
    var_y = sum((y - mean_y) ** 2 for y in ys)
    if var_x == 0 or var_y == 0:
        return None
    return cov / math.sqrt(var_x * var_y)


def compare_series(
    assets: Sequence[dict[str, Any]], series: dict[UUID, list[tuple[date, float]]]
) -> tuple[list[AssetPerformance], int, list[Correlation], list[RebasedPoint]]:
    """Per-symbol performance, correlations and the rebased series (D-j)."""
    performances = []
    for asset in assets:
        rows = series.get(asset["asset_id"], [])
        prices = [price for _, price in rows]
        performances.append(
            AssetPerformance(
                symbol=asset["symbol"],
                asset_class=asset["asset_class"],
                observations=len(rows),
                first_date=rows[0][0] if rows else None,
                last_date=rows[-1][0] if rows else None,
                first_close=prices[0] if prices else None,
                last_close=prices[-1] if prices else None,
                total_return=(
                    prices[-1] / prices[0] - 1 if len(prices) > 1 and prices[0] > 0 else None
                ),
                volatility=volatility(prices, asset["asset_class"]),
                max_drawdown=max_drawdown(prices),
            )
        )
    by_date = {asset["asset_id"]: dict(series.get(asset["asset_id"], [])) for asset in assets}
    shared = sorted(set.intersection(*(set(days) for days in by_date.values())))
    shared_prices = {
        asset["symbol"]: [by_date[asset["asset_id"]][day] for day in shared] for asset in assets
    }
    # Returns between consecutive shared dates, kept only where every symbol
    # has a positive price on both dates, so the series stay aligned.
    aligned: dict[str, list[float]] = {symbol: [] for symbol in shared_prices}
    for i in range(1, len(shared)):
        pairs = {s: (p[i - 1], p[i]) for s, p in shared_prices.items()}
        if all(prev > 0 and cur > 0 for prev, cur in pairs.values()):
            for symbol, (prev, cur) in pairs.items():
                aligned[symbol].append(math.log(cur / prev))
    correlations = [
        Correlation(
            symbol_a=a,
            symbol_b=b,
            observations=len(aligned[a]),
            correlation=pearson(aligned[a], aligned[b]),
        )
        for a, b in combinations(aligned, 2)
    ]
    rebased = []
    if shared and all(p[0] > 0 for p in shared_prices.values()):
        rebased = [
            RebasedPoint(
                date=day,
                values={s: p[i] / p[0] * 100 for s, p in shared_prices.items()},
            )
            for i, day in enumerate(shared)
        ]
    return performances, len(shared), correlations, rebased


class MarketService:
    """Market reads for REST and MCP, on the ``mcp_reader`` engine only."""

    def __init__(self, assets: AssetRepository, prices: PriceRepository) -> None:
        self._assets = assets
        self._prices = prices

    @classmethod
    def for_engine(cls, reader: AsyncEngine) -> MarketService:
        return cls(AssetRepository(reader), PriceRepository(reader))

    async def list_assets(
        self, asset_class: str | None = None, include_inactive: bool = False
    ) -> AssetList:
        rows = await self._assets.list(check_asset_class(asset_class), include_inactive)
        return AssetList(assets=[MarketAsset(**row) for row in rows])

    async def get_asset(self, symbol: str) -> MarketAsset:
        symbol = normalize_symbol(symbol)
        found = await self._assets.by_symbols([symbol])
        if symbol not in found:
            raise UnknownSymbolError(symbol)
        return MarketAsset(**found[symbol])

    async def _active(self, symbols: list[str]) -> list[dict[str, Any]]:
        found = await self._assets.by_symbols(symbols)
        for symbol in symbols:
            if symbol not in found or not found[symbol]["is_active"]:
                raise UnknownSymbolError(symbol)
        return [found[symbol] for symbol in symbols]

    async def price_history(
        self, symbol: str, start_date: date | None = None, end_date: date | None = None
    ) -> PriceHistory:
        [asset] = await self._active([normalize_symbol(symbol)])
        latest = (await self._prices.latest_dates([asset["asset_id"]])).get(asset["asset_id"])
        start, end = resolve_window(start_date, end_date, latest)
        rows = await self._prices.history([asset["asset_id"]], start, end)
        return PriceHistory(
            symbol=asset["symbol"],
            asset_id=asset["asset_id"],
            base_currency=asset["base_currency"],
            start_date=start,
            end_date=end,
            prices=[
                PricePoint(
                    date=row["price_date"],
                    open=_number(row["open"]),
                    high=_number(row["high"]),
                    low=_number(row["low"]),
                    close=float(row["close"]),
                    adj_close=_number(row["adj_close"]),
                    adjusted_close=float(row["adjusted_close"]),
                    volume=_number(row["volume"]),
                    source_name=row["source_name"],
                    source_count=row["source_count"],
                )
                for row in rows
            ],
        )

    async def market_summary(
        self, symbols: Sequence[str] | None = None, asset_class: str | None = None
    ) -> MarketSummaryList:
        asset_class = check_asset_class(asset_class)
        wanted = None
        if symbols is not None:
            wanted = normalize_symbols(symbols)
            if not wanted:
                raise InvalidInputError("symbols must not be empty")
            if len(wanted) > MAX_SUMMARY_SYMBOLS:
                raise InvalidInputError(f"at most {MAX_SUMMARY_SYMBOLS} symbols")
            await self._active(wanted)
        as_of, rows = await self._prices.summaries(wanted, asset_class)
        summaries = []
        for row in rows:
            values = {
                key: _number(value) if isinstance(value, Decimal) else value
                for key, value in row.items()
            }
            summaries.append(MarketSummary(**values))
        return MarketSummaryList(as_of=as_of, assets=summaries)

    async def compare(
        self,
        symbols: Sequence[str],
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> Comparison:
        wanted = normalize_symbols(symbols)
        if not MIN_COMPARE_SYMBOLS <= len(wanted) <= MAX_COMPARE_SYMBOLS:
            raise InvalidInputError(
                f"compare needs {MIN_COMPARE_SYMBOLS} to {MAX_COMPARE_SYMBOLS} distinct symbols"
            )
        assets = await self._active(wanted)
        ids = [asset["asset_id"] for asset in assets]
        latest = await self._prices.latest_dates(ids)
        start, end = resolve_window(start_date, end_date, max(latest.values(), default=None))
        series: dict[UUID, list[tuple[date, float]]] = {asset_id: [] for asset_id in ids}
        for row in await self._prices.history(ids, start, end):
            series[row["asset_id"]].append((row["price_date"], float(row["adjusted_close"])))
        performances, shared, correlations, rebased = compare_series(assets, series)
        return Comparison(
            start_date=start,
            end_date=end,
            assets=performances,
            shared_dates=shared,
            correlations=correlations,
            rebased=rebased,
        )
