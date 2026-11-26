-- Every line of the bill once (a node's compute line replaced by its pod lines, overhead by kind for every line without
-- a Stream key; SPEC.md 6.12), plus gateway model calls priced from the declared price table (Issues #106, #108).
-- Whether a Stream key names a Stream file at that hour is decided in kosten_bezug_tag.
with original as (
    select * from {{ ref('cur_zeilen') }} where parent_id is null
), pools as (
    -- The own pool of an instance-hour, from the karpenter.sh/nodepool tag of its compute line.
    select resource_id, starts_at, ends_at, waehrung, cell, max(eigener_pool) as eigener_pool
    from {{ ref('cur_zeilen') }}
    where parent_id is null and is_compute
    group by resource_id, starts_at, ends_at, waehrung, cell
), split as (
    select child.*, parent.use_net, pool.eigener_pool as parent_pool
    from {{ ref('cur_zeilen') }} child
    left join {{ ref('scad_parent') }} parent
        on child.parent_id = parent.resource_id
        and child.starts_at = parent.starts_at
        and child.ends_at = parent.ends_at
        and child.waehrung = parent.waehrung
        and child.cell = parent.cell
    left join pools pool
        on child.parent_id = pool.resource_id
        and child.starts_at = pool.starts_at
        and child.ends_at = pool.ends_at
        and child.waehrung = pool.waehrung
        and child.cell = pool.cell
    where child.parent_id is not null
)
select
    concat(original.line_id, ':direct') as event_id,
    original.starts_at as ts,
    original.factory,
    original.cell,
    original.stream,
    original.task,
    original.resource_id,
    cast(null as varchar) as parent_id,
    original.waehrung,
    original.cost as betrag,
    'cur_direct' as art,
    false as geschaetzt,
    original.snapshot_id,
    original.quelle_stand,
    cast(0 as bigint) as input_tokens,
    cast(0 as bigint) as cached_input_tokens,
    cast(0 as bigint) as output_tokens,
    cast(0 as bigint) as tokens,
    cast(null as varchar) as model,
    case when original.is_network or original.stream = 'unzugeordnet' then cast(null as varchar)
        else original.kosten_art end as kosten_art,
    case when original.is_network then 'network'
        when original.stream <> 'unzugeordnet' then cast(null as varchar)
        -- A compute instance-hour without pod lines outside an own pool is idle capacity.
        when original.is_compute then 'idle'
        else 'fixed' end as gemeinkosten
from original
where not (original.is_compute and exists (
    select 1 from split
    where split.parent_id = original.resource_id
        and split.starts_at = original.starts_at
        and split.ends_at = original.ends_at
        and split.waehrung = original.waehrung
        and split.cell = original.cell
))
and not (original.product_code = 'AmazonBedrock' and exists (
    select 1 from {{ ref('model_zuordnung') }} model
    where model.profile_arn = original.resource_id
        and model.tag = cast(date_trunc('day', original.starts_at) as date)
        and model.waehrung = original.waehrung
        and model.factory = original.factory and model.cell = original.cell
))
union all
-- On an own-pool instance every pod line belongs to the pool's Stream, a DaemonSet's included.
select
    concat(line_id, ':split'), starts_at, factory, cell, coalesce(parent_pool, stream),
    case when parent_pool is not null and parent_pool <> stream then 'betrieb' else task end,
    resource_id, parent_id, waehrung,
    case when use_net = 1 then net_split_cost else split_cost end,
    'scad_used', false, snapshot_id, quelle_stand,
    cast(0 as bigint), cast(0 as bigint), cast(0 as bigint), cast(0 as bigint),
    cast(null as varchar),
    case when coalesce(parent_pool, stream) <> 'unzugeordnet' then 'compute' end,
    case when coalesce(parent_pool, stream) = 'unzugeordnet' then 'core-and-zentrale' end
from split
union all
-- The unused share of a shared instance belongs to no Stream: spreading it by pod share is what the layer excludes.
select
    concat(line_id, ':unused'), starts_at, factory, cell, coalesce(parent_pool, 'unzugeordnet'),
    case when parent_pool is null then 'unzugeordnet' else 'betrieb' end,
    resource_id, parent_id, waehrung,
    case when use_net = 1 then net_unused_cost else unused_cost end,
    'scad_unused', false, snapshot_id, quelle_stand,
    cast(0 as bigint), cast(0 as bigint), cast(0 as bigint), cast(0 as bigint),
    cast(null as varchar),
    case when parent_pool is not null then 'compute' end,
    case when parent_pool is null then 'idle' end
from split
union all
-- The residual of an instance-hour (split_total - parent_cost) is overhead of its own, so the lines equal the bill.
select
    concat({{ literal(var('snapshot_id')) }}, ':residual|', resource_id, '|', {{ cur_identity_timestamp('starts_at') }}, '|', waehrung),
    starts_at, factory, cell, 'unzugeordnet', 'unzugeordnet', resource_id, cast(null as varchar), waehrung,
    -residual, 'scad_residual', false,
    {{ literal(var('snapshot_id')) }}, cast({{ literal(var('source_stand')) }} as timestamp),
    cast(0 as bigint), cast(0 as bigint), cast(0 as bigint), cast(0 as bigint),
    cast(null as varchar), cast(null as varchar), 'scad-residual'
from {{ ref('scad_parent') }}
where has_scad and residual is not null and residual <> 0
union all
select concat(snapshot_id, ':model|', profile_arn, '|', cast(tag as varchar), '|', stream, '|', task, '|', waehrung),
    cast(tag as timestamp), factory, cell, stream, task,
    profile_arn, cast(null as varchar), waehrung, betrag,
    'model_reconciled', false, snapshot_id, quelle_stand,
    cast(0 as bigint), cast(0 as bigint), cast(0 as bigint), tokens,
    cast(null as varchar), 'model', cast(null as varchar)
from {{ ref('model_zuordnung') }}
union all
-- Gateway model calls priced from the declared price table (Issues #106, #108): outside AWS CUR, reconciled separately
-- against model_aufrufe in statement_query().
select concat({{ literal(var('snapshot_id')) }}, ':gateway|', invocation_id),
    ts, factory, cell, stream, task,
    coalesce(backend, provider), cast(null as varchar), waehrung, priced_amount,
    'model_gateway', false,
    {{ literal(var('snapshot_id')) }}, cast({{ literal(var('source_stand')) }} as timestamp),
    input_tokens, cached_input_tokens, output_tokens, tokens,
    model_key, 'model', cast(null as varchar)
from {{ ref('model_aufrufe') }}
where is_gateway and is_priced and not is_refused and not is_zero_token_rejected and not is_prev_month_spill
