-- One row per active tracked asset with its latest price, returns, 30-day
-- volatility, 52-week range and 30-day average volume (IP-0005 D-d, D-g).
-- Every return and risk figure uses adjusted_close (D-n). A return's base is
-- the latest price on or before the target date (last_price_date minus 1, 7,
-- 30 or 90 calendar days; for YTD, the last price of the previous year); no
-- base row gives null. Volatility is the sample standard deviation of log
-- returns between consecutive price rows inside the 30 days up to
-- last_price_date, annualized with 365 days for crypto and 252 otherwise;
-- null with fewer than 10 returns. days_since_last_price is not stored: the
-- API computes it at read time.
{{ config(
    materialized='table',
    indexes=[{'columns': ['asset_id'], 'unique': True}, {'columns': ['symbol'], 'unique': True}]
) }}

{% set return_days = [1, 7, 30, 90] %}

with assets as (
    select asset_id, symbol, name, asset_class, base_currency
    from {{ ref('dim_assets') }}
    where is_active
),

-- not materialized: each lateral below reads fct_daily_prices through its
-- (asset_id, price_date) index instead of scanning a materialized copy.
prices as not materialized (
    select asset_id, price_date, close, adjusted_close, volume, source_name
    from {{ ref('fct_daily_prices') }}
),

last_price as (
    select distinct on (asset_id)
        asset_id,
        price_date as last_price_date,
        close as last_close,
        adjusted_close as last_adjusted_close,
        source_name as last_source_name
    from prices
    order by asset_id, price_date desc
)

select
    assets.asset_id,
    assets.symbol,
    assets.name,
    assets.asset_class,
    assets.base_currency,
    last_price.last_price_date,
    last_price.last_close,
    last_price.last_adjusted_close,
    last_price.last_source_name,
    {% for days in return_days -%}
    {{ pct_change('last_price.last_adjusted_close', 'base_' ~ days ~ '.adjusted_close') }} as return_{{ days }}d,
    {% endfor -%}
    {{ pct_change('last_price.last_adjusted_close', 'base_ytd.adjusted_close') }} as return_ytd,
    volatility.volatility_30d,
    window_365.high_52w,
    window_365.low_52w,
    window_30.avg_volume_30d
from assets
left join last_price
    on last_price.asset_id = assets.asset_id
{% for days in return_days %}
left join lateral (
    select prices.adjusted_close
    from prices
    where prices.asset_id = last_price.asset_id
        and prices.price_date <= last_price.last_price_date - {{ days }}
    order by prices.price_date desc
    limit 1
) as base_{{ days }} on true
{% endfor %}
left join lateral (
    select prices.adjusted_close
    from prices
    where prices.asset_id = last_price.asset_id
        and prices.price_date < date_trunc('year', last_price.last_price_date)::date
    order by prices.price_date desc
    limit 1
) as base_ytd on true
left join lateral (
    select
        max(prices.adjusted_close) as high_52w,
        min(prices.adjusted_close) as low_52w
    from prices
    where prices.asset_id = last_price.asset_id
        and prices.price_date > last_price.last_price_date - 365
) as window_365 on true
left join lateral (
    select avg(prices.volume) as avg_volume_30d
    from prices
    where prices.asset_id = last_price.asset_id
        and prices.price_date > last_price.last_price_date - 30
) as window_30 on true
left join lateral (
    select
        case
            when count(log_return) >= 10
                then stddev_samp(log_return)
                    * sqrt(case when assets.asset_class = 'crypto' then 365 else 252 end)
        end as volatility_30d
    from (
        select
            case
                when prices.adjusted_close > 0 and lag(prices.adjusted_close) over day_order > 0
                    then ln(prices.adjusted_close / lag(prices.adjusted_close) over day_order)
            end as log_return
        from prices
        where prices.asset_id = last_price.asset_id
            and prices.price_date > last_price.last_price_date - 30
        window day_order as (order by prices.price_date)
    ) as returns
) as volatility on true
