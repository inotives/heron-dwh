-- The data sources heron-dwh ingests, from the seed (IP-0005 D-h).
{{ config(
    materialized='table',
    indexes=[{'columns': ['source_name'], 'unique': True}]
) }}

select
    source_name,
    display_name,
    source_type,
    is_best_effort
from {{ ref('sources') }}
