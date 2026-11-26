"""The ledger's models on fixtures in DuckDB, without a cloud: run with the Python that has requirements-test.txt.

    python3 ledger/sql_test.py

Each case runs in a transaction that is rolled back (macro fixture_cases); a SQL or tool error is no passed refusal. The base
fixture (October, files 00001 and 00002) is the taken-over one; the layer fixture (November, file 00003) and a git history
built here carry the workspace layer's cases W49 to W53 and W55 (its SPEC.md section 12).
"""

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bezug  # noqa: E402

SNAPSHOT = "a" * 64
FILES = "s3://fixture-costs/cur/fixture/data/BILLING_PERIOD={month}/fixture-{n}.snappy.parquet"
BASE = {"factory": "fixture", "cell": "cell-test", "nat_typ": "t4g.nano", "billing_month": "2026-10", "snapshot_id": SNAPSHOT,
        "source_stand": "2026-10-31 06:00:00", "stream_bezug": [],
        "cur_files": [FILES.format(month="2026-10", n="00001"), FILES.format(month="2026-10", n="00002")]}
LAYER = {**BASE, "billing_month": "2026-11", "source_stand": "2026-11-21 06:00:00",
         "cur_files": [FILES.format(month="2026-11", n="00003")]}
# The base fixture bills 17.70 USD that day; no accepted case may change what the installation is billed or allocated.
CELL_SUM = """ union all select 'sum of the installation changed' from ledger.abgleich_tag
where tag = date '2026-10-31' and waehrung = 'USD' and (betrag_cur <> 17.7 or betrag_ledger <> 17.7)"""


class Dbt:
    def __init__(self, directory, variables):
        self.directory, self.variables = Path(directory), variables

    def run(self, *args, check=True):
        command = [sys.executable, "-c", "import sys; from dbt.cli.main import cli; sys.exit(cli())", *args,
                   "--project-dir", str(HERE), "--profiles-dir", str(HERE), "--target", "test",
                   "--vars", json.dumps(self.variables)]
        env = {**os.environ, "DBT_SEND_ANONYMOUS_USAGE_STATS": "false", "DBT_USE_COLORS": "false",
               "DBT_LOG_PATH": str(self.directory / "logs"), "DBT_TARGET_PATH": str(self.directory / "target"),
               "LEDGER_TEST_DATABASE": str(self.directory / "fixture.duckdb"),
               "AWS_PROFILE": "fixture-no-credentials", "AWS_EC2_METADATA_DISABLED": "true"}
        result = subprocess.run(command, env=env, capture_output=True, text=True, cwd=self.directory)
        if check and result.returncode != 0:
            raise AssertionError(f"dbt {args[0]} failed:\n{result.stdout[-6000:]}\n{result.stderr[-2000:]}")
        return result

    def build(self, *exclude):
        self.run("build", "--full-refresh", "--exclude", "no_person_columns", *exclude)
        self.run("test", "--select", "no_person_columns", "--warn-error-options", '{"error":["NothingToDo"]}')

    def cases(self, cases):
        self.run("run-operation", "fixture_cases", "--args", json.dumps({"cases": cases}))


def case(name, check, sql, accept=False, verify="", reasons=""):
    return {"name": name, "check": check, "sql": sql, "accept": accept, "verify": verify, "reasons": reasons}


def policy_rows(parent, split, count, days, currency):
    start = f"timestamp '2026-10-01' + cast(series.i % {days} as integer) * interval '1 day'"
    return f"""insert into ledger.cur_rows
select template.* replace (
    concat('policy-parent-', '{currency}', '-', cast(series.i as varchar)) as identity_line_item_id,
    {start} as line_item_usage_start_date, {start} + interval '1 hour' as line_item_usage_end_date,
    concat('policy-node-', '{currency}', '-', cast(series.i as varchar)) as line_item_resource_id,
    '{currency}' as line_item_currency_code, {parent} as line_item_unblended_cost)
from ledger.cur_rows template cross join range({count}) series(i)
where template.identity_line_item_id = 'node-unassigned';
insert into ledger.cur_rows
select template.* replace (
    concat('policy-child-', '{currency}', '-', cast(series.i as varchar)) as identity_line_item_id,
    {start} as line_item_usage_start_date, {start} + interval '1 hour' as line_item_usage_end_date,
    concat('policy-pod-', '{currency}', '-', cast(series.i as varchar)) as line_item_resource_id,
    concat('policy-node-', '{currency}', '-', cast(series.i as varchar)) as split_line_item_parent_resource_id,
    '{currency}' as line_item_currency_code, {split} as split_line_item_split_cost,
    0 as split_line_item_unused_cost)
from ledger.cur_rows template cross join range({count}) series(i)
where template.identity_line_item_id = 'unassigned-pod'"""


# Amounts one step (1e-12) past a limit, built so no source line holds a run of twelve digits (the guard's account rule).
TICK = "0." + "0" * 11 + "1"
ABOVE = "1.05" + "0" * 9 + "1"
BELOW = "0.94" + "9" * 10
SMALL_ABOVE = "0.00105" + "0" * 6 + "1"
BEYOND = "0.0000000" + "10001"


# A residual is booked as overhead scad-residual, so the day reconciles to zero and the residual stays visible as that line.
VISIBLE = """select 'hidden_daily_residual' from ledger.abgleich_tag
where absolute_residual_day > 0 and (differenz <> 0 or unexplained_difference <> 0 or not accepted_under_policy)
union all
select 'residual_not_overhead' from ledger.abgleich_tag bill
where absolute_residual_day > 0 and -bill.scad_residual <> (select coalesce(sum(betrag), 0) from ledger.kosten_ereignis event
    where event.art = 'scad_residual' and event.gemeinkosten = 'scad-residual' and event.cell = bill.cell
    and event.waehrung = bill.waehrung and cast(date_trunc('day', event.ts) as date) = bill.tag)
union all
select 'changed_split_amount' from ledger.cur_zeilen child
left join ledger.kosten_ereignis event on event.parent_id = child.parent_id
    and event.resource_id = child.resource_id and event.ts = child.starts_at
    and event.waehrung = child.waehrung and event.art = 'scad_used'
where child.parent_id like 'policy-node-%'
group by child.line_id, child.split_cost
having count(event.event_id) <> 1 or sum(event.betrag) <> child.split_cost
union all
select 'invented_adjustment' from ledger.kosten_ereignis
where art not in ('cur_direct', 'scad_used', 'scad_unused', 'scad_residual', 'model_reconciled', 'model_gateway') or geschaetzt"""


def unexpected(amount):
    # Snapshot the real reconciliation input before replacing its view; the case transaction rolls both back.
    return f"""; create table ledger.policy_unexplained_events as
select * replace (
    betrag + case when parent_id = 'policy-node-USD-0' and art = 'scad_used' and not geschaetzt
        and cast(date_trunc('day', ts) as date) = date '2026-10-01' and waehrung = 'USD'
        then cast({amount} as decimal(38, 12)) else 0 end as betrag)
from ledger.kosten_ereignis;
create or replace view ledger.kosten_ereignis as select * from ledger.policy_unexplained_events"""


def probe_row(id_, cluster, task, start, end):
    return (f"insert into ledger.cur_rows select * replace ('{id_}' as identity_line_item_id, "
            f"timestamp '{start}' as line_item_usage_start_date, timestamp '{end}' as line_item_usage_end_date, "
            f"'cell-test' as cell, '{cluster}' as eks_cluster, '{task}' as task, "
            f"'i-probe-missing' as split_line_item_parent_resource_id) "
            f"from ledger.cur_rows where identity_line_item_id = 'a-cpu'")


