{% macro validate_aws_target() %}
  {% if target.name == 'aws' %}
    {% set prefix = 's3://' ~ var('cost_bucket') ~ '/athena-results/' %}
    {% if not target.s3_staging_dir.startswith(prefix) %}
      {{ exceptions.raise_compiler_error('Athena results must use the manifest cost bucket under athena-results/') }}
    {% endif %}
  {% endif %}
{% endmacro %}
