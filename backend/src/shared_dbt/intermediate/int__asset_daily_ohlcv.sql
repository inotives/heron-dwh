-- Yahoo daily OHLCV of tracked assets (IP-0004 Models).
-- Keeps a row only when the asset is active and its active yahoo_finance
-- mapping still points at the ticker the row was fetched with, so the old
-- rows of a remapped ticker drop out. config.asset_source_mappings holds at
-- most one mapping per (asset_id, source_name), so one row per asset and day.
{{ config(materialized='table') }}

select
    ohlcv.asset_id,
    assets.symbol,
    ohlcv.external_id as yahoo_ticker,
    ohlcv.price_date,
    ohlcv.open,
    ohlcv.high,
    ohlcv.low,
    ohlcv.close,
    ohlcv.adj_close,
    ohlcv.volume,
    ohlcv.currency,
    ohlcv.batch_id,
    ohlcv.ingested_at
from {{ ref('stg_yahoo_finance__ohlcv') }} as ohlcv
inner join {{ source('config', 'tracked_assets') }} as assets
    on assets.id = ohlcv.asset_id
    and assets.is_active
inner join {{ source('config', 'asset_source_mappings') }} as mappings
    on mappings.asset_id = ohlcv.asset_id
    and mappings.source_name = 'yahoo_finance'
    and mappings.is_active
    and mappings.external_id = ohlcv.external_id
