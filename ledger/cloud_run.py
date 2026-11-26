"""One bounded, manifest-scoped Athena build of the ledger for one installation, run by publish.py (ledger/README.md)."""

import hashlib
import json
import os
from pathlib import Path
import re
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

# Set by configure() from the publisher's input (eingabe.schema.json); the run names no installation of its own.
ACCOUNT = REGION = CELL = FACTORY = BUCKET = EXPORT = RESULTS = TASK = NAT_TYP = WORKGROUP = RAW_SCHEMA = SCHEMA = None
TARGET_CURRENCY = "USD"
FX_RATE = None
MODEL_PRICES = None
PROVIDER_INVOICES = []
INPUT_FIELDS = frozenset(("installation", "factory", "account", "region", "natTyp", "deklaration", "zeitplan"))
OPTIONAL_INPUT_FIELDS = frozenset(("cur_exclusions", "waehrung", "wechselkurs", "preise", "provider_rechnungen"))
NAME = re.compile(r"[a-z]([a-z0-9-]{0,61}[a-z0-9])?")
VIEWS = frozenset(("cur_zeilen", "scad_parent", "model_aufrufe", "model_zuordnung", "kosten_ereignis",
                   "kosten_task_tag", "kosten_stream_tag", "abgleich_tag", "stream_bezug", "kosten_bezug_tag",
                   "model_refused_bezug_tag"))
TERMINAL = frozenset(("SUCCEEDED", "FAILED", "CANCELLED"))
MAX_QUERIES = 100
MAX_MANIFEST = 8 << 20
PRIVACY_TEST = "no_person_columns"
EXCLUSION_FIELDS = frozenset(("eks_cluster", "task", "starts_after", "ends_before", "grund"))
EXCLUSION_ID = re.compile(r"[a-z0-9-]+")
EXCLUSION_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z")
MAX_EXCLUSION_WINDOW = timedelta(hours=24)
CURRENCIES = frozenset(("USD", "EUR"))
MODEL_NAME = re.compile(r"[A-Za-z0-9._:/-]{1,128}")
PROVIDER_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
MONTH_PATTERN = re.compile(r"\d{4}-(0[1-9]|1[0-2])")
DATE_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}")
INVOICE_AMOUNT = re.compile(r"(0|[1-9][0-9]{0,15})(\.[0-9]{1,6})?")


def _check_date(value, field):
    if not isinstance(value, str) or not DATE_PATTERN.fullmatch(value):
        raise ValueError(f"{field} must be YYYY-MM-DD")
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        raise ValueError(f"{field} is not a calendar date") from None
    return value


def _check_source(value, field):
    if not isinstance(value, str) or not value.strip() or len(value) > 200 or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError(f"{field} must be a non-empty single-line string without control chars (max 200 chars)")
    return value


def _validate_fx_entry(entry, label="wechselkurs"):
    if not isinstance(entry, dict) or set(entry) != {"von", "nach", "kurs", "quelle", "datum"}:
        raise ValueError(f"{label} must have exactly von, nach, kurs, quelle and datum")
    von, nach, kurs = entry["von"], entry["nach"], entry["kurs"]
    if von not in CURRENCIES or nach not in CURRENCIES or von == nach:
        raise ValueError(f"{label} von and nach must be distinct supported currencies")
    if isinstance(kurs, bool) or not isinstance(kurs, (int, float)) or not (0 < kurs < 1e9):
        raise ValueError(f"{label} kurs must be a positive finite number")
    return {
        "von": von,
        "nach": nach,
        "kurs": kurs,
        "quelle": _check_source(entry["quelle"], f"{label}.quelle"),
        "datum": _check_date(entry["datum"], f"{label}.datum"),
    }


def validate_fx(raw):
    if raw is None:
        return None
    if isinstance(raw, dict):
        entries = [_validate_fx_entry(raw)]
    elif isinstance(raw, list) and raw:
        entries = [_validate_fx_entry(e, f"wechselkurs[{i}]") for i, e in enumerate(raw)]
    else:
        raise ValueError("wechselkurs must be an object or non-empty list of objects")
    pair = (entries[0]["von"], entries[0]["nach"])
    seen_dates = set()
    for e in entries:
        if (e["von"], e["nach"]) != pair:
            raise ValueError("wechselkurs entries must share the same (von, nach) currency pair")
        if e["datum"] in seen_dates:
            raise ValueError(f"wechselkurs duplicates effective date {e['datum']!r}")
        seen_dates.add(e["datum"])
    return sorted(entries, key=lambda e: e["datum"])


