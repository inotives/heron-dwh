-- Daily OHLCV per tracked asset for completed UTC days only (IP-0004).
-- The current UTC day is still trading (crypto) or may be partial, so it is
-- left out until the next build after midnight UTC.
{{ config(
    materialized='table',
    indexes=[{'columns': ['asset_id', 'price_date'], 'unique': True}, {'columns': ['price_date']}]
) }}

select
    asset_id,
    price_date,
    open,
    high,
    low,
    close,
    adj_close,
    volume,
    currency,
    'yahoo_finance'::text as source_name,
    yahoo_ticker as external_id,
    batch_id,
    ingested_at
from {{ ref('int__asset_daily_ohlcv') }}
where price_date < (now() at time zone 'UTC')::date
