{% macro literal(value) -%}
'{{ value | string | replace("'", "''") }}'
{%- endmacro %}
