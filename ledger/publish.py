"""Daily cost files and statements of one installation from the bounded dbt/Athena run (ledger/README.md).

    python3 publish.py INPUT_JSON WORK_DIRECTORY

Runs in the CronJob kosten/kosten-publisher with its own Pod Identity, from a directory holding ledger/. Publishes only after a
passed build of an unchanged, complete snapshot. Writes per completed UTC day kosten/<factory>/<day>.json (cost per Stream and
Task) and kosten/<factory>/aufstellung/<day>.json (the installation statement of the workspace layer's SPEC.md 9.3), and
refuses a statement whose lines do not sum to the bill.
"""

import base64
import decimal
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

import bezug
import cloud_run as ledger

NAME = re.compile(r"[a-z]([a-z0-9-]*[a-z0-9])?")
CURRENCY = re.compile(r"[A-Z]{3}")
AMOUNT = re.compile(r"-?(0|[1-9][0-9]{0,25})(\.[0-9]{1,12})?")
TOKENS = re.compile(r"0|[1-9][0-9]{0,31}")
INPUT = re.compile(r"(cur|model-usage)/[A-Za-z0-9_./=-]+")
VIEW_AMOUNT = re.compile(r"-?[0-9]{1,26}(\.[0-9]{1,12})?")
MAX_ITEMS = 10000
MAX_INPUTS = 1001
MAX_USAGE_BYTES = 1 << 20
MAX_DAY_BYTES = 8 << 20
EXACT = decimal.Context(prec=80)
COLUMNS = ["tag", "stream", "task", "waehrung", "betrag", "betrag_abgerechnet", "betrag_geschaetzt", "tokens", "snapshot_id"]
QUERY = ("SELECT cast(tag AS varchar) AS tag, stream, task, waehrung, cast(betrag AS varchar) AS betrag, "
         "cast(betrag_abgerechnet AS varchar) AS betrag_abgerechnet, cast(betrag_geschaetzt AS varchar) AS betrag_geschaetzt, "
         "cast(coalesce(tokens, 0) AS varchar) AS tokens, snapshot_id FROM kosten_task_tag "
         "WHERE factory = '{factory}' AND cell = '{cell}' ORDER BY 1, 2, 3, 4")
LINE_COLUMNS = ["tag", "linie", "stream", "board_repo", "board_item", "waehrung", "betrag", "snapshot_id"]
LINE_QUERY = ("SELECT cast(tag AS varchar) AS tag, linie, coalesce(stream, '') AS stream, coalesce(board_repo, '') AS board_repo, "
              "cast(coalesce(board_item, 0) AS varchar) AS board_item, waehrung, cast(sum(betrag) AS varchar) AS betrag, snapshot_id "
              "FROM kosten_bezug_tag WHERE cell = '{cell}' GROUP BY 1, 2, 3, 4, 5, 6, 8 ORDER BY 1, 2, 3, 4, 5, 6")
BILL_COLUMNS = ["tag", "waehrung", "betrag_cur"]
BILL_QUERY = ("SELECT cast(tag AS varchar) AS tag, waehrung, cast(betrag_cur AS varchar) AS betrag_cur FROM abgleich_tag "
              "WHERE cell = '{cell}' ORDER BY 1, 2")
LINES = ("board-item", "unreferenced", "idle", "core-and-zentrale", "network", "fixed", "scad-residual")
TOLERANCE = decimal.Decimal("0.00000001")
# AWS may restate a billing period within two weeks after it ends (unverified; layer SPEC.md U31): rebuild it until then.
RESTATE = timedelta(days=14)
READER = "argocd-deklaration"


def parse_input(path):
    """The installation's input (eingabe.schema.json); binds cloud_run to it and returns the checked cur_exclusions."""
    return ledger.configure(json.loads(Path(path).read_text()))


