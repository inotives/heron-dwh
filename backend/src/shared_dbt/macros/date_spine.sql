{#-
  One row per calendar day from start_date to end_date, both included, as a
  select with one column, date_day. Both arguments are SQL date expressions.
  Postgres only (generate_series); the project uses no dbt packages (D39).
-#}
{% macro date_spine(start_date, end_date) -%}
    select day::date as date_day
    from generate_series(({{ start_date }})::date, ({{ end_date }})::date, interval '1 day') as day
{%- endmacro %}
