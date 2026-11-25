select
    tag, factory, cell, stream, waehrung,
    sum(case when task = 'betrieb' then 0 else betrag end) as betrag_direkt,
    sum(case when task = 'betrieb' then betrag else 0 end) as betrag_umgelegt,
    sum(betrag_geschaetzt) as betrag_geschaetzt,
    sum(betrag_abgerechnet) as betrag_abgerechnet,
    max(case when geschaetzt then 1 else 0 end) = 1 as geschaetzt,
    snapshot_id,
    max(quelle_stand) as quelle_stand
from {{ ref('kosten_task_tag') }}
group by tag, factory, cell, stream, waehrung, snapshot_id
