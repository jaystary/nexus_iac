{% macro reconciliation_query() %}
select * from {{ ref('abgleich_tag') }}
where betrag_cur is null or betrag_ledger is null or not accepted_under_policy
    or unexplained_difference is null or abs(unexplained_difference) > cast(0.00000001 as decimal(38, 12))
{% endmacro %}

{% macro statement_query() %}
{# A day's statement lines (board items, unreferenced, overhead) sum to the bill's parent-level total, and no hour of a
   Stream has two references. #}
with lines as (
    select tag, cell, waehrung, sum(betrag) as betrag_linien from {{ ref('kosten_bezug_tag') }}
    group by tag, cell, waehrung
)
select 'statement_differs_from_bill' as reason from {{ ref('abgleich_tag') }} bill
full outer join lines on bill.tag = lines.tag and bill.cell = lines.cell and bill.waehrung = lines.waehrung
where bill.betrag_cur is null or lines.betrag_linien is null
    or abs(lines.betrag_linien - bill.betrag_cur) > cast(0.00000001 as decimal(38, 12))
union all
select 'overlapping_stream_bezug' from {{ ref('stream_bezug') }} a
join {{ ref('stream_bezug') }} b on a.stream = b.stream
    and (a.valid_from < b.valid_from or (a.valid_from = b.valid_from and a.board_item < b.board_item))
    and (a.valid_to is null or a.valid_to > b.valid_from)
{% endmacro %}