def active_fx(fx, as_of_date=None):
    """Returns the latest effective-dated FX entry with datum <= as_of_date, falling back to the earliest declared entry
    when as_of_date precedes every declared datum (or latest when as_of_date is None)."""
    if fx is None:
        return None
    entries = [fx] if isinstance(fx, dict) else list(fx)
    if not entries:
        return None
    ordered = sorted(entries, key=lambda e: e["datum"])
    if as_of_date is None:
        return ordered[-1]
    eligible = [e for e in ordered if e["datum"] <= as_of_date]
    return eligible[-1] if eligible else ordered[0]


def _validate_price_entry(entry, label):
    if not isinstance(entry, dict) or set(entry) != {"inputNano", "cachedInputNano", "outputNano", "quelle", "datum"}:
        raise ValueError(f"{label} must have inputNano, cachedInputNano, outputNano, quelle and datum")
    cleaned = {}
    for k in ("inputNano", "cachedInputNano", "outputNano"):
        v = entry[k]
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            raise ValueError(f"{label}.{k} must be a non-negative integer")
        cleaned[k] = v
    cleaned["quelle"] = _check_source(entry["quelle"], f"{label}.quelle")
    cleaned["datum"] = _check_date(entry["datum"], f"{label}.datum")
    return cleaned


def validate_prices(raw, target_currency, fx):
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) != {"waehrung", "modelle"}:
        raise ValueError("preise must have exactly waehrung and modelle")
    currency, models = raw["waehrung"], raw["modelle"]
    if currency not in CURRENCIES:
        raise ValueError("preise.waehrung must be USD or EUR")
    if not isinstance(models, dict) or not models:
        raise ValueError("preise.modelle must be a non-empty mapping")
    fx_latest = active_fx(fx)
    if currency != target_currency and (fx_latest is None or fx_latest["von"] != currency or fx_latest["nach"] != target_currency):
        raise ValueError(f"preise.waehrung ({currency}) differs from target currency ({target_currency}) without a matching wechselkurs")
    out = {}
    for model_name, raw_entry in models.items():
        if not isinstance(model_name, str) or not MODEL_NAME.fullmatch(model_name):
            raise ValueError(f"preise.modelle key {model_name!r} is invalid")
        if isinstance(raw_entry, dict):
            versions = [_validate_price_entry(raw_entry, f"preise.modelle[{model_name!r}]")]
        elif isinstance(raw_entry, list) and raw_entry:
            versions = [_validate_price_entry(v, f"preise.modelle[{model_name!r}][{i}]") for i, v in enumerate(raw_entry)]
        else:
            raise ValueError(f"preise.modelle[{model_name!r}] must be an object or non-empty list")
        seen_dates = set()
        for v in versions:
            if v["datum"] in seen_dates:
                raise ValueError(f"preise.modelle[{model_name!r}] duplicates effective date {v['datum']!r}")
            seen_dates.add(v["datum"])
        out[model_name] = sorted(versions, key=lambda v: v["datum"])
    return {"waehrung": currency, "modelle": out}


def active_model_price(entries, as_of_date=None):
    """Returns the latest effective-dated price version with datum <= as_of_date, falling back to the earliest declared
    version when as_of_date precedes every declared datum (or latest when as_of_date is None)."""
    versions = [entries] if isinstance(entries, dict) else list(entries)
    if not versions:
        return None
    ordered = sorted(versions, key=lambda v: v["datum"])
    if as_of_date is None:
        return ordered[-1]
    eligible = [v for v in ordered if v["datum"] <= as_of_date]
    return eligible[-1] if eligible else ordered[0]


