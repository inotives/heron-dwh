-- One row per platform in the latest /asset_platforms snapshot (IP-0004 Models).
{{ config(materialized='view') }}

with latest as (
    select id, batch_id, ingested_at, payload
    from {{ source('raw', 'coingecko_asset_platforms') }}
    order by ingested_at desc, id desc
    limit 1
)

select
    entry ->> 'id' as platform_id,
    entry ->> 'name' as name,
    nullif(entry ->> 'shortname', '') as shortname,
    case
        -- Only whole numbers in bigint range; anything else is null, never a cast error.
        when jsonb_typeof(entry -> 'chain_identifier') = 'number'
            and (entry ->> 'chain_identifier')::numeric
            between -9223372036854775808 and 9223372036854775807
            and (entry ->> 'chain_identifier')::numeric
            = trunc((entry ->> 'chain_identifier')::numeric)
            then (entry ->> 'chain_identifier')::numeric::bigint
    end as chain_identifier,
    nullif(entry ->> 'native_coin_id', '') as native_coin_id,
    latest.batch_id,
    latest.ingested_at
from latest
cross join lateral jsonb_array_elements(latest.payload) as entry
