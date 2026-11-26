-- Unpriced / refused gateway model calls per UTC day, Stream, and epic reference (Issues #106, #108):
-- Carries call count and token totals only (NEVER an amount, NEVER priced at zero) so one Stream's unpriced
-- model fails closed for that epic only (complete=false, refusedCalls>0 in mtd.json) without bricking other Streams.
select
    cast(date_trunc('day', calls.ts) as date) as tag,
    calls.factory,
    calls.cell,
    case when bezug.stream is null then 'unreferenced' else 'board-item' end as linie,
    calls.stream,
    bezug.board_repo,
    bezug.board_item,
    coalesce(calls.model_key, '') as model,
    count(*) as refused_calls,
    sum(calls.input_tokens) as input_tokens,
    sum(calls.cached_input_tokens) as cached_input_tokens,
    sum(calls.output_tokens) as output_tokens,
    sum(calls.tokens) as tokens,
    {{ literal(var('snapshot_id')) }} as snapshot_id
from {{ ref('model_aufrufe') }} calls
left join {{ ref('stream_bezug') }} bezug
    on bezug.stream = calls.stream
    and calls.ts >= bezug.valid_from
    and (bezug.valid_to is null or calls.ts < bezug.valid_to)
where calls.is_gateway and calls.is_refused
group by
    cast(date_trunc('day', calls.ts) as date),
    calls.factory,
    calls.cell,
    case when bezug.stream is null then 'unreferenced' else 'board-item' end,
    calls.stream,
    bezug.board_repo,
    bezug.board_item,
    coalesce(calls.model_key, '')