def validate_provider_invoices(raw):
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("provider_rechnungen must be a list")
    seen, out = set(), []
    for entry in raw:
        if not isinstance(entry, dict) or set(entry) != {"monat", "provider", "waehrung", "betrag", "quelle", "datum"}:
            raise ValueError("provider_rechnungen entry must have monat, provider, waehrung, betrag, quelle and datum")
        monat, provider, waehrung, betrag = entry["monat"], entry["provider"], entry["waehrung"], entry["betrag"]
        if not isinstance(monat, str) or not MONTH_PATTERN.fullmatch(monat):
            raise ValueError("provider_rechnungen.monat must be YYYY-MM")
        if not isinstance(provider, str) or not PROVIDER_NAME.fullmatch(provider):
            raise ValueError("provider_rechnungen.provider is invalid")
        if waehrung not in CURRENCIES:
            raise ValueError("provider_rechnungen.waehrung must be USD or EUR")
        if not isinstance(betrag, str) or not INVOICE_AMOUNT.fullmatch(betrag):
            raise ValueError("provider_rechnungen.betrag must be a non-negative decimal string")
        key = (monat, provider)
        if key in seen:
            raise ValueError(f"provider_rechnungen duplicates ({monat}, {provider})")
        seen.add(key)
        out.append({
            "monat": monat,
            "provider": provider,
            "waehrung": waehrung,
            "betrag": betrag,
            "quelle": _check_source(entry["quelle"], "provider_rechnungen.quelle"),
            "datum": _check_date(entry["datum"], "provider_rechnungen.datum"),
        })
    return out


def timestamp(value):
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("source timestamp requires a timezone")
    return parsed.astimezone(timezone.utc).isoformat()


def configure(value):
    """Binds the run to the installation of the input: its export, bucket, workgroup, Glue databases, account and region.
    Every name is the installation's own, by the same rule as ledger/aws and infra/cell/kosten.tf."""
    global ACCOUNT, REGION, CELL, FACTORY, BUCKET, EXPORT, RESULTS, TASK, NAT_TYP, WORKGROUP, RAW_SCHEMA, SCHEMA
    global TARGET_CURRENCY, FX_RATE, MODEL_PRICES, PROVIDER_INVOICES
    if not isinstance(value, dict) or not INPUT_FIELDS <= set(value) <= INPUT_FIELDS | OPTIONAL_INPUT_FIELDS:
        raise ValueError("input fields differ from ledger/eingabe.schema.json")
    installation, factory, account = value["installation"], value["factory"], value["account"]
    if (not all(isinstance(v, str) and NAME.fullmatch(v) for v in (installation, factory))
            or not isinstance(account, str) or not re.fullmatch(r"[0-9]{12}", account)
            or not isinstance(value["region"], str) or not re.fullmatch(r"[a-z]{2}(-[a-z]+)+-[0-9]", value["region"])
            or not isinstance(value["natTyp"], str) or not re.fullmatch(r"[a-z0-9]+\.[a-z0-9]+", value["natTyp"])):
        raise ValueError("input names an invalid installation, Factory, account, region or NAT type")
    target_currency = value.get("waehrung", "USD")
    if target_currency not in CURRENCIES:
        raise ValueError("input waehrung must be USD or EUR")
    fx = validate_fx(value.get("wechselkurs"))
    prices = validate_prices(value.get("preise"), target_currency, fx)
    invoices = validate_provider_invoices(value.get("provider_rechnungen"))
    exclusions = validate_exclusions(value.get("cur_exclusions", []), installation)
    ACCOUNT, REGION, CELL, FACTORY, NAT_TYP = account, value["region"], installation, factory, value["natTyp"]
    BUCKET, EXPORT, WORKGROUP = f"{CELL}-{ACCOUNT}-kosten", f"{CELL}-kosten", f"{CELL}-kosten"
    RAW_SCHEMA, SCHEMA = f"{CELL.replace('-', '_')}_kosten_roh", f"{CELL.replace('-', '_')}_kosten"
    RESULTS = f"s3://{BUCKET}/athena-results/"
    TASK = f"kosten/{CELL}"
    TARGET_CURRENCY, FX_RATE, MODEL_PRICES, PROVIDER_INVOICES = target_currency, fx, prices, invoices
    return exclusions


