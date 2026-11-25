{% macro cur_integrity_query() %}
with rows as (
    select * from {{ ref('cur_zeilen') }}
)
select line_id, 'invalid_required_field' as reason from rows
where line_id is null or line_id = '' or aws_line_id is null or aws_line_id = ''
    or source_path is null or source_path = '' or starts_at is null or ends_at <= starts_at
    or ends_at is null or waehrung is null or length(waehrung) <> 3
    or waehrung <> upper(waehrung) or (parent_id is null and cost is null)
union all
select line_id, 'foreign_scope' from rows
where cell <> {{ literal(var('cell')) }} or coalesce(eks_cluster, cell) <> {{ literal(var('cell')) }}
    -- A pod line carries the Factory of its pod; an installation hosts several. Infrastructure belongs to the installation's Factory.
    or (parent_id is null and factory <> {{ literal(var('factory')) }})
union all
select line_id, 'unsupported_commitment_allocation' from rows
where line_type in ('DiscountedUsage', 'RIFee', 'SavingsPlanCoveredUsage',
    'SavingsPlanNegation', 'SavingsPlanRecurringFee', 'SavingsPlanUpfrontFee')
union all
select line_id, 'duplicate_line_id' from rows group by line_id having count(*) <> 1
union all
select child.line_id, 'missing_scad_parent' from rows child
left join {{ ref('scad_parent') }} parent on child.parent_id = parent.resource_id
    and child.starts_at = parent.starts_at and child.ends_at = parent.ends_at
    and child.waehrung = parent.waehrung and child.cell = parent.cell
where child.parent_id is not null and parent.resource_id is null
union all
select child.line_id, 'mixed_or_missing_scad_cost_basis' from rows child
join {{ ref('scad_parent') }} parent on child.parent_id = parent.resource_id
    and child.starts_at = parent.starts_at and child.ends_at = parent.ends_at
    and child.waehrung = parent.waehrung and child.cell = parent.cell
where parent.use_net <> parent.max_use_net
    or child.split_cost is null or child.unused_cost is null
    or child.split_cost < 0 or child.unused_cost < 0
    or (parent.use_net = 1 and (child.net_split_cost is null or child.net_unused_cost is null))
    or (parent.use_net = 0 and (child.net_split_cost is not null or child.net_unused_cost is not null))
union all
select parent.resource_id, 'scad_parent_difference' from {{ ref('scad_parent') }} parent
where has_scad and not within_parent_policy
union all
select resource_id, 'scad_daily_residual_limit' from {{ ref('scad_parent') }}
where has_scad and not within_day_policy
union all
select resource_id, 'scad_monthly_residual_limit' from {{ ref('scad_parent') }}
where has_scad and not within_month_policy
union all
select 'snapshot', 'empty_snapshot' where not exists (select 1 from rows)
{% endmacro %}
