with parents as (
    select resource_id, starts_at, ends_at, waehrung, factory, cell,
        sum(cost) as parent_cost,
        min(case when net_cost is null then 0 else 1 end) as use_net,
        max(case when net_cost is null then 0 else 1 end) as max_use_net
    from {{ ref('cur_zeilen') }}
    where parent_id is null and is_compute
    group by resource_id, starts_at, ends_at, waehrung, factory, cell
), splits as (
    select parent.resource_id, parent.starts_at, parent.ends_at, parent.waehrung, parent.factory, parent.cell,
        sum(case when parent.use_net = 1 then child.net_split_cost + child.net_unused_cost
            else child.split_cost + child.unused_cost end) as split_total,
        min(case when child.split_cost is null or child.unused_cost is null
            or child.split_cost < 0 or child.unused_cost < 0
            or (parent.use_net = 1 and (child.net_split_cost is null or child.net_unused_cost is null))
            or (parent.use_net = 0 and (child.net_split_cost is not null or child.net_unused_cost is not null))
            then 0 else 1 end) as complete_cost_basis
    from parents parent join {{ ref('cur_zeilen') }} child
        on child.parent_id = parent.resource_id and child.starts_at = parent.starts_at
        and child.ends_at = parent.ends_at and child.waehrung = parent.waehrung
        and child.cell = parent.cell
    group by parent.resource_id, parent.starts_at, parent.ends_at, parent.waehrung, parent.factory, parent.cell
), residuals as (
    select parent.*, split.resource_id is not null as has_scad, split.split_total,
        split.split_total - parent.parent_cost as residual,
        split.complete_cost_basis
    from parents parent left join splits split
        on parent.resource_id = split.resource_id and parent.starts_at = split.starts_at
        and parent.ends_at = split.ends_at and parent.waehrung = split.waehrung
        and parent.factory = split.factory and parent.cell = split.cell
), sums as (
    select *,
        sum(abs(residual)) over (partition by factory, cell, waehrung, cast(date_trunc('day', starts_at) as date)) as absolute_residual_day,
        sum(abs(residual)) over (partition by factory, cell, waehrung) as absolute_residual_month,
        -- Only parents with SCAD lines carry a residual, so only their cost is the cost the summed residuals are measured against.
        sum(case when has_scad then parent_cost end) over (partition by factory, cell, waehrung, cast(date_trunc('day', starts_at) as date)) as scad_cost_day,
        sum(case when has_scad then parent_cost end) over (partition by factory, cell, waehrung) as scad_cost_month
    from residuals
), limits as (
    -- A residual is accepted up to 5 % of the cost it belongs to (taken over); a cost of zero allows only zero.
    select *,
        case when has_scad and complete_cost_basis = 1 and use_net = max_use_net
            and waehrung in ('USD', 'EUR') and residual is not null
            and abs(residual) <= abs(parent_cost) * {{ scad_residual_share() }}
            then true else false end as within_parent_policy,
        case when absolute_residual_day <= abs(scad_cost_day) * {{ scad_residual_share() }}
            then true else false end as within_day_policy,
        case when absolute_residual_month <= abs(scad_cost_month) * {{ scad_residual_share() }}
            then true else false end as within_month_policy
    from sums
)
select *, case when within_parent_policy and within_day_policy and within_month_policy
    then true else false end as accepted_under_policy
from limits
