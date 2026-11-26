-- One row per model call across every provider (Issues #106, #108):
-- - Gateway calls (profile_arn null/empty) are keyed by verified Stream without requiring a Task, priced from the
--   effective-dated model_prices table (latest datum <= call timestamp, falling back to the earliest declared datum when
--   ts precedes all declared dates so mid-month initial dates and previous-month restatements stay valid).
-- - Matching joins on coalesce(response_model, model): fallback to requested model happens ONLY when response_model is
--   null/empty (a non-empty unpriced response_model is refused rather than underpriced).
-- - Exact byte-identical S3-replayed duplicates collapse to one row (counted once); conflicting duplicates (same
--   invocation_id with differing payload), reserved stream='unzugeordnet' rows, and unpriced billable/2xx gateway calls
--   carry is_refused = true (NEVER priced at zero) and flow to model_refused_bezug_tag so only affected epic(s) fail
--   closed (complete=false, refusedCalls>0 in mtd.json) without bricking unrelated Streams.
-- - 0-token non-2xx rejected/aborted calls stay here for audit (is_zero_token_rejected = true) without tripping refusal.
-- - Cross-midnight / month-boundary calls: month M reads all gateway rows of partition M+1 whose ts lies in M (no 5-min cap),
--   while month M+1 excludes rows with ts < month_start (is_prev_month_spill = true) without error.
-- - Live current-month runs pass var('today') so gateway rows on today (ts >= today 00:00Z) are cleanly excluded.
-- - Legacy cloud-billed Bedrock rows (non-empty profile_arn) reconcile against AmazonBedrock lines in model_zuordnung.
-- No agent, agent_uid, session_id, sandbox_uid, or person column exists here.
{% set prices_cfg = var('model_prices', {}) %}
{% set price_currency = prices_cfg.get('waehrung', prices_cfg.get('currency', '')) if prices_cfg is mapping else '' %}
{% set price_models = prices_cfg.get('modelle', prices_cfg.get('models', {})) if prices_cfg is mapping else {} %}
{% if prices_cfg is not mapping %}
  {{ exceptions.raise_compiler_error('model_prices must be a mapping') }}
{% endif %}
{% set price_rows = [] %}
{% if price_models %}
  {% if price_currency not in ['USD', 'EUR'] %}
    {{ exceptions.raise_compiler_error('model_prices currency must be USD or EUR') }}
  {% endif %}
  {% for m_name, m_raw in price_models | dictsort %}
    {% if m_name is not string or not modules.re.fullmatch('[A-Za-z0-9._:/-]{1,128}', m_name) %}
      {{ exceptions.raise_compiler_error('invalid model name in model_prices: ' ~ m_name) }}
    {% endif %}
    {% if m_raw is mapping %}
      {% set m_versions = [m_raw] %}
    {% elif m_raw is sequence and m_raw is not string and m_raw | length > 0 %}
      {% set m_versions = m_raw %}
    {% else %}
      {{ exceptions.raise_compiler_error('model_prices entry must be a mapping or non-empty list: ' ~ m_name) }}
    {% endif %}
    {% set seen_dates = [] %}
    {% for m_entry in m_versions %}
      {% if m_entry is not mapping %}
        {{ exceptions.raise_compiler_error('model_prices version must be a mapping: ' ~ m_name) }}
      {% endif %}
      {% for k in ['inputNano', 'cachedInputNano', 'outputNano'] %}
        {% set v = m_entry.get(k) %}
        {% if v is none or v is sameas true or v is sameas false or v is not number or v < 0 or v != (v | int) %}
          {{ exceptions.raise_compiler_error('model_prices.' ~ m_name ~ '.' ~ k ~ ' must be a non-negative integer') }}
        {% endif %}
      {% endfor %}
      {% set d = m_entry.get('datum', m_entry.get('date', '1970-01-01')) %}
      {% if d is not string or not modules.re.fullmatch('[0-9]{4}-[0-9]{2}-[0-9]{2}', d) %}
        {{ exceptions.raise_compiler_error('model_prices.' ~ m_name ~ '.datum must be YYYY-MM-DD') }}
      {% endif %}
      {% if d in seen_dates %}
        {{ exceptions.raise_compiler_error('model_prices.' ~ m_name ~ ' duplicates effective date: ' ~ d) }}
      {% endif %}
      {% do seen_dates.append(d) %}
      {% do price_rows.append((m_name, price_currency, d ~ ' 00:00:00', m_entry['inputNano'] | int, m_entry['cachedInputNano'] | int, m_entry['outputNano'] | int)) %}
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
{% set month_start_date = bm ~ '-01' %}
{% set next_month_start_date = next_month ~ '-01' %}
{% set today_var = var('today', '') %}
{% if today_var and (today_var is not string or not modules.re.fullmatch('[0-9]{4}-[0-9]{2}-[0-9]{2}', today_var)) %}
  {{ exceptions.raise_compiler_error('today var must be YYYY-MM-DD') }}
{% endif %}
{% set today_in_month = (today_var != '' and today_var >= month_start_date and today_var < next_month_start_date) %}
{% set cutoff_date = today_var if today_in_month else next_month_start_date %}
{% set month_start_lit = literal(month_start_date ~ ' 00:00:00') %}
{% set next_month_start_lit = literal(next_month_start_date ~ ' 00:00:00') %}
{% set cutoff_lit = literal(cutoff_date ~ ' 00:00:00') %}
{% set usage_rel = ref('model_usage') if target.name == 'test' else source('cur', 'model_usage') %}

with price_table as (
{% if price_rows | length == 0 %}
    select
        cast(null as varchar) as model_key,
        cast(null as varchar) as price_currency,
        cast(null as timestamp) as valid_from_ts,
        cast(null as bigint) as input_nano,
        cast(null as bigint) as cached_input_nano,
        cast(null as bigint) as output_nano
    where false
{% else %}
    select * from (values
    {% for r in price_rows %}
        (cast({{ literal(r[0]) }} as varchar), cast({{ literal(r[1]) }} as varchar),
         cast({{ literal(r[2]) }} as timestamp),
         cast({{ r[3] }} as bigint), cast({{ r[4] }} as bigint), cast({{ r[5] }} as bigint)){% if not loop.last %},{% endif %}
    {% endfor %}
    ) as pt (model_key, price_currency, valid_from_ts, input_nano, cached_input_nano, output_nano)
{% endif %}
), partitioned_rows as (
    -- Strict equality predicates per partition keep AWS Athena injected partition projection valid.
    select *
    from {{ usage_rel }}
    where billing_period = {{ literal(bm) }}
    {% if today_in_month %}
      and (nullif(profile_arn, '') is not null
           or {{ utc_timestamp('occurred_at') }} is null
           or {{ utc_timestamp('occurred_at') }} < cast({{ cutoff_lit }} as timestamp))
    {% endif %}
    {% if not today_in_month %}
    union all
    select *
    from {{ usage_rel }}
    where billing_period = {{ literal(next_month) }}
      and nullif(profile_arn, '') is null
      and {{ utc_timestamp('occurred_at') }} >= cast({{ month_start_lit }} as timestamp)
      and {{ utc_timestamp('occurred_at') }} < cast({{ next_month_start_lit }} as timestamp)
    {% endif %}
), normalized_calls as (
    select
        invocation_id,
        {{ utc_timestamp('occurred_at') }} as ts,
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
        nullif(response_model, '') as response_model_key,
        nullif(model, '') as request_model_key,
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
), gateway_dedup as (
    -- Collapse exact identical S3-replayed gateway rows; keep distinct conflicting payloads so
    -- conflict_count > 1 quarantines conflicting invocation_ids per-Stream without bricking unrelated epics.
    select distinct
        invocation_id, ts, profile_arn, is_gateway, factory, cell, stream, task, provider, backend,
        response_model_key, request_model_key, http_status, cached_input_tokens, input_tokens, output_tokens,
        raw_tokens, raw_currency, raw_priced_amount
    from normalized_calls
    where is_gateway
), raw_calls as (
    select
        *,
        count(*) over (partition by invocation_id) as conflict_count,
        row_number() over (
            partition by invocation_id
            order by
                ts, stream, task, provider, coalesce(backend, ''),
                coalesce(response_model_key, ''), coalesce(request_model_key, ''),
                coalesce(http_status, 0), input_tokens, cached_input_tokens, output_tokens,
                coalesce(raw_tokens, 0)
        ) as dup_ord
    from gateway_dedup
    union all
    select
        *,
        cast(1 as bigint) as conflict_count,
        row_number() over (
            partition by invocation_id
            order by ts, stream, task, coalesce(profile_arn, ''), coalesce(raw_tokens, 0)
        ) as dup_ord
    from normalized_calls
    where not is_gateway
), priced_calls as (
    -- Single pass over raw_calls: join price_table on coalesce(response_model_key, request_model_key) so fallback
    -- occurs ONLY when response_model is null/empty; rank effective dates to pick latest valid_from_ts <= ts,
    -- falling back to earliest declared valid_from_ts when ts precedes all declared dates.
    select
        rc.*,
        (rc.is_gateway and rc.conflict_count > 1) as is_conflicting_duplicate,
        (rc.is_gateway and rc.stream = 'unzugeordnet') as is_reserved_stream,
        (rc.is_gateway
            and rc.ts is not null
            and rc.ts < cast({{ month_start_lit }} as timestamp)) as is_prev_month_spill,
        (rc.is_gateway
            and rc.conflict_count = 1
            and coalesce(rc.stream, '') <> 'unzugeordnet'
            and rc.http_status is not null
            and (rc.http_status < 200 or rc.http_status >= 300)
            and rc.input_tokens = 0
            and rc.cached_input_tokens = 0
            and rc.output_tokens = 0
            and coalesce(rc.raw_tokens, 0) = 0) as is_zero_token_rejected,
        pt.model_key as matched_model_key,
        pt.price_currency,
        pt.input_nano,
        pt.cached_input_nano,
        pt.output_nano,
        row_number() over (
            partition by rc.is_gateway, rc.invocation_id, rc.dup_ord
            order by
                case when pt.valid_from_ts <= rc.ts then 0 else 1 end asc,
                case when pt.valid_from_ts <= rc.ts then pt.valid_from_ts end desc,
                pt.valid_from_ts asc
        ) as rn
    from raw_calls rc
    left join price_table pt
        on rc.is_gateway
        and rc.conflict_count = 1
        and coalesce(rc.stream, '') <> 'unzugeordnet'
        and rc.ts is not null
        and coalesce(rc.response_model_key, rc.request_model_key) is not null
        and pt.model_key = coalesce(rc.response_model_key, rc.request_model_key)
)
select
    c.invocation_id,
    c.ts,
    c.profile_arn,
    c.is_gateway,
    c.is_prev_month_spill,
    c.is_zero_token_rejected,
    c.is_conflicting_duplicate,
    (c.is_gateway and not c.is_prev_month_spill
        and (c.is_conflicting_duplicate
             or c.is_reserved_stream
             or (not c.is_zero_token_rejected and c.matched_model_key is null))) as is_refused,
    c.factory,
    c.cell,
    c.stream,
    c.task,
    c.provider,
    c.backend,
    coalesce(c.matched_model_key, c.response_model_key, c.request_model_key) as model_key,
    c.http_status,
    c.input_tokens,
    c.cached_input_tokens,
    c.output_tokens,
    coalesce(c.raw_tokens, c.input_tokens + c.cached_input_tokens + c.output_tokens) as tokens,
    case when c.is_gateway then (not c.is_conflicting_duplicate and not c.is_reserved_stream and c.matched_model_key is not null) else true end as is_priced,
    case when c.is_gateway then c.price_currency else c.raw_currency end as waehrung,
    case when c.is_gateway then
        case when not c.is_conflicting_duplicate and not c.is_reserved_stream and c.matched_model_key is not null then
            cast(
                cast(
                    cast(c.input_tokens as decimal(18, 0)) * cast(c.input_nano as decimal(18, 0))
                    + cast(c.cached_input_tokens as decimal(18, 0)) * cast(c.cached_input_nano as decimal(18, 0))
                    + cast(c.output_tokens as decimal(18, 0)) * cast(c.output_nano as decimal(18, 0))
                    as decimal(38, 12)
                ) / cast(1000000000 as decimal(10, 0))
                as decimal(38, 12)
            )
        else cast(null as decimal(38, 12)) end
    else c.raw_priced_amount end as priced_amount
from priced_calls c
where c.rn = 1
