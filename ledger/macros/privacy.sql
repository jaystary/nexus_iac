{% macro privacy_query() %}
select table_name, column_name
from information_schema.columns
where table_schema = {{ literal(ref('kosten_ereignis').schema) }}
    and table_name in ('cur_zeilen', 'model_aufrufe', 'model_zuordnung', 'kosten_ereignis',
        'kosten_task_tag', 'kosten_stream_tag', 'abgleich_tag', 'stream_bezug', 'kosten_bezug_tag')
    and (lower(column_name) like '%subject%' or lower(column_name) like '%owner%'
        or lower(column_name) like '%person%' or lower(column_name) like '%principal%'
        or lower(column_name) like '%email%' or lower(column_name) like '%user%')
{% endmacro %}

{% macro person_columns_query() %}
{# Skip quoted identifiers and literals when looking for a field boundary. #}
{% set person_field = "^(?:[^\"']|\"(?:\"\"|[^\"])*\"|'(?:''|[^'])*')*[,(]\\s*(?:person|\"person\")\\s+" %}
select table_name, column_name
from information_schema.columns
where lower(table_catalog) = lower({{ literal(target.database) }})
    and lower(table_schema) = lower({{ literal(target.schema) }})
    and (
        lower(column_name) like '%subject%'
        or lower(column_name) like '%owner%'
        or lower(column_name) like '%person%'
        or lower(column_name) like '%principal%'
        or lower(column_name) like '%email%'
        or lower(column_name) like '%user%'
        {% if target.type == 'duckdb' %}
        or regexp_matches(lower(data_type), {{ literal(person_field) }})
        {% else %}
        or regexp_like(lower(data_type), {{ literal(person_field) }})
        {% endif %}
        or (
            -- An unstructured Bezug can hide a person from the catalog.
            lower(column_name) like '%bezug%'
            and lower(data_type) not like '{{ "struct" if target.type == "duckdb" else "row" }}(%)'
        )
    )
{% endmacro %}
