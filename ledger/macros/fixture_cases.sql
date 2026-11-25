{% macro fixture_cases(cases) %}
  {% if target.name != 'test' or target.type != 'duckdb' %}
    {{ exceptions.raise_compiler_error('fixture mutations require the local DuckDB test target') }}
  {% endif %}
  {% set errors = [] %}
  {% for case in cases %}
    {% do run_query('begin transaction') %}
    {% do run_query(case.sql) %}
    {% if case.check == 'cur' %}
      {% set failures = run_query(cur_integrity_query()) %}
    {% elif case.check == 'model' %}
      {% set failures = run_query(model_integrity_query()) %}
    {% elif case.check == 'privacy' %}
      {% set failures = run_query(privacy_query()) %}
    {% elif case.check == 'person_columns' %}
      {% set failures = run_query(person_columns_query()) %}
    {% elif case.check == 'policy' %}
      {% set query %}
        select reason from ({{ cur_integrity_query() }}) integrity
        union all select 'daily_reconciliation' from ({{ reconciliation_query() }}) reconciliation
        union all select reason from ({{ statement_query() }}) statement
      {% endset %}
      {% set failures = run_query(query) %}
    {% elif case.check == 'none' %}
      {% set failures = run_query('select 1 as reason where false') %}
    {% else %}
      {{ exceptions.raise_compiler_error('unknown fixture assertion') }}
    {% endif %}
    {% set reasons = failures.columns['reason'].values() | unique | sort | join(',') if 'reason' in failures.column_names else '' %}
    {% if case.accept | default(false) and failures | length != 0 %}
      {% do errors.append('valid fixture rejected: ' ~ case.name ~ ' (' ~ reasons ~ ')') %}
    {% elif not (case.accept | default(false)) and failures | length == 0 %}
      {% do errors.append('invalid fixture accepted: ' ~ case.name) %}
    {% elif case.reasons | default('') and reasons != case.reasons %}
      {% do errors.append('fixture refused for other reasons: ' ~ case.name ~ ' (' ~ reasons ~ ')') %}
    {% endif %}
    {% if case.verify | default('') %}
      {% set verification_failures = run_query(case.verify) %}
      {% if verification_failures | length != 0 %}
        {% do errors.append('fixture evidence mismatch: ' ~ case.name) %}
      {% endif %}
    {% endif %}
    {% do run_query('rollback') %}
  {% endfor %}
  {% if errors %}
    {{ exceptions.raise_compiler_error(errors | join('; ')) }}
  {% endif %}
{% endmacro %}
