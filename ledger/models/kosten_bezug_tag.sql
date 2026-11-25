-- The statement per UTC day (the workspace layer's SPEC.md 9.3): a Stream's lines under the board item it named at each
-- hour, a Stream-keyed line without such a reference as unreferenced, and the overhead by part. Estimates are not on the
-- bill and stay out, so the lines of a day sum to abgleich_tag's betrag_cur.
with events as (
    select * from {{ ref('kosten_ereignis') }} where not geschaetzt
)
select
    cast(date_trunc('day', events.ts) as date) as tag,
    events.factory, events.cell, events.waehrung,
    case when events.gemeinkosten is not null then events.gemeinkosten
        when bezug.stream is null then 'unreferenced' else 'board-item' end as linie,
    case when events.gemeinkosten is null then events.stream end as stream,
    bezug.board_repo, bezug.board_item,
    sum(events.betrag) as betrag,
    events.snapshot_id,
    max(events.quelle_stand) as quelle_stand
from events
left join {{ ref('stream_bezug') }} bezug
    on events.gemeinkosten is null and bezug.stream = events.stream
    and events.ts >= bezug.valid_from and (bezug.valid_to is null or events.ts < bezug.valid_to)
group by cast(date_trunc('day', events.ts) as date), events.factory, events.cell, events.waehrung,
    case when events.gemeinkosten is not null then events.gemeinkosten
        when bezug.stream is null then 'unreferenced' else 'board-item' end,
    case when events.gemeinkosten is null then events.stream end,
    bezug.board_repo, bezug.board_item, events.snapshot_id
