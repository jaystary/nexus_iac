"""Daily cost files, statements, and month-to-date epic spend of one installation from the bounded dbt/Athena run (ledger/README.md).

    python3 publish.py INPUT_JSON WORK_DIRECTORY

Runs in the CronJob kosten/kosten-publisher with its own Pod Identity, from a directory holding ledger/. Publishes only after a
passed build of an unchanged, complete snapshot. Writes per completed UTC day:
- kosten/<factory>/<day>.json (cost per Stream and Task),
- kosten/<factory>/aufstellung/<day>.json (the installation statement of the workspace layer's SPEC.md 9.3),
- kosten/<factory>/aufstellung/workspace-cost-statement/<day>.json (workspace-cost-statement/v1 daily epic rows),
and per billing month:
- kosten/<factory>/aufstellung/mtd/<month>.json (workspace-epic-spend/v1 exact integer-cent sum of completed days),
plus single-writer handoff of the current UTC month's workspace-epic-spend/v1 into ConfigMap/kosten/workspace-epic-spend
(data["mtd.json"]) so workspace-controller reads MTD epic spend without holding cloud credentials.
"""

import base64
import calendar
import decimal
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import signal
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request

import bezug
import cloud_run as ledger
import privacy_gen

NAME = re.compile(r"[a-z]([a-z0-9-]*[a-z0-9])?")
TASK = re.compile(r"[A-Za-z0-9._:/#-]{1,128}")
CURRENCY = re.compile(r"[A-Z]{3}")
AMOUNT = re.compile(r"-?(0|[1-9][0-9]{0,25})(\.[0-9]{1,12})?")
TOKENS = re.compile(r"0|[1-9][0-9]{0,31}")
INPUT = re.compile(r"(cur|model-usage)/[A-Za-z0-9_./=-]+")
VIEW_AMOUNT = re.compile(r"-?[0-9]{1,26}(\.[0-9]{1,12})?")
MAX_ITEMS = 10000
MAX_INPUTS = 1001
MAX_USAGE_BYTES = 1 << 20
MAX_DAY_BYTES = 8 << 20
MAX_CONFIGMAP_BYTES = 900_000
EXACT = decimal.Context(prec=80)
COLUMNS = ["tag", "stream", "task", "waehrung", "betrag", "betrag_abgerechnet", "betrag_geschaetzt", "tokens", "snapshot_id"]
QUERY = ("SELECT cast(tag AS varchar) AS tag, stream, task, waehrung, cast(betrag AS varchar) AS betrag, "
         "cast(betrag_abgerechnet AS varchar) AS betrag_abgerechnet, cast(betrag_geschaetzt AS varchar) AS betrag_geschaetzt, "
         "cast(coalesce(tokens, 0) AS varchar) AS tokens, snapshot_id FROM kosten_task_tag "
         "WHERE factory = '{factory}' AND cell = '{cell}' ORDER BY 1, 2, 3, 4")
LINE_COLUMNS = [
    "tag", "linie", "kosten_art", "im_cur", "stream", "board_repo", "board_item",
    "model", "waehrung", "betrag", "input_tokens", "cached_input_tokens",
    "output_tokens", "tokens", "snapshot_id",
]
LINE_QUERY = (
    "SELECT cast(tag AS varchar) AS tag, linie, coalesce(kosten_art, '') AS kosten_art, "
    "CASE WHEN im_cur THEN 'true' ELSE 'false' END AS im_cur, "
    "coalesce(stream, '') AS stream, coalesce(board_repo, '') AS board_repo, "
    "cast(coalesce(board_item, 0) AS varchar) AS board_item, coalesce(model, '') AS model, "
    "waehrung, cast(sum(betrag) AS varchar) AS betrag, "
    "cast(coalesce(sum(input_tokens), 0) AS varchar) AS input_tokens, "
    "cast(coalesce(sum(cached_input_tokens), 0) AS varchar) AS cached_input_tokens, "
    "cast(coalesce(sum(output_tokens), 0) AS varchar) AS output_tokens, "
    "cast(coalesce(sum(tokens), 0) AS varchar) AS tokens, snapshot_id "
    "FROM kosten_bezug_tag WHERE cell = '{cell}' "
    "GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9, 15 "
    "ORDER BY 1, 2, 3, 4, 5, 6, 7, 8, 9"
)
BILL_COLUMNS = ["tag", "waehrung", "betrag_cur"]
BILL_QUERY = ("SELECT cast(tag AS varchar) AS tag, waehrung, cast(betrag_cur AS varchar) AS betrag_cur FROM abgleich_tag "
              "WHERE cell = '{cell}' ORDER BY 1, 2")
PROVIDER_COLUMNS = ["provider", "waehrung", "betrag"]
PROVIDER_QUERY = (
    "SELECT provider, waehrung, cast(sum(priced_amount) AS varchar) AS betrag "
    "FROM model_aufrufe WHERE cell = '{cell}' AND is_gateway AND is_priced "
    "AND NOT is_refused AND NOT is_zero_token_rejected AND NOT is_prev_month_spill "
    "AND cast(date_trunc('day', ts) AS date) < date '{today}' "
    "GROUP BY 1, 2 ORDER BY 1, 2"
)
REFUSED_COLUMNS = [
    "tag", "linie", "stream", "board_repo", "board_item", "model",
    "refused_calls", "input_tokens", "cached_input_tokens", "output_tokens", "tokens", "snapshot_id",
]
REFUSED_QUERY = (
    "SELECT cast(tag AS varchar) AS tag, linie, stream, "
    "coalesce(board_repo, '') AS board_repo, cast(coalesce(board_item, 0) AS varchar) AS board_item, "
    "coalesce(model, '') AS model, cast(refused_calls AS varchar) AS refused_calls, "
    "cast(coalesce(input_tokens, 0) AS varchar) AS input_tokens, "
    "cast(coalesce(cached_input_tokens, 0) AS varchar) AS cached_input_tokens, "
    "cast(coalesce(output_tokens, 0) AS varchar) AS output_tokens, "
    "cast(coalesce(tokens, 0) AS varchar) AS tokens, snapshot_id "
    "FROM model_refused_bezug_tag WHERE cell = '{cell}' "
    "ORDER BY 1, 2, 3, 4, 5, 6"
)
LINES = ("board-item", "unreferenced", "idle", "core-and-zentrale", "network", "fixed", "scad-residual")
OVERHEAD_LINES = ("idle", "core-and-zentrale", "network", "fixed", "scad-residual")
LINE_KINDS = ("compute", "volumes", "snapshots", "model")
TOLERANCE = decimal.Decimal("0.00000001")
# AWS may restate a billing period within two weeks after it ends (unverified; layer SPEC.md U31): rebuild it until then.
RESTATE = timedelta(days=14)
READER = "argocd-deklaration"
SPEND_CONFIGMAP_NAMESPACE = "kosten"
SPEND_CONFIGMAP_NAME = "workspace-epic-spend"
SPEND_CONFIGMAP_KEY = "mtd.json"
SA_TOKEN_PATH = Path("/var/run/secrets/kubernetes.io/serviceaccount/token")
SA_CA_PATH = Path("/var/run/secrets/kubernetes.io/serviceaccount/ca.crt")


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


