select
    invocation_id,
    {{ utc_timestamp('occurred_at') }} as ts,
    profile_arn,
    factory, cell, stream, task, agent,
    currency as waehrung,
    cast(priced_amount as decimal(38, 12)) as priced_amount,
    cast(tokens as bigint) as tokens
from {% if target.name == 'test' %}{{ ref('model_usage') }}{% else %}{{ source('cur', 'model_usage') }}{% endif %}
where billing_period = {{ literal(var('billing_month')) }}
    and (provider is null or provider = 'bedrock')
