"""Reads of ``mart.fct_daily_prices`` and ``mart.obt_agent_market_summary``.

Every query runs on the ``mcp_reader`` engine (IP-0005 D-i).
``days_since_last_price`` and ``as_of`` use the current UTC date at read time,
so they stay right between dbt builds (D-g).
"""

from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncEngine

from src.domains.reader import reader_engine

_PRICE_COLUMNS = (
    "asset_id, price_date, open, high, low, close, adj_close, adjusted_close, volume,"
    " source_name, source_count"
)
_SUMMARY_COLUMNS = (
    "asset_id, symbol, name, asset_class, base_currency, last_price_date, last_close,"
    " last_adjusted_close, last_source_name, return_1d, return_7d, return_30d, return_90d,"
    " return_ytd, volatility_30d, high_52w, low_52w, avg_volume_30d,"
    " (now() AT TIME ZONE 'UTC')::date - last_price_date AS days_since_last_price"
)


class PriceRepository:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = reader_engine(engine)

    async def latest_dates(self, asset_ids: list[UUID]) -> dict[UUID, date]:
        """The last price date of each asset that has prices."""
        async with self._engine.connect() as conn:
            rows = await conn.execute(
                text(
                    "SELECT asset_id, max(price_date) AS last_date FROM mart.fct_daily_prices"
                    " WHERE asset_id IN :asset_ids GROUP BY asset_id"
                ).bindparams(bindparam("asset_ids", expanding=True)),
                {"asset_ids": asset_ids},
            )
            return {row.asset_id: row.last_date for row in rows}

    async def history(self, asset_ids: list[UUID], start: date, end: date) -> list[dict[str, Any]]:
        """Price rows of the assets from ``start`` to ``end``, both included, by date."""
        async with self._engine.connect() as conn:
            rows = await conn.execute(
                text(
                    f"SELECT {_PRICE_COLUMNS} FROM mart.fct_daily_prices"  # noqa: S608
                    " WHERE asset_id IN :asset_ids"
                    " AND price_date BETWEEN :start AND :end"
                    " ORDER BY asset_id, price_date"
                ).bindparams(bindparam("asset_ids", expanding=True)),
                {"asset_ids": asset_ids, "start": start, "end": end},
            )
            return [dict(row._mapping) for row in rows]

    async def summaries(
        self, symbols: list[str] | None, asset_class: str | None
    ) -> tuple[date, list[dict[str, Any]]]:
        """The current UTC date and the summary rows, by symbol."""
        where = ["(CAST(:asset_class AS text) IS NULL OR asset_class = :asset_class)"]
        params: dict[str, Any] = {"asset_class": asset_class}
        statement_symbols = symbols is not None
        if statement_symbols:
            where.append("symbol IN :symbols")
            params["symbols"] = symbols
        statement = text(
            f"SELECT {_SUMMARY_COLUMNS} FROM mart.obt_agent_market_summary"  # noqa: S608
            f" WHERE {' AND '.join(where)} ORDER BY symbol"
        )
        if statement_symbols:
            statement = statement.bindparams(bindparam("symbols", expanding=True))
        async with self._engine.connect() as conn:
            as_of = await conn.scalar(text("SELECT (now() AT TIME ZONE 'UTC')::date"))
            rows = await conn.execute(statement, params)
            return as_of, [dict(row._mapping) for row in rows]
