-- Every tracked asset, active or not, with its active vendor ids (IP-0004).
{{ config(
    materialized='table',
    indexes=[{'columns': ['asset_id'], 'unique': True}, {'columns': ['symbol'], 'unique': True}]
) }}

select
    assets.id as asset_id,
    assets.symbol,
    assets.name,
    assets.asset_class,
    assets.base_currency,
    assets.is_active,
    yahoo.external_id as yahoo_ticker,
    coingecko.external_id as coingecko_id,
    assets.metadata ->> 'csv_id' as csv_id,
    assets.created_at,
    assets.updated_at
from {{ source('config', 'tracked_assets') }} as assets
left join {{ source('config', 'asset_source_mappings') }} as yahoo
    on yahoo.asset_id = assets.id
    and yahoo.source_name = 'yahoo_finance'
    and yahoo.is_active
left join {{ source('config', 'asset_source_mappings') }} as coingecko
    on coingecko.asset_id = assets.id
    and coingecko.source_name = 'coingecko'
    and coingecko.is_active