def history(repo):
    """The declaration repository of W52: first-parent commits, one merged branch, times in UTC."""
    def commit(message, when, *args):
        env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_NAME": "Fixture",
               "GIT_AUTHOR_EMAIL": "fixture@example.org", "GIT_COMMITTER_NAME": "Fixture",
               "GIT_COMMITTER_EMAIL": "fixture@example.org"}
        subprocess.run(["git", "-C", str(repo), *args, "-m", message], env=env, check=True, capture_output=True)

    def stream(name, item=None):
        body = f"schema: workspaces/v1\nstream:\n  name: {name}\n  pool: shared\n"
        (repo / "streams" / f"{name}.yaml").write_text(body + (f"  boardItem: {item}\n" if item else ""))

    def git(*args):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    (repo / "streams").mkdir(parents=True)
    git("init", "--quiet", "--initial-branch=main")
    (repo / "installation.yaml").write_text(
        'schema: workspaces/v1\n"installation":\n  "git":\n    "declarationRepo": "https://git.example.org/acme/declarations.git"\n')
    for name, item in (("alpha", 17), ("beta", None), ("gamma", 40), ("delta", 52)):
        stream(name, item)
    git("add", "-A")
    commit("streams", "2026-11-19T08:00:00Z", "commit")
    stream("alpha", 23)
    commit("alpha to 23", "2026-11-20T10:20:00Z", "commit", "-a")
    git("checkout", "--quiet", "-b", "side")
    stream("alpha", 99)
    commit("alpha to 99 on a branch", "2026-11-20T11:30:00Z", "commit", "-a")
    git("checkout", "--quiet", "main")
    stream("alpha", 31)
    commit("alpha to 31", "2026-11-20T11:10:00Z", "commit", "-a")
    stream("alpha", 23)
    commit("alpha back to 23", "2026-11-20T11:40:00Z", "commit", "-a")
    git("rm", "--quiet", "streams/delta.yaml")
    commit("delta removed", "2026-11-20T12:20:00Z", "commit")
    stream("zeta", 60)
    git("add", "-A")
    commit("zeta created", "2026-11-20T13:20:00Z", "commit")
    commit("merge side", "2026-11-20T13:40:00Z", "merge", "--no-ff", "--no-edit", "side", "-X", "theirs")
    # A commit that cannot be read makes its Streams unreferenced from its hour on; the next good commit names them again.
    (repo / "streams" / "gamma.yaml").write_text("schema: workspaces/v1\nstream:\n  name: gamma\n  pool: shared\n  boardItem: x\n")
    commit("gamma with an invalid item", "2026-11-21T08:10:00Z", "commit", "-a")
    stream("gamma", 40)
    commit("gamma fixed", "2026-11-21T10:30:00Z", "commit", "-a")


REFERENCES = [
    {"stream": "alpha", "board_repo": "acme/declarations", "board_item": 17, "valid_from": "2026-11-19 09:00:00", "valid_to": "2026-11-20 11:00:00"},
    {"stream": "gamma", "board_repo": "acme/declarations", "board_item": 40, "valid_from": "2026-11-19 09:00:00", "valid_to": "2026-11-21 09:00:00"},
    {"stream": "delta", "board_repo": "acme/declarations", "board_item": 52, "valid_from": "2026-11-19 09:00:00", "valid_to": "2026-11-20 13:00:00"},
    {"stream": "alpha", "board_repo": "acme/declarations", "board_item": 23, "valid_from": "2026-11-20 11:00:00", "valid_to": "2026-11-20 14:00:00"},
    {"stream": "zeta", "board_repo": "acme/declarations", "board_item": 60, "valid_from": "2026-11-20 14:00:00", "valid_to": "2026-11-21 09:00:00"},
    {"stream": "alpha", "board_repo": "acme/declarations", "board_item": 99, "valid_from": "2026-11-20 14:00:00", "valid_to": "2026-11-21 09:00:00"},
    {"stream": "alpha", "board_repo": "acme/declarations", "board_item": 99, "valid_from": "2026-11-21 11:00:00", "valid_to": None},
    {"stream": "gamma", "board_repo": "acme/declarations", "board_item": 40, "valid_from": "2026-11-21 11:00:00", "valid_to": None},
    {"stream": "zeta", "board_repo": "acme/declarations", "board_item": 60, "valid_from": "2026-11-21 11:00:00", "valid_to": None},
]

# W51: every part of the installation statement of 2026-11-20 with its amount; the parts sum to the bill, 5.3942 USD.
STATEMENT = """with expected (linie, stream, board_item, betrag) as (values
    ('board-item', 'alpha', 17, 0.37), ('board-item', 'alpha', 23, 0.55), ('board-item', 'gamma', 40, 2.5),
    ('board-item', 'delta', 52, 0.08), ('board-item', 'zeta', 60, 0.03),
    ('unreferenced', 'beta', null, 0.2), ('unreferenced', 'delta', null, 0.04), ('unreferenced', 'epsilon', null, 0.07),
    ('unreferenced', 'zeta', null, 0.03),
    ('idle', null, null, 1.12), ('core-and-zentrale', null, null, 0.25), ('network', null, null, 0.0442),
    ('fixed', null, null, 0.13), ('scad-residual', null, null, -0.02)
), actual as (
    select linie, stream, board_item, sum(betrag) as betrag from ledger.kosten_bezug_tag
    where tag = date '2026-11-20' and waehrung = 'USD' group by linie, stream, board_item
)
select concat('statement line differs: ', coalesce(actual.linie, expected.linie), ' ', coalesce(actual.stream, expected.stream, ''))
from actual full outer join expected on actual.linie = expected.linie
    and coalesce(actual.stream, '') = coalesce(expected.stream, '') and coalesce(actual.board_item, 0) = coalesce(expected.board_item, 0)
where actual.betrag is null or expected.betrag is null or actual.betrag <> cast(expected.betrag as decimal(38, 12))
union all
select 'statement not the bill' from ledger.abgleich_tag where tag = date '2026-11-20'
    and (betrag_cur <> 5.3942 or unexplained_difference <> 0 or scad_residual <> 0.02 or not accepted_under_policy)
union all
select 'repo of the reference' from ledger.kosten_bezug_tag where linie = 'board-item' and board_repo <> 'acme/declarations'"""

