{% macro utc_timestamp(column) %}
{% set pattern = '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}([.][0-9]+)?(Z|[+-][0-9]{2}:[0-9]{2})$' %}
case when
{% if target.type == 'duckdb' %}
    regexp_matches({{ column }}, {{ literal(pattern) }})
    then cast(try_cast({{ column }} as timestamp with time zone) at time zone 'UTC' as timestamp)
{% else %}
    regexp_like({{ column }}, {{ literal(pattern) }})
    then cast(try(from_iso8601_timestamp({{ column }})) at time zone 'UTC' as timestamp)
{% endif %}
else cast(null as timestamp) end
{% endmacro %}
