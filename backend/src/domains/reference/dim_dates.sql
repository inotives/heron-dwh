-- Calendar days from 2000-01-01 to the current UTC date at build time
-- (IP-0005 D-h). No dependency on any fact.
{{ config(
    materialized='table',
    indexes=[{'columns': ['date_day'], 'unique': True}]
) }}

with days as (
    {{ date_spine("date '2000-01-01'", "(now() at time zone 'UTC')::date") }}
)

select
    date_day,
    extract(year from date_day)::int as year,
    extract(quarter from date_day)::int as quarter,
    extract(month from date_day)::int as month,
    extract(day from date_day)::int as day_of_month,
    extract(isodow from date_day)::int as day_of_week,
    extract(week from date_day)::int as iso_week,
    extract(isodow from date_day) in (6, 7) as is_weekend,
    date_trunc('month', date_day)::date as month_start,
    date_trunc('year', date_day)::date as year_start
from days
