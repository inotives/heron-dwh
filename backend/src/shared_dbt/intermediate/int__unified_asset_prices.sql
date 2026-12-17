-- One price row per asset and day, picked across sources by mapping priority
-- (IP-0005 D-b). The source rows of an asset and day are ranked by the
-- priority of the asset's active mapping for that source (lowest number
-- first), then by source_name as a fixed tie-break; the first row wins. A
-- source without an active mapping for the asset is ignored. A lower-priority
-- source therefore fills the days the preferred source is missing.
-- adjusted_close (D-n) is the split- and dividend-adjusted close when the
-- source has one, else the close; every return and risk figure uses it.
{{ config(materialized='table') }}

with mappings as (
    select asset_id, source_name, priority
    from {{ source('config', 'asset_source_mappings') }}
    where is_active
),

ranked as (
    select
        prices.*,
        mappings.priority as source_priority,
        count(*) over (partition by prices.asset_id, prices.price_date) as source_count,
        row_number() over (
            partition by prices.asset_id, prices.price_date
            order by mappings.priority, prices.source_name
        ) as source_rank
    from {{ ref('int__asset_daily_prices_by_source') }} as prices
    inner join mappings
        on mappings.asset_id = prices.asset_id
        and mappings.source_name = prices.source_name
)

select
    asset_id,
    price_date,
    open,
    high,
    low,
    close,
    adj_close,
    coalesce(adj_close, close) as adjusted_close,
    volume,
    currency,
    source_name,
    external_id,
    source_priority,
    source_count::int as source_count,
    batch_id,
    ingested_at
from ranked
where source_rank = 1
