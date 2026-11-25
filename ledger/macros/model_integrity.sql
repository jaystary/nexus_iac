{% macro model_integrity_query() %}
with calls as (
    select * from {{ ref('model_aufrufe') }}
), available as (
    select cast(date_trunc('day', ts) as date) as tag, profile_arn, factory, cell, waehrung,
        sum(priced_amount) as weight
    from calls
    group by cast(date_trunc('day', ts) as date), profile_arn, factory, cell, waehrung
)
select invocation_id, 'invalid_model_record' as reason from calls
where invocation_id is null or invocation_id = '' or profile_arn is null or profile_arn = ''
    or ts is null or coalesce(stream, '') = '' or coalesce(task, '') = '' or coalesce(agent, '') = ''
    or cast(date_trunc('month', ts) as date) <> cast({{ literal(var('billing_month') ~ '-01') }} as date)
    or task = 'unzugeordnet' or stream = 'unzugeordnet'
    or factory <> {{ literal(var('factory')) }} or cell <> {{ literal(var('cell')) }}
    or factory is null or cell is null or waehrung is null or length(waehrung) <> 3
    or priced_amount is null or priced_amount < 0 or tokens is null or tokens < 0
union all
select invocation_id, 'duplicate_model_request' from calls
group by invocation_id, profile_arn having count(*) <> 1
union all
select billed.line_id, 'missing_model_weights' from {{ ref('cur_zeilen') }} billed
left join available on cast(date_trunc('day', billed.starts_at) as date) = available.tag
    and billed.resource_id = available.profile_arn and billed.factory = available.factory
    and billed.cell = available.cell and billed.waehrung = available.waehrung
where billed.parent_id is null and billed.product_code = 'AmazonBedrock'
    and coalesce(available.weight, 0) <= 0
union all
select invocation_id, 'unsupported_model_provider'
from {% if target.name == 'test' %}{{ ref('model_usage') }}{% else %}{{ source('cur', 'model_usage') }}{% endif %}
where billing_period = {{ literal(var('billing_month')) }}
    and provider is not null and provider <> 'bedrock'
{% endmacro %}