def month_close_day(month):
    """Exact calendar last day of billing month YYYY-MM (e.g. '2026-11' -> '2026-11-30') for month-close FX."""
    year, number = map(int, month.split("-"))
    last_day = calendar.monthrange(year, number)[1]
    return f"{year:04d}-{number:02d}-{last_day:02d}"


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


def usage_provenance(usage):
    """Single aggregate provenance entry for model usage objects in quellen (avoids the 1,000-object wall)."""
    if not usage or usage.get("objects", 0) == 0:
        return []
    prefix = usage["prefix"]
    if not INPUT.fullmatch(prefix) or len(prefix) > 512 or ".." in prefix or "//" in prefix:
        raise ValueError("model usage prefix outside the reader's contract")
    return [{
        "quelle": prefix,
        "sha256": usage["sha256"],
        "quelleStand": usage["latest_modified"],
        "objekte": int(usage["objects"]),
    }]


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


def convert_amount(value, source_currency, target_currency, fx=None, as_of_date=None):
    """Deterministic effective-dated currency conversion; fails closed when no declared wechselkurs applies on as_of_date."""
    if source_currency == target_currency:
        return value
    active = ledger.active_fx(fx, as_of_date=as_of_date)
    if active is None or active.get("von") != source_currency or active.get("nach") != target_currency:
        raise ValueError(f"cannot convert {source_currency} to {target_currency} on {as_of_date or 'latest'} without a declared wechselkurs")
    return EXACT.multiply(value, decimal.Decimal(str(active["kurs"])))


def to_cents(value):
    """Deterministic ROUND_HALF_UP integer cents (symmetric away from zero for negative credits/refunds)."""
    return int(EXACT.multiply(value, decimal.Decimal(100)).quantize(decimal.Decimal("1"), rounding=decimal.ROUND_HALF_UP))


def to_cents_ceil(value):
    """Conservative upward integer cents (ROUND_CEILING) for monthly budget enforcement so sub-cent spend never evades caps."""
    return int(EXACT.multiply(value, decimal.Decimal(100)).quantize(decimal.Decimal("1"), rounding=decimal.ROUND_CEILING))


