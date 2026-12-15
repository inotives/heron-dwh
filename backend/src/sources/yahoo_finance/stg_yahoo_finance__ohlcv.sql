-- Daily OHLCV from every Yahoo Finance batch, one row per
-- (asset_id, external_id, price_date) from the latest batch that has it
-- (IP-0004 Models). No joins (D19).
--
-- Rows with a null close are dropped before ranking, so a later batch with a
-- null close never replaces an earlier real close for that day.
-- Ranking runs on the JSON text and casting only on the winners: a value that
-- an older batch held but a newer batch replaced can never break this view.
-- The connector's validate() admits only finite numbers or null and ISO dates.
{{ config(materialized='view') }}

with unpacked as (
    select
        src.id as raw_id,
        src.batch_id,
        src.ingested_at,
        src.asset_id,
        src.external_id,
        src.payload -> 'metadata' ->> 'currency' as currency,
        day.value as day,
        day.ordinality as day_position
    from {{ source('raw', 'yahoo_finance_ohlcv') }} as src
    cross join lateral jsonb_array_elements(
        case
            when jsonb_typeof(src.payload -> 'rows') = 'array' then src.payload -> 'rows'
            else '[]'::jsonb
        end
    ) with ordinality as day (value, ordinality)
),

ranked as (
    select
        *,
        row_number() over (
            partition by asset_id, external_id, day ->> 'date'
            -- Latest batch first; within one payload, the last row for a date.
            order by ingested_at desc, raw_id desc, day_position desc
        ) as batch_rank
    from unpacked
    where day ->> 'close' is not null
)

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
    ingested_at
from ranked
where batch_rank = 1