def prepare_manifest(data, modified):
    """dbt variables of one delivered CUR 2.0 manifest: its Parquet files of this export, one month, and its digest."""
    if len(data) > MAX_MANIFEST:
        raise ValueError("manifest exceeds its bound")
    manifest = json.loads(data)
    if not isinstance(manifest, dict):
        raise ValueError("manifest must be a JSON object")
    pattern = re.compile(rf"cur/{re.escape(EXPORT)}/data/BILLING_PERIOD=(\d{{4}}-(?:0[1-9]|1[0-2]))/"
                         rf"{re.escape(EXPORT)}-\d{{5}}\.snappy\.parquet")
    files, months = set(), set()

    def visit(item):
        if isinstance(item, dict):
            for key, child in item.items():
                if key != "additionalOutputFiles":
                    visit(child)
        elif isinstance(item, list):
            for child in item:
                visit(child)
        elif isinstance(item, str):
            if item.endswith(".csv.gz"):
                raise ValueError("manifest must contain only the configured Parquet data format")
            if not item.endswith(".parquet"):
                return
            key = item.removeprefix(f"s3://{BUCKET}/")
            match = pattern.fullmatch(key)
            if not match:
                raise ValueError("manifest contains a data file outside the expected export")
            if key in files:
                raise ValueError("manifest contains a duplicate data file")
            files.add(key)
            months.add(match[1])

    visit(manifest)
    if not files:
        raise ValueError("manifest has no Parquet data files")
    if len(months) != 1:
        raise ValueError("manifest mixes billing months")
    return {"cost_bucket": BUCKET, "cur_schema": RAW_SCHEMA, "factory": FACTORY, "cell": CELL, "nat_typ": NAT_TYP,
            "snapshot_id": hashlib.sha256(data).hexdigest(),
            "source_stand": datetime.fromisoformat(timestamp(modified)).strftime("%Y-%m-%d %H:%M:%S"),
            "billing_month": months.pop(), "cur_files": sorted(f"s3://{BUCKET}/{key}" for key in files)}


def validate_exclusions(raw, cell):
    """Fail-closed validation of the optional exclusions of another cluster's mislabelled CUR lines (spec.kosten.curAusschluesse)."""
    if not isinstance(raw, list):
        raise ValueError("cur_exclusions must be a list")
    validated, seen = [], set()
    for entry in raw:
        if not isinstance(entry, dict) or set(entry) != EXCLUSION_FIELDS:
            raise ValueError("cur_exclusions entry must have exactly eks_cluster, task, starts_after, ends_before and grund")
        cluster, task, grund = entry["eks_cluster"], entry["task"], entry["grund"]
        if not isinstance(cluster, str) or not EXCLUSION_ID.fullmatch(cluster) or len(cluster) > 63:
            raise ValueError("cur_exclusions eks_cluster must match ^[a-z0-9-]+$ (max 63 chars)")
        if cluster == cell:
            raise ValueError("cur_exclusions eks_cluster must never equal this installation")
        if not isinstance(task, str) or not EXCLUSION_ID.fullmatch(task) or len(task) > 63:
            raise ValueError("cur_exclusions task must match ^[a-z0-9-]+$ (max 63 chars)")
        if not isinstance(grund, str) or not grund.strip() or len(grund) > 500 or any(ord(c) < 32 or ord(c) == 127 for c in grund):
            raise ValueError("cur_exclusions grund must be a non-empty single-line reason without control chars (max 500 chars)")
        starts_after, ends_before = entry["starts_after"], entry["ends_before"]
        if (not isinstance(starts_after, str) or not EXCLUSION_TIME.fullmatch(starts_after)
                or not isinstance(ends_before, str) or not EXCLUSION_TIME.fullmatch(ends_before)):
            raise ValueError("cur_exclusions timestamps must be ISO-8601 UTC ending in Z")
        start_dt = datetime.fromisoformat(starts_after[:-1] + "+00:00")
        end_dt = datetime.fromisoformat(ends_before[:-1] + "+00:00")
        window = end_dt - start_dt
        if not timedelta(0) < window <= MAX_EXCLUSION_WINDOW:
            raise ValueError("cur_exclusions window must satisfy 0 < ends_before - starts_after <= 24h")
        fingerprint = (cluster, task, starts_after, ends_before, grund)
        if fingerprint in seen:
            raise ValueError("cur_exclusions contains a duplicate entry")
        seen.add(fingerprint)
        validated.append({"eks_cluster": cluster, "task": task, "starts_after": starts_after,
                          "ends_before": ends_before, "grund": grund})
    return validated


