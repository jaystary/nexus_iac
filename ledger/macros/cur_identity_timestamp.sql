{% macro cur_identity_timestamp(column) -%}
{% if target.type == 'duckdb' -%}
strftime({{ column }}, '%Y-%m-%dT%H:%M:%S.%fZ')
{% else -%}
date_format({{ column }}, '%Y-%m-%dT%H:%i:%s.%fZ')
{% endif -%}
{%- endmacro %}
