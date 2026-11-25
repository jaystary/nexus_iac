{{ config(enabled = target.name == 'test') }}

select coalesce(actual.task, expected.task) as task,
    actual.betrag as actual_cost, expected.betrag as expected_cost
from {{ ref('kosten_task_tag') }} actual
full outer join {{ ref('expected_costs') }} expected
    on actual.tag = cast(expected.tag as date)
    and actual.factory = expected.factory and actual.cell = expected.cell
    and actual.stream = expected.stream and actual.task = expected.task
    and actual.waehrung = expected.waehrung
where actual.betrag is null or expected.betrag is null
    or abs(actual.betrag - expected.betrag) > cast(0.00000001 as decimal(38, 12))
    or actual.tokens <> expected.tokens