def months(today):
    """(billing month, provisional) to build on a UTC day: yesterday's month, and the previous one until it is final."""
    first = today.replace(day=1)
    result = {(today - timedelta(days=1)).strftime("%Y-%m")}
    if today <= first + RESTATE:
        result.add((first - timedelta(days=1)).strftime("%Y-%m"))
    return [(month, today < month_end(month) + RESTATE) for month in sorted(result)]


def month_end(month):
    year, number = map(int, month.split("-"))
    return datetime(year + number // 12, number % 12 + 1, 1).date()


def utc(value):
    return datetime.fromisoformat(ledger.timestamp(value))


def absent(error):
    # Without s3:ListBucket on the key S3 answers 403 for a missing object; every key read here lies under a granted prefix.
    return getattr(error, "response", {}).get("Error", {}).get("Code") in ("404", "403", "NoSuchKey", "NotFound", "AccessDenied")


def read_object(s3, key, etag, limit):
    body = s3.get_object(Bucket=ledger.BUCKET, Key=key, IfMatch=etag, ExpectedBucketOwner=ledger.ACCOUNT)["Body"]
    try:
        data = body.read(limit + 1)
    finally:
        body.close()
    if len(data) > limit:
        raise ValueError("source object exceeds its bound")
    return data


def select_snapshot(s3, month):
    """The delivered manifest of the month and its files, or None while AWS has delivered none."""
    key = f"cur/{ledger.EXPORT}/metadata/BILLING_PERIOD={month}/{ledger.EXPORT}-Manifest.json"
    try:
        head = s3.head_object(Bucket=ledger.BUCKET, Key=key, ExpectedBucketOwner=ledger.ACCOUNT)
    except Exception as error:
        if absent(error):
            return None
        raise
    body = read_object(s3, key, head["ETag"], ledger.MAX_MANIFEST)
    variables = ledger.prepare_manifest(body, head["LastModified"])
    prefix = f"s3://{ledger.BUCKET}/"
    data = {}
    for uri in variables["cur_files"]:
        if not uri.startswith(prefix):
            raise ValueError("manifest names a foreign bucket")
        item = s3.head_object(Bucket=ledger.BUCKET, Key=uri[len(prefix):], ExpectedBucketOwner=ledger.ACCOUNT)
        # AWS writes the manifest last; a newer data object belongs to a delivery that is still being written.
        if utc(item["LastModified"]) > utc(head["LastModified"]):
            raise ValueError("export delivery still running")
        data[uri[len(prefix):]] = {"etag": item["ETag"], "last_modified": ledger.timestamp(item["LastModified"]),
                                   "size": item["ContentLength"]}
    snapshot = {"billing_month": month, "manifest_key": key, "manifest_sha256": hashlib.sha256(body).hexdigest(),
                "manifest_etag": head["ETag"], "manifest_last_modified": ledger.timestamp(head["LastModified"]),
                "manifest_size": len(body), "data_objects": data}
    objects = ledger.validate_snapshot(snapshot)
    if (variables["billing_month"], variables["snapshot_id"]) != (month, snapshot["manifest_sha256"]):
        raise ValueError("manifest variables differ from the selected snapshot")
    return snapshot, objects, variables


def usage_inputs(s3, month):
    """Every model usage object of the month the dbt source reads, with the SHA-256 of its bytes."""
    listed = s3.list_objects_v2(Bucket=ledger.BUCKET, Prefix=f"model-usage/BILLING_PERIOD={month}/", MaxKeys=1000,
                                ExpectedBucketOwner=ledger.ACCOUNT)
    if listed.get("IsTruncated"):
        raise ValueError("model usage exceeds this bounded run")
    inputs = []
    for item in listed.get("Contents", []):
        key = item["Key"]
        if not INPUT.fullmatch(key) or not key.endswith(".json") or len(key) > 512 or ".." in key or "//" in key:
            raise ValueError("model usage key outside the reader's contract")
        data = read_object(s3, key, item["ETag"], MAX_USAGE_BYTES)
        inputs.append({"quelle": key, "sha256": hashlib.sha256(data).hexdigest(),
                       "quelleStand": ledger.timestamp(item["LastModified"])})
    return inputs


def check_views(glue):
    # Daily replacement archives one Glue version per view; unlike the one-off job the publisher accepts that history.
    for name in sorted(ledger.VIEWS):
        try:
            table = glue.get_table(CatalogId=ledger.ACCOUNT, DatabaseName=ledger.SCHEMA, Name=name)["Table"]
        except Exception as error:
            if getattr(error, "response", {}).get("Error", {}).get("Code") == "EntityNotFoundException":
                continue
            raise
        if table.get("TableType") != "VIRTUAL_VIEW":
            raise ValueError("existing Ledger target is not a view")


def dbt_build(work, run_id):
    process = subprocess.Popen([sys.executable, ledger.__file__, "--dbt", str(work / "eingabe.json"), str(work), run_id])
    try:
        if process.wait(timeout=1800) != 0:
            raise ValueError("dbt build or data tests failed")
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def query_rows(athena, journal, sql, columns):
    """Rows of one read of the ledger's views, and the AWS time the query completed."""
    # The dbt child counted its submissions in the shared journal; continuing the count keeps each ClientRequestToken new.
    journal.requests = sum(json.loads(line).get("state") == "SUBMITTING" for line in journal.path.read_text().splitlines())
    # The same SQL guard and journal as the dbt child, called directly: the client stays free to settle the child's queries.
    params, context = {"QueryString": sql, "WorkGroup": ledger.WORKGROUP,
                       "QueryExecutionContext": {"Catalog": "AwsDataCatalog", "Database": ledger.SCHEMA},
                       "ResultConfiguration": {"OutputLocation": ledger.RESULTS}}, {}
    journal.before_start(params, context=context)
    started = athena.start_query_execution(**params)
    journal.started(started, context=context)
    query_id = started["QueryExecutionId"]
    deadline = time.monotonic() + 300
    while True:
        query = athena.get_query_execution(QueryExecutionId=query_id)["QueryExecution"]
        journal.observed({"QueryExecution": query})
        if query["Status"]["State"] in ledger.TERMINAL:
            break
        if time.monotonic() > deadline:
            raise ValueError("cost query did not finish")
        time.sleep(2)
    if query["Status"]["State"] != "SUCCEEDED":
        raise ValueError("cost query failed")
    rows = [[cell.get("VarCharValue") for cell in row["Data"]]
            for page in athena.get_paginator("get_query_results").paginate(QueryExecutionId=query_id)
            for row in page["ResultSet"]["Rows"]]
    if not rows or rows[0] != columns:
        raise ValueError("cost query returned another shape")
    return rows[1:], query["Status"]["CompletionDateTime"]


def amount(text):
    if not isinstance(text, str) or not VIEW_AMOUNT.fullmatch(text):
        raise ValueError("view amount is not a Ledger decimal")
    value = EXACT.normalize(decimal.Decimal(text))
    return "0" if value == 0 else format(value, "f")


def check_document(doc):
    items, usage = doc["items"], sum(i["quelle"].startswith("model-usage/") for i in doc["quellen"])
    if not 0 < len(items) <= MAX_ITEMS or not 0 < len(doc["quellen"]) <= MAX_INPUTS:
        raise ValueError("daily cost file outside the reader's limits")
    datetime.strptime(doc["tag"], "%Y-%m-%d")
    seen = set()
    for item in items:
        key = (item["stream"], item["task"], item["waehrung"])
        if (key in seen or not all(isinstance(n, str) and NAME.fullmatch(n) and len(n) <= 63 for n in key[:2])
                or not isinstance(key[2], str) or not CURRENCY.fullmatch(key[2])
                or not isinstance(item["tokens"], str) or not TOKENS.fullmatch(item["tokens"])
                or not all(AMOUNT.fullmatch(item[f]) for f in ("betrag", "betrag_abgerechnet", "betrag_geschaetzt"))):
            raise ValueError("daily cost row identity, tokens or amount invalid")
        seen.add(key)
        billed, estimated = decimal.Decimal(item["betrag_abgerechnet"]), decimal.Decimal(item["betrag_geschaetzt"])
        if EXACT.add(billed, estimated) != decimal.Decimal(item["betrag"]) or estimated != 0 and usage == 0:
            raise ValueError("daily cost amounts or estimate provenance invalid")
    for source in doc["quellen"]:
        if len(source["quelle"]) > 512 or not INPUT.fullmatch(source["quelle"]):
            raise ValueError("daily cost input provenance invalid")


def documents(rows, factory, snapshot, inputs, stand, today):
    """One file per completed UTC day with rows; a day without rows gets none, never zero costs."""
    manifest = {"quelle": snapshot["manifest_key"], "sha256": snapshot["manifest_sha256"],
                "quelleStand": snapshot["manifest_last_modified"]}
    days = {}
    for row in rows:
        if len(row) != len(COLUMNS):
            raise ValueError("cost query row has another shape")
        tag, stream, task, currency, total, billed, estimated, tokens, snapshot_id = row
        if snapshot_id != snapshot["manifest_sha256"]:
            raise ValueError("a view row belongs to another snapshot")
        if not isinstance(tag, str) or tag[:7] != snapshot["billing_month"]:
            raise ValueError("a view row lies outside the billing month")
        if tag >= today:
            continue
        days.setdefault(tag, []).append({"stream": stream, "task": task, "waehrung": currency, "betrag": amount(total),
                                         "betrag_abgerechnet": amount(billed), "betrag_geschaetzt": amount(estimated),
                                         "tokens": tokens})
    result = {}
    for tag, items in sorted(days.items()):
        gap = any("unzugeordnet" in (i["stream"], i["task"]) and decimal.Decimal(i["betrag"]) != 0 for i in items)
        doc = {"version": 1, "factory": factory, "cell": ledger.CELL, "tag": tag, "stand": stand,
               "snapshot_id": snapshot["manifest_sha256"], "quelle_stand": snapshot["manifest_last_modified"],
               "quellen": [manifest, *inputs], "abdeckung": "teilweise" if gap else "unbekannt", "items": items}
        check_document(doc)
        result[tag] = doc
    return result


def statements(lines, bills, snapshot, stand, today, provisional):
    """One installation statement per completed UTC day; refuses a day whose lines differ from the bill's total."""
    days, billed = {}, {}
    for row in bills:
        if len(row) != len(BILL_COLUMNS):
            raise ValueError("bill query row has another shape")
        tag, currency, total = row
        billed.setdefault(tag, {})[currency] = decimal.Decimal(amount(total))
    for row in lines:
        if len(row) != len(LINE_COLUMNS):
            raise ValueError("statement query row has another shape")
        tag, line, stream, repo, item, currency, total, snapshot_id = row
        if snapshot_id != snapshot["manifest_sha256"]:
            raise ValueError("a view row belongs to another snapshot")
        if not isinstance(tag, str) or tag[:7] != snapshot["billing_month"]:
            raise ValueError("a view row lies outside the billing month")
        if line not in LINES or not isinstance(currency, str) or not CURRENCY.fullmatch(currency):
            raise ValueError("statement line or currency invalid")
        days.setdefault(tag, []).append({"linie": line, "stream": stream or None, "board_repo": repo or None,
                                         "board_item": int(item) or None, "waehrung": currency, "betrag": amount(total)})
    result = {}
    for tag in sorted(set(days) | set(billed)):
        if tag >= today:
            continue
        items, bill = days.get(tag, []), billed.get(tag, {})
        sums = {}
        for item in items:
            sums[item["waehrung"]] = EXACT.add(sums.get(item["waehrung"], decimal.Decimal(0)), decimal.Decimal(item["betrag"]))
        if set(sums) != set(bill) or any(abs(sums[c] - bill[c]) > TOLERANCE for c in bill):
            raise ValueError(f"statement of {tag} differs from the bill")
        result[tag] = {"version": 1, "installation": ledger.CELL, "tag": tag, "stand": stand,
                       "snapshot_id": snapshot["manifest_sha256"], "quelle_stand": snapshot["manifest_last_modified"],
                       "provisional": provisional, "rechnung": {c: format(v, "f") for c, v in sorted(bill.items())},
                       "linien": items}
    return result


def current(s3, key):
    try:
        response = s3.get_object(Bucket=ledger.BUCKET, Key=key, ExpectedBucketOwner=ledger.ACCOUNT)
    except Exception as error:
        if absent(error):
            return None, None
        raise
    body = response["Body"]
    try:
        data = body.read(MAX_DAY_BYTES + 1)
    finally:
        body.close()
    try:
        return response["ETag"], json.loads(data)
    except ValueError:
        return response["ETag"], None


def publish(s3, docs):
    """Writes each object whose content without stand changed, conditional on the version just read."""
    written, unchanged = [], []
    for key, doc in sorted(docs.items()):
        etag, existing = current(s3, key)
        if isinstance(existing, dict) and dict(existing, stand=None) == dict(doc, stand=None):
            unchanged.append(key)
            continue
        body = (json.dumps(doc, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
        condition = {"IfMatch": etag} if etag else {"IfNoneMatch": "*"}
        result = s3.put_object(Bucket=ledger.BUCKET, Key=key, Body=body, ContentType="application/json",
                               ExpectedBucketOwner=ledger.ACCOUNT, ChecksumAlgorithm="SHA256",
                               ChecksumSHA256=base64.b64encode(hashlib.sha256(body).digest()).decode(), **condition)
        written.append({"key": key, "version": result.get("VersionId")})
    return written, unchanged


def run_month(clients, work, run_id, month, provisional, references, today, exclusions, build=dbt_build):
    """Builds one billing month and publishes its day files and statements; None while AWS has delivered no manifest."""
    s3, athena = clients["s3"], clients["athena"]
    factory = ledger.FACTORY
    work.mkdir(parents=True, exist_ok=True)
    journal = ledger.QueryJournal(work / "ledger-queries.jsonl", run_id)
    journal.path.touch(exist_ok=False)
    evidence = {"month": month, "provisional": provisional, "status": "failed"}
    try:
        selected = select_snapshot(s3, month)
        if selected is None:
            evidence["status"] = "ausstehend"
            return evidence
        snapshot, objects, variables = selected
        evidence["snapshot"] = snapshot["manifest_sha256"]
        usage = ledger.usage_snapshot(s3, month)
        inputs = usage_inputs(s3, month)
        variables = {**variables, "stream_bezug": references, "cur_exclusions": exclusions}
        (work / "ledger-vars.json").write_text(json.dumps(variables) + "\n")
        build(work, run_id)
        if not ledger.settle_queries(athena, journal, cancel=False):
            raise ValueError("dbt left a query running")
        rows, finished = query_rows(athena, journal, QUERY.format(factory=factory, cell=ledger.CELL), COLUMNS)
        lines, _ = query_rows(athena, journal, LINE_QUERY.format(cell=ledger.CELL), LINE_COLUMNS)
        bills, _ = query_rows(athena, journal, BILL_QUERY.format(cell=ledger.CELL), BILL_COLUMNS)
        queries = ledger.read_queries(journal.path, run_id)
        if not queries or any(item["state"] != "SUCCEEDED" for item in queries.values()):
            raise ValueError("not every query succeeded")
        ledger.check_objects(s3, objects)
        if ledger.usage_snapshot(s3, month) != usage:
            raise ValueError("model usage changed during the run")
        stand = ledger.timestamp(finished)
        docs = {f"kosten/{factory}/{tag}.json": doc
                for tag, doc in documents(rows, factory, snapshot, inputs, stand, today).items()}
        # Every statement is checked against the bill before anything of the month is written.
        docs.update({f"kosten/{factory}/aufstellung/{tag}.json": doc
                     for tag, doc in statements(lines, bills, snapshot, stand, today, provisional).items()})
        evidence["written"], evidence["unchanged"] = publish(s3, docs)
        evidence["status"] = "succeeded"
        return evidence
    finally:
        evidence["queries_terminal"] = ledger.settle_queries(athena, journal, cancel=True)


def clone(url, destination, secrets):
    """A read-only clone of the declaration repository with Argo CD's read token (layer SPEC.md B7; docs/SPEC.md 6.12)."""
    # The bootstrap's read-only account of the declaration repository; its rotation needs no step here, each run reads it anew.
    name = f"fabrik/{ledger.FACTORY}/{ledger.CELL}/argocd/{READER}"
    token = secrets.get_secret_value(SecretId=name)["SecretString"].strip()
    header = "Authorization: Basic " + base64.b64encode(f"{READER}:{token}".encode()).decode()
    environment = {**os.environ, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.extraHeader", "GIT_CONFIG_VALUE_0": header,
                   "GIT_TERMINAL_PROMPT": "0"}
    subprocess.run(["git", "clone", "--quiet", "--single-branch", url, str(destination)], env=environment, check=True,
                   capture_output=True, timeout=300)


class Interrupted(RuntimeError):
    """SIGTERM: the run stops at once, no further month starts."""


def each_month(items, run):
    """Runs every (month, provisional) and keeps going past a failed one: a month that fails writes nothing, so the other
    months still get their files. Returns the evidence of each month and the failed months."""
    evidence, failed = [], []
    for month, provisional in items:
        try:
            evidence.append(run(month, provisional))
        except Interrupted:
            raise
        except Exception as error:
            detail = f": {error}" if isinstance(error, ValueError) else ""
            evidence.append({"month": month, "provisional": provisional, "status": "failed", "error": f"{type(error).__name__}{detail}"})
            failed.append(month)
    return evidence, failed


def main():
    if len(sys.argv) != 3:
        raise ValueError("usage: publish.py INPUT_JSON WORK_DIRECTORY")
    value = json.loads(Path(sys.argv[1]).read_text())
    exclusions = ledger.configure(value)

    def interrupted(signum, _frame):
        raise Interrupted(f"cost publisher interrupted by signal {signum}")

    signal.signal(signal.SIGTERM, interrupted)
    import boto3
    from botocore.config import Config

    session = boto3.Session(region_name=ledger.REGION)
    credentials = session.get_credentials()
    if credentials is None or credentials.method != "container-role":
        raise ValueError("cost publisher requires its Pod Identity")
    config = Config(connect_timeout=3, read_timeout=30, retries={"total_max_attempts": 1})
    if session.client("sts", config=config).get_caller_identity()["Account"] != ledger.ACCOUNT:
        raise ValueError("wrong AWS account")
    now = datetime.now(timezone.utc)
    run_id = "kosten-" + now.strftime("%Y%m%dt%H%M%S")
    work = Path(sys.argv[2]) / run_id
    clients = {name: session.client(name, config=config) for name in ("s3", "athena", "glue", "secretsmanager")}
    ledger.check_workgroup(clients["athena"])
    check_views(clients["glue"])
    clone(value["deklaration"], work / "deklaration", clients["secretsmanager"])
    references = bezug.stream_bezug(work / "deklaration")
    today = now.date()
    evidence = {"task": ledger.TASK, "run_id": run_id, "cur_exclusions_count": len(exclusions), "months": []}
    def run(month, provisional):
        month_work = work / month
        month_work.mkdir(parents=True)
        (month_work / "eingabe.json").write_text(json.dumps(value) + "\n")
        return run_month(clients, month_work, f"{run_id}-{month}", month, provisional, references, today.isoformat(), exclusions)

    try:
        evidence["months"], failed = each_month(months(today), run)
    finally:
        print(json.dumps(evidence, sort_keys=True), flush=True)
    if failed:
        raise ValueError(f"month {', '.join(failed)} failed; every other month is written")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        detail = f": {error}" if isinstance(error, ValueError) else ""
        print(f"Cost publisher failed: {type(error).__name__}{detail}", file=sys.stderr)
        sys.exit(1)
