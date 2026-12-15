-- Daily OHLCV from every Yahoo Finance batch, one row per
-- (asset_id, external_id, price_date) from the latest batch that has it
-- (IP-0004 Models). Rows with a null close are dropped. No joins (D19).
{{ config(materialized='view') }}

with unpacked as (
    select
        src.id as raw_id,
        src.batch_id,
        src.ingested_at,
        src.asset_id,
        src.external_id,
        src.payload -> 'metadata' ->> 'currency' as currency,
        day
    from {{ source('raw', 'yahoo_finance_ohlcv') }} as src
    cross join lateral jsonb_array_elements(
        case
            when jsonb_typeof(src.payload -> 'rows') = 'array' then src.payload -> 'rows'
            else '[]'::jsonb
        end
    ) as day
),

typed as (
    select
        asset_id,
        external_id,
        (day ->> 'date')::date as price_date,
        (day ->> 'open')::numeric(24, 8) as open,
        (day ->> 'high')::numeric(24, 8) as high,
        (day ->> 'low')::numeric(24, 8) as low,
        (day ->> 'close')::numeric(24, 8) as close,
        (day ->> 'adj_close')::numeric(24, 8) as adj_close,
        (day ->> 'volume')::numeric as volume,
        currency,
        batch_id,
        ingested_at,
        row_number() over (
            partition by asset_id, external_id, (day ->> 'date')::date
            order by ingested_at desc, raw_id desc
        ) as batch_rank
    from unpacked
    where day ->> 'close' is not null
)

select
    asset_id,
    external_id,
    price_date,
    open,
    high,
    low,
    close,
    adj_close,
    volume,
    currency,
    batch_id,
    ingested_at
from typed
where batch_rank = 1