def validate_snapshot(snapshot):
    expected = {"billing_month", "manifest_key", "manifest_sha256", "manifest_etag",
                "manifest_last_modified", "manifest_size", "data_objects"}
    if not isinstance(snapshot, dict) or not expected <= set(snapshot) <= expected | {"cur_exclusions"} or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", snapshot["billing_month"]):
        raise ValueError("invalid snapshot fields or billing month")
    if "cur_exclusions" in snapshot:
        validate_exclusions(snapshot["cur_exclusions"], CELL)
    month = snapshot["billing_month"]
    if snapshot["manifest_key"] != f"cur/{EXPORT}/metadata/BILLING_PERIOD={month}/{EXPORT}-Manifest.json":
        raise ValueError("manifest outside selected export")
    if not re.fullmatch(r"[0-9a-f]{64}", snapshot["manifest_sha256"]):
        raise ValueError("invalid manifest digest")
    if not 0 < snapshot["manifest_size"] <= MAX_MANIFEST or not snapshot["data_objects"]:
        raise ValueError("empty or oversized snapshot")
    objects = {snapshot["manifest_key"]: {
        "etag": snapshot["manifest_etag"], "last_modified": snapshot["manifest_last_modified"],
        "size": snapshot["manifest_size"],
    }, **snapshot["data_objects"]}
    for key, metadata in objects.items():
        if key != snapshot["manifest_key"] and not re.fullmatch(
                rf"cur/{EXPORT}/data/BILLING_PERIOD={month}/{EXPORT}-\d{{5}}\.snappy\.parquet", key):
            raise ValueError("data object outside selected export")
        if set(metadata) != {"etag", "last_modified", "size"} or not metadata["size"] > 0:
            raise ValueError("invalid object metadata")
        if not re.fullmatch(r'"[0-9a-f]{32}(?:-\d+)?"', metadata["etag"]):
            raise ValueError("invalid object ETag")
        timestamp(metadata["last_modified"])
    return objects


def check_objects(s3, objects):
    for key, expected in objects.items():
        actual = s3.head_object(Bucket=BUCKET, Key=key, ExpectedBucketOwner=ACCOUNT)
        if (actual["ETag"] != expected["etag"] or actual["ContentLength"] != expected["size"]
                or timestamp(actual["LastModified"]) != timestamp(expected["last_modified"])):
            raise ValueError("selected source object changed")


USAGE_KEY = re.compile(r"model-usage/[A-Za-z0-9_./=-]+")
USAGE_SUFFIXES = (".json", ".json.gz", ".txt", ".txt.gz")
USAGE_FLUSH_MARGIN = timedelta(hours=2)


def next_month(month):
    year, number = map(int, month.split("-"))
    return f"{year + number // 12:04d}-{number % 12 + 1:02d}"


def list_usage_objects(s3, month, today=None):
    """Lists model-usage objects for month (and next_month spill when past month end) bounded by LastModified < cutoff.

    Paginates across all S3 pages (no 1,000-file wall). Bounding LastModified to min(today, next_month_start) + 2h
    keeps current-month builds stable under live OTel traffic while capturing cross-midnight calls flushed after 00:00Z.
    """
    nxt = next_month(month)
    next_start = datetime.strptime(f"{nxt}-01", "%Y-%m-%d").replace(tzinfo=timezone.utc)
    today_start = datetime.strptime(today, "%Y-%m-%d").replace(tzinfo=timezone.utc) if today else None
    limit_start = min(today_start, next_start) if today_start is not None else next_start
    cutoff = limit_start + USAGE_FLUSH_MARGIN
    periods = [month]
    if today_start is None or today_start >= next_start:
        periods.append(nxt)
    items = []
    for period in periods:
        token = None
        while True:
            params = {"Bucket": BUCKET, "Prefix": f"model-usage/BILLING_PERIOD={period}/",
                      "MaxKeys": 1000, "ExpectedBucketOwner": ACCOUNT}
            if token is not None:
                params["ContinuationToken"] = token
            result = s3.list_objects_v2(**params)
            for item in result.get("Contents", []):
                key = item["Key"]
                if (len(key) > 512 or ".." in key or "//" in key
                        or not USAGE_KEY.fullmatch(key) or not key.endswith(USAGE_SUFFIXES)):
                    raise ValueError("model usage key outside the reader's contract")
                modified = timestamp(item["LastModified"])
                if datetime.fromisoformat(modified) >= cutoff:
                    continue
                items.append((item, modified))
            if not result.get("IsTruncated"):
                break
            token = result.get("NextContinuationToken")
            if not token:
                raise ValueError("truncated S3 listing missing NextContinuationToken")
    items.sort(key=lambda pair: pair[0]["Key"])
    return items


