{{ config(enabled = target.name == 'test') }}

with corrections as (
    select * from {{ ref('cur_zeilen') }}
    where aws_line_id in ('compute-credit', 'compute-refund')
)
select 'missing_compute_correction_fixture' as reason
from corrections
having count(*) <> 2
union all
select 'correction_classified_as_replaceable_compute'
where exists (select 1 from corrections where is_compute)
union all
select 'compute_correction_not_preserved_once'
from corrections correction
left join {{ ref('kosten_ereignis') }} event
    on event.event_id = concat(correction.line_id, ':direct') and event.art = 'cur_direct'
group by correction.line_id, correction.cost
having count(event.event_id) <> 1 or sum(event.betrag) <> correction.cost
union all
select 'compute_correction_changed_parent_cost_basis'
from {{ ref('scad_parent') }}
where resource_id = 'i-node-a' and starts_at = timestamp '2026-10-31 00:00:00'
    and waehrung = 'USD' and (parent_cost <> cast(8 as decimal(38, 12)) or use_net <> 1 or max_use_net <> 1)
