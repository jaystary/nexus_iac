{# Fail-closed validation of the optional exclusions of another cluster's mislabelled CUR lines (spec.kosten.curAusschluesse). #}
{% macro cur_exclusions_validated() -%}
  {% set raw = var('cur_exclusions', []) %}
  {% if raw is not iterable or raw is string or raw is mapping %}
    {{ exceptions.raise_compiler_error('cur_exclusions must be a list of exclusion objects') }}
  {% endif %}
  {% set current_cell = var('cell') %}
  {% set expected_keys = ['eks_cluster', 'ends_before', 'grund', 'starts_after', 'task'] %}
  {% set id_re = '^[a-z0-9-]+$' %}
  {% set ts_re = '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}([.][0-9]{1,6})?Z$' %}
  {% set zero = modules.datetime.timedelta(0) %}
  {% set max_window = modules.datetime.timedelta(hours=24) %}
  {% set validated = [] %}
  {% set seen = [] %}
  {% for entry in raw %}
    {% if entry is not mapping %}
      {{ exceptions.raise_compiler_error('cur_exclusions entry must be an object') }}
    {% endif %}
    {% if (entry.keys() | list | sort) != expected_keys %}
      {{ exceptions.raise_compiler_error('cur_exclusions entry must have exactly eks_cluster, task, starts_after, ends_before and grund') }}
    {% endif %}
    {% set eks_cluster = entry['eks_cluster'] %}
    {% set task = entry['task'] %}
    {% set starts_after = entry['starts_after'] %}
    {% set ends_before = entry['ends_before'] %}
    {% set grund = entry['grund'] %}
    {% if eks_cluster is not string or eks_cluster | length == 0 or eks_cluster | length > 63 or not modules.re.fullmatch(id_re, eks_cluster) %}
      {{ exceptions.raise_compiler_error('cur_exclusions eks_cluster must match ^[a-z0-9-]+$ (max 63 chars)') }}
    {% endif %}
    {% if eks_cluster == current_cell %}
      {{ exceptions.raise_compiler_error('cur_exclusions eks_cluster must never equal this installation') }}
    {% endif %}
    {% if task is not string or task | length == 0 or task | length > 63 or not modules.re.fullmatch(id_re, task) %}
      {{ exceptions.raise_compiler_error('cur_exclusions task must match ^[a-z0-9-]+$ (max 63 chars)') }}
    {% endif %}
    {% if grund is not string or grund | trim == '' or grund | length > 500 or modules.re.search('[\x00-\x1f\x7f]', grund) %}
      {{ exceptions.raise_compiler_error('cur_exclusions grund must be a non-empty single-line reason without control chars (max 500 chars)') }}
    {% endif %}
    {% if starts_after is not string or not modules.re.fullmatch(ts_re, starts_after) %}
      {{ exceptions.raise_compiler_error('cur_exclusions starts_after must be an ISO-8601 UTC timestamp ending in Z') }}
    {% endif %}
    {% if ends_before is not string or not modules.re.fullmatch(ts_re, ends_before) %}
      {{ exceptions.raise_compiler_error('cur_exclusions ends_before must be an ISO-8601 UTC timestamp ending in Z') }}
    {% endif %}
    {% set start_dt = modules.datetime.datetime.fromisoformat(starts_after[:-1] ~ '+00:00') %}
    {% set end_dt = modules.datetime.datetime.fromisoformat(ends_before[:-1] ~ '+00:00') %}
    {% set window = end_dt - start_dt %}
    {% if window <= zero or window > max_window %}
      {{ exceptions.raise_compiler_error('cur_exclusions window must satisfy 0 < ends_before - starts_after <= 24h') }}
    {% endif %}
    {% set fingerprint = eks_cluster ~ '|' ~ task ~ '|' ~ starts_after ~ '|' ~ ends_before ~ '|' ~ grund %}
    {% if fingerprint in seen %}
      {{ exceptions.raise_compiler_error('cur_exclusions contains a duplicate entry') }}
    {% endif %}
    {% do seen.append(fingerprint) %}
    {% set start_sql = start_dt.strftime('%Y-%m-%d %H:%M:%S.%f') if start_dt.microsecond else start_dt.strftime('%Y-%m-%d %H:%M:%S') %}
    {% set end_sql = end_dt.strftime('%Y-%m-%d %H:%M:%S.%f') if end_dt.microsecond else end_dt.strftime('%Y-%m-%d %H:%M:%S') %}
    {% do validated.append({'eks_cluster': eks_cluster, 'task': task, 'starts_after_sql': start_sql, 'ends_before_sql': end_sql}) %}
  {% endfor %}
  {{ return(validated) }}
{%- endmacro %}
