{{ config(enabled = target.name == 'test') }}

with reused_id as (
    select * from {{ ref('cur_zeilen') }} where aws_line_id = 'ebs'
)
select 'legitimate_hour_and_partition_reuse_lost' as reason
from reused_id
having count(*) <> 3 or count(distinct line_id) <> 3
    or count(distinct source_path) <> 2
    or count(distinct starts_at) <> 2
    or sum(cost) <> cast(2.25 as decimal(38, 12))
union all
select 'snapshot_missing_from_row_identity'
where exists (
    select 1 from {{ ref('cur_zeilen') }}
    where substr(line_id, 1, 67) <> concat('64:', {{ literal(var('snapshot_id')) }})
)
union all
select 'noncanonical_utc_usage_interval'
where exists (
    select 1 from reused_id
    where starts_at = timestamp '2026-10-31 00:00:00'
        and line_id not like '%27:2026-10-31T00:00:00.000000Z27:2026-10-31T01:00:00.000000Z'
)
union all
select 'snapshot_missing_from_model_event_identity'
where exists (
    select 1 from {{ ref('kosten_ereignis') }}
    where art = 'model_reconciled'
        and substr(event_id, 1, 71) <> concat({{ literal(var('snapshot_id')) }}, ':model|')
)
