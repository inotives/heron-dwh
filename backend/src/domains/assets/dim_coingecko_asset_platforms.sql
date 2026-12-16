-- The latest CoinGecko asset platform catalogue (IP-0004).
{{ config(
    materialized='table',
    indexes=[{'columns': ['platform_id'], 'unique': True}]
) }}

select
    platform_id,
    name,
    shortname,
    chain_identifier,
    native_coin_id,
    batch_id as snapshot_batch_id,
    ingested_at as snapshot_at
from {{ ref('stg_coingecko__asset_platforms') }}
