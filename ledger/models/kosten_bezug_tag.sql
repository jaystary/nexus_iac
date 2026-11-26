-- The statement per UTC day (SPEC.md 6.12, Issues #86, #106, #108): a Stream's cloud lines (compute, volumes,
-- snapshots) and gateway model calls (model) under the board item it named at each hour, a Stream-keyed line without
-- such a reference as unreferenced, and the cloud overhead by part. Cloud lines (im_cur = true) reconcile strictly to
-- abgleich_tag.betrag_cur; table-priced gateway model lines (im_cur = false) reconcile strictly to model_aufrufe.
with events as (
    select * from {{ ref('kosten_ereignis') }} where not geschaetzt
)
select
    cast(date_trunc('day', events.ts) as date) as tag,
    events.factory, events.cell, events.waehrung,
    case when events.gemeinkosten is not null then events.gemeinkosten
        when bezug.stream is null then 'unreferenced' else 'board-item' end as linie,
    case when events.gemeinkosten is null then events.kosten_art end as kosten_art,
    (events.art <> 'model_gateway') as im_cur,
    case when events.gemeinkosten is null then events.stream end as stream,
    bezug.board_repo, bezug.board_item,
    case when events.kosten_art = 'model' then events.model end as model,
    sum(events.betrag) as betrag,
    sum(events.input_tokens) as input_tokens,
    sum(events.cached_input_tokens) as cached_input_tokens,
    sum(events.output_tokens) as output_tokens,
    sum(events.tokens) as tokens,
    events.snapshot_id,
    max(events.quelle_stand) as quelle_stand
from events
left join {{ ref('stream_bezug') }} bezug
    on events.gemeinkosten is null and bezug.stream = events.stream
    and events.ts >= bezug.valid_from and (bezug.valid_to is null or events.ts < bezug.valid_to)
group by cast(date_trunc('day', events.ts) as date), events.factory, events.cell, events.waehrung,
    case when events.gemeinkosten is not null then events.gemeinkosten
        when bezug.stream is null then 'unreferenced' else 'board-item' end,
    case when events.gemeinkosten is null then events.kosten_art end,
    (events.art <> 'model_gateway'),
    case when events.gemeinkosten is null then events.stream end,
    bezug.board_repo, bezug.board_item,
    case when events.kosten_art = 'model' then events.model end,
    events.snapshot_id
