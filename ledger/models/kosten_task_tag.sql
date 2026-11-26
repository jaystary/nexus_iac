select
    cast(date_trunc('day', ts) as date) as tag,
    factory, cell, stream, task, waehrung,
    sum(betrag) as betrag,
    sum(case when geschaetzt or art = 'model_gateway' then betrag else cast(0 as decimal(38, 12)) end) as betrag_geschaetzt,
    sum(case when geschaetzt or art = 'model_gateway' then cast(0 as decimal(38, 12)) else betrag end) as betrag_abgerechnet,
    max(case when geschaetzt or art = 'model_gateway' then 1 else 0 end) = 1 as geschaetzt,
    sum(tokens) as tokens,
    snapshot_id,
    max(quelle_stand) as quelle_stand
from {{ ref('kosten_ereignis') }}
group by cast(date_trunc('day', ts) as date), factory, cell, stream, task, waehrung, snapshot_id