def usage_snapshot(s3, month, today=None):
    listed = list_usage_objects(s3, month, today=today)
    rows = [(item["Key"], item["ETag"], item["Size"], modified) for item, modified in listed]
    latest = max((modified for _, modified in listed), default=None)
    return {
        "prefix": f"model-usage/BILLING_PERIOD={month}/",
        "objects": len(rows),
        "sha256": hashlib.sha256(json.dumps(rows).encode()).hexdigest(),
        "latest_modified": latest,
    }


def check_workgroup(athena):
    group = athena.get_work_group(WorkGroup=WORKGROUP)["WorkGroup"]
    config = group["Configuration"]
    output = config["ResultConfiguration"]
    if (group["State"] != "ENABLED" or not config["EnforceWorkGroupConfiguration"]
            or config["BytesScannedCutoffPerQuery"] != 100000000
            or config["EngineVersion"]["SelectedEngineVersion"] != "Athena engine version 3"
            or output["OutputLocation"] != RESULTS or output["ExpectedBucketOwner"] != ACCOUNT
            or output["EncryptionConfiguration"]["EncryptionOption"] != "SSE_S3"):
        raise ValueError("workgroup differs from the bounded Ledger contract")


def check_dbt_manifest(manifest):
    models = set()
    guards = 0
    for node in manifest["nodes"].values():
        kind, config = node["resource_type"], node["config"]
        if any(config.get(key) for key in ("pre-hook", "post-hook", "pre_hook", "post_hook")):
            raise ValueError("dbt node contains an unapproved hook")
        if kind == "model":
            models.add(node["name"])
            if (config.get("materialized") != "view" or node["schema"] != SCHEMA
                    or node["database"] != "AwsDataCatalog" or node.get("alias") != node["name"]):
                raise ValueError("dbt plan contains an unexpected target")
        elif kind == "operation":
            if (node.get("package_name") != "kosten"
                    or node.get("name") != "kosten-on-run-start-0" or node.get("tags") != ["on-run-start"]
                    or node.get("raw_code", "").strip() != "{{ validate_aws_target() }}"):
                raise ValueError("dbt plan contains an unapproved operation")
            guards += 1
        elif kind != "test" or config.get("store_failures") or config.get("store_failures_as"):
            raise ValueError("dbt plan contains a write outside the ledger views")
    if models != VIEWS or guards != 1:
        raise ValueError("dbt plan does not contain exactly the ledger views and target guard")
    sources = {(node["database"], node["schema"], node["identifier"])
               for node in manifest["sources"].values()}
    if sources != {("AwsDataCatalog", RAW_SCHEMA, "cur_rows"), ("AwsDataCatalog", RAW_SCHEMA, "model_usage")}:
        raise ValueError("dbt source scope changed")


