"""Response models of the market domain, shared by REST and MCP (IP-0005 D-k).

The same models are the REST response bodies and the MCP tool output schemas.
Prices, returns and volumes are JSON numbers; returns are fractions (0.05 is
+5%) and volatility is annualized. Nothing here carries a batch id, a
connection detail or any column of another schema than ``mart``.
"""

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

AssetClass = Literal["crypto", "equity", "etf", "commodity"]
SourceName = Literal["coingecko", "yahoo_finance"]


class MarketAsset(BaseModel):
    asset_id: UUID
    symbol: str
    name: str
    asset_class: AssetClass
    base_currency: str
    is_active: bool
    yahoo_ticker: str | None = Field(description="Ticker of the active yahoo_finance mapping.")
    coingecko_id: str | None = Field(description="Coin id of the active coingecko mapping.")


class AssetList(BaseModel):
    assets: list[MarketAsset]


class PricePoint(BaseModel):
    date: date
    open: float | None
    high: float | None
    low: float | None
    close: float = Field(description="The source's raw close, not adjusted.")
    adj_close: float | None = Field(description="The source's adjusted close, if it has one.")
    adjusted_close: float = Field(
        description="adj_close, else close: the basis of every return and risk figure."
    )
    volume: float | None
    source_name: SourceName = Field(description="The source this day's price came from.")
    source_count: int = Field(description="How many sources had a price for this day.")


class PriceHistory(BaseModel):
    symbol: str
    asset_id: UUID
    base_currency: str
    start_date: date
    end_date: date
    prices: list[PricePoint]


class MarketSummary(BaseModel):
    asset_id: UUID
    symbol: str
    name: str
    asset_class: AssetClass
    base_currency: str
    last_price_date: date | None
    last_close: float | None = Field(description="Raw quoted close of the last price date.")
    last_adjusted_close: float | None
    last_source_name: SourceName | None
    days_since_last_price: int | None = Field(
        description="Current UTC date minus last_price_date, at the time of the request."
    )
    return_1d: float | None
    return_7d: float | None
    return_30d: float | None
    return_90d: float | None
    return_ytd: float | None
    volatility_30d: float | None = Field(description="Annualized; null with under 10 returns.")
    high_52w: float | None
    low_52w: float | None
    avg_volume_30d: float | None


class MarketSummaryList(BaseModel):
    as_of: date = Field(description="Current UTC date when the request was served.")
    assets: list[MarketSummary]


class AssetPerformance(BaseModel):
    symbol: str
    asset_class: AssetClass
    observations: int = Field(description="Price days of this symbol in the window.")
    first_date: date | None
    last_date: date | None
    first_close: float | None = Field(description="First adjusted close in the window.")
    last_close: float | None = Field(description="Last adjusted close in the window.")
    total_return: float | None
    volatility: float | None = Field(description="Annualized; null with under 10 returns.")
    max_drawdown: float | None = Field(description="Largest peak-to-trough fall, <= 0.")


class Correlation(BaseModel):
    symbol_a: str
    symbol_b: str
    observations: int = Field(description="Log returns between consecutive shared dates.")
    correlation: float | None = Field(description="Pearson; null with under 10 returns.")


class RebasedPoint(BaseModel):
    date: date
    values: dict[str, float] = Field(
        description="Adjusted close per symbol, first shared date = 100."
    )


class Comparison(BaseModel):
    start_date: date
    end_date: date
    assets: list[AssetPerformance]
    shared_dates: int = Field(description="Dates on which every symbol has a price.")
    correlations: list[Correlation]
    rebased: list[RebasedPoint] = Field(
        description="Empty when the symbols share no date or a first shared price is not positive."
    )
