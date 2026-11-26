{% macro model_integrity_query() %}
with calls as (
    select * from {{ ref('model_aufrufe') }}
), available as (
    select cast(date_trunc('day', ts) as date) as tag, profile_arn, factory, cell, waehrung,
        sum(priced_amount) as weight
    from calls
    where not is_gateway
    group by cast(date_trunc('day', ts) as date), profile_arn, factory, cell, waehrung
)
-- Legacy cloud-billed Bedrock records (non-empty profile_arn)
select invocation_id, 'invalid_model_record' as reason from calls
where not is_gateway and (
    invocation_id is null or invocation_id = '' or profile_arn is null or profile_arn = ''
    or ts is null or coalesce(stream, '') = '' or coalesce(task, '') = ''
    or cast(date_trunc('month', ts) as date) <> cast({{ literal(var('billing_month') ~ '-01') }} as date)
    or task = 'unzugeordnet' or stream = 'unzugeordnet'
    or factory <> {{ literal(var('factory')) }} or cell <> {{ literal(var('cell')) }}
    or factory is null or cell is null or waehrung is null or length(waehrung) <> 3
    or priced_amount is null or priced_amount < 0 or tokens is null or tokens < 0
)
union all
-- Gateway model records (profile_arn null/empty, keyed by verified Stream; Task is optional).
-- Bounded 5-minute previous-month flush-skew tail rows are cleanly attributed by the previous month's build;
-- 0-token non-2xx rejected/aborted calls may lack a valid model_key without bricking the monthly ledger.
select invocation_id, 'invalid_model_record' as reason from calls
where is_gateway and (
    invocation_id is null or invocation_id = ''
    or ts is null or coalesce(stream, '') = '' or stream = 'unzugeordnet'
    or (not is_zero_token_rejected and coalesce(model_key, '') = '')
    or (not is_prev_month_flush_tail
        and cast(date_trunc('month', ts) as date) <> cast({{ literal(var('billing_month') ~ '-01') }} as date))
    or factory <> {{ literal(var('factory')) }} or cell <> {{ literal(var('cell')) }}
    or factory is null or cell is null
    or input_tokens < 0 or cached_input_tokens < 0 or output_tokens < 0 or tokens is null or tokens < 0
)
union all
-- Unpriced gateway model: strictly fail-closed on any billable/2xx/null-status call (never priced at zero),
-- while 0-token non-2xx rejected/aborted calls and bounded prev-month flush-tail rows do not DoS the month (Issue #108).
select invocation_id, 'unpriced_model' as reason from calls
where is_gateway and not is_prev_month_flush_tail and not is_zero_token_rejected
    and (not is_priced or waehrung is null or length(waehrung) <> 3 or priced_amount is null or priced_amount < 0)
union all
-- Duplicate invocation_id refused across all calls (Issue #106)
select invocation_id, 'duplicate_model_request' as reason from calls
group by invocation_id having count(*) <> 1
union all
select billed.line_id, 'missing_model_weights' as reason from {{ ref('cur_zeilen') }} billed
left join available on cast(date_trunc('day', billed.starts_at) as date) = available.tag
    and billed.resource_id = available.profile_arn and billed.factory = available.factory
    and billed.cell = available.cell and billed.waehrung = available.waehrung
where billed.parent_id is null and billed.product_code = 'AmazonBedrock'
    and coalesce(available.weight, 0) <= 0
{% endmacro %}