# W49, W50, W55: the class of single lines, so a misclassified line fails here and not only in the sum.
LINES = """with expected (aws_line_id, art, stream, gemeinkosten, betrag) as (values
    ('l-alpha-10', 'scad_used', 'alpha', null, 0.3), ('l-alpha-10', 'scad_unused', 'unzugeordnet', 'idle', 0.2),
    ('l-beta-10', 'scad_used', 'beta', null, 0.2), ('l-beta-10', 'scad_unused', 'unzugeordnet', 'idle', 0.1),
    ('l-system-10', 'scad_used', 'unzugeordnet', 'core-and-zentrale', 0.1), ('l-system-10', 'scad_unused', 'unzugeordnet', 'idle', 0.1),
    ('l-adapter-11', 'scad_used', 'unzugeordnet', 'core-and-zentrale', 0.05),
    ('l-gamma-10', 'scad_used', 'gamma', null, 1), ('l-gamma-10', 'scad_unused', 'gamma', null, 0.5),
    ('l-daemonset-10', 'scad_used', 'gamma', null, 0.2), ('l-daemonset-10', 'scad_unused', 'gamma', null, 0.3),
    ('l-own-empty-11', 'cur_direct', 'gamma', null, 0.5),
    ('l-own-transfer-10', 'cur_direct', 'unzugeordnet', 'network', 0.03),
    ('l-shared-empty-10', 'cur_direct', 'unzugeordnet', 'idle', 0.3),
    ('l-nat-10', 'cur_direct', 'unzugeordnet', 'network', 0.0042),
    ('l-nat-transfer-10', 'cur_direct', 'unzugeordnet', 'network', 0.01),
    ('l-eks-fee-10', 'cur_direct', 'unzugeordnet', 'fixed', 0.1),
    ('l-database-10', 'cur_direct', 'unzugeordnet', 'fixed', 0.02),
    ('l-vol-alpha-10', 'cur_direct', 'alpha', null, 0.05),
    ('l-snap-alpha-10', 'cur_direct', 'alpha', null, 0.02),
    ('l-snap-other-10', 'cur_direct', 'unzugeordnet', 'fixed', 0.01),
    ('l-vol-epsilon-10', 'cur_direct', 'epsilon', null, 0.07)
), actual as (
    select line.aws_line_id, event.art, event.stream, event.gemeinkosten, event.betrag
    from ledger.kosten_ereignis event join ledger.cur_zeilen line on event.event_id in (
        concat(line.line_id, ':direct'), concat(line.line_id, ':split'), concat(line.line_id, ':unused'))
)
select concat('line differs: ', expected.aws_line_id, ' ', expected.art) from expected
left join actual on actual.aws_line_id = expected.aws_line_id and actual.art = expected.art
where actual.betrag is null or actual.stream <> expected.stream
    or coalesce(actual.gemeinkosten, '') <> coalesce(expected.gemeinkosten, '')
    or actual.betrag <> cast(expected.betrag as decimal(38, 12))
union all
select 'own-pool instance or shared parent left as a line' from ledger.kosten_ereignis
where art = 'cur_direct' and resource_id in ('i-shared-1', 'i-own-1') and gemeinkosten is distinct from 'network'
union all
select 'no single residual event' where (select count(*) from ledger.kosten_ereignis where art = 'scad_residual') <> 1"""

# W53: both privacy checks read the new tables.
COVERED = """select 'privacy does not cover ' || name from (values ('stream_bezug'), ('kosten_bezug_tag')) as tables (name)
where name not in (select table_name from information_schema.columns where table_schema = 'ledger')"""


