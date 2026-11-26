-- Pods of every Factory of the installation replace the node they run on, so the bill reconciles per installation (column cell), not per Factory.
with billed as (
    select cast(date_trunc('day', starts_at) as date) as tag,
        cell, waehrung, sum(cost) as betrag_cur
    from {{ ref('cur_zeilen') }}
    where parent_id is null
    group by cast(date_trunc('day', starts_at) as date), cell, waehrung
), allocated as (
    select cast(date_trunc('day', ts) as date) as tag, cell, waehrung,
        sum(betrag) as betrag_ledger,
        sum(case when task = 'unzugeordnet' or stream = 'unzugeordnet' then betrag else 0 end) as betrag_unzugeordnet
    from {{ ref('kosten_ereignis') }}
    where not geschaetzt and art <> 'model_gateway'
    group by cast(date_trunc('day', ts) as date), cell, waehrung
), residual_day as (
    select cast(date_trunc('day', starts_at) as date) as tag, cell, waehrung,
        case when count(residual) = count(*) then sum(residual) end as scad_residual,
        case when count(residual) = count(*) then sum(abs(residual)) end as absolute_residual_day
    from {{ ref('scad_parent') }} where has_scad
    group by cast(date_trunc('day', starts_at) as date), cell, waehrung
), residual_month as (
    select cell, waehrung,
        case when count(residual) = count(*) then sum(abs(residual)) end as absolute_residual_month,
        min(case when accepted_under_policy then 1 else 0 end) as policy_accepted
    from {{ ref('scad_parent') }} where has_scad
    group by cell, waehrung
), amounts as (
select
    coalesce(billed.tag, allocated.tag) as tag,
    coalesce(billed.cell, allocated.cell) as cell,
    coalesce(billed.waehrung, allocated.waehrung) as waehrung,
    billed.betrag_cur,
    allocated.betrag_ledger,
    allocated.betrag_unzugeordnet,
    allocated.betrag_ledger - billed.betrag_cur as differenz
from billed
full outer join allocated on billed.tag = allocated.tag
    and billed.cell = allocated.cell
    and billed.waehrung = allocated.waehrung
)
select amounts.*,
    case when day.cell is null then cast(0 as decimal(38, 12)) else day.scad_residual end as scad_residual,
    case when day.cell is null then cast(0 as decimal(38, 12)) else day.absolute_residual_day end as absolute_residual_day,
    case when month.cell is null then cast(0 as decimal(38, 12)) else month.absolute_residual_month end as absolute_residual_month,
    coalesce(month.policy_accepted, 1) = 1 as accepted_under_policy,
    -- kosten_ereignis books each residual as overhead scad-residual, so no residual is left to explain.
    amounts.differenz as unexplained_difference
from amounts
left join residual_day day on amounts.tag = day.tag
    and amounts.cell = day.cell and amounts.waehrung = day.waehrung
left join residual_month month on amounts.cell = month.cell and amounts.waehrung = month.waehrung
