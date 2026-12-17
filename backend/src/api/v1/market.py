"""Unified market data for ``data_analyst``+ (spec 4.3, IP-0005 D-c).

Every read goes through ``MarketService`` on the ``mcp_reader`` engine (D8):
``mart.*`` only, in read-only sessions. A login JWT or a PAT is accepted (D24
does not cover reads). The asset registry stays at ``/api/v1/assets`` for
``data_engineer``+ (D37); these paths are the analyst view of the warehouse.

Errors: a rule broken by the input gets ``422`` in the usual
``loc``/``msg``/``type`` shape with a fixed message; an unknown symbol, or an
inactive one where an active asset is needed, gets ``404 not found``.
"""

from collections.abc import Awaitable
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status

from src.api.v1.common import Market, not_found
from src.core.auth import Role, require_roles
from src.domains.market_service import InvalidInputError, UnknownSymbolError, normalize_symbol
from src.domains.models import (
    AssetClass,
    AssetList,
    MarketAsset,
    MarketSummaryList,
    PriceHistory,
)

require_data_analyst = require_roles(Role.SUPER_ADMIN, Role.DATA_ENGINEER, Role.DATA_ANALYST)

router = APIRouter(
    prefix="/api/v1/market",
    tags=["market"],
    dependencies=[Depends(require_data_analyst)],
)

SymbolPath = Annotated[str, Path(max_length=64, description="Asset symbol, case-insensitive.")]
StartDate = Annotated[date | None, Query(description="First day, included.")]
EndDate = Annotated[
    date | None, Query(description="Last day, included. Default: the latest price date.")
]
NOT_FOUND = {404: {"description": "Unknown symbol, or an inactive asset"}}


async def _call[T](where: str, result: Awaitable[T]) -> T:
    try:
        return await result
    except InvalidInputError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=[{"loc": [where], "msg": str(exc), "type": "value_error"}],
        ) from None
    except UnknownSymbolError:
        raise not_found() from None


def _path_symbol(symbol: str) -> str:
    """A path symbol that breaks the rule is a ``path`` error, not a ``query`` one."""
    try:
        return normalize_symbol(symbol)
    except InvalidInputError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=[{"loc": ["path"], "msg": str(exc), "type": "value_error"}],
        ) from None


@router.get("/assets")
async def list_assets(
    market: Market,
    asset_class: AssetClass | None = None,
    include_inactive: bool = False,
) -> AssetList:
    """Tracked assets from the warehouse, by symbol; active only by default."""
    return await _call("query", market.list_assets(asset_class, include_inactive))


@router.get("/assets/{symbol}", responses={404: {"description": "Unknown symbol"}})
async def get_asset(market: Market, symbol: SymbolPath) -> MarketAsset:
    """One tracked asset, active or not."""
    return await _call("path", market.get_asset(_path_symbol(symbol)))


@router.get("/prices/{symbol}", responses=NOT_FOUND)
async def get_prices(
    market: Market,
    symbol: SymbolPath,
    start_date: StartDate = None,
    end_date: EndDate = None,
) -> PriceHistory:
    """Daily prices of an active asset, one per completed UTC day.

    Each day comes from the highest-priority source that has it. The default
    window is the last 90 days up to the latest price; at most 1,830 days.
    """
    return await _call("query", market.price_history(_path_symbol(symbol), start_date, end_date))


@router.get("/summary", responses=NOT_FOUND)
async def get_summary(
    market: Market,
    symbols: Annotated[
        list[str] | None,
        Query(description="Repeat for several symbols (at most 50). Default: every active asset."),
    ] = None,
    asset_class: AssetClass | None = None,
) -> MarketSummaryList:
    """Latest price, returns, volatility and 52-week range per active asset."""
    return await _call("query", market.market_summary(symbols, asset_class))
