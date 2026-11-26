-- One row per model call across every provider (Issues #106, #108):
-- - Gateway calls (profile_arn null/empty) are keyed by verified Stream without requiring a Task, priced from the declared
--   model_prices table (unpriced billable/2xx calls carry is_priced = false so model_integrity refuses them rather than
--   pricing at zero; 0-token non-2xx rejected/aborted calls are retained here for audit without bricking the month).
-- - Bounded UTC month-boundary flush skew (5 minutes): awss3 partitions by export wall-clock UTC month while
--   batch/model_usage buffers up to 15s, so a call in the final 5 minutes of month M flushed into month M+1 is excluded
--   from M+1 (is_prev_month_flush_tail = true) and picked up by M via a strict equality partition read on M+1.
-- - Legacy cloud-billed Bedrock rows (non-empty profile_arn) reconcile against AmazonBedrock lines in model_zuordnung.
-- No agent, agent_uid, session_id, sandbox_uid, or person column exists here.
{% set prices_cfg = var('model_prices', {}) %}
{% set price_currency = prices_cfg.get('waehrung', prices_cfg.get('currency', '')) if prices_cfg is mapping else '' %}
{% set price_models = prices_cfg.get('modelle', prices_cfg.get('models', {})) if prices_cfg is mapping else {} %}
{% if prices_cfg is not mapping %}
  {{ exceptions.raise_compiler_error('model_prices must be a mapping') }}
{% endif %}
{% if price_models %}
  {% if price_currency not in ['USD', 'EUR'] %}
    {{ exceptions.raise_compiler_error('model_prices currency must be USD or EUR') }}
  {% endif %}
  {% for m_name, m_entry in price_models.items() %}
    {% if m_name is not string or not modules.re.fullmatch('[A-Za-z0-9._:/-]{1,128}', m_name) %}
      {{ exceptions.raise_compiler_error('invalid model name in model_prices: ' ~ m_name) }}
    {% endif %}
    {% if m_entry is not mapping %}
      {{ exceptions.raise_compiler_error('model_prices entry must be a mapping: ' ~ m_name) }}
    {% endif %}
    {% for k in ['inputNano', 'cachedInputNano', 'outputNano'] %}
      {% set v = m_entry.get(k) %}
      {% if v is none or v is sameas true or v is sameas false or v is not number or v < 0 or v != (v | int) %}
        {{ exceptions.raise_compiler_error('model_prices.' ~ m_name ~ '.' ~ k ~ ' must be a non-negative integer') }}
      {% endif %}
    {% endfor %}
  {% endfor %}
{% endif %}
{% set bm = var('billing_month') %}
{% set bm_parts = bm.split('-') %}
{% set bm_year = bm_parts[0] | int %}
{% set bm_num = bm_parts[1] | int %}
{% set next_year = bm_year + (1 if bm_num == 12 else 0) %}
{% set next_num = 1 if bm_num == 12 else (bm_num + 1) %}
{% set next_month = '%04d-%02d' | format(next_year, next_num) %}
{% set month_start_lit = literal(bm ~ '-01 00:00:00') %}
{% set next_month_start_lit = literal(next_month ~ '-01 00:00:00') %}
{% set usage_rel = ref('model_usage') if target.name == 'test' else source('cur', 'model_usage') %}

with price_table as (
{% if price_models | length == 0 %}
    select
        cast(null as varchar) as model_key,
        cast(null as varchar) as price_currency,
        cast(null as bigint) as input_nano,
        cast(null as bigint) as cached_input_nano,
        cast(null as bigint) as output_nano
    where false
{% else %}
    select * from (values
    {% for m_name, m_entry in price_models | dictsort %}
        (cast({{ literal(m_name) }} as varchar), cast({{ literal(price_currency) }} as varchar),
         cast({{ m_entry['inputNano'] | int }} as bigint),
         cast({{ m_entry['cachedInputNano'] | int }} as bigint),
         cast({{ m_entry['outputNano'] | int }} as bigint)){% if not loop.last %},{% endif %}
    {% endfor %}
    ) as pt (model_key, price_currency, input_nano, cached_input_nano, output_nano)
{% endif %}
), partitioned_rows as (
    -- Strict equality predicates per partition keep AWS Athena injected partition projection valid.
    select *, false as from_next_partition
    from {{ usage_rel }}
    where billing_period = {{ literal(bm) }}
    union all
    select *, true as from_next_partition
    from {{ usage_rel }}
    where billing_period = {{ literal(next_month) }}
      and nullif(profile_arn, '') is null
      and {{ utc_timestamp('occurred_at') }} >= cast({{ next_month_start_lit }} as timestamp) - interval '5' minute
      and {{ utc_timestamp('occurred_at') }} < cast({{ next_month_start_lit }} as timestamp)
), raw_calls as (
    select
        invocation_id,
        {{ utc_timestamp('occurred_at') }} as ts,
        from_next_partition,
        nullif(profile_arn, '') as profile_arn,
        (nullif(profile_arn, '') is null) as is_gateway,
        factory,
        cell,
        stream,
        case when nullif(profile_arn, '') is null
            then coalesce(nullif(task, ''), 'unzugeordnet')
            else task end as task,
        coalesce(nullif(provider, ''), case when nullif(profile_arn, '') is null then 'hosted' else 'bedrock' end) as provider,
        nullif(backend, '') as backend,
        coalesce(nullif(response_model, ''), nullif(model, '')) as model_key,
        cast(http_status as bigint) as http_status,
        coalesce(cast(cached_input_tokens as bigint), cast(0 as bigint)) as cached_input_tokens,
        case
            when input_tokens is not null then cast(input_tokens as bigint)
            when input_inclusive_tokens is not null then greatest(
                cast(input_inclusive_tokens as bigint) - coalesce(cast(cached_input_tokens as bigint), cast(0 as bigint)),
                cast(0 as bigint)
            )
            else cast(0 as bigint)
        end as input_tokens,
        coalesce(cast(output_tokens as bigint), cast(0 as bigint)) as output_tokens,
        cast(tokens as bigint) as raw_tokens,
        currency as raw_currency,
        cast(priced_amount as decimal(38, 12)) as raw_priced_amount
    from partitioned_rows
)
select
    raw_calls.invocation_id,
    raw_calls.ts,
    raw_calls.profile_arn,
    raw_calls.is_gateway,
    (raw_calls.is_gateway
        and not raw_calls.from_next_partition
        and raw_calls.ts is not null
        and raw_calls.ts >= cast({{ month_start_lit }} as timestamp) - interval '5' minute
        and raw_calls.ts < cast({{ month_start_lit }} as timestamp)) as is_prev_month_flush_tail,
    (raw_calls.is_gateway
        and raw_calls.http_status is not null
        and (raw_calls.http_status < 200 or raw_calls.http_status >= 300)
        and raw_calls.input_tokens = 0
        and raw_calls.cached_input_tokens = 0
        and raw_calls.output_tokens = 0
        and coalesce(raw_calls.raw_tokens, 0) = 0) as is_zero_token_rejected,
    raw_calls.factory,
    raw_calls.cell,
    raw_calls.stream,
    raw_calls.task,
    raw_calls.provider,
    raw_calls.backend,
    raw_calls.model_key,
    raw_calls.http_status,
    raw_calls.input_tokens,
    raw_calls.cached_input_tokens,
    raw_calls.output_tokens,
    coalesce(raw_calls.raw_tokens, raw_calls.input_tokens + raw_calls.cached_input_tokens + raw_calls.output_tokens) as tokens,
    case when raw_calls.is_gateway then (pt.model_key is not null) else true end as is_priced,
    case when raw_calls.is_gateway then pt.price_currency else raw_calls.raw_currency end as waehrung,
    case when raw_calls.is_gateway then
        case when pt.model_key is not null then
            cast(
                (cast(raw_calls.input_tokens as decimal(38, 12)) * cast(pt.input_nano as decimal(38, 12))
                 + cast(raw_calls.cached_input_tokens as decimal(38, 12)) * cast(pt.cached_input_nano as decimal(38, 12))
                 + cast(raw_calls.output_tokens as decimal(38, 12)) * cast(pt.output_nano as decimal(38, 12)))
                / cast(1000000000 as decimal(38, 12))
                as decimal(38, 12)
            )
        else cast(null as decimal(38, 12)) end
    else raw_calls.raw_priced_amount end as priced_amount
from raw_calls
left join price_table pt on raw_calls.is_gateway and raw_calls.model_key = pt.model_key