class QueryJournal:
    def __init__(self, path, run_id):
        self.path, self.run_id = Path(path), run_id
        self.ids, self.requests = set(), 0
        self.lock = threading.Lock()

    def append(self, entry):
        with self.lock, self.path.open("a", encoding="utf-8") as output:
            output.write(json.dumps({"task": TASK, "run_id": self.run_id, **entry}) + "\n")
            output.flush()
            os.fsync(output.fileno())

    def before_start(self, params, context=None, **_):
        query_context = params.get("QueryExecutionContext", {})
        if (params.get("WorkGroup") != WORKGROUP or query_context.get("Catalog") != "AwsDataCatalog"
                or query_context.get("Database") != SCHEMA
                or params.get("ResultConfiguration", {}).get("OutputLocation") != RESULTS):
            raise ValueError("query escaped its Ledger workgroup or schema")
        sql = re.sub(r"\A(?:\s|/\*.*?\*/|--[^\r\n]*(?:\r\n|\r|\n|\Z))*", "", params["QueryString"], flags=re.S)
        if not re.match(r"(?i)^(SELECT|WITH)\b", sql):
            match = re.match(r'(?is)^CREATE\s+OR\s+REPLACE\s+VIEW\s+([\w".]+)\s+AS\b', sql)
            target = match[1].replace('"', '').split('.') if match else []
            if (not target or target[-1] not in VIEWS
                    or target[:-1] not in ([], [SCHEMA], ["AwsDataCatalog", SCHEMA])):
                raise ValueError("query is not a Ledger read or approved view replacement")
        with self.lock:
            if self.requests >= MAX_QUERIES:
                raise ValueError("Ledger query count exceeded")
            self.requests += 1
            submission = hashlib.sha256(f"{TASK}/{self.run_id}/{self.requests}".encode()).hexdigest()
        if not isinstance(context, dict):
            raise ValueError("Athena request context is missing")
        context["ledger_submission"] = submission
        params["ClientRequestToken"] = submission
        self.append({"submission_id": submission, "state": "SUBMITTING"})
        params["QueryString"] = f"-- task={TASK} run={self.run_id}\n" + params["QueryString"]

    def started(self, parsed, context=None, **_):
        query_id = parsed.get("QueryExecutionId")
        if not query_id:
            # Preserve the SDK error; the durable submission remains explicitly unresolved.
            return
        if not re.fullmatch(r"[0-9a-f-]{36}", query_id):
            raise ValueError("Athena did not return a query ID")
        self.ids.add(query_id)
        self.append({"query_id": query_id, "state": "STARTED",
                     "submission_id": (context or {}).get("ledger_submission")})

    def own_query(self, params, **_):
        if params.get("QueryExecutionId") not in self.ids:
            raise ValueError("query ID was not started by this run")

    def observed(self, parsed, **_):
        query = parsed.get("QueryExecution")
        if query:
            self.append({"query_id": query["QueryExecutionId"], "state": query["Status"]["State"],
                         "scanned_bytes": query.get("Statistics", {}).get("DataScannedInBytes", 0)})

    def attach(self, client):
        events = client.meta.events
        events.register("before-parameter-build.athena.StartQueryExecution", self.before_start)
        events.register("after-call.athena.StartQueryExecution", self.started)
        events.register("after-call.athena.GetQueryExecution", self.observed)
        for operation in ("GetQueryExecution", "GetQueryResults", "StopQueryExecution"):
            events.register(f"before-parameter-build.athena.{operation}", self.own_query)


def read_journal(path, run_id):
    queries, submissions, resolved = {}, set(), {}
    valid = True
    for line in Path(path).read_text().splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            valid = False
            continue
        if not isinstance(item, dict) or item.get("task") != TASK or item.get("run_id") != run_id:
            valid = False
            continue
        submission = item.get("submission_id")
        if item.get("state") == "SUBMITTING" and isinstance(submission, str) and re.fullmatch(r"[0-9a-f]{64}", submission):
            submissions.add(submission)
            continue
        query_id = item.get("query_id")
        if not isinstance(query_id, str) or not re.fullmatch(r"[0-9a-f-]{36}", query_id):
            valid = False
            continue
        if item.get("state") == "STARTED":
            if not isinstance(submission, str) or submission not in submissions or resolved.get(submission, query_id) != query_id:
                valid = False
                continue
            else:
                resolved[submission] = query_id
        elif query_id not in queries or item.get("state") not in TERMINAL | {"QUEUED", "RUNNING"}:
            valid = False
            continue
        queries[query_id] = item
    return queries, submissions - set(resolved), valid


def read_queries(path, run_id):
    return read_journal(path, run_id)[0]


def archive_dbt_json(source, destination):
    value = json.loads(source.read_text())
    allowed = {"dbt_schema_version", "dbt_version", "generated_at", "invocation_id", "project_name", "project_id"}
    value["metadata"] = {key: item for key, item in value.get("metadata", {}).items() if key in allowed}
    value.pop("args", None)
    destination.write_text(json.dumps(value) + "\n")


