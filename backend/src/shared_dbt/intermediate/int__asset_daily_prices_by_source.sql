-- Daily prices of tracked assets from every price source, one row per asset,
-- day and source (IP-0005 D-a). Each branch keeps only rows of active assets
-- fetched with the external id of the asset's current active mapping.
-- A new price source adds one branch here with the same columns; nothing
-- downstream changes. Today only Yahoo Finance has daily prices.
{{ config(materialized='view') }}

select
    asset_id,
    price_date,
    'yahoo_finance'::text as source_name,
    yahoo_ticker as external_id,
    open,
    high,
    low,
    close,
    adj_close,
    volume,
    currency,
    batch_id,
    ingested_at
from {{ ref('int__asset_daily_ohlcv') }}
