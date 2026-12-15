-- The latest CoinGecko coin catalogue (IP-0004).
{{ config(
    materialized='table',
    indexes=[{'columns': ['coin_id'], 'unique': True}, {'columns': ['symbol']}]
) }}

select
    coin_id,
    symbol,
    name,
    platforms,
    batch_id as snapshot_batch_id,
    ingested_at as snapshot_at
from {{ ref('stg_coingecko__coins') }}
