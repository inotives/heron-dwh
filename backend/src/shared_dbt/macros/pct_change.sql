{#-
  Simple return from base to current as a fraction (0.05 is +5%).
  Null when either value is null or the base is zero.
-#}
{% macro pct_change(current, base) -%}
    case
        when ({{ base }}) is null or ({{ base }}) = 0 or ({{ current }}) is null then null
        else ({{ current }}) / ({{ base }}) - 1
    end
{%- endmacro %}
