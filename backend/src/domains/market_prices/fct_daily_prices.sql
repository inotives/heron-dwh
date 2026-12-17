-- One price per tracked asset and completed UTC day, from the highest-priority
-- source that has the day (IP-0005 D-b). The current UTC day is left out until
-- the next build after midnight UTC, as in fct_daily_ohlcv.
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
    adjusted_close,
    volume,
    currency,
    source_name,
    external_id,
    source_priority,
    source_count
from {{ ref('int__unified_asset_prices') }}
where price_date < (now() at time zone 'UTC')::date
