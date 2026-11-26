{% macro reconciliation_query() %}
select * from {{ ref('abgleich_tag') }}
where betrag_cur is null or betrag_ledger is null or not accepted_under_policy
    or unexplained_difference is null or abs(unexplained_difference) > cast(0.00000001 as decimal(38, 12))
{% endmacro %}

{% macro statement_query() %}
{# A day's cloud statement lines (board items, unreferenced, overhead) sum to the bill's parent-level total;
   table-priced gateway model lines reconcile strictly to model_aufrufe; refused gateway calls reconcile strictly
   to model_refused_bezug_tag; and no hour of a Stream has two references. #}
with cloud_lines as (
    select tag, cell, waehrung, sum(betrag) as betrag_linien from {{ ref('kosten_bezug_tag') }}
    where im_cur
    group by tag, cell, waehrung
), gateway_lines as (
    select tag, cell, waehrung, sum(betrag) as betrag_linien, sum(tokens) as tokens_linien
    from {{ ref('kosten_bezug_tag') }}
    where not im_cur
    group by tag, cell, waehrung
), gateway_calls as (
    select cast(date_trunc('day', ts) as date) as tag, cell, waehrung,
        sum(priced_amount) as betrag_calls, sum(tokens) as tokens_calls
    from {{ ref('model_aufrufe') }}
    where is_gateway and is_priced and not is_refused and not is_zero_token_rejected and not is_prev_month_spill
    group by cast(date_trunc('day', ts) as date), cell, waehrung
), refused_lines as (
    select tag, cell, sum(refused_calls) as calls_linien, sum(tokens) as tokens_linien
    from {{ ref('model_refused_bezug_tag') }}
    group by tag, cell
), refused_calls as (
    select cast(date_trunc('day', ts) as date) as tag, cell, count(*) as calls_raw, sum(tokens) as tokens_raw
    from {{ ref('model_aufrufe') }}
    where is_gateway and is_refused
    group by cast(date_trunc('day', ts) as date), cell
)
select 'statement_differs_from_bill' as reason from {{ ref('abgleich_tag') }} bill
full outer join cloud_lines on bill.tag = cloud_lines.tag and bill.cell = cloud_lines.cell and bill.waehrung = cloud_lines.waehrung
where bill.betrag_cur is null or cloud_lines.betrag_linien is null
    or abs(cloud_lines.betrag_linien - bill.betrag_cur) > cast(0.00000001 as decimal(38, 12))
union all
select 'gateway_model_statement_mismatch' as reason from gateway_calls calls
full outer join gateway_lines lines on calls.tag = lines.tag and calls.cell = lines.cell and calls.waehrung = lines.waehrung
where calls.betrag_calls is null or lines.betrag_linien is null
    or abs(lines.betrag_linien - calls.betrag_calls) > cast(0.00000001 as decimal(38, 12))
    or coalesce(lines.tokens_linien, -1) <> coalesce(calls.tokens_calls, -2)
union all
select 'gateway_refused_statement_mismatch' as reason from refused_calls raw
full outer join refused_lines lines on raw.tag = lines.tag and raw.cell = lines.cell
where raw.calls_raw is null or lines.calls_linien is null
    or raw.calls_raw <> lines.calls_linien
    or coalesce(raw.tokens_raw, -1) <> coalesce(lines.tokens_linien, -2)
union all
select 'overlapping_stream_bezug' from {{ ref('stream_bezug') }} a
join {{ ref('stream_bezug') }} b on a.stream = b.stream
    and (a.valid_from < b.valid_from or (a.valid_from = b.valid_from and a.board_item < b.board_item))
    and (a.valid_to is null or a.valid_to > b.valid_from)
{% endmacro %}
