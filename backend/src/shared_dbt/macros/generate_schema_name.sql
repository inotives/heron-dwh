{#-
    Use a custom schema name exactly as configured (for example `+schema: mart`
    builds in `mart`, not `<target_schema>_mart`). Without a custom schema (none
    or blank), use the target schema from profiles.yml.

    dbt_transformer cannot create schemas, so the resolved schema must be
    `staging`, `intermediate` or `mart` (spec 5.1, 5.2). Any other value fails
    at parse time with a compiler error instead of at run time.
-#}
{% macro generate_schema_name(custom_schema_name, node) -%}
    {%- set allowed_schemas = ['staging', 'intermediate', 'mart'] -%}
    {%- if custom_schema_name is none or (custom_schema_name | trim) == '' -%}
        {%- set resolved_schema = target.schema | trim -%}
    {%- else -%}
        {%- set resolved_schema = custom_schema_name | trim -%}
    {%- endif -%}
    {%- if resolved_schema not in allowed_schemas -%}
        {%- set node_name = node.unique_id if node is not none else 'unknown node' -%}
        {{ exceptions.raise_compiler_error(
            "Schema '" ~ resolved_schema ~ "' for " ~ node_name
            ~ " is not allowed. Use one of: " ~ allowed_schemas | join(', ') ~ "."
        ) }}
    {%- endif -%}
    {{ resolved_schema }}
{%- endmacro %}
