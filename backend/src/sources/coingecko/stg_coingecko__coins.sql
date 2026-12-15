-- One row per coin in the latest /coins/list snapshot (IP-0004 Models).
-- Older batches are kept in raw for replay but are not unpacked.
{{ config(materialized='view') }}

with latest as (
    select id, batch_id, ingested_at, payload
    from {{ source('raw', 'coingecko_coins') }}
    order by ingested_at desc, id desc
    limit 1
)

select
    entry ->> 'id' as coin_id,
    entry ->> 'symbol' as symbol,
    entry ->> 'name' as name,
    case
        when jsonb_typeof(entry -> 'platforms') = 'object' then entry -> 'platforms'
        else '{}'::jsonb
    end as platforms,
    latest.batch_id,
    latest.ingested_at
from latest
cross join lateral jsonb_array_elements(latest.payload) as entry