def check_document(doc):
    items, usage = doc["items"], sum(i["quelle"].startswith("model-usage/") for i in doc["quellen"])
    if not 0 < len(items) <= MAX_ITEMS or not 0 < len(doc["quellen"]) <= MAX_INPUTS:
        raise ValueError("daily cost file outside the reader's limits")
    datetime.strptime(doc["tag"], "%Y-%m-%d")
    seen = set()
    for item in items:
        key = (item["stream"], item["task"], item["waehrung"])
        if (key in seen
                or not isinstance(key[0], str) or not NAME.fullmatch(key[0]) or len(key[0]) > 63
                or not isinstance(key[1], str) or not TASK.fullmatch(key[1])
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


def statements(lines, bills, snapshot, stand, today, provisional, refused_rows=None):
    """One installation statement per completed UTC day; refuses a day whose cloud lines differ from the bill's total."""
    days, billed, refused_by_day = {}, {}, {}
    for row in bills:
        if len(row) != len(BILL_COLUMNS):
            raise ValueError("bill query row has another shape")
        tag, currency, total = row
        billed.setdefault(tag, {})[currency] = decimal.Decimal(amount(total))
    for row in lines:
        if len(row) != len(LINE_COLUMNS):
            raise ValueError("statement query row has another shape")
        (tag, line, kosten_art, im_cur_raw, stream, repo, item, model_name, currency, total,
         in_tok, cached_tok, out_tok, tok, snapshot_id) = row
        if snapshot_id != snapshot["manifest_sha256"]:
            raise ValueError("a view row belongs to another snapshot")
        if not isinstance(tag, str) or tag[:7] != snapshot["billing_month"]:
            raise ValueError("a view row lies outside the billing month")
        if line not in LINES or not isinstance(currency, str) or not CURRENCY.fullmatch(currency):
            raise ValueError("statement line or currency invalid")
        if im_cur_raw not in ("true", "false"):
            raise ValueError("statement im_cur flag invalid")
        im_cur = im_cur_raw == "true"
        if kosten_art and kosten_art not in LINE_KINDS:
            raise ValueError("statement kosten_art invalid")
        if line == "board-item" and kosten_art not in LINE_KINDS:
            raise ValueError("board-item statement line requires kosten_art")
        if not all(isinstance(t, str) and TOKENS.fullmatch(t) for t in (in_tok, cached_tok, out_tok, tok)):
            raise ValueError("statement token counts invalid")
        entry = {
            "linie": line,
            "stream": stream or None,
            "board_repo": repo or None,
            "board_item": int(item) or None,
            "waehrung": currency,
            "betrag": amount(total),
            "im_cur": im_cur,
        }
        if kosten_art:
            entry["kosten_art"] = kosten_art
        if kosten_art == "model":
            if model_name:
                entry["model"] = model_name
            entry["input_tokens"] = int(in_tok)
            entry["cached_input_tokens"] = int(cached_tok)
            entry["output_tokens"] = int(out_tok)
            entry["tokens"] = int(tok)
        days.setdefault(tag, []).append(entry)
    for row in (refused_rows or []):
        if len(row) != len(REFUSED_COLUMNS):
            raise ValueError("refused query row has another shape")
        (tag, line, stream, repo, item, model_name, calls, in_tok, cached_tok, out_tok, tok, snapshot_id) = row
        if snapshot_id != snapshot["manifest_sha256"]:
            raise ValueError("a refused view row belongs to another snapshot")
        if not isinstance(tag, str) or tag[:7] != snapshot["billing_month"]:
            raise ValueError("a refused view row lies outside the billing month")
        if line not in ("board-item", "unreferenced") or not stream:
            raise ValueError("refused statement line or stream invalid")
        if not all(isinstance(t, str) and TOKENS.fullmatch(t) for t in (calls, in_tok, cached_tok, out_tok, tok)) or int(calls) < 1:
            raise ValueError("refused statement counts invalid")
        ref_entry = {
            "linie": line,
            "stream": stream,
            "board_repo": repo or None,
            "board_item": int(item) or None,
            "model": model_name or None,
            "calls": int(calls),
            "input_tokens": int(in_tok),
            "cached_input_tokens": int(cached_tok),
            "output_tokens": int(out_tok),
            "tokens": int(tok),
        }
        refused_by_day.setdefault(tag, []).append(ref_entry)
    result = {}
    for tag in sorted(set(days) | set(billed) | set(refused_by_day)):
        if tag >= today:
            continue
        items, bill, day_refused = days.get(tag, []), billed.get(tag, {}), refused_by_day.get(tag, [])
        cloud_sums, model_sums = {}, {}
        for item in items:
            target = cloud_sums if item["im_cur"] else model_sums
            target[item["waehrung"]] = EXACT.add(target.get(item["waehrung"], decimal.Decimal(0)), decimal.Decimal(item["betrag"]))
        if set(cloud_sums) != set(bill) or any(abs(cloud_sums[c] - bill[c]) > TOLERANCE for c in bill):
            raise ValueError(f"statement of {tag} differs from the bill")
        doc = {
            "version": 1,
            "installation": ledger.CELL,
            "tag": tag,
            "stand": stand,
            "snapshot_id": snapshot["manifest_sha256"],
            "quelle_stand": snapshot["manifest_last_modified"],
            "provisional": provisional,
            "rechnung": {c: format(v, "f") for c, v in sorted(bill.items())},
            "linien": items,
        }
        if model_sums:
            doc["modell_kosten"] = {
                c: "0" if v == 0 else format(EXACT.normalize(v), "f")
                for c, v in sorted(model_sums.items())
            }
        if day_refused:
            doc["refused"] = day_refused
        result[tag] = doc
    return result


def workspace_cost_statements(statement_docs, snapshot, provisional, target_currency="USD", fx=None):
    """Daily workspace-cost-statement/v1 epic projections (zero PSP/Kostenstelle/person fields, ROUND_HALF_UP integer cents)."""
    if target_currency not in ledger.CURRENCIES:
        raise ValueError("target currency must be USD or EUR")
    month = snapshot["billing_month"]
    result = {}
    for tag, doc in sorted(statement_docs.items()):
        if not tag.startswith(f"{month}-"):
            raise ValueError(f"statement date {tag} lies outside billing month {month}")
        grouped = {}
        for item in doc["linien"]:
            if item["linie"] != "board-item":
                continue
            repo, board_item, workspace, kind = item["board_repo"], item["board_item"], item["stream"], item.get("kosten_art")
            if not repo or not isinstance(board_item, int) or board_item < 1 or not workspace or kind not in LINE_KINDS:
                raise ValueError("board-item line missing repo, item, workspace or kosten_art")
            model_name = item.get("model", "") if kind == "model" else ""
            converted = convert_amount(decimal.Decimal(item["betrag"]), item["waehrung"], target_currency, fx, as_of_date=tag)
            key = (repo, board_item, workspace, kind, model_name)
            acc = grouped.setdefault(key, {"amount": decimal.Decimal(0), "in": 0, "cached": 0, "out": 0})
            acc["amount"] = EXACT.add(acc["amount"], converted)
            if kind == "model":
                acc["in"] += int(item.get("input_tokens", 0))
                acc["cached"] += int(item.get("cached_input_tokens", 0))
                acc["out"] += int(item.get("output_tokens", 0))
        rows = []
        for (repo, board_item, workspace, kind, model_name), acc in sorted(grouped.items()):
            cents = to_cents(acc["amount"])
            ref_suffix = f":{model_name}" if model_name else ""
            row = {
                "boardRepo": repo,
                "boardItem": board_item,
                "workspace": workspace,
                "lineKind": kind,
                "amountCents": cents,
                "currency": target_currency,
                "date": tag,
                "lineRef": f"{tag}:{repo}#{board_item}:{workspace}:{kind}{ref_suffix}",
            }
            if kind == "model" and model_name:
                row["model"] = model_name
                row["inputTokens"] = acc["in"]
                row["cachedInputTokens"] = acc["cached"]
                row["outputTokens"] = acc["out"]
            if cents < 0:
                row["isCredit"] = True
            rows.append(row)
        ws_refused = []
        for ref_item in doc.get("refused", []):
            if ref_item["linie"] != "board-item":
                continue
            repo, board_item, workspace = ref_item["board_repo"], ref_item["board_item"], ref_item["stream"]
            if not repo or not isinstance(board_item, int) or board_item < 1 or not workspace:
                raise ValueError("board-item refused line missing repo, item, or workspace")
            ws_refused.append({
                "boardRepo": repo,
                "boardItem": board_item,
                "workspace": workspace,
                "model": ref_item.get("model") or "",
                "calls": int(ref_item["calls"]),
                "inputTokens": int(ref_item["input_tokens"]),
                "cachedInputTokens": int(ref_item["cached_input_tokens"]),
                "outputTokens": int(ref_item["output_tokens"]),
                "date": tag,
            })
        rows_digest = hashlib.sha256(
            json.dumps({"rows": rows, "refused": ws_refused}, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:32]
        out_doc = {
            "schema": "workspace-cost-statement/v1",
            "month": month,
            "date": tag,
            "statementRef": f"{tag}:{snapshot['manifest_sha256'][:16]}:{rows_digest}",
            "provisional": provisional,
            "rows": rows,
        }
        if ws_refused:
            out_doc["refused"] = ws_refused
        result[tag] = out_doc
    return result


def export_exchange_rate(fx, as_of_date=None):
    """Normalizes the active effective-dated manifest wechselkurs into the English wire representation."""
    active = ledger.active_fx(fx, as_of_date=as_of_date)
    if active is None:
        return None
    return {
        "from": active["von"],
        "to": active["nach"],
        "rate": active["kurs"],
        "source": active["quelle"],
        "date": active["datum"],
    }


def export_price_table(prices, target_currency, fx=None, as_of_date=None):
    """Exports the active model price table in English wire keys and target_currency (ROUND_CEILING under FX so caps never overshoot)."""
    if prices is None:
        return None
    source_currency = prices["waehrung"]
    models_out = {}
    for model_name, raw_entry in sorted(prices["modelle"].items()):
        entry = ledger.active_model_price(raw_entry, as_of_date=as_of_date)
        if entry is None:
            continue
        converted = {}
        for k in ("inputNano", "cachedInputNano", "outputNano"):
            raw = decimal.Decimal(entry[k])
            if source_currency != target_currency:
                raw = convert_amount(raw, source_currency, target_currency, fx, as_of_date=as_of_date)
                converted[k] = int(raw.quantize(decimal.Decimal("1"), rounding=decimal.ROUND_CEILING))
            else:
                converted[k] = int(entry[k])
        models_out[model_name] = {
            **converted,
            "source": entry["quelle"],
            "date": entry["datum"],
        }
    return {"currency": target_currency, "models": models_out}


def provider_comparison(provider_rows, invoices, month, target_currency="USD", fx=None):
    """Compares declared monthly external model provider invoices against table-priced gateway model spend (informational only)."""
    relevant = [inv for inv in (invoices or []) if inv["monat"] == month]
    if not relevant:
        return []
    totals = {}
    for row in provider_rows:
        if len(row) != len(PROVIDER_COLUMNS):
            raise ValueError("provider total query row has another shape")
        provider, currency, total = row
        converted = convert_amount(decimal.Decimal(amount(total)), currency, target_currency, fx)
        totals[provider] = EXACT.add(totals.get(provider, decimal.Decimal(0)), converted)
    out = []
    for inv in sorted(relevant, key=lambda x: x["provider"]):
        invoiced = convert_amount(decimal.Decimal(inv["betrag"]), inv["waehrung"], target_currency, fx, as_of_date=inv["datum"])
        invoiced_cents = to_cents(invoiced)
        table_priced_cents = to_cents(totals.get(inv["provider"], decimal.Decimal(0)))
        delta_cents = invoiced_cents - table_priced_cents
        out.append({
            "provider": inv["provider"],
            "month": month,
            "currency": target_currency,
            "invoicedCents": invoiced_cents,
            "tablePricedCents": table_priced_cents,
            "deltaCents": delta_cents,
            "source": inv["quelle"],
            "date": inv["datum"],
        })
    return out


def mtd_epic_spend(daily_statements, month, target_currency, stand, provisional, snapshot_id=None,
                   fx=None, prices=None, provider_comp=None, source_statements=None, checked_at=None, as_of_date=None):
    """Month-to-date epic spend (workspace-epic-spend/v1).

    When source_statements (exact decimal day statements) are passed, accumulates exact converted decimals per
    (epic, lineKind) across the month and rounds each epic kind ONCE upwards (ROUND_CEILING) so sub-cent spend
    across many days never evades monthly budget caps. Refused (unpriced) gateway calls flag only the affected
    epic with complete=false and refusedCalls>0 so workspace-controller fails closed for that epic only.
    """
    if target_currency not in ledger.CURRENCIES:
        raise ValueError("target currency must be USD or EUR")
    if not ledger.MONTH_PATTERN.fullmatch(month):
        raise ValueError("invalid billing month")
    epics_map = {}

    def _entry(repo, item):
        return epics_map.setdefault(
            (repo, item),
            {
                "workspaces": set(),
                "byKindCents": {k: 0 for k in LINE_KINDS},
                "byKindExact": {k: decimal.Decimal(0) for k in LINE_KINDS},
                "tokens": {"input": 0, "cached": 0, "output": 0},
                "refusedCalls": 0,
            },
        )

    use_exact = source_statements is not None
    unreferenced_refused = 0
    for tag, doc in sorted(daily_statements.items()):
        if not tag.startswith(f"{month}-") or doc.get("month") != month or doc.get("date") != tag:
            raise ValueError(f"daily statement {tag} does not match month {month}")
        for row in doc.get("rows", []):
            if row.get("currency") != target_currency:
                raise ValueError(f"daily statement row currency {row.get('currency')} differs from {target_currency}")
            kind = row.get("lineKind")
            cents = row.get("amountCents")
            if kind not in LINE_KINDS or isinstance(cents, bool) or not isinstance(cents, int):
                raise ValueError("daily statement row lineKind or amountCents invalid")
            entry = _entry(row["boardRepo"], row["boardItem"])
            entry["workspaces"].add(row["workspace"])
            entry["byKindCents"][kind] += cents
            if kind == "model":
                entry["tokens"]["input"] += int(row.get("inputTokens", 0))
                entry["tokens"]["cached"] += int(row.get("cachedInputTokens", 0))
                entry["tokens"]["output"] += int(row.get("outputTokens", 0))
        for ref_row in doc.get("refused", []):
            entry = _entry(ref_row["boardRepo"], ref_row["boardItem"])
            entry["workspaces"].add(ref_row["workspace"])
            entry["refusedCalls"] += int(ref_row["calls"])

    if use_exact:
        for tag, sdoc in sorted(source_statements.items()):
            if not tag.startswith(f"{month}-"):
                raise ValueError(f"source statement {tag} does not match month {month}")
            for item in sdoc.get("linien", []):
                if item["linie"] != "board-item":
                    continue
                kind = item.get("kosten_art")
                if kind not in LINE_KINDS:
                    raise ValueError("source statement board-item missing kosten_art")
                converted = convert_amount(decimal.Decimal(item["betrag"]), item["waehrung"], target_currency, fx, as_of_date=tag)
                entry = _entry(item["board_repo"], item["board_item"])
                entry["workspaces"].add(item["stream"])
                entry["byKindExact"][kind] = EXACT.add(entry["byKindExact"][kind], converted)
            for ref_item in sdoc.get("refused", []):
                if ref_item["linie"] == "unreferenced":
                    unreferenced_refused += int(ref_item["calls"])

    epics = []
    totals_by_kind = {k: 0 for k in LINE_KINDS}
    totals_tokens = {"input": 0, "cached": 0, "output": 0}
    total_refused_calls = unreferenced_refused
    for (repo, item), entry in sorted(epics_map.items()):
        if use_exact:
            bk = {k: to_cents_ceil(entry["byKindExact"][k]) for k in LINE_KINDS}
        else:
            bk = {k: entry["byKindCents"][k] for k in LINE_KINDS}
        for k in LINE_KINDS:
            totals_by_kind[k] += bk[k]
        tok = entry["tokens"]
        totals_tokens["input"] += tok["input"]
        totals_tokens["cached"] += tok["cached"]
        totals_tokens["output"] += tok["output"]
        ref_calls = entry["refusedCalls"]
        total_refused_calls += ref_calls
        epic_obj = {
            "boardRepo": repo,
            "boardItem": item,
            "workspaces": sorted(entry["workspaces"]),
            "computeCents": bk["compute"],
            "volumesCents": bk["volumes"],
            "snapshotsCents": bk["snapshots"],
            "modelCents": bk["model"],
            "totalCents": bk["compute"] + bk["volumes"] + bk["snapshots"] + bk["model"],
            "inputTokens": tok["input"],
            "cachedInputTokens": tok["cached"],
            "outputTokens": tok["output"],
            "complete": ref_calls == 0,
            "refusedCalls": ref_calls,
        }
        epics.append(epic_obj)
    mtd_total_cents = sum(e["totalCents"] for e in epics)
    if mtd_total_cents != sum(totals_by_kind.values()):
        raise ValueError("MTD epic spend sum differs from kind totals")
    daily_sum_cents = sum(
        entry["byKindCents"][k] for entry in epics_map.values() for k in LINE_KINDS
    )
    # Signed budget-enforcement rounding delta (monthly ROUND_CEILING minus sum of daily ROUND_HALF_UP):
    # can be negative (e.g., 10 daily rows of 0.5c -> daily sum 10c vs monthly ceil(5.0c)=5c -> -5c)
    # and is strictly excluded from financial P&L / billed & effective cost totals.
    mtd_ceil_delta_cent = mtd_total_cents - daily_sum_cents
    through_date = max(daily_statements) if daily_statements else None
    active_date = as_of_date or through_date
    doc = {
        "schema": "workspace-epic-spend/v1",
        "installation": ledger.CELL,
        "factory": ledger.FACTORY,
        "month": month,
        "currency": target_currency,
        "asOf": stand,
        "checkedAt": checked_at or stand,
        "throughDate": through_date,
        "billThrough": through_date,
        "provisional": provisional,
        "snapshotId": snapshot_id,
        "complete": total_refused_calls == 0,
        "refusedCalls": total_refused_calls,
        "computeCents": totals_by_kind["compute"],
        "volumesCents": totals_by_kind["volumes"],
        "snapshotsCents": totals_by_kind["snapshots"],
        "modelCents": totals_by_kind["model"],
        "totalCents": mtd_total_cents,
        "mtdCeilDeltaCents": mtd_ceil_delta_cent,
        "mtd_ceil_delta_cent": mtd_ceil_delta_cent,
        "inputTokens": totals_tokens["input"],
        "cachedInputTokens": totals_tokens["cached"],
        "outputTokens": totals_tokens["output"],
        "epics": epics,
    }
    if fx is not None:
        exported_fx = export_exchange_rate(fx, as_of_date=active_date)
        if exported_fx is not None:
            doc["exchangeRate"] = exported_fx
    if prices is not None:
        doc["priceTable"] = export_price_table(prices, target_currency, fx, as_of_date=active_date)
    if provider_comp:
        doc["providerComparison"] = provider_comp
    privacy_gen.scan_json_privacy(doc)
    return doc


def aufstellung_manifest(
    month,
    factory,
    day_statements,
    ws_statements,
    mtd_doc,
    snapshot,
    stand,
    provisional,
    target_currency="USD",
    fx=None,
    as_of_date=None,
):
    """Builds per-month ``kosten/<factory>/aufstellung/manifest/<YYYY-MM>.json`` reconciling billed/effective costs,
    per-linie totals, shared overhead, signed ``mtd_ceil_delta_cent`` (budget artifact excluded from P&L), signed
    ``kursdifferenz_cent`` (daily FX vs billing-month-end close FX), and vendored privacy policy SHA-256."""
    privacy_gen.verify_vendor_policy_digest()
    if target_currency not in ledger.CURRENCIES:
        raise ValueError("target currency must be USD or EUR")
    if not ledger.MONTH_PATTERN.fullmatch(month):
        raise ValueError("invalid billing month")

    through_date = max(day_statements) if day_statements else None
    # Always look up month-close FX as of the billing month's calendar last day so restatement rebuilds
    # in month+1 never shift historical month kursdifferenz to month+1's exchange rate.
    close_date = month_close_day(month)
    month_billed_exact = decimal.Decimal(0)
    month_effective_exact = decimal.Decimal(0)
    month_close_fx_exact = decimal.Decimal(0)
    month_ai_model_exact = decimal.Decimal(0)
    month_overhead_exact = {k: decimal.Decimal(0) for k in OVERHEAD_LINES}
    month_by_line = {}
    days_out = []

    for tag, sdoc in sorted(day_statements.items()):
        if not tag.startswith(f"{month}-"):
            raise ValueError(f"statement date {tag} lies outside billing month {month}")
        day_billed = decimal.Decimal(0)
        day_effective = decimal.Decimal(0)
        day_ai_model = decimal.Decimal(0)
        day_overhead = {k: decimal.Decimal(0) for k in OVERHEAD_LINES}
        for item in sdoc.get("linien", []):
            raw_val = decimal.Decimal(item["betrag"])
            src_cur = item["waehrung"]
            conv_daily = convert_amount(raw_val, src_cur, target_currency, fx, as_of_date=tag)
            conv_close = convert_amount(raw_val, src_cur, target_currency, fx, as_of_date=close_date)
            day_effective = EXACT.add(day_effective, conv_daily)
            month_close_fx_exact = EXACT.add(month_close_fx_exact, conv_close)
            if item.get("im_cur"):
                day_billed = EXACT.add(day_billed, conv_daily)
            if item.get("kosten_art") == "model":
                day_ai_model = EXACT.add(day_ai_model, conv_daily)
            linie = item.get("linie")
            if linie in day_overhead:
                day_overhead[linie] = EXACT.add(day_overhead[linie], conv_daily)
            if linie:
                l_acc = month_by_line.setdefault(
                    linie, {"billed": decimal.Decimal(0), "effective": decimal.Decimal(0)}
                )
                l_acc["effective"] = EXACT.add(l_acc["effective"], conv_daily)
                if item.get("im_cur"):
                    l_acc["billed"] = EXACT.add(l_acc["billed"], conv_daily)
        month_billed_exact = EXACT.add(month_billed_exact, day_billed)
        month_effective_exact = EXACT.add(month_effective_exact, day_effective)
        month_ai_model_exact = EXACT.add(month_ai_model_exact, day_ai_model)
        for k in OVERHEAD_LINES:
            month_overhead_exact[k] = EXACT.add(month_overhead_exact[k], day_overhead[k])
        entry = {
            "date": tag,
            "aufstellungKey": f"kosten/{factory}/aufstellung/{tag}.json",
            "billedCostCents": to_cents(day_billed),
            "effectiveCostCents": to_cents(day_effective),
            "aiModelCents": to_cents(day_ai_model),
            "overheadCents": {k: to_cents(day_overhead[k]) for k in OVERHEAD_LINES},
            "provisional": provisional,
        }
        if tag in ws_statements:
            entry["workspaceStatementKey"] = f"kosten/{factory}/aufstellung/workspace-cost-statement/{tag}.json"
            entry["statementRef"] = ws_statements[tag]["statementRef"]
        days_out.append(entry)

    overhead_totals = {k: to_cents(month_overhead_exact[k]) for k in OVERHEAD_LINES}
    overhead_totals["total"] = sum(overhead_totals[k] for k in OVERHEAD_LINES)
    billed_total_cents = to_cents(month_billed_exact)
    effective_total_cents = to_cents(month_effective_exact)
    ai_model_total_cents = to_cents(month_ai_model_exact)
    kursdifferenz_cent = effective_total_cents - to_cents(month_close_fx_exact)
    raw_delta = mtd_doc.get("mtd_ceil_delta_cent", mtd_doc.get("mtdCeilDeltaCents", 0))
    if isinstance(raw_delta, bool) or not isinstance(raw_delta, int):
        raise ValueError("mtd_ceil_delta_cent must be a signed integer")
    lines_out = [
        {
            "linie": linie,
            "billedCostCents": to_cents(acc["billed"]),
            "effectiveCostCents": to_cents(acc["effective"]),
        }
        for linie, acc in sorted(month_by_line.items())
    ]

    doc = {
        "schema": "kosten-aufstellung-manifest/v1",
        "installation": ledger.CELL,
        "factory": factory,
        "month": month,
        "closeDate": close_date,
        "currency": target_currency,
        "stand": stand,
        "throughDate": through_date,
        "provisional": provisional,
        "snapshot_id": snapshot["manifest_sha256"] if snapshot else None,
        "mtdKey": f"kosten/{factory}/aufstellung/mtd/{month}.json",
        "billedCostCents": billed_total_cents,
        "effectiveCostCents": effective_total_cents,
        "aiModelCents": ai_model_total_cents,
        "overheadCents": overhead_totals,
        "lines": lines_out,
        "mtd_ceil_delta_cent": raw_delta,
        "mtdCeilDeltaCents": raw_delta,
        "kursdifferenz_cent": kursdifferenz_cent,
        "kursdifferenzCents": kursdifferenz_cent,
        "privacyPolicySha256": privacy_gen.VENDOR_POLICY_SHA256,
        "ka6837Compliance": {
            "cadence": privacy_gen.TIER_A_AI_HUMAN_CADENCE,
            "minCohortKRequired": privacy_gen.K_MINIMUM,
            "orgRosterKVerified": False,
            "humanTokensExposed": False,
            "dailyAiBreakdownExposed": False,
        },
        "days": days_out,
    }
    privacy_gen.scan_json_privacy(doc)
    return doc


def _stable_doc(doc):
    return {k: v for k, v in doc.items() if k not in ("stand", "asOf", "checkedAt")}


def _stable_cm_doc(doc):
    # ConfigMap updates whenever checkedAt advances so workspace-controller can detect stale publisher runs.
    return {k: v for k, v in doc.items() if k != "asOf"}


def spend_configmap_object(mtd_doc, resource_version=None):
    """Builds the Kubernetes ConfigMap/kosten/workspace-epic-spend payload for single-writer upsert."""
    payload = json.dumps(mtd_doc, ensure_ascii=False, separators=(",", ":")) + "\n"
    if len(payload.encode("utf-8")) > MAX_CONFIGMAP_BYTES:
        raise ValueError("workspace-epic-spend payload exceeds ConfigMap size limit")
    metadata = {
        "name": SPEND_CONFIGMAP_NAME,
        "namespace": SPEND_CONFIGMAP_NAMESPACE,
        "labels": {
            "app.kubernetes.io/managed-by": "kosten-publisher",
            "fabrik.example.org/factory": ledger.FACTORY,
            "fabrik.example.org/installation": ledger.CELL,
        },
        "annotations": {
            "fabrik.example.org/checked-at": str(mtd_doc.get("checkedAt") or mtd_doc.get("asOf") or ""),
        },
    }
    if resource_version is not None:
        metadata["resourceVersion"] = resource_version
    return {"apiVersion": "v1", "kind": "ConfigMap", "metadata": metadata, "data": {SPEND_CONFIGMAP_KEY: payload}}


def _k8s_request(url, token, ssl_ctx, method="GET", body=None):
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, context=ssl_ctx, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def upsert_spend_configmap(mtd_doc, host=None, port=None, token_path=SA_TOKEN_PATH, ca_path=SA_CA_PATH, request_fn=_k8s_request):
    """Single-writer upsert of ConfigMap/kosten/workspace-epic-spend via the in-cluster Kubernetes API."""
    host = host if host is not None else os.environ.get("KUBERNETES_SERVICE_HOST", "")
    port = port if port is not None else os.environ.get("KUBERNETES_SERVICE_PORT", "443")
    if not host:
        raise ValueError("KUBERNETES_SERVICE_HOST is not set; cannot upsert workspace-epic-spend ConfigMap")
    token = Path(token_path).read_text(encoding="utf-8").strip()
    if not token:
        raise ValueError("ServiceAccount token is empty")
    if not Path(ca_path).is_file():
        raise ValueError(f"ServiceAccount CA bundle missing at {ca_path}")
    ssl_ctx = ssl.create_default_context(cafile=str(ca_path))
    netloc = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    base = f"https://{netloc}/api/v1/namespaces/{SPEND_CONFIGMAP_NAMESPACE}/configmaps"
    item_url = f"{base}/{SPEND_CONFIGMAP_NAME}"
    try:
        existing = request_fn(item_url, token, ssl_ctx, method="GET")
    except urllib.error.HTTPError as err:
        if err.code != 404:
            raise
        request_fn(base, token, ssl_ctx, method="POST", body=spend_configmap_object(mtd_doc))
        return "created"
    raw_prev = (existing.get("data") or {}).get(SPEND_CONFIGMAP_KEY)
    if isinstance(raw_prev, str):
        try:
            prev_doc = json.loads(raw_prev)
            if isinstance(prev_doc, dict) and _stable_cm_doc(prev_doc) == _stable_cm_doc(mtd_doc):
                return "unchanged"
        except ValueError:
            pass
    rv = (existing.get("metadata") or {}).get("resourceVersion")
    request_fn(item_url, token, ssl_ctx, method="PUT", body=spend_configmap_object(mtd_doc, resource_version=rv))
    return "updated"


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
    """Writes each object whose content without stand/asOf changed, conditional on the version just read."""
    privacy_gen.verify_vendor_policy_digest()
    written, unchanged = [], []
    for key, doc in sorted(docs.items()):
        privacy_gen.scan_json_privacy(doc)
        etag, existing = current(s3, key)
        if isinstance(existing, dict) and _stable_doc(existing) == _stable_doc(doc):
            unchanged.append(key)
            continue
        body = (json.dumps(doc, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
        condition = {"IfMatch": etag} if etag else {"IfNoneMatch": "*"}
        result = s3.put_object(Bucket=ledger.BUCKET, Key=key, Body=body, ContentType="application/json",
                               ExpectedBucketOwner=ledger.ACCOUNT, ChecksumAlgorithm="SHA256",
                               ChecksumSHA256=base64.b64encode(hashlib.sha256(body).digest()).decode(), **condition)
        written.append({"key": key, "version": result.get("VersionId")})
    return written, unchanged


def run_month(clients, work, run_id, month, provisional, references, today, exclusions, build=dbt_build,
              now_stand=None, current_month=None, upsert_cm=upsert_spend_configmap):
    """Builds one billing month and publishes its day files, statements, and MTD epic spend."""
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
            if current_month == month and now_stand is not None:
                empty_mtd = mtd_epic_spend(
                    {}, month, ledger.TARGET_CURRENCY, now_stand, True, snapshot_id=None,
                    fx=ledger.FX_RATE, prices=ledger.MODEL_PRICES, checked_at=now_stand, as_of_date=today,
                )
                empty_manifest = aufstellung_manifest(
                    month, factory, {}, {}, empty_mtd, None, now_stand, True,
                    target_currency=ledger.TARGET_CURRENCY, fx=ledger.FX_RATE, as_of_date=today,
                )
                mtd_docs = {
                    f"kosten/{factory}/aufstellung/mtd/{month}.json": empty_mtd,
                    f"kosten/{factory}/aufstellung/manifest/{month}.json": empty_manifest,
                }
                evidence["written"], evidence["unchanged"] = publish(s3, mtd_docs)
                evidence["configmap"] = upsert_cm(empty_mtd)
            return evidence
        snapshot, objects, variables = selected
        evidence["snapshot"] = snapshot["manifest_sha256"]
        usage = ledger.usage_snapshot(s3, month, today=today)
        inputs = usage_provenance(usage)
        variables = {
            **variables,
            "today": today,
            "stream_bezug": references,
            "cur_exclusions": exclusions,
            "model_prices": ledger.MODEL_PRICES or {},
        }
        (work / "ledger-vars.json").write_text(json.dumps(variables) + "\n")
        build(work, run_id)
        if not ledger.settle_queries(athena, journal, cancel=False):
            raise ValueError("dbt left a query running")
        rows, finished = query_rows(athena, journal, QUERY.format(factory=factory, cell=ledger.CELL), COLUMNS)
        lines, _ = query_rows(athena, journal, LINE_QUERY.format(cell=ledger.CELL), LINE_COLUMNS)
        bills, _ = query_rows(athena, journal, BILL_QUERY.format(cell=ledger.CELL), BILL_COLUMNS)
        refused_rows, _ = query_rows(athena, journal, REFUSED_QUERY.format(cell=ledger.CELL), REFUSED_COLUMNS)
        provider_rows = []
        if any(inv["monat"] == month for inv in ledger.PROVIDER_INVOICES):
            provider_rows, _ = query_rows(athena, journal, PROVIDER_QUERY.format(cell=ledger.CELL, today=today), PROVIDER_COLUMNS)
        queries = ledger.read_queries(journal.path, run_id)
        if not queries or any(item["state"] != "SUCCEEDED" for item in queries.values()):
            raise ValueError("not every query succeeded")
        ledger.check_objects(s3, objects)
        if ledger.usage_snapshot(s3, month, today=today) != usage:
            raise ValueError("model usage changed during the run")
        stand = ledger.timestamp(finished)
        daily_docs = {f"kosten/{factory}/{tag}.json": doc
                      for tag, doc in documents(rows, factory, snapshot, inputs, stand, today).items()}
        # Every statement is checked against the bill before anything of the month is written.
        day_statements = statements(lines, bills, snapshot, stand, today, provisional, refused_rows=refused_rows)
        daily_docs.update({f"kosten/{factory}/aufstellung/{tag}.json": doc for tag, doc in day_statements.items()})
        ws_statements = workspace_cost_statements(day_statements, snapshot, provisional, ledger.TARGET_CURRENCY, ledger.FX_RATE)
        daily_docs.update({f"kosten/{factory}/aufstellung/workspace-cost-statement/{tag}.json": doc
                           for tag, doc in ws_statements.items()})
        comp = provider_comparison(provider_rows, ledger.PROVIDER_INVOICES, month, ledger.TARGET_CURRENCY, ledger.FX_RATE)
        mtd_doc = mtd_epic_spend(
            ws_statements, month, ledger.TARGET_CURRENCY, stand, provisional,
            snapshot_id=snapshot["manifest_sha256"], fx=ledger.FX_RATE, prices=ledger.MODEL_PRICES, provider_comp=comp,
            source_statements=day_statements, checked_at=now_stand or stand, as_of_date=today,
        )
        manifest_doc = aufstellung_manifest(
            month, factory, day_statements, ws_statements, mtd_doc, snapshot, stand, provisional,
            target_currency=ledger.TARGET_CURRENCY, fx=ledger.FX_RATE, as_of_date=today,
        )
        # Write daily statements BEFORE per-month MTD summary and manifest (and ConfigMap last) so readers never see MTD ahead of day files.
        written_days, unchanged_days = publish(s3, daily_docs)
        summary_docs = {
            f"kosten/{factory}/aufstellung/mtd/{month}.json": mtd_doc,
            f"kosten/{factory}/aufstellung/manifest/{month}.json": manifest_doc,
        }
        written_mtd, unchanged_mtd = publish(s3, summary_docs)
        evidence["written"] = written_days + written_mtd
        evidence["unchanged"] = unchanged_days + unchanged_mtd
        if current_month == month:
            evidence["configmap"] = upsert_cm(mtd_doc)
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
    now_stand = ledger.timestamp(now)
    run_id = "kosten-" + now.strftime("%Y%m%dt%H%M%S")
    work = Path(sys.argv[2]) / run_id
    clients = {name: session.client(name, config=config) for name in ("s3", "athena", "glue", "secretsmanager")}
    ledger.check_workgroup(clients["athena"])
    check_views(clients["glue"])
    clone(value["deklaration"], work / "deklaration", clients["secretsmanager"])
    references = bezug.stream_bezug(work / "deklaration")
    today = now.date()
    current_month = today.strftime("%Y-%m")
    planned = months(today)
    evidence = {"task": ledger.TASK, "run_id": run_id, "cur_exclusions_count": len(exclusions), "months": []}

    def run(month, provisional):
        month_work = work / month
        month_work.mkdir(parents=True)
        (month_work / "eingabe.json").write_text(json.dumps(value) + "\n")
        return run_month(
            clients, month_work, f"{run_id}-{month}", month, provisional, references, today.isoformat(), exclusions,
            now_stand=now_stand, current_month=current_month,
        )

    try:
        evidence["months"], failed = each_month(planned, run)
        # On UTC day 1 of a new month, months(today) only builds the previous month; reset MTD spend for current_month to zero.
        if all(m != current_month for m, _ in planned):
            empty_mtd = mtd_epic_spend(
                {}, current_month, ledger.TARGET_CURRENCY, now_stand, True, snapshot_id=None,
                fx=ledger.FX_RATE, prices=ledger.MODEL_PRICES, checked_at=now_stand, as_of_date=today.isoformat(),
            )
            empty_manifest = aufstellung_manifest(
                current_month, ledger.FACTORY, {}, {}, empty_mtd, None, now_stand, True,
                target_currency=ledger.TARGET_CURRENCY, fx=ledger.FX_RATE, as_of_date=today.isoformat(),
            )
            mtd_docs = {
                f"kosten/{ledger.FACTORY}/aufstellung/mtd/{current_month}.json": empty_mtd,
                f"kosten/{ledger.FACTORY}/aufstellung/manifest/{current_month}.json": empty_manifest,
            }
            written, unchanged = publish(clients["s3"], mtd_docs)
            cm_state = upsert_spend_configmap(empty_mtd)
            evidence["months"].append({
                "month": current_month,
                "provisional": True,
                "status": "ausstehend",
                "written": written,
                "unchanged": unchanged,
                "configmap": cm_state,
            })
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