def settle_queries(athena, journal, cancel):
    queries, unresolved, valid = read_journal(journal.path, journal.run_id)
    deadline = time.monotonic() + 20
    complete = valid and not unresolved
    for query_id, item in queries.items():
        if item["state"] in TERMINAL:
            continue
        if time.monotonic() >= deadline:
            complete = False
            break
        try:
            query = athena.get_query_execution(QueryExecutionId=query_id)["QueryExecution"]
            if query["WorkGroup"] != WORKGROUP:
                raise ValueError("recorded query belongs to a different workgroup")
            if cancel and query["Status"]["State"] not in TERMINAL:
                athena.stop_query_execution(QueryExecutionId=query_id)
                query = athena.get_query_execution(QueryExecutionId=query_id)["QueryExecution"]
            journal.observed({"QueryExecution": query})
            complete = complete and query["Status"]["State"] in TERMINAL
        except Exception:
            complete = False
    return complete


@contextmanager
def track_athena(journal):
    import boto3.session

    original_client = boto3.session.Session.client

    def instrumented_client(session, service_name, *args, **kwargs):
        client = original_client(session, service_name, *args, **kwargs)
        if service_name == "athena":
            journal.attach(client)
        return client

    # The pinned adapter creates its own sessions; attach public events to each Athena client.
    boto3.session.Session.client = instrumented_client
    try:
        yield
    finally:
        boto3.session.Session.client = original_client


def privacy_result(path):
    try:
        report = json.loads(path.read_text())
        results = [result for result in report["results"]
                   if result["unique_id"] == f"test.kosten.{PRIVACY_TEST}"]
        if len(results) == 1:
            return {"status": results[0]["status"], "invocation_id": report["metadata"]["invocation_id"]}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def dbt_child(work, run_id):
    from dbt.cli.main import dbtRunner

    journal = QueryJournal(work / "ledger-queries.jsonl", run_id)
    os.environ.update(LEDGER_SCHEMA=SCHEMA, LEDGER_ATHENA_WORKGROUP=WORKGROUP, LEDGER_REGION=REGION,
                      LEDGER_ATHENA_RESULTS=RESULTS, DBT_SEND_ANONYMOUS_USAGE_STATS="false")
    project = str(Path(__file__).resolve().parent)
    common = ["--project-dir", project, "--profiles-dir", project, "--target", "aws",
              "--vars", (work / "ledger-vars.json").read_text(), "--target-path", str(work / "dbt-target"),
              "--log-path", str(work / "dbt-logs"), "--no-partial-parse", "--no-use-colors"]
    with track_athena(journal):
        runner = dbtRunner()
        if not runner.invoke(["parse", *common]).success:
            raise ValueError("dbt parse failed")
        manifest = work / "dbt-target" / "manifest.json"
        check_dbt_manifest(json.loads(manifest.read_text()))
        archive_dbt_json(manifest, work / "dbt-manifest.json")
        result = runner.invoke(["build", *common, "--threads", "1", "--exclude", PRIVACY_TEST])
        result_file = work / "dbt-target" / "run_results.json"
        if result_file.is_file():
            archive_dbt_json(result_file, work / "dbt-run-results.json")
        if not result.success:
            raise ValueError("dbt build or data tests failed")
        result = runner.invoke(["test", *common, "--threads", "1", "--select", PRIVACY_TEST])
        privacy = privacy_result(result_file)
        if not result.success or not privacy or privacy["status"] != "pass":
            raise ValueError("dbt ledger privacy test did not pass")


def main():
    if len(sys.argv) != 5 or sys.argv[1] != "--dbt":
        raise ValueError("usage: cloud_run.py --dbt INPUT_JSON WORK_DIRECTORY RUN_ID")
    configure(json.loads(Path(sys.argv[2]).read_text()))
    dbt_child(Path(sys.argv[3]), sys.argv[4])


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        detail = f": {error}" if isinstance(error, ValueError) else ""
        print(f"Ledger dbt run failed: {type(error).__name__}{detail}", file=sys.stderr)
        sys.exit(1)