class LedgerModels(unittest.TestCase):
    def test_models(self):
        with tempfile.TemporaryDirectory() as temp:
            self.base(Path(temp) / "base")
            self.exclusions(Path(temp))
            self.layer(Path(temp) / "layer")
            self.gateway_models(Path(temp) / "gateway")

    def base(self, directory):
        directory.mkdir()
        dbt = Dbt(directory, BASE)
        dbt.build()
        dbt.cases([
            case("duplicate compound identity", "cur", "insert into ledger.cur_rows select * from ledger.cur_rows where identity_line_item_id='ebs'"),
            case("compound identity reused with changed amount", "cur", "insert into ledger.cur_rows select * replace (99 as line_item_unblended_cost) from ledger.cur_rows where identity_line_item_id='ebs' limit 1"),
            case("missing AWS identity", "cur", "update ledger.cur_rows set identity_line_item_id=null where identity_line_item_id='ebs'"),
            case("orphan split", "cur", "update ledger.cur_rows set split_line_item_parent_resource_id='i-missing' where identity_line_item_id='a-cpu'"),
            case("missing gross amount", "cur", "update ledger.cur_rows set line_item_unblended_cost=null where identity_line_item_id='ebs'"),
            case("missing net split", "cur", "update ledger.cur_rows set split_line_item_net_split_cost=null where identity_line_item_id='a-cpu'"),
            case("different split sum", "cur", "update ledger.cur_rows set split_line_item_net_split_cost=99 where identity_line_item_id='a-cpu'"),
            case("foreign factory", "cur", "update ledger.cur_rows set factory='foreign' where identity_line_item_id='ebs'"),
            case("installation tag of another installation on a line of this cluster", "cur", "update ledger.cur_rows set cell='foreign' where identity_line_item_id='ebs'"),
            case("cluster tag of another installation on a line of this installation", "cur", "update ledger.cur_rows set eks_cluster='foreign' where identity_line_item_id='ebs'"),
            case("unapproved commitment", "cur", "update ledger.cur_rows set line_item_line_item_type='SavingsPlanCoveredUsage' where identity_line_item_id='node-usd'"),
            case("empty snapshot", "cur", "delete from ledger.cur_rows"),
            case("duplicate request", "model", "insert into ledger.model_usage select * from ledger.model_usage where invocation_id='call-1'"),
            case("missing task", "model", "update ledger.model_usage set task=null where invocation_id='call-1'"),
            case("missing stream", "model", "update ledger.model_usage set stream=null where invocation_id='call-1'"),
            case("missing factory", "model", "update ledger.model_usage set factory=null where invocation_id='call-1'"),
            case("missing time zone", "model", "update ledger.model_usage set occurred_at='2026-10-31T00:10:00' where invocation_id='call-1'"),
            case("invalid time", "model", "update ledger.model_usage set occurred_at='2026-10-32T00:10:00Z' where invocation_id='call-1'"),
            case("wrong billing month", "model", "update ledger.model_usage set occurred_at='2026-09-30T00:10:00Z' where invocation_id='call-1'"),
            case("negative token price", "model", "update ledger.model_usage set priced_amount=-1 where invocation_id='call-1'"),
            case("missing weights", "model", "update ledger.model_usage set priced_amount=0 where profile_arn='profile-one'"),
            case("foreign model factory", "model", "update ledger.model_usage set factory='foreign' where invocation_id='call-1'"),
            case("currency mismatch", "model", "update ledger.model_usage set currency='EUR'"),
            case("person field", "privacy", "create or replace view ledger.kosten_task_tag as select *, 'fixture-role' as owner_subject from ledger.kosten_ereignis"),
            case("person field in a new table", "privacy", "create or replace view ledger.stream_bezug as select 1 as board_owner"),
            case("person columns subject name", "person_columns", 'create table ledger.fixture_agent_cost ("Actor_SubJect" varchar)'),
            case("person columns owner name", "person_columns", 'create view ledger.fixture_agent_cost as select 1 as "Cost_OwNeR"'),
            case("person columns person name", "person_columns", 'create view ledger.fixture_agent_cost as select 1 as "Run_PeRsOn"'),
            case("person columns principal name", "person_columns", 'create view ledger.fixture_agent_cost as select 1 as "Iam_PriNcipal"'),
            case("person columns email name", "person_columns", 'create view ledger.fixture_agent_cost as select 1 as "Contact_EMail"'),
            case("person columns user name", "person_columns", 'create view ledger.fixture_agent_cost as select 1 as "Run_UsEr"'),
            case("person columns nested struct outside bezug", "person_columns", "create view ledger.fixture_agent_cost as select {'scope': {'person': 'p-0007'}} as details"),
            case("person columns bezug struct with person", "person_columns", "create view ledger.fixture_agent_cost as select {'einheit': 'fixture-unit', 'person': 'p-0007'} as bezug"),
            case("person columns JSON bezug", "person_columns", """create view ledger.fixture_agent_cost as select cast('{"person":"p-0007"}' as json) as json_bezug"""),
            case("person columns TEXT bezug", "person_columns", """create view ledger.fixture_agent_cost as select '{"person":"p-0007"}' as text_bezug"""),
            case("person columns array bezug", "person_columns", "create view ledger.fixture_agent_cost as select [{'einheit': 'fixture-unit'}] as list_bezug"),
        ])
        dbt.cases([
            case("lines of another installation in the same export", "policy", """insert into ledger.cur_rows select * replace ('probe-node' as identity_line_item_id, 'i-probe' as line_item_resource_id, 'other-probe' as cell, 'other-probe' as eks_cluster)
from ledger.cur_rows where identity_line_item_id = 'node-unassigned';
insert into ledger.cur_rows select * replace ('probe-pod' as identity_line_item_id, 'i-probe' as split_line_item_parent_resource_id, 'other-probe' as eks_cluster)
from ledger.cur_rows where identity_line_item_id = 'unassigned-pod';
insert into ledger.cur_rows select * replace ('probe-untagged-cluster' as identity_line_item_id, 'other-probe' as cell, cast(null as varchar) as eks_cluster)
from ledger.cur_rows where identity_line_item_id = 'control-plane'""", True,
                 """select 'line of another installation read' from ledger.cur_zeilen where aws_line_id like 'probe-%'
union all select 'cost of another installation counted' from ledger.kosten_ereignis where cell <> 'cell-test'""" + CELL_SUM),
            case("pod of another Factory on a node of the installation", "policy",
                 "update ledger.cur_rows set factory='other', task='t-ci' where identity_line_item_id='b-cpu'", True,
                 """select 'pod not under its Factory' where not exists (select 1 from ledger.kosten_task_tag
    where factory = 'other' and cell = 'cell-test' and stream = 'plattform' and task = 't-ci' and waehrung = 'USD' and betrag = 1.6)
union all select 'unused share not overhead of its Factory' where not exists (select 1 from ledger.kosten_task_tag
    where factory = 'other' and cell = 'cell-test' and stream = 'unzugeordnet' and task = 'unzugeordnet' and waehrung = 'USD' and betrag = 0.4)
union all select 'node counted next to its pods' from ledger.kosten_ereignis event
join ledger.cur_zeilen line on event.event_id = concat(line.line_id, ':direct') where line.aws_line_id = 'node-usd'""" + CELL_SUM),
            case("the old stream tag names no Stream", "none", "select 1", True,
                 """select 'stream tag read' from ledger.kosten_ereignis where stream = 'plattform' and art = 'cur_direct'
    and resource_id in ('cluster-a', 'i-node-a', 'i-node-c')"""),
            case("person columns bezug with unit and case", "person_columns",
                 "create view ledger.fixture_agent_cost as select {'einheit': 'fixture-unit', 'fall': 'fixture-case'} as bezug", True),
            case("person columns quoted field lookalike", "person_columns",
                 "create view ledger.fixture_agent_cost as select {'einheit': 'fixture-unit', 'fall, person note': 1} as bezug", True),
            case("person columns enum literal lookalike", "person_columns",
                 "create view ledger.fixture_agent_cost as select {'einheit': cast('fixture-unit' as enum('fixture-unit', 'note, person here'))} as bezug", True),
            case("person columns person field in another schema", "person_columns",
                 'create schema fixture_other; create view fixture_other.fixture_agent_cost as select 1 as "Person"', True),
        ])
        parent = "daily_reconciliation,scad_parent_difference"
        day = "daily_reconciliation,scad_daily_residual_limit,scad_parent_difference"
        month = "daily_reconciliation,scad_daily_residual_limit,scad_monthly_residual_limit,scad_parent_difference"
        # The base fixture holds no SCAD parent in EUR once its lines are gone, so the month total can sit exactly on its limit.
        only_eur = "delete from ledger.cur_rows where line_item_currency_code = 'EUR';"
        dbt.cases([
            case("inclusive parent limit", "policy", policy_rows("1", "1.05", 1, 1, "USD"), True, VISIBLE),
            case("inclusive parent limit of a small parent", "policy", policy_rows("0.01", "0.0105", 1, 1, "USD"), True, VISIBLE),
            case("residual above the former absolute limit at 0.0013 % of the parent", "policy", policy_rows("0.0768", "0.0768" + "01027253", 1, 1, "USD"), True, VISIBLE),
            case("negative residual on the limit remains visible", "policy", policy_rows("1", "0.95", 1, 1, "EUR"), True, VISIBLE),
            case("zero parent zero residual", "policy", policy_rows("0", "0", 1, 1, "USD"), True, VISIBLE),
            case("parent limit exceeded", "policy", policy_rows("1", ABOVE, 1, 1, "USD"), reasons=day),
            case("negative parent limit exceeded", "policy", policy_rows("1", BELOW, 1, 1, "USD"), reasons=day),
            case("parent limit of a small parent exceeded", "policy", policy_rows("0.001", SMALL_ABOVE, 1, 1, "USD"), reasons=day),
            case("one parent outside, its day and month inside", "policy", policy_rows("1", f"case when series.i = 0 then {ABOVE} else 1 end", 2, 1, "USD"), reasons=parent),
            case("zero parent nonzero residual", "policy", policy_rows("0", TICK, 1, 1, "USD"), reasons=day),
            case("unapproved SCAD currency even with zero residual", "policy", policy_rows("1", "1", 1, 1, "JPY"), reasons=parent),
            case("inclusive daily total", "policy", policy_rows("1", "1.05", 4, 1, "USD"), True, VISIBLE),
            case("daily total exceeded, month inside", "policy", policy_rows("1", f"case when series.i = 0 then {ABOVE} else 1.05 end", 4, 1, "USD"), reasons=day),
            case("opposite residuals cannot net daily", "policy", policy_rows("1", "1 + case when series.i % 2 = 0 then 0.06 else -0.06 end", 2, 1, "USD"), reasons=day),
            case("inclusive selected month total", "policy", only_eur + policy_rows("1", "1.05", 20, 10, "EUR"), True, VISIBLE),
            case("selected month total exceeded", "policy", only_eur + policy_rows("1", f"case when series.i = 0 then {ABOVE} else 1.05 end", 20, 10, "EUR"), reasons=month),
            case("opposite residuals cannot net monthly", "policy", policy_rows("1000", "1000 + case when series.i % 2 = 0 then 60 else -60 end", 2, 2, "USD"), reasons=month),
            case("USD and EUR limits remain separate", "policy", policy_rows("1", "1.05", 4, 1, "USD") + ";" + policy_rows("1", "0.95", 4, 1, "EUR"), True, VISIBLE),
            case("other currency cannot hide USD daily failure", "policy", policy_rows("1", "1.06", 1, 1, "USD") + ";" + policy_rows("1000", "1000", 1, 1, "EUR"), reasons=day),
            case("unexplained difference at the technical limit", "policy", policy_rows("1", "1.000001", 1, 1, "USD") + unexpected("0.00000001"), True,
                 "select 'technical_limit_changed' from ledger.abgleich_tag where tag = date '2026-10-01' and waehrung = 'USD' "
                 "and (unexplained_difference <> 0.00000001 or differenz <> 0.00000001 or scad_residual <> 0.000001)"),
            case("SCAD policy cannot excuse other daily differences", "policy", policy_rows("1", "1.000001", 1, 1, "USD") + unexpected(BEYOND)),
            case("SCAD policy cannot excuse negative daily differences", "policy", policy_rows("1", "1.000001", 1, 1, "USD") + unexpected("-" + BEYOND)),
        ])
        # A second complete run gives the same sums.
        dbt.build()

    def exclusions(self, temp):
        exclusion = {"eks_cluster": "other-probe-03", "task": "task-observability", "starts_after": "2026-11-19T03:59:59Z",
                     "ends_before": "2026-11-19T15:00:01Z", "grund": "fixture: a probe installation's lines misattributed in one window"}
        empty = Dbt(temp / "exclusions-empty", BASE)
        empty.directory.mkdir()
        empty.build()
        failing = "foreign_scope,missing_scad_parent"
        empty.cases([case("probe row fails when cur_exclusions is empty", "cur",
                          probe_row("probe-obs-1", "other-probe-03", "task-observability", "2026-11-19 04:00:00", "2026-11-19 05:00:00"), reasons=failing)])
        excluded = Dbt(temp / "exclusions-ok", {**BASE, "cur_exclusions": [exclusion]})
        excluded.directory.mkdir()
        excluded.build()
        excluded.cases([
            case("exact exclusion filters only matching probe rows and keeps NULL-tagged own rows", "policy",
                 probe_row("probe-obs-in-start", "other-probe-03", "task-observability", "2026-11-19 04:00:00", "2026-11-19 05:00:00") + ";\n"
                 + probe_row("probe-obs-in-last", "other-probe-03", "task-observability", "2026-11-19 15:00:00", "2026-11-19 16:00:00") + """;
insert into ledger.cur_rows select * replace ('own-null-cluster' as identity_line_item_id,
    timestamp '2026-10-31 05:00:00' as line_item_usage_start_date, timestamp '2026-10-31 06:00:00' as line_item_usage_end_date,
    cast(null as varchar) as eks_cluster, cast(null as varchar) as task, cast(0 as decimal(38, 12)) as line_item_unblended_cost)
from ledger.cur_rows where identity_line_item_id = 'control-plane'""", True,
                 """select 'excluded row leaked into cur_zeilen' from ledger.cur_zeilen where aws_line_id in ('probe-obs-in-start', 'probe-obs-in-last')
union all select 'own null-tagged row dropped' where not exists (select 1 from ledger.cur_zeilen where aws_line_id = 'own-null-cluster')""" + CELL_SUM),
            case("different eks_cluster still fails", "cur", probe_row("probe-other-cluster", "other-probe-04", "task-observability", "2026-11-19 04:00:00", "2026-11-19 05:00:00"), reasons=failing),
            case("different task still fails", "cur", probe_row("probe-other-task", "other-probe-03", "task-other", "2026-11-19 04:00:00", "2026-11-19 05:00:00"), reasons=failing),
            case("timestamp on starts_after still fails", "cur", probe_row("probe-at-start", "other-probe-03", "task-observability", "2026-11-19 03:59:59", "2026-11-19 04:59:59"), reasons=failing),
            case("timestamp on ends_before still fails", "cur", probe_row("probe-at-end", "other-probe-03", "task-observability", "2026-11-19 15:00:01", "2026-11-19 16:00:01"), reasons=failing),
            case("timestamp outside the window still fails", "cur", probe_row("probe-after-window", "other-probe-03", "task-observability", "2026-11-19 17:00:00", "2026-11-19 18:00:00"), reasons=failing),
        ])
        invalid = {
            "window_over_24h": {**exclusion, "starts_after": "2026-11-19T00:00:00Z", "ends_before": "2026-11-20T00:00:01Z"},
            "zero_window": {**exclusion, "starts_after": "2026-11-19T04:00:00Z", "ends_before": "2026-11-19T04:00:00Z"},
            "own_installation": {**exclusion, "eks_cluster": "cell-test"},
            "bad_cluster_chars": {**exclusion, "eks_cluster": "Bad_Cluster"},
            "bad_task_chars": {**exclusion, "task": "t/bad"},
            "empty_grund": {**exclusion, "grund": "  "},
            "tab_in_grund": {**exclusion, "grund": "bad\tcontrol"},
            "del_in_grund": {**exclusion, "grund": "bad\x7fcontrol"},
        }
        for name, entry in invalid.items():
            dbt = Dbt(temp / f"invalid-{name}", {**BASE, "cur_exclusions": [entry]})
            dbt.directory.mkdir()
            self.assertNotEqual(dbt.run("compile", "--select", "cur_zeilen", check=False).returncode, 0, name)

    def layer(self, directory):
        directory.mkdir()
        repo = directory / "deklaration"
        history(repo)
        log = io.StringIO()
        with contextlib.redirect_stderr(log):
            references = bezug.stream_bezug(repo)
        bad = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD~1"], check=True, capture_output=True, text=True).stdout.strip()
        self.assertIn(f"commit {bad} unreadable", log.getvalue())
        # W52: the hour after the one containing the commit, the last change of an hour, first parents only.
        self.assertEqual(sorted(references, key=lambda r: (r["valid_from"], r["stream"], r["board_item"])),
                         sorted(REFERENCES, key=lambda r: (r["valid_from"], r["stream"], r["board_item"])))
        dbt = Dbt(directory, {**LAYER, "stream_bezug": references})
        # The base's own expectations (fixture_expected, cur_identity, compute_corrections) are about the October fixture.
        dbt.build("fixture_expected", "cur_identity", "compute_corrections")
        dbt.cases([
            case("W49 W50 W55: the class of each line", "policy", "select 1", True, LINES),
            case("W51 W52: every part of the statement", "policy", "select 1", True, STATEMENT),
            case("W53: privacy covers the new tables", "privacy", "select 1", True, COVERED),
            case("inter-region transfer on an own-pool instance is network", "policy",
                 "update ledger.cur_rows set line_item_usage_type = 'EUC1-USE1-AWS-Out-Bytes' where identity_line_item_id = 'l-own-transfer-10'",
                 True, LINES),
            case("W53: a statement that differs from the bill is refused", "policy",
                 "update ledger.cur_rows set line_item_unblended_cost = 0.06 where identity_line_item_id = 'l-vol-epsilon-10';"
                 "create table ledger.fixture_events as select * from ledger.kosten_ereignis;"
                 "update ledger.fixture_events set betrag = 0.07 where resource_id = 'vol-epsilon';"
                 "create or replace view ledger.kosten_ereignis as select * from ledger.fixture_events",
                 reasons="daily_reconciliation,statement_differs_from_bill"),
            case("overlapping references are refused", "policy",
                 "create or replace view ledger.stream_bezug as select * from (values ('gamma', 'acme/declarations', cast(40 as bigint), "
                 "timestamp '2026-11-19 09:00:00', cast(null as timestamp)), ('gamma', 'acme/declarations', cast(41 as bigint), "
                 "timestamp '2026-11-20 10:00:00', cast(null as timestamp))) as bezug (stream, board_repo, board_item, valid_from, valid_to)",
                 reasons="overlapping_stream_bezug,statement_differs_from_bill"),
        ])
        bad = Dbt(directory, {**LAYER, "stream_bezug": [{**REFERENCES[0], "board_item": 0}]})
        self.assertNotEqual(bad.run("compile", "--select", "stream_bezug", check=False).returncode, 0)

    def gateway_models(self, directory):
        """Issues #106 & #108: gateway model calls keyed by Stream without Task, nano price table, lineKind breakdown,
        month boundaries, duplicate/unpriced refusals, and dropped legacy agent/session/sandbox columns."""
        directory.mkdir()
        prices = {
            "waehrung": "USD",
            "modelle": {
                "fixture-model-fast": {
                    "inputNano": 300,
                    "cachedInputNano": 30,
                    "outputNano": 500,
                    "quelle": "fixture price list",
                    "datum": "2026-10-01",
                },
            },
        }
        dbt = Dbt(directory, {**LAYER, "stream_bezug": REFERENCES, "model_prices": prices})
        dbt.build("fixture_expected", "cur_identity", "compute_corrections")

        # Insert 3 valid gateway calls on 2026-11-20 without profile_arn and without task:
        # 1) alpha at 10:30Z -> board_item 17: 1_000_000 in (0.30) + 500_000 cached (0.015) + 200_000 out (0.10) = 0.415 USD
        # 2) alpha at 11:30Z -> board_item 23: 500_000 in (0.15) + 0 cached + 100_000 out (0.05) = 0.20 USD
        # 3) beta at 10:45Z -> unreferenced: 100_000 in (0.03) + 0 cached + 20_000 out (0.01) = 0.04 USD
        gw_valid = """
insert into ledger.model_usage
    (invocation_id, occurred_at, profile_arn, factory, cell, stream, task, currency, priced_amount, tokens,
     billing_period, provider, backend, model, response_model, input_tokens, input_inclusive_tokens,
     cached_input_tokens, output_tokens, streaming, http_status)
values
    ('gw-1', '2026-11-20T10:30:00Z', null, 'fixture', 'cell-test', 'alpha', null, null, null, 1700000,
     '2026-11', 'hosted', 'hosted-models', 'fixture-model-fast', 'fixture-model-fast', 1000000, 1500000, 500000, 200000, true, 200),
    ('gw-2', '2026-11-20T11:30:00Z', null, 'fixture', 'cell-test', 'alpha', null, null, null, 600000,
     '2026-11', 'hosted', 'hosted-models', 'fixture-model-fast', 'fixture-model-fast', 500000, 500000, 0, 100000, false, 200),
    ('gw-3', '2026-11-20T10:45:00Z', null, 'fixture', 'cell-test', 'beta', null, null, null, 120000,
     '2026-11', 'hosted', 'hosted-models', 'fixture-model-fast', 'fixture-model-fast', 100000, 100000, 0, 20000, false, 200)
"""
        verify_gw = """
select 'gw alpha 17 wrong' where not exists (
    select 1 from ledger.kosten_bezug_tag
    where tag = date '2026-11-20' and linie = 'board-item' and kosten_art = 'model' and not im_cur
      and stream = 'alpha' and board_repo = 'acme/declarations' and board_item = 17
      and model = 'fixture-model-fast' and waehrung = 'USD'
      and betrag = cast(0.415 as decimal(38, 12))
      and input_tokens = 1000000 and cached_input_tokens = 500000 and output_tokens = 200000 and tokens = 1700000
)
union all
select 'gw alpha 23 wrong' where not exists (
    select 1 from ledger.kosten_bezug_tag
    where tag = date '2026-11-20' and linie = 'board-item' and kosten_art = 'model' and not im_cur
      and stream = 'alpha' and board_item = 23 and betrag = cast(0.20 as decimal(38, 12))
)
union all
select 'gw beta unreferenced wrong' where not exists (
    select 1 from ledger.kosten_bezug_tag
    where tag = date '2026-11-20' and linie = 'unreferenced' and kosten_art = 'model' and not im_cur
      and stream = 'beta' and board_item is null and betrag = cast(0.04 as decimal(38, 12))
)
union all
select 'cloud line kinds wrong' where not exists (
    select 1 from ledger.kosten_bezug_tag where tag = date '2026-11-20' and stream = 'alpha' and board_item = 17 and kosten_art = 'compute' and im_cur and betrag = cast(0.30 as decimal(38, 12))
) or not exists (
    select 1 from ledger.kosten_bezug_tag where tag = date '2026-11-20' and stream = 'alpha' and board_item = 17 and kosten_art = 'volumes' and im_cur and betrag = cast(0.05 as decimal(38, 12))
) or not exists (
    select 1 from ledger.kosten_bezug_tag where tag = date '2026-11-20' and stream = 'alpha' and board_item = 17 and kosten_art = 'snapshots' and im_cur and betrag = cast(0.02 as decimal(38, 12))
)
union all
select 'aws cur reconciliation disturbed by gateway model' from ledger.abgleich_tag
where tag = date '2026-11-20' and (betrag_cur <> cast(5.3942 as decimal(38, 12)) or betrag_ledger <> cast(5.3942 as decimal(38, 12)) or unexplained_difference <> 0)
union all
select 'legacy agent column leaked' from information_schema.columns
where table_schema = 'ledger' and table_name in ('model_aufrufe', 'kosten_bezug_tag', 'kosten_ereignis')
  and lower(column_name) in ('agent', 'agent_uid', 'session_id', 'sandbox_uid')
"""
        dbt.cases([
            case("gateway calls without task priced by table and joined by hour", "policy", gw_valid, True, verify_gw),
            # SF2: fallback to requested model happens ONLY when response_model is null/empty; a non-empty unpriced
            # response_model MUST be refused rather than underpriced under a cheaper requested model.
            case("gateway empty response_model falls back to requested model price", "policy",
                 gw_valid + "; update ledger.model_usage set response_model = '' where invocation_id = 'gw-1'",
                 True, verify_gw),
            case("gateway non-empty unpriced response_model is refused rather than underpriced", "policy",
                 gw_valid + "; update ledger.model_usage set response_model = 'expensive-unpriced' where invocation_id = 'gw-1'",
                 True, """
select 'unpriced response_model not refused' where not exists (
    select 1 from ledger.model_refused_bezug_tag
    where tag = date '2026-11-20' and linie = 'board-item' and stream = 'alpha' and board_item = 17
      and model = 'expensive-unpriced' and refused_calls = 1 and tokens = 1700000
)
union all
select 'unpriced response_model leaked as priced spend' from ledger.kosten_bezug_tag
where tag = date '2026-11-20' and stream = 'alpha' and board_item = 17 and kosten_art = 'model'
union all
select 'unrelated beta affected by unpriced response_model' where not exists (
    select 1 from ledger.kosten_bezug_tag
    where tag = date '2026-11-20' and linie = 'unreferenced' and stream = 'beta' and kosten_art = 'model' and not im_cur
      and betrag = cast(0.04 as decimal(38, 12))
)"""),
            # M3 / Should-Fix: 0-token non-2xx rejected/aborted calls (bogus or empty model) stay auditable without tripping refusal.
            case("gateway 0-token non-2xx rejected/aborted calls admitted cleanly", "policy",
                 gw_valid + """;
insert into ledger.model_usage
    (invocation_id, occurred_at, profile_arn, factory, cell, stream, task, currency, priced_amount, tokens,
     billing_period, provider, backend, model, response_model, input_tokens, input_inclusive_tokens,
     cached_input_tokens, output_tokens, streaming, http_status)
values
    ('gw-rej-400', '2026-11-20T10:31:00Z', null, 'fixture', 'cell-test', 'alpha', null, null, null, 0,
     '2026-11', 'hosted', 'hosted-models', 'bogus-unpriced-model', '', 0, 0, 0, 0, false, 400),
    ('gw-rej-429', '2026-11-20T10:32:00Z', null, 'fixture', 'cell-test', 'alpha', null, null, null, 0,
     '2026-11', 'hosted', 'hosted-models', '', '', 0, 0, 0, 0, false, 429)""",
                 True, verify_gw + " union all select 'rejected leaked to refused' from ledger.model_refused_bezug_tag"),
            # M5: unpriced billable/2xx gateway call emits per-Stream refused line (count+tokens, NEVER zero, NEVER bricks other Streams).
            case("gateway unpriced model emits per-stream refused line without bricking other streams", "policy",
                 gw_valid + """;
insert into ledger.model_usage
    (invocation_id, occurred_at, profile_arn, factory, cell, stream, task, currency, priced_amount, tokens,
     billing_period, provider, backend, model, response_model, input_tokens, input_inclusive_tokens,
     cached_input_tokens, output_tokens, streaming, http_status)
values
    ('gw-unpriced-500', '2026-11-20T10:33:00Z', null, 'fixture', 'cell-test', 'alpha', null, null, null, 50,
     '2026-11', 'hosted', 'hosted-models', 'bogus-unpriced-model', '', 50, 50, 0, 0, false, 500),
    ('gw-unpriced-200', '2026-11-20T10:34:00Z', null, 'fixture', 'cell-test', 'alpha', null, null, null, 100,
     '2026-11', 'hosted', 'hosted-models', 'bogus-unpriced-model', '', 100, 100, 0, 0, false, 200)""",
                 True, verify_gw + """
union all
select 'refused line missing' where not exists (
    select 1 from ledger.model_refused_bezug_tag
    where tag = date '2026-11-20' and linie = 'board-item' and stream = 'alpha' and board_item = 17
      and model = 'bogus-unpriced-model' and refused_calls = 2 and tokens = 150
)
union all
select 'unpriced model leaked as priced zero' from ledger.kosten_bezug_tag where model = 'bogus-unpriced-model'"""),
            # M6: cross-midnight previous-month spill (even >5 min, e.g. 23:40:00Z Oct 31 flushed into Nov) ignored cleanly by Nov.
            case("gateway previous-month spill (>5 min) ignored cleanly by new month", "policy",
                 gw_valid + """;
insert into ledger.model_usage
    (invocation_id, occurred_at, profile_arn, factory, cell, stream, task, currency, priced_amount, tokens,
     billing_period, provider, backend, model, response_model, input_tokens, input_inclusive_tokens,
     cached_input_tokens, output_tokens, streaming, http_status)
values
    ('gw-oct-spill', '2026-10-31T23:40:00Z', null, 'fixture', 'cell-test', 'alpha', null, null, null, 100000,
     '2026-11', 'hosted', 'hosted-models', 'fixture-model-fast', 'fixture-model-fast', 100000, 100000, 0, 0, false, 200)""",
                 True, verify_gw),
            # Should-Fix: large token count does not trigger decimal overflow (500M input tokens * 300 nano = 150.00 USD).
            case("gateway large token count avoids decimal overflow", "policy",
                 gw_valid + """;
insert into ledger.model_usage
    (invocation_id, occurred_at, profile_arn, factory, cell, stream, task, currency, priced_amount, tokens,
     billing_period, provider, backend, model, response_model, input_tokens, input_inclusive_tokens,
     cached_input_tokens, output_tokens, streaming, http_status)
values
    ('gw-big', '2026-11-20T10:35:00Z', null, 'fixture', 'cell-test', 'beta', null, null, null, 500000000,
     '2026-11', 'hosted', 'hosted-models', 'fixture-model-fast', 'fixture-model-fast', 500000000, 500000000, 0, 0, false, 200)""",
                 True, """
select 'big token math wrong' where not exists (
    select 1 from ledger.kosten_bezug_tag
    where tag = date '2026-11-20' and stream = 'beta' and kosten_art = 'model' and not im_cur
      and betrag = cast(150.04 as decimal(38, 12))
)"""),
            # Should-Fix: table-priced gateway model spend appears under betrag_geschaetzt in kosten_task_tag (CUR billed stays in betrag_abgerechnet).
            case("gateway table-priced spend separated into betrag_geschaetzt in kosten_task_tag", "policy",
                 gw_valid, True, """
select 'gateway spend misclassified in kosten_task_tag' where not exists (
    select 1 from ledger.kosten_task_tag
    where tag = date '2026-11-20' and stream = 'alpha' and task = 'unzugeordnet'
      and betrag_geschaetzt = cast(0.615 as decimal(38, 12))
      and betrag_abgerechnet = cast(0.92 as decimal(38, 12))
      and betrag = cast(1.535 as decimal(38, 12))
)"""),
            # Q1: exact byte-identical OTLP retry duplicate collapses to 1 call (counted once, zero refused).
            case("gateway exact identical duplicate invocation_id collapses to single call", "policy",
                 gw_valid + "; insert into ledger.model_usage select * from ledger.model_usage where invocation_id = 'gw-1'",
                 True, verify_gw + " union all select 'exact dup leaked to refused' from ledger.model_refused_bezug_tag"),
            # Q1: conflicting duplicate (same invocation_id, different payload) quarantines affected epic only; other streams stay healthy.
            case("gateway conflicting duplicate invocation_id quarantined per-stream without bricking others", "policy",
                 gw_valid + """;
insert into ledger.model_usage
    (invocation_id, occurred_at, profile_arn, factory, cell, stream, task, currency, priced_amount, tokens,
     billing_period, provider, backend, model, response_model, input_tokens, input_inclusive_tokens,
     cached_input_tokens, output_tokens, streaming, http_status)
values
    ('gw-1', '2026-11-20T10:30:00Z', null, 'fixture', 'cell-test', 'alpha', null, null, null, 2500000,
     '2026-11', 'hosted', 'hosted-models', 'fixture-model-fast', 'fixture-model-fast', 1000000, 1500000, 500000, 999999, true, 200)""",
                 True, """
select 'conflicting dup not quarantined for alpha 17' where not exists (
    select 1 from ledger.model_refused_bezug_tag
    where tag = date '2026-11-20' and linie = 'board-item' and stream = 'alpha' and board_item = 17 and refused_calls = 2
)
union all
select 'conflicting dup leaked into alpha 17 priced spend' from ledger.kosten_bezug_tag
where tag = date '2026-11-20' and stream = 'alpha' and board_item = 17 and kosten_art = 'model'
union all
select 'unrelated beta affected by alpha conflicting dup' where not exists (
    select 1 from ledger.kosten_bezug_tag
    where tag = date '2026-11-20' and linie = 'unreferenced' and stream = 'beta' and kosten_art = 'model' and not im_cur
      and betrag = cast(0.04 as decimal(38, 12))
)"""),
            case("gateway missing stream refused", "model",
                 gw_valid + "; update ledger.model_usage set stream = '' where invocation_id = 'gw-1'",
                 reasons="invalid_model_record"),
            # R3: reserved stream='unzugeordnet' quarantines cleanly in model_refused_bezug_tag without bricking other streams.
            case("gateway unzugeordnet stream quarantined as refused without bricking other streams", "policy",
                 gw_valid + "; update ledger.model_usage set stream = 'unzugeordnet' where invocation_id = 'gw-1'",
                 True, """
select 'unzugeordnet stream not quarantined' where not exists (
    select 1 from ledger.model_refused_bezug_tag
    where tag = date '2026-11-20' and linie = 'unreferenced' and stream = 'unzugeordnet'
      and board_item is null and refused_calls = 1 and tokens = 1700000
)
union all
select 'unzugeordnet stream leaked as priced spend' from ledger.kosten_bezug_tag
where stream = 'unzugeordnet' and kosten_art = 'model'
union all
select 'unrelated beta affected by unzugeordnet stream' where not exists (
    select 1 from ledger.kosten_bezug_tag
    where tag = date '2026-11-20' and linie = 'unreferenced' and stream = 'beta' and kosten_art = 'model' and not im_cur
      and betrag = cast(0.04 as decimal(38, 12))
)"""),
            case("gateway call after month boundary (00:00:00Z next month) refused", "model",
                 gw_valid + "; update ledger.model_usage set occurred_at = '2026-12-01T00:00:00Z' where invocation_id = 'gw-1'",
                 reasons="invalid_model_record"),
            case("gateway negative output tokens refused", "model",
                 gw_valid + "; update ledger.model_usage set output_tokens = -5 where invocation_id = 'gw-1'",
                 reasons="invalid_model_record"),
            case("gateway foreign cell refused", "model",
                 gw_valid + "; update ledger.model_usage set cell = 'other-cell' where invocation_id = 'gw-1'",
                 reasons="invalid_model_record"),
        ])

        # M6: Verify October picks up a >5 min cross-midnight call (23:40:00Z Oct 31) stored in billing_period='2026-11'.
        oct_dir = directory / "oct-tail"
        oct_dir.mkdir()
        oct_dbt = Dbt(oct_dir, {**BASE, "model_prices": prices})
        oct_dbt.build("fixture_expected", "cur_identity", "compute_corrections")
        oct_dbt.cases([
            case("october build picks up 23:40:00Z cross-midnight spill from november partition", "policy", """
insert into ledger.model_usage
    (invocation_id, occurred_at, profile_arn, factory, cell, stream, task, currency, priced_amount, tokens,
     billing_period, provider, backend, model, response_model, input_tokens, input_inclusive_tokens,
     cached_input_tokens, output_tokens, streaming, http_status)
values
    ('gw-oct-spill', '2026-10-31T23:40:00Z', null, 'fixture', 'cell-test', 'alpha', null, null, null, 1000000,
     '2026-11', 'hosted', 'hosted-models', 'fixture-model-fast', 'fixture-model-fast', 1000000, 1000000, 0, 0, false, 200)""",
                 True, """
select 'oct spill missing' where not exists (
    select 1 from ledger.kosten_bezug_tag
    where tag = date '2026-10-31' and stream = 'alpha' and kosten_art = 'model' and not im_cur
      and betrag = cast(0.3 as decimal(38, 12)) and input_tokens = 1000000
)"""),
        ])

        # M3 + M7: Effective-dated mid-month price update never rewrites prior days; var('today') excludes live today calls.
        eff_dir = directory / "eff-prices"
        eff_dir.mkdir()
        eff_prices = {
            "waehrung": "USD",
            "modelle": {
                "fixture-model-fast": [
                    {"inputNano": 300, "cachedInputNano": 30, "outputNano": 500, "datum": "2026-11-10"},
                    {"inputNano": 600, "cachedInputNano": 60, "outputNano": 1000, "datum": "2026-11-20"},
                ],
            },
        }
        eff_dbt = Dbt(eff_dir, {**LAYER, "stream_bezug": REFERENCES, "model_prices": eff_prices, "today": "2026-11-21"})
        eff_dbt.build("fixture_expected", "cur_identity", "compute_corrections")
        eff_dbt.cases([
            case("effective-dated prices preserve history, fall back before earliest datum, and exclude live today traffic", "policy", """
insert into ledger.model_usage
    (invocation_id, occurred_at, profile_arn, factory, cell, stream, task, currency, priced_amount, tokens,
     billing_period, provider, backend, model, response_model, input_tokens, input_inclusive_tokens,
     cached_input_tokens, output_tokens, streaming, http_status)
values
    ('gw-before-eff', '2026-11-05T10:00:00Z', null, 'fixture', 'cell-test', 'alpha', null, null, null, 1000000,
     '2026-11', 'hosted', 'hosted-models', 'fixture-model-fast', 'fixture-model-fast', 1000000, 1000000, 0, 0, false, 200),
    ('gw-old-price', '2026-11-19T10:00:00Z', null, 'fixture', 'cell-test', 'alpha', null, null, null, 1000000,
     '2026-11', 'hosted', 'hosted-models', 'fixture-model-fast', 'fixture-model-fast', 1000000, 1000000, 0, 0, false, 200),
    ('gw-new-price', '2026-11-20T10:30:00Z', null, 'fixture', 'cell-test', 'alpha', null, null, null, 1000000,
     '2026-11', 'hosted', 'hosted-models', 'fixture-model-fast', 'fixture-model-fast', 1000000, 1000000, 0, 0, false, 200),
    ('gw-live-today', '2026-11-21T06:15:00Z', null, 'fixture', 'cell-test', 'alpha', null, null, null, 1000000,
     '2026-11', 'hosted', 'hosted-models', 'fixture-model-fast', 'fixture-model-fast', 1000000, 1000000, 0, 0, false, 200)""",
                 True, """
select 'pre-effective nov 5 call did not fall back to earliest declared price' where not exists (
    select 1 from ledger.kosten_bezug_tag
    where tag = date '2026-11-05' and stream = 'alpha' and kosten_art = 'model' and not im_cur
      and betrag = cast(0.3 as decimal(38, 12))
)
union all
select 'nov 19 rewritten by nov 20 price' where not exists (
    select 1 from ledger.kosten_bezug_tag
    where tag = date '2026-11-19' and stream = 'alpha' and kosten_art = 'model' and not im_cur
      and betrag = cast(0.3 as decimal(38, 12))
)
union all
select 'nov 20 did not use nov 20 price' where not exists (
    select 1 from ledger.kosten_bezug_tag
    where tag = date '2026-11-20' and stream = 'alpha' and kosten_art = 'model' and not im_cur
      and betrag = cast(0.6 as decimal(38, 12))
)
union all
select 'unexpected refusal on effective-dated fallback' from ledger.model_refused_bezug_tag
union all
select 'live today call leaked into model_aufrufe' from ledger.model_aufrufe where invocation_id = 'gw-live-today'"""),
        ])
        for bad_name, bad_prices in {
            "bad_currency": {"waehrung": "GBP", "modelle": prices["modelle"]},
            "negative_nano": {"waehrung": "USD", "modelle": {"m": {"inputNano": -1, "cachedInputNano": 0, "outputNano": 0}}},
            "bad_model_name": {"waehrung": "USD", "modelle": {"bad model": {"inputNano": 1, "cachedInputNano": 0, "outputNano": 0}}},
        }.items():
            bad_dbt = Dbt(directory / f"bad-{bad_name}", {**LAYER, "stream_bezug": REFERENCES, "model_prices": bad_prices})
            bad_dbt.directory.mkdir()
            self.assertNotEqual(bad_dbt.run("compile", "--select", "model_aufrufe", check=False).returncode, 0, bad_name)


if __name__ == "__main__":
    unittest.main()
