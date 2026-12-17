"""Reads of ``mart.dim_assets`` on the ``mcp_reader`` engine (IP-0005 D-i)."""

from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncEngine

from src.domains.reader import reader_engine

_COLUMNS = (
    "asset_id, symbol, name, asset_class, base_currency, is_active, yahoo_ticker, coingecko_id"
)


class AssetRepository:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = reader_engine(engine)

    async def list(self, asset_class: str | None, include_inactive: bool) -> list[dict[str, Any]]:
        async with self._engine.connect() as conn:
            rows = await conn.execute(
                text(
                    f"SELECT {_COLUMNS} FROM mart.dim_assets"  # noqa: S608 - fixed column list
                    " WHERE (CAST(:asset_class AS text) IS NULL OR asset_class = :asset_class)"
                    " AND (:include_inactive OR is_active)"
                    " ORDER BY symbol"
                ),
                {"asset_class": asset_class, "include_inactive": include_inactive},
            )
            return [dict(row._mapping) for row in rows]

    async def by_symbols(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        """Registered assets with these symbols, active or not, keyed by symbol."""
        async with self._engine.connect() as conn:
            rows = await conn.execute(
                text(
                    f"SELECT {_COLUMNS} FROM mart.dim_assets"  # noqa: S608 - fixed column list
                    " WHERE symbol IN :symbols"
                ).bindparams(bindparam("symbols", expanding=True)),
                {"symbols": symbols},
            )
            return {row.symbol: dict(row._mapping) for row in rows}
