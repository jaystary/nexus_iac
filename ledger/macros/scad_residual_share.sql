{# The share of the real cost up to which a SCAD residual is accepted (taken over unchanged). #}
{% macro scad_residual_share() %}cast(0.05 as decimal(3, 2)){% endmacro %}
