{#-
    Fails for every combination of the given columns that appears more than
    once. Used for compound grains such as (asset_id, price_date). The project
    uses no dbt packages, so this replaces dbt_utils.unique_combination_of_columns.
-#}
{% test unique_combination_of_columns(model, combination_of_columns) %}
    {%- set columns = combination_of_columns | join(', ') %}
    select {{ columns }}, count(*) as duplicate_rows
    from {{ model }}
    group by {{ columns }}
    having count(*) > 1
{% endtest %}
