with billed as (
    select cast(date_trunc('day', starts_at) as date) as tag,
        resource_id as profile_arn, factory, cell, waehrung,
        sum(cost) as billed_cost, max(snapshot_id) as snapshot_id,
        max(quelle_stand) as quelle_stand
    from {{ ref('cur_zeilen') }}
    where parent_id is null and product_code = 'AmazonBedrock'
    group by cast(date_trunc('day', starts_at) as date), resource_id, factory, cell, waehrung
), usage_per_task as (
    select cast(date_trunc('day', ts) as date) as tag,
        profile_arn, factory, cell, stream, task, agent, waehrung,
        sum(priced_amount) as weight, sum(tokens) as tokens
    from {{ ref('model_aufrufe') }}
    group by cast(date_trunc('day', ts) as date), profile_arn, factory, cell, stream, task, agent, waehrung
), weights as (
    select *, sum(weight) over (partition by tag, profile_arn, factory, cell, waehrung) as total_weight
    from usage_per_task
), shares as (
    select weights.*, billed.billed_cost, billed.snapshot_id, billed.quelle_stand,
        cast(billed.billed_cost * weights.weight / nullif(weights.total_weight, 0) as decimal(38, 12)) as share
    from weights
    join billed on weights.tag = billed.tag and weights.profile_arn = billed.profile_arn
        and weights.factory = billed.factory and weights.cell = billed.cell
        and weights.waehrung = billed.waehrung
    where weights.total_weight > 0
)
select
    tag, profile_arn, factory, cell, stream, task, agent, waehrung, tokens,
    share + case when row_number() over (
        partition by tag, profile_arn, factory, cell, waehrung order by stream, task, agent
    ) = 1 then billed_cost - sum(share) over (
        partition by tag, profile_arn, factory, cell, waehrung
    ) else cast(0 as decimal(38, 12)) end as betrag,
    snapshot_id, quelle_stand
from shares
