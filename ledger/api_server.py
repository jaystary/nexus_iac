#!/usr/bin/env python3
"""Read-only SPIFFE mTLS host-side cost reader service (kosten-api).

Exposes daily AWS CUR snapshots published under ``kosten/<factory>/<YYYY-MM-DD>.json``
(and MTD provisional metadata under ``kosten/<factory>/aufstellung/mtd/<YYYY-MM>.json``)
from the installation's cost bucket over strict TLS 1.3 SPIFFE mTLS to authorized Stream
callers via ``installation.core.hostServices``.

Endpoints on ``--listen`` (TLS 1.3 mTLS, default ``0.0.0.0:8443``):
  - ``GET /v1/kosten/meta``
  - ``GET /v1/kosten/days?ebene=factory|stream|task&von=YYYY-MM-DD&bis=YYYY-MM-DD&stream=<optional>``
    (``ebene=task`` and token rows are restricted strictly to automated budget circuit-breakers)
  - ``GET /v1/kosten/aufstellung?ebene=factory|linie&von=YYYY-MM-DD&bis=YYYY-MM-DD``
    (reconciled shared overhead, billed/effective cents, signed ``mtdCeilDeltaCents`` / ``kursdifferenzCents``,
    and org-bound monthly ``ka-6837`` AI spend with zero contributor IDs or human-facing token rows)

Endpoints on ``--probe-listen`` (plain HTTP for kubelet probes only, default ``0.0.0.0:8081``):
  - ``GET /healthz``
  - ``GET /readyz``
"""

from __future__ import annotations

import argparse
import calendar
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import decimal
import hashlib
import http.server
import json
import logging
import os
from pathlib import Path
import re
import signal
import socket
import socketserver
import ssl
import sys
import threading
import time
import urllib.parse

_LEDGER_DIR = str(Path(__file__).resolve().parent)
if _LEDGER_DIR not in sys.path:
    sys.path.insert(0, _LEDGER_DIR)
import privacy_gen  # noqa: E402

SCHEMA_META = "kosten-api-meta/v1"
SCHEMA_DAYS = "kosten-api-days/v1"
SCHEMA_AUFSTELLUNG = "kosten-api-aufstellung/v1"

MAX_OBJECT_BYTES = 8 * 1024 * 1024  # 8 MiB fail-closed cap per S3 JSON object
MAX_ITEMS_PER_DAY = 10_000
MAX_RANGE_DAYS = 93
MAX_LIST_PAGES = 100
RESTATE_DAYS = 14
DEFAULT_CACHE_TTL_SECONDS = 300
DEFAULT_CACHE_MAX_ENTRIES = 256
SOCKET_TIMEOUT_SECONDS = 15.0

EXACT = decimal.Context(prec=80)

DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
MONTH_RE = re.compile(r"^[0-9]{4}-(?:0[1-9]|1[0-2])$")
STREAM_RE = re.compile(r"^[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$")
TASK_RE = re.compile(r"^[A-Za-z0-9._:/#-]{1,128}$")
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
AMOUNT_RE = re.compile(r"^-?(0|[1-9][0-9]{0,25})(\.[0-9]{1,12})?$")
TOKENS_RE = re.compile(r"^(?:0|[1-9][0-9]{0,31})$")
BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
REGION_RE = re.compile(r"^[a-z]{2}-[a-z]+-[0-9]+$")
ACCOUNT_RE = re.compile(r"^[0-9]{12}$")
SPIFFE_ID_RE = re.compile(r"^spiffe://[a-z0-9](?:[a-z0-9.-]{0,253}[a-z0-9])?(?:/[A-Za-z0-9._-]+)+$")

VALID_EBENEN = frozenset({"factory", "stream", "task"})
VALID_QUERY_PARAMS = frozenset({"ebene", "von", "bis", "stream"})
VALID_AUFSTELLUNG_EBENEN = frozenset({"factory", "linie"})
VALID_AUFSTELLUNG_PARAMS = frozenset({"ebene", "von", "bis"})
OVERHEAD_LINES = ("idle", "core-and-zentrale", "network", "fixed", "scad-residual")
ALL_AUFSTELLUNG_LINES = frozenset({"board-item", "unreferenced", *OVERHEAD_LINES})
CIRCUIT_BREAKER_SPIFFE_RE = re.compile(
    r"^spiffe://[a-z0-9](?:[a-z0-9.-]{0,253}[a-z0-9])?/"
    r"(?:core/(?:workspace-controller|budget-circuit-breaker|kernel)"
    r"|ns/[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?/sa/(?:workspace-controller|budget-circuit-breaker))$"
)
CONFIG_KEYS = frozenset({
    "bucket",
    "factory",
    "installation",
    "region",
    "expectedBucketOwner",
    "allowedCallerSpiffeIds",
    "taskAllowedCallerSpiffeIds",
    "defaultCurrency",
    "cacheTtlSeconds",
    "cacheMaxEntries",
})

LOG = logging.getLogger("kosten-api")


def _ka6837_compliance_metadata() -> dict[str, object]:
    """Honest ka-6837 compliance metadata: enforces monthly AI cadence and zero human tokens/daily AI rows,
    while explicitly reporting orgRosterKVerified=False because kosten-api holds no org roster to compute k."""
    return {
        "cadence": privacy_gen.TIER_A_AI_HUMAN_CADENCE,
        "minCohortKRequired": privacy_gen.K_MINIMUM,
        "orgRosterKVerified": False,
        "humanTokensExposed": False,
        "dailyAiBreakdownExposed": False,
    }


def _month_bounds(month_str: str) -> tuple[date, date]:
    year, month = map(int, month_str.split("-"))
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last_day)


class BadRequestError(ValueError):
    """Client supplied invalid query parameters or scope combination (HTTP 400)."""


class ForbiddenError(PermissionError):
    """Caller SPIFFE ID is not authorized for the requested privilege tier (HTTP 403)."""


class IntegrityError(ValueError):
    """Upstream cost object failed size, schema, currency, or Invariant 2 checks (HTTP 502)."""


class StorageError(RuntimeError):
    """S3 backend call failed (HTTP 502)."""


@dataclass(frozen=True)
class ApiConfig:
    bucket: str
    factory: str
    installation: str
    region: str
    allowed_caller_spiffe_ids: frozenset[str]
    task_allowed_caller_spiffe_ids: frozenset[str] = frozenset()
    expected_bucket_owner: str | None = None
    default_currency: str = "USD"
    cache_ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS
    cache_max_entries: int = DEFAULT_CACHE_MAX_ENTRIES


def is_valid_spiffe_id(value: str) -> bool:
    if not isinstance(value, str) or len(value) > 256 or not SPIFFE_ID_RE.fullmatch(value):
        return False
    path = value.split("://", 1)[1].split("/", 1)[1]
    return not any(seg in ("", ".", "..") for seg in path.split("/"))


def is_valid_circuit_breaker_spiffe_id(value: str) -> bool:
    """Strict positive allowlist for automated budget circuit-breakers eligible for ebene=task."""
    return is_valid_spiffe_id(value) and bool(CIRCUIT_BREAKER_SPIFFE_RE.fullmatch(value))


def load_config(
    path: str | Path,
    cli_allowed_spiffe_ids: list[str] | None = None,
    cli_task_allowed_spiffe_ids: list[str] | None = None,
) -> ApiConfig:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("api-config.json must be a JSON object")
    unknown = set(raw) - CONFIG_KEYS
    if unknown:
        raise ValueError(f"api-config.json contains unsupported keys: {sorted(unknown)}")

    bucket = raw.get("bucket")
    if not isinstance(bucket, str) or not BUCKET_RE.fullmatch(bucket):
        raise ValueError("api-config.json: invalid bucket")
    factory = raw.get("factory")
    if not isinstance(factory, str) or not STREAM_RE.fullmatch(factory):
        raise ValueError("api-config.json: invalid factory")
    installation = raw.get("installation")
    if not isinstance(installation, str) or not STREAM_RE.fullmatch(installation):
        raise ValueError("api-config.json: invalid installation")
    region = raw.get("region")
    if not isinstance(region, str) or not REGION_RE.fullmatch(region):
        raise ValueError("api-config.json: invalid region")

    owner = raw.get("expectedBucketOwner")
    if owner is not None:
        if not isinstance(owner, str) or not ACCOUNT_RE.fullmatch(owner):
            raise ValueError("api-config.json: invalid expectedBucketOwner")

    default_currency = raw.get("defaultCurrency", "USD")
    if not isinstance(default_currency, str) or not CURRENCY_RE.fullmatch(default_currency):
        raise ValueError("api-config.json: invalid defaultCurrency")

    ttl = raw.get("cacheTtlSeconds", DEFAULT_CACHE_TTL_SECONDS)
    if isinstance(ttl, bool) or not isinstance(ttl, int) or not (1 <= ttl <= 3600):
        raise ValueError("api-config.json: cacheTtlSeconds must be an integer in 1..3600")

    max_entries = raw.get("cacheMaxEntries", DEFAULT_CACHE_MAX_ENTRIES)
    if isinstance(max_entries, bool) or not isinstance(max_entries, int) or not (8 <= max_entries <= 2048):
        raise ValueError("api-config.json: cacheMaxEntries must be an integer in 8..2048")

    if cli_allowed_spiffe_ids is not None:
        raw_spiffe = cli_allowed_spiffe_ids
    else:
        raw_spiffe = raw.get("allowedCallerSpiffeIds")
    if not isinstance(raw_spiffe, list) or not raw_spiffe:
        raise ValueError("allowedCallerSpiffeIds must be a non-empty list of SPIFFE IDs")
    allowed = []
    for entry in raw_spiffe:
        if not is_valid_spiffe_id(entry):
            raise ValueError(f"invalid caller SPIFFE ID: {entry!r}")
        allowed.append(entry)

    if cli_task_allowed_spiffe_ids is not None:
        raw_task_spiffe = cli_task_allowed_spiffe_ids
    else:
        raw_task_spiffe = raw.get("taskAllowedCallerSpiffeIds", [])
    if not isinstance(raw_task_spiffe, list):
        raise ValueError("taskAllowedCallerSpiffeIds must be a list of SPIFFE IDs")
    task_allowed = []
    for entry in raw_task_spiffe:
        if not is_valid_circuit_breaker_spiffe_id(entry):
            raise ValueError(f"invalid circuit-breaker SPIFFE ID for ebene=task: {entry!r}")
        task_allowed.append(entry)

    return ApiConfig(
        bucket=bucket,
        factory=factory,
        installation=installation,
        region=region,
        allowed_caller_spiffe_ids=frozenset(allowed),
        task_allowed_caller_spiffe_ids=frozenset(task_allowed),
        expected_bucket_owner=owner,
        default_currency=default_currency,
        cache_ttl_seconds=ttl,
        cache_max_entries=max_entries,
    )


def reject_person_data(value: object, path: str = "") -> None:
    """Enforce vendored privacy-policy/v2 (NFKC + UTS #39 confusable folding) recursively."""
    privacy_gen.scan_json_privacy(value, path=path, error_cls=IntegrityError)


def _reject_nonfinite(constant: str) -> None:
    raise IntegrityError(f"non-finite JSON constant not allowed: {constant}")


def strict_json_loads(raw: bytes) -> object:
    try:
        text = raw.decode("utf-8")
        return json.loads(text, parse_constant=_reject_nonfinite)
    except IntegrityError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        raise IntegrityError(f"invalid JSON payload: {err}") from None


def fmt_decimal(value: decimal.Decimal) -> str:
    norm = EXACT.normalize(value)
    return "0" if norm == 0 else format(norm, "f")


def to_cents(value: decimal.Decimal) -> int:
    return int(EXACT.multiply(value, decimal.Decimal(100)).quantize(decimal.Decimal("1"), rounding=decimal.ROUND_HALF_UP))


def parse_calendar_date(raw: str, label: str) -> date:
    if not isinstance(raw, str) or not DATE_RE.fullmatch(raw):
        raise BadRequestError(f"{label} must be YYYY-MM-DD")
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise BadRequestError(f"{label} is not a valid calendar date") from None


def _is_s3_not_found(error: Exception) -> bool:
    code = getattr(error, "response", {}).get("Error", {}).get("Code")
    return code in ("404", "NoSuchKey", "NotFound")


class BoundedTTLCache:
    """Thread-safe bounded LRU+TTL cache."""

    def __init__(self, ttl_seconds: int, max_entries: int, clock=time.monotonic):
        self._ttl = float(ttl_seconds)
        self._max_entries = max_entries
        self._clock = clock
        self._lock = threading.Lock()
        self._store: OrderedDict[tuple, tuple[float, object]] = OrderedDict()

    def get(self, key: tuple) -> tuple[bool, object]:
        now = self._clock()
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return False, None
            expires_at, value = entry
            if now >= expires_at:
                del self._store[key]
                return False, None
            self._store.move_to_end(key)
            return True, value

    def set(self, key: tuple, value: object) -> None:
        expires_at = self._clock() + self._ttl
        with self._lock:
            if key in self._store:
                self._store.move_to_end(key)
            self._store[key] = (expires_at, value)
            while len(self._store) > self._max_entries:
                self._store.popitem(last=False)


class CostReader:
    """Read-only S3 reader and exact-Decimal aggregator for daily CUR snapshots."""

    def __init__(
        self,
        config: ApiConfig,
        s3_client,
        *,
        today_fn=None,
        clock=time.monotonic,
    ):
        self.config = config
        privacy_gen.verify_vendor_policy_digest()
        self._s3 = s3_client
        self._today_fn = today_fn or (lambda: datetime.now(timezone.utc).date())
        self._cache = BoundedTTLCache(config.cache_ttl_seconds, config.cache_max_entries, clock=clock)
        esc_factory = re.escape(config.factory)
        self._day_key_re = re.compile(rf"^kosten/{esc_factory}/([0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}})\.json$")
        self._aufstellung_key_re = re.compile(
            rf"^kosten/{esc_factory}/aufstellung/([0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}})\.json$"
        )
        self._mtd_key_re = re.compile(rf"^kosten/{esc_factory}/aufstellung/mtd/([0-9]{{4}}-(?:0[1-9]|1[0-2]))\.json$")
        self._manifest_key_re = re.compile(
            rf"^kosten/{esc_factory}/aufstellung/manifest/([0-9]{{4}}-(?:0[1-9]|1[0-2]))\.json$"
        )

    def _s3_owner_kwargs(self) -> dict[str, str]:
        if self.config.expected_bucket_owner:
            return {"ExpectedBucketOwner": self.config.expected_bucket_owner}
        return {}

    def _list_prefix_keys(self, prefix: str) -> list[str]:
        keys: list[str] = []
        token: str | None = None
        for _ in range(MAX_LIST_PAGES):
            kwargs = {
                "Bucket": self.config.bucket,
                "Prefix": prefix,
                "Delimiter": "/",
                **self._s3_owner_kwargs(),
            }
            if token is not None:
                kwargs["ContinuationToken"] = token
            try:
                resp = self._s3.list_objects_v2(**kwargs)
            except Exception as err:
                raise StorageError(f"list_objects_v2 failed for {prefix}: {type(err).__name__}") from None
            for obj in resp.get("Contents") or ():
                key = obj.get("Key")
                if isinstance(key, str):
                    keys.append(key)
            if not resp.get("IsTruncated"):
                return keys
            token = resp.get("NextContinuationToken")
            if not token:
                return keys
        raise StorageError(f"list_objects_v2 exceeded {MAX_LIST_PAGES} pages for {prefix}")

    def _get_index(self) -> tuple[list[str], list[str]]:
        hit, cached = self._cache.get(("index",))
        if hit:
            return cached  # type: ignore[return-value]

        day_prefix = f"kosten/{self.config.factory}/"
        mtd_prefix = f"kosten/{self.config.factory}/aufstellung/mtd/"

        dates: set[str] = set()
        for key in self._list_prefix_keys(day_prefix):
            m = self._day_key_re.fullmatch(key)
            if m:
                d_str = m.group(1)
                try:
                    date.fromisoformat(d_str)
                except ValueError:
                    continue
                dates.add(d_str)

        months: set[str] = {d[:7] for d in dates}
        for key in self._list_prefix_keys(mtd_prefix):
            m = self._mtd_key_re.fullmatch(key)
            if m:
                months.add(m.group(1))

        result = (sorted(dates), sorted(months))
        self._cache.set(("index",), result)
        return result

    def _read_s3_json(self, key: str) -> tuple[str, object] | None:
        try:
            resp = self._s3.get_object(Bucket=self.config.bucket, Key=key, **self._s3_owner_kwargs())
        except Exception as err:
            if _is_s3_not_found(err):
                return None
            raise StorageError(f"get_object failed for {key}: {type(err).__name__}") from None

        body = resp["Body"]
        try:
            raw = body.read(MAX_OBJECT_BYTES + 1)
        except Exception as err:
            raise StorageError(f"reading body failed for {key}: {type(err).__name__}") from None
        finally:
            try:
                body.close()
            except Exception:
                pass

        if len(raw) > MAX_OBJECT_BYTES:
            raise IntegrityError(f"object {key} exceeds {MAX_OBJECT_BYTES}-byte limit")

        digest = hashlib.sha256(raw).hexdigest()
        doc = strict_json_loads(raw)
        reject_person_data(doc)
        return digest, doc

    def _validate_daily_doc(self, expected_date: str, doc: object) -> dict:
        if not isinstance(doc, dict):
            raise IntegrityError(f"daily cost file {expected_date} is not a JSON object")
        if doc.get("version") != 1:
            raise IntegrityError(f"daily cost file {expected_date}: unsupported version")
        if doc.get("factory") != self.config.factory:
            raise IntegrityError(f"daily cost file {expected_date}: factory mismatch")
        if doc.get("tag") != expected_date:
            raise IntegrityError(f"daily cost file {expected_date}: tag mismatch")

        coverage = doc.get("abdeckung", "unbekannt")
        if not isinstance(coverage, str) or coverage not in ("vollstaendig", "teilweise", "unbekannt"):
            raise IntegrityError(f"daily cost file {expected_date}: invalid abdeckung")

        as_of = doc.get("stand") or ""
        source_as_of = doc.get("quelle_stand") or ""
        snapshot_id = doc.get("snapshot_id") or ""
        if not all(isinstance(v, str) for v in (as_of, source_as_of, snapshot_id)):
            raise IntegrityError(f"daily cost file {expected_date}: invalid provenance fields")

        raw_items = doc.get("items")
        if not isinstance(raw_items, list) or len(raw_items) > MAX_ITEMS_PER_DAY:
            raise IntegrityError(f"daily cost file {expected_date}: invalid items list")

        parsed_items = []
        seen_keys: set[tuple[str, str, str]] = set()
        for item in raw_items:
            if not isinstance(item, dict):
                raise IntegrityError(f"daily cost file {expected_date}: item is not an object")
            stream = item.get("stream")
            task = item.get("task")
            currency = item.get("waehrung")
            betrag_s = item.get("betrag")
            billed_s = item.get("betrag_abgerechnet")
            est_s = item.get("betrag_geschaetzt")
            tokens_s = item.get("tokens")

            if (
                not isinstance(stream, str) or not STREAM_RE.fullmatch(stream)
                or not isinstance(task, str) or not TASK_RE.fullmatch(task)
                or not isinstance(currency, str) or not CURRENCY_RE.fullmatch(currency)
                or not isinstance(betrag_s, str) or not AMOUNT_RE.fullmatch(betrag_s)
                or not isinstance(billed_s, str) or not AMOUNT_RE.fullmatch(billed_s)
                or not isinstance(est_s, str) or not AMOUNT_RE.fullmatch(est_s)
                or not isinstance(tokens_s, str) or not TOKENS_RE.fullmatch(tokens_s)
            ):
                raise IntegrityError(f"daily cost file {expected_date}: invalid row identity, amount, or tokens")

            row_key = (stream, task, currency)
            if row_key in seen_keys:
                raise IntegrityError(f"daily cost file {expected_date}: duplicate row identity")
            seen_keys.add(row_key)

            amount_d = decimal.Decimal(betrag_s)
            billed_d = decimal.Decimal(billed_s)
            est_d = decimal.Decimal(est_s)
            if EXACT.add(billed_d, est_d) != amount_d:
                raise IntegrityError(f"daily cost file {expected_date}: betrag != betrag_abgerechnet + betrag_geschaetzt")

            parsed_items.append({
                "stream": stream,
                "task": task,
                "currency": currency,
                "amount": amount_d,
                "billed": billed_d,
                "estimated": est_d,
                "tokens": int(tokens_s),
            })

        return {
            "date": expected_date,
            "coverage": coverage,
            "asOf": as_of,
            "sourceAsOf": source_as_of,
            "snapshotId": snapshot_id,
            "items": parsed_items,
        }

    def _get_day(self, date_str: str) -> dict | None:
        cache_key = ("day", date_str)
        hit, cached = self._cache.get(cache_key)
        if hit:
            return cached  # type: ignore[return-value]

        key = f"kosten/{self.config.factory}/{date_str}.json"
        loaded = self._read_s3_json(key)
        if loaded is None:
            self._cache.set(cache_key, None)
            return None

        digest, raw_doc = loaded
        validated = self._validate_daily_doc(date_str, raw_doc)
        validated["key"] = key
        validated["sha256"] = digest
        self._cache.set(cache_key, validated)
        return validated

    def _get_mtd_doc(self, month_str: str) -> dict | None:
        cache_key = ("mtd_doc", month_str)
        hit, cached = self._cache.get(cache_key)
        if hit:
            return cached  # type: ignore[return-value]

        key = f"kosten/{self.config.factory}/aufstellung/mtd/{month_str}.json"
        loaded = self._read_s3_json(key)
        if loaded is None:
            self._cache.set(cache_key, None)
            return None

        _, raw_doc = loaded
        if not isinstance(raw_doc, dict):
            raise IntegrityError(f"MTD statement {month_str} is not a JSON object")
        prov = raw_doc.get("provisional")
        if prov is not None and not isinstance(prov, bool):
            raise IntegrityError(f"MTD statement {month_str}: provisional must be a boolean")
        for delta_key in ("mtdCeilDeltaCents", "mtd_ceil_delta_cent"):
            if delta_key in raw_doc:
                dv = raw_doc[delta_key]
                if isinstance(dv, bool) or not isinstance(dv, int):
                    raise IntegrityError(f"MTD statement {month_str}: {delta_key} must be an integer")
        self._cache.set(cache_key, raw_doc)
        return raw_doc

    def _get_mtd_provisional(self, month_str: str) -> bool | None:
        raw_doc = self._get_mtd_doc(month_str)
        if raw_doc is None:
            return None
        prov = raw_doc.get("provisional")
        return bool(prov) if prov is not None else None

    def _get_aufstellung_index(self) -> tuple[list[str], list[str]]:
        hit, cached = self._cache.get(("aufstellung_index",))
        if hit:
            return cached  # type: ignore[return-value]
        prefix = f"kosten/{self.config.factory}/aufstellung/"
        mtd_prefix = f"kosten/{self.config.factory}/aufstellung/mtd/"
        manifest_prefix = f"kosten/{self.config.factory}/aufstellung/manifest/"
        dates: set[str] = set()
        for key in self._list_prefix_keys(prefix):
            m = self._aufstellung_key_re.fullmatch(key)
            if m:
                d_str = m.group(1)
                try:
                    date.fromisoformat(d_str)
                except ValueError:
                    continue
                dates.add(d_str)
        months: set[str] = {d[:7] for d in dates}
        for key in self._list_prefix_keys(mtd_prefix):
            m = self._mtd_key_re.fullmatch(key)
            if m:
                months.add(m.group(1))
        for key in self._list_prefix_keys(manifest_prefix):
            m = self._manifest_key_re.fullmatch(key)
            if m:
                months.add(m.group(1))
        result = (sorted(dates), sorted(months))
        self._cache.set(("aufstellung_index",), result)
        return result

    def _validate_aufstellung_doc(self, expected_date: str, doc: object) -> dict:
        if not isinstance(doc, dict):
            raise IntegrityError(f"aufstellung file {expected_date} is not a JSON object")
        if doc.get("version") != 1:
            raise IntegrityError(f"aufstellung file {expected_date}: unsupported version")
        if doc.get("tag") != expected_date:
            raise IntegrityError(f"aufstellung file {expected_date}: tag mismatch")
        prov = doc.get("provisional")
        if not isinstance(prov, bool):
            raise IntegrityError(f"aufstellung file {expected_date}: provisional must be a boolean")
        raw_lines = doc.get("linien")
        if not isinstance(raw_lines, list) or len(raw_lines) > MAX_ITEMS_PER_DAY:
            raise IntegrityError(f"aufstellung file {expected_date}: invalid linien list")
        parsed_lines = []
        for row in raw_lines:
            if not isinstance(row, dict):
                raise IntegrityError(f"aufstellung file {expected_date}: line is not an object")
            linie = row.get("linie")
            currency = row.get("waehrung")
            betrag_s = row.get("betrag")
            im_cur = row.get("im_cur")
            kosten_art = row.get("kosten_art", "")
            if (
                not isinstance(linie, str) or linie not in ALL_AUFSTELLUNG_LINES
                or not isinstance(currency, str) or not CURRENCY_RE.fullmatch(currency)
                or not isinstance(betrag_s, str) or not AMOUNT_RE.fullmatch(betrag_s)
                or not isinstance(im_cur, bool)
                or (kosten_art != "" and (not isinstance(kosten_art, str) or kosten_art not in ("compute", "volumes", "snapshots", "model")))
            ):
                raise IntegrityError(f"aufstellung file {expected_date}: invalid line fields")
            parsed_lines.append({
                "linie": linie,
                "currency": currency,
                "amount": decimal.Decimal(betrag_s),
                "im_cur": im_cur,
                "kosten_art": kosten_art,
            })
        return {
            "date": expected_date,
            "provisional": prov,
            "lines": parsed_lines,
        }

    def _get_aufstellung_day(self, date_str: str) -> dict | None:
        cache_key = ("aufstellung_day", date_str)
        hit, cached = self._cache.get(cache_key)
        if hit:
            return cached  # type: ignore[return-value]
        key = f"kosten/{self.config.factory}/aufstellung/{date_str}.json"
        loaded = self._read_s3_json(key)
        if loaded is None:
            self._cache.set(cache_key, None)
            return None
        digest, raw_doc = loaded
        validated = self._validate_aufstellung_doc(date_str, raw_doc)
        validated["key"] = key
        validated["sha256"] = digest
        self._cache.set(cache_key, validated)
        return validated

    def _get_aufstellung_manifest(self, month_str: str) -> dict | None:
        cache_key = ("aufstellung_manifest", month_str)
        hit, cached = self._cache.get(cache_key)
        if hit:
            return cached  # type: ignore[return-value]
        key = f"kosten/{self.config.factory}/aufstellung/manifest/{month_str}.json"
        loaded = self._read_s3_json(key)
        if loaded is None:
            self._cache.set(cache_key, None)
            return None
        digest, raw_doc = loaded
        if not isinstance(raw_doc, dict):
            raise IntegrityError(f"aufstellung manifest {month_str} is not a JSON object")
        if raw_doc.get("month") != month_str:
            raise IntegrityError(f"aufstellung manifest {month_str}: month mismatch")
        currency = raw_doc.get("currency")
        if not isinstance(currency, str) or not CURRENCY_RE.fullmatch(currency):
            raise IntegrityError(f"aufstellung manifest {month_str}: invalid currency")
        prov = raw_doc.get("provisional")
        if not isinstance(prov, bool):
            raise IntegrityError(f"aufstellung manifest {month_str}: provisional must be a boolean")
        for req_int in ("billedCostCents", "effectiveCostCents", "aiModelCents"):
            val = raw_doc.get(req_int)
            if isinstance(val, bool) or not isinstance(val, int):
                raise IntegrityError(f"aufstellung manifest {month_str}: {req_int} must be an integer")
        for int_key in ("mtdCeilDeltaCents", "mtd_ceil_delta_cent", "kursdifferenzCents", "kursdifferenz_cent"):
            if int_key in raw_doc:
                val = raw_doc[int_key]
                if isinstance(val, bool) or not isinstance(val, int):
                    raise IntegrityError(f"aufstellung manifest {month_str}: {int_key} must be an integer")
        overhead = raw_doc.get("overheadCents")
        if not isinstance(overhead, dict):
            raise IntegrityError(f"aufstellung manifest {month_str}: overheadCents must be an object")
        for ok in OVERHEAD_LINES:
            ov = overhead.get(ok)
            if isinstance(ov, bool) or not isinstance(ov, int):
                raise IntegrityError(f"aufstellung manifest {month_str}: overheadCents.{ok} must be an integer")
        lines_raw = raw_doc.get("lines")
        if lines_raw is not None:
            if not isinstance(lines_raw, list):
                raise IntegrityError(f"aufstellung manifest {month_str}: lines must be a list")
            for row in lines_raw:
                if (
                    not isinstance(row, dict)
                    or row.get("linie") not in ALL_AUFSTELLUNG_LINES
                    or isinstance(row.get("billedCostCents"), bool)
                    or not isinstance(row.get("billedCostCents"), int)
                    or isinstance(row.get("effectiveCostCents"), bool)
                    or not isinstance(row.get("effectiveCostCents"), int)
                ):
                    raise IntegrityError(f"aufstellung manifest {month_str}: invalid lines entry")
        enriched = dict(raw_doc)
        enriched["_key"] = key
        enriched["_sha256"] = digest
        self._cache.set(cache_key, enriched)
        return enriched

    def get_meta(self) -> dict:
        available_dates, available_months = self._get_index()
        return {
            "schemaVersion": SCHEMA_META,
            "factory": self.config.factory,
            "installation": self.config.installation,
            "availableDates": available_dates,
            "availableMonths": available_months,
            "earliestDate": available_dates[0] if available_dates else None,
            "latestDate": available_dates[-1] if available_dates else None,
        }

    def get_days(
        self,
        *,
        ebene: str | None = None,
        von: str | None = None,
        bis: str | None = None,
        stream: str | None = None,
        caller_spiffe_id: str | None = None,
        allow_task_and_tokens: bool | None = None,
    ) -> dict:
        level = "factory" if (ebene is None or ebene == "") else ebene
        if level not in VALID_EBENEN:
            raise BadRequestError("ebene must be one of factory, stream, task")

        if caller_spiffe_id is not None:
            is_circuit_breaker = caller_spiffe_id in self.config.task_allowed_caller_spiffe_ids
        elif allow_task_and_tokens is not None:
            is_circuit_breaker = bool(allow_task_and_tokens)
        else:
            is_circuit_breaker = False

        if level == "task" and not is_circuit_breaker:
            raise ForbiddenError("ebene=task is restricted strictly to automated budget circuit-breakers")

        stream_filter = "" if stream is None else stream
        if stream_filter != "":
            if level == "factory":
                raise BadRequestError("stream filter is not allowed when ebene=factory")
            if not STREAM_RE.fullmatch(stream_filter):
                raise BadRequestError("stream must be a valid RFC 1035 name or unzugeordnet")

        von_s = "" if von is None else von
        bis_s = "" if bis is None else bis
        if bool(von_s) != bool(bis_s):
            raise BadRequestError("von and bis must both be provided or both omitted")

        available_dates, available_months = self._get_index()
        available_set = set(available_dates)

        if not von_s and not bis_s:
            if available_dates:
                latest_month = available_dates[-1][:7]
                month_dates = [d for d in available_dates if d.startswith(latest_month + "-")]
                von_s = month_dates[0]
                bis_s = month_dates[-1]
            else:
                empty_totals: dict[str, object] = {
                    "currency": self.config.default_currency,
                    "amount": "0",
                    "billed": "0",
                }
                if is_circuit_breaker:
                    empty_totals["estimated"] = "0"
                    empty_totals["tokens"] = "0"
                resp = {
                    "schemaVersion": SCHEMA_DAYS,
                    "factory": self.config.factory,
                    "installation": self.config.installation,
                    "ebene": level,
                    "von": "",
                    "bis": "",
                    "streamFilter": stream_filter,
                    "currency": self.config.default_currency,
                    "provisional": False,
                    "coverage": "fehlend",
                    "gatewayEstimatesSuppressed": not is_circuit_breaker,
                    "availableDates": available_dates,
                    "availableMonths": available_months,
                    "missingDates": [],
                    "streams": [],
                    "totals": empty_totals,
                    "daily": [],
                    "items": [],
                    "sources": [],
                    "ka6837Compliance": _ka6837_compliance_metadata(),
                }
                reject_person_data(resp)
                return resp

        d_von = parse_calendar_date(von_s, "von")
        d_bis = parse_calendar_date(bis_s, "bis")
        if d_von > d_bis:
            raise BadRequestError("von must be <= bis")
        span = (d_bis - d_von).days + 1
        if span > MAX_RANGE_DAYS:
            raise BadRequestError(f"date range exceeds maximum of {MAX_RANGE_DAYS} days")

        requested_dates = [(d_von + timedelta(days=i)).isoformat() for i in range(span)]
        today_utc = self._today_fn()

        mtd_months = sorted({d[:7] for d in requested_dates})
        mtd_provisional: dict[str, bool] = {}
        for m_str in mtd_months:
            prov_flag = self._get_mtd_provisional(m_str)
            mtd_provisional[m_str] = bool(prov_flag)

        missing_dates: list[str] = []
        loaded_days: list[dict] = []
        for d_str in requested_dates:
            if d_str not in available_set:
                missing_dates.append(d_str)
                continue
            day_doc = self._get_day(d_str)
            if day_doc is None:
                missing_dates.append(d_str)
                continue
            loaded_days.append(day_doc)

        currencies: set[str] = set()
        all_currencies: set[str] = set()
        period_streams: set[str] = set()
        for day_doc in loaded_days:
            for row in day_doc["items"]:
                period_streams.add(row["stream"])
                all_currencies.add(row["currency"])
                if stream_filter == "" or row["stream"] == stream_filter:
                    currencies.add(row["currency"])

        if len(currencies) > 1:
            raise IntegrityError(f"mixed currencies across selected range: {sorted(currencies)}")
        if currencies:
            currency = next(iter(currencies))
        elif len(all_currencies) == 1:
            currency = next(iter(all_currencies))
        else:
            currency = self.config.default_currency

        total_amount = decimal.Decimal(0)
        total_billed = decimal.Decimal(0)
        total_estimated = decimal.Decimal(0)
        total_tokens = 0

        daily_out: list[dict] = []
        sources_out: list[dict] = []
        grouped: dict[tuple[str, str], dict] = {}
        # Human/dashboard callers never receive per-task breakdown rows (ka-6837 / INV-2).
        group_by_task = is_circuit_breaker and (
            (level == "task") or (level == "stream" and stream_filter != "")
        )

        for day_doc in loaded_days:
            d_str = day_doc["date"]
            d_obj = date.fromisoformat(d_str)
            day_prov = ((today_utc - d_obj).days <= RESTATE_DAYS) or mtd_provisional.get(d_str[:7], False)

            day_amount = decimal.Decimal(0)
            day_billed = decimal.Decimal(0)
            day_estimated = decimal.Decimal(0)
            day_tokens = 0

            for row in day_doc["items"]:
                if stream_filter != "" and row["stream"] != stream_filter:
                    continue
                day_amount = EXACT.add(day_amount, row["amount"])
                day_billed = EXACT.add(day_billed, row["billed"])
                day_estimated = EXACT.add(day_estimated, row["estimated"])
                day_tokens += row["tokens"]

                g_key = (row["stream"], row["task"]) if group_by_task else (row["stream"], "")
                acc = grouped.get(g_key)
                if acc is None:
                    acc = {
                        "ebene": "task" if group_by_task else "stream",
                        "stream": row["stream"],
                        "task": row["task"] if group_by_task else "",
                        "amount": decimal.Decimal(0),
                        "billed": decimal.Decimal(0),
                        "estimated": decimal.Decimal(0),
                        "tokens": 0,
                        "days": set(),
                    }
                    grouped[g_key] = acc
                acc["amount"] = EXACT.add(acc["amount"], row["amount"])
                acc["billed"] = EXACT.add(acc["billed"], row["billed"])
                acc["estimated"] = EXACT.add(acc["estimated"], row["estimated"])
                acc["tokens"] += row["tokens"]
                acc["days"].add(d_str)

            total_amount = EXACT.add(total_amount, day_amount)
            total_billed = EXACT.add(total_billed, day_billed)
            total_estimated = EXACT.add(total_estimated, day_estimated)
            total_tokens += day_tokens

            day_entry: dict[str, object] = {
                "date": d_str,
                "currency": currency,
                "amount": fmt_decimal(day_amount if is_circuit_breaker else day_billed),
                "billed": fmt_decimal(day_billed),
                "coverage": day_doc["coverage"],
                "provisional": day_prov,
                "asOf": day_doc["asOf"],
                "sourceAsOf": day_doc["sourceAsOf"],
                "snapshotId": day_doc["snapshotId"],
            }
            if is_circuit_breaker:
                day_entry["estimated"] = fmt_decimal(day_estimated)
                day_entry["tokens"] = str(day_tokens)
            daily_out.append(day_entry)

            sources_out.append({
                "date": d_str,
                "key": day_doc["key"],
                "sha256": day_doc["sha256"],
                "asOf": day_doc["asOf"],
                "sourceAsOf": day_doc["sourceAsOf"],
                "coverage": day_doc["coverage"],
            })

        items_out = []
        sort_field = "amount" if is_circuit_breaker else "billed"
        for acc in sorted(grouped.values(), key=lambda a: (-a[sort_field], a["stream"], a["task"])):
            item_entry: dict[str, object] = {
                "ebene": acc["ebene"],
                "stream": acc["stream"],
                "task": acc["task"],
                "currency": currency,
                "amount": fmt_decimal(acc["amount"] if is_circuit_breaker else acc["billed"]),
                "billed": fmt_decimal(acc["billed"]),
                "days": len(acc["days"]),
            }
            if is_circuit_breaker:
                item_entry["estimated"] = fmt_decimal(acc["estimated"])
                item_entry["tokens"] = str(acc["tokens"])
            items_out.append(item_entry)

        if not loaded_days:
            overall_coverage = "fehlend"
            overall_provisional = any(
                ((today_utc - date.fromisoformat(d)).days <= RESTATE_DAYS) or mtd_provisional.get(d[:7], False)
                for d in requested_dates
            )
        else:
            if not missing_dates and all(d["coverage"] == "vollstaendig" for d in loaded_days):
                overall_coverage = "vollstaendig"
            else:
                overall_coverage = "teilweise"
            overall_provisional = any(d["provisional"] for d in daily_out)

        totals_obj: dict[str, object] = {
            "currency": currency,
            "amount": fmt_decimal(total_amount if is_circuit_breaker else total_billed),
            "billed": fmt_decimal(total_billed),
        }
        if is_circuit_breaker:
            totals_obj["estimated"] = fmt_decimal(total_estimated)
            totals_obj["tokens"] = str(total_tokens)

        resp = {
            "schemaVersion": SCHEMA_DAYS,
            "factory": self.config.factory,
            "installation": self.config.installation,
            "ebene": level,
            "von": von_s,
            "bis": bis_s,
            "streamFilter": stream_filter,
            "currency": currency,
            "provisional": overall_provisional,
            "coverage": overall_coverage,
            "gatewayEstimatesSuppressed": not is_circuit_breaker,
            "availableDates": available_dates,
            "availableMonths": available_months,
            "missingDates": missing_dates,
            "streams": sorted(period_streams),
            "totals": totals_obj,
            "daily": daily_out,
            "items": items_out,
            "sources": sources_out,
            "ka6837Compliance": _ka6837_compliance_metadata(),
        }
        reject_person_data(resp)
        return resp

    def get_aufstellung(
        self,
        *,
        ebene: str | None = None,
        von: str | None = None,
        bis: str | None = None,
        caller_spiffe_id: str | None = None,
    ) -> dict:
        """Return reconciled shared overhead, billed/effective cents, signed mtdCeilDeltaCents &
        kursdifferenzCents, and monthly ka-6837 AI spend (enforcing whole closed calendar month ranges
        for non-circuit-breaker callers, per-month manifests in a single unified currency, and zero
        contributor IDs or token rows)."""
        level = "factory" if (ebene is None or ebene == "") else ebene
        if level not in VALID_AUFSTELLUNG_EBENEN:
            raise BadRequestError("ebene for /v1/kosten/aufstellung must be factory or linie")

        is_circuit_breaker = (
            caller_spiffe_id is not None and caller_spiffe_id in self.config.task_allowed_caller_spiffe_ids
        )

        von_s = "" if von is None else von
        bis_s = "" if bis is None else bis
        if bool(von_s) != bool(bis_s):
            raise BadRequestError("von and bis must both be provided or both omitted")

        available_dates, available_months = self._get_aufstellung_index()
        available_set = set(available_dates)
        today_utc = self._today_fn()

        def _empty_aufstellung(*, open_month_withheld: bool = False) -> dict:
            empty_overhead = {k: 0 for k in OVERHEAD_LINES}
            empty_overhead["total"] = 0
            resp_empty: dict[str, object] = {
                "schemaVersion": SCHEMA_AUFSTELLUNG,
                "factory": self.config.factory,
                "installation": self.config.installation,
                "ebene": level,
                "von": "",
                "bis": "",
                "currency": self.config.default_currency,
                "provisional": False,
                "openMonthWithheld": open_month_withheld,
                "availableDates": available_dates,
                "availableMonths": available_months,
                "missingDates": [],
                "billedCostCents": 0,
                "effectiveCostCents": 0,
                "aiModelCents": None if open_month_withheld else 0,
                "overheadCents": empty_overhead,
                "mtdCeilDeltaCents": None,
                "kursdifferenzCents": None,
                "monthlyKa6837": [],
                "lines": [],
                "ka6837Compliance": _ka6837_compliance_metadata(),
                "privacyPolicySha256": privacy_gen.VENDOR_POLICY_SHA256,
                "sources": [],
            }
            reject_person_data(resp_empty)
            return resp_empty

        if not von_s and not bis_s:
            if not available_months:
                return _empty_aufstellung(open_month_withheld=False)
            if is_circuit_breaker:
                selected_month = available_months[-1]
            else:
                closed_months: list[str] = []
                for cand_m in available_months:
                    _, cand_end = _month_bounds(cand_m)
                    if today_utc <= cand_end:
                        continue
                    cand_manifest = self._get_aufstellung_manifest(cand_m)
                    if cand_manifest is not None:
                        through_s = cand_manifest.get("throughDate")
                        if not isinstance(through_s, str) or through_s < cand_end.isoformat():
                            continue
                    elif cand_end.isoformat() not in available_set:
                        continue
                    closed_months.append(cand_m)
                if not closed_months:
                    return _empty_aufstellung(open_month_withheld=True)
                selected_month = closed_months[-1]
            m_start, m_end = _month_bounds(selected_month)
            von_s = m_start.isoformat()
            bis_s = m_end.isoformat()

        d_von = parse_calendar_date(von_s, "von")
        d_bis = parse_calendar_date(bis_s, "bis")
        if d_von > d_bis:
            raise BadRequestError("von must be <= bis")
        _, expected_bis_end = _month_bounds(d_bis.strftime("%Y-%m"))
        if d_von.day != 1 or d_bis != expected_bis_end:
            raise BadRequestError(
                "aufstellung requires whole calendar month bounds (von=YYYY-MM-01, bis=YYYY-MM-<last-day>)"
            )
        span = (d_bis - d_von).days + 1
        if span > MAX_RANGE_DAYS:
            raise BadRequestError(f"date range exceeds maximum of {MAX_RANGE_DAYS} days")

        requested_dates = [(d_von + timedelta(days=i)).isoformat() for i in range(span)]
        covered_months = sorted({d[:7] for d in requested_dates})

        if not is_circuit_breaker:
            for m_str in covered_months:
                _, m_end = _month_bounds(m_str)
                if today_utc <= m_end:
                    raise BadRequestError(
                        f"aufstellung month {m_str} is still open; non-circuit-breaker callers may only query closed calendar months"
                    )

        manifests: dict[str, dict | None] = {m: self._get_aufstellung_manifest(m) for m in covered_months}
        all_have_manifests = bool(covered_months) and all(manifests[m] is not None for m in covered_months)

        if all_have_manifests:
            if not is_circuit_breaker:
                for m_str in covered_months:
                    mdoc_chk = manifests[m_str]
                    assert mdoc_chk is not None
                    _, m_end = _month_bounds(m_str)
                    through_s = mdoc_chk.get("throughDate")
                    if not isinstance(through_s, str) or through_s < m_end.isoformat():
                        raise BadRequestError(
                            f"aufstellung month {m_str} manifest is incomplete (throughDate={through_s!r} < {m_end.isoformat()}); closed month required for non-circuit-breaker callers"
                        )
            manifest_currencies = {manifests[m]["currency"] for m in covered_months}  # type: ignore[index]
            if len(manifest_currencies) > 1:
                raise IntegrityError(f"mixed currencies across aufstellung manifests: {sorted(manifest_currencies)}")
            currency = next(iter(manifest_currencies))
            billed_cents = 0
            effective_cents = 0
            ai_model_cents = 0
            overhead_cents = {k: 0 for k in OVERHEAD_LINES}
            mtd_ceil_delta_cents = 0
            kursdifferenz_cents = 0
            by_line_cents: dict[str, dict[str, int]] = {}
            monthly_ka6837 = []
            sources_out: list[dict] = []
            any_provisional = False
            manifest_day_dates: set[str] = set()

            for m_str in covered_months:
                mdoc = manifests[m_str]
                assert mdoc is not None
                billed_cents += int(mdoc["billedCostCents"])
                effective_cents += int(mdoc["effectiveCostCents"])
                m_ai = int(mdoc["aiModelCents"])
                ai_model_cents += m_ai
                for k in OVERHEAD_LINES:
                    overhead_cents[k] += int(mdoc["overheadCents"][k])
                mtd_ceil_delta_cents += int(mdoc.get("mtdCeilDeltaCents", mdoc.get("mtd_ceil_delta_cent", 0)))
                kursdifferenz_cents += int(mdoc.get("kursdifferenzCents", mdoc.get("kursdifferenz_cent", 0)))
                if mdoc["provisional"]:
                    any_provisional = True
                for d_row in mdoc.get("days") or ():
                    if isinstance(d_row, dict) and isinstance(d_row.get("date"), str):
                        manifest_day_dates.add(d_row["date"])
                for row in mdoc.get("lines") or ():
                    acc = by_line_cents.setdefault(row["linie"], {"billed": 0, "effective": 0})
                    acc["billed"] += int(row["billedCostCents"])
                    acc["effective"] += int(row["effectiveCostCents"])
                monthly_ka6837.append({
                    "month": m_str,
                    "aiModelCents": m_ai,
                    "cadence": privacy_gen.TIER_A_AI_HUMAN_CADENCE,
                    "minCohortKRequired": privacy_gen.K_MINIMUM,
                    "orgRosterKVerified": False,
                })
                sources_out.append({
                    "month": m_str,
                    "key": mdoc["_key"],
                    "sha256": mdoc["_sha256"],
                    "provisional": mdoc["provisional"],
                })

            overhead_cents["total"] = sum(overhead_cents[k] for k in OVERHEAD_LINES)
            lines_out = []
            if level == "linie":
                for linie in sorted(by_line_cents):
                    lines_out.append({
                        "linie": linie,
                        "billedCostCents": by_line_cents[linie]["billed"],
                        "effectiveCostCents": by_line_cents[linie]["effective"],
                    })

            manifest_missing_dates = [d for d in requested_dates if d not in manifest_day_dates]
            overall_provisional = any_provisional or any(
                (today_utc - date.fromisoformat(d)).days <= RESTATE_DAYS for d in requested_dates
            )
            resp = {
                "schemaVersion": SCHEMA_AUFSTELLUNG,
                "factory": self.config.factory,
                "installation": self.config.installation,
                "ebene": level,
                "von": von_s,
                "bis": bis_s,
                "currency": currency,
                "provisional": overall_provisional,
                "availableDates": available_dates,
                "availableMonths": available_months,
                "missingDates": manifest_missing_dates,
                "billedCostCents": billed_cents,
                "effectiveCostCents": effective_cents,
                "aiModelCents": ai_model_cents,
                "overheadCents": overhead_cents,
                "mtdCeilDeltaCents": mtd_ceil_delta_cents,
                "kursdifferenzCents": kursdifferenz_cents,
                "monthlyKa6837": monthly_ka6837,
                "lines": lines_out,
                "ka6837Compliance": _ka6837_compliance_metadata(),
                "privacyPolicySha256": privacy_gen.VENDOR_POLICY_SHA256,
                "sources": sources_out,
            }
            reject_person_data(resp)
            return resp

        # Fallback when per-month reconciled manifests are absent for one or more months:
        # read raw daily aufstellung/<day>.json files in a single unified currency and refuse currency mixing.
        if not is_circuit_breaker:
            for m_str in covered_months:
                _, m_end = _month_bounds(m_str)
                if m_end.isoformat() not in available_set:
                    raise BadRequestError(
                        f"aufstellung month {m_str} lacks final day {m_end.isoformat()}; closed month required for non-circuit-breaker callers"
                    )
        missing_dates: list[str] = []
        loaded_days: list[dict] = []
        for d_str in requested_dates:
            if d_str not in available_set:
                missing_dates.append(d_str)
                continue
            day_doc = self._get_aufstellung_day(d_str)
            if day_doc is None:
                missing_dates.append(d_str)
                continue
            loaded_days.append(day_doc)

        currencies: set[str] = set()
        billed_exact = decimal.Decimal(0)
        effective_exact = decimal.Decimal(0)
        ai_model_exact = decimal.Decimal(0)
        overhead_exact = {k: decimal.Decimal(0) for k in OVERHEAD_LINES}
        monthly_ai_exact: dict[str, decimal.Decimal] = {m: decimal.Decimal(0) for m in covered_months}
        by_line: dict[str, dict[str, decimal.Decimal]] = {}
        sources_out = []

        for day_doc in loaded_days:
            d_str = day_doc["date"]
            m_str = d_str[:7]
            for row in day_doc["lines"]:
                currencies.add(row["currency"])
                val = row["amount"]
                effective_exact = EXACT.add(effective_exact, val)
                if row["im_cur"]:
                    billed_exact = EXACT.add(billed_exact, val)
                if row["kosten_art"] == "model":
                    ai_model_exact = EXACT.add(ai_model_exact, val)
                    monthly_ai_exact[m_str] = EXACT.add(monthly_ai_exact[m_str], val)
                linie = row["linie"]
                if linie in overhead_exact:
                    overhead_exact[linie] = EXACT.add(overhead_exact[linie], val)
                l_acc = by_line.setdefault(
                    linie,
                    {"billed": decimal.Decimal(0), "effective": decimal.Decimal(0)},
                )
                l_acc["effective"] = EXACT.add(l_acc["effective"], val)
                if row["im_cur"]:
                    l_acc["billed"] = EXACT.add(l_acc["billed"], val)
            sources_out.append({
                "date": d_str,
                "key": day_doc["key"],
                "sha256": day_doc["sha256"],
                "provisional": day_doc["provisional"],
            })

        if len(currencies) > 1:
            raise IntegrityError(f"mixed currencies across aufstellung range: {sorted(currencies)}")
        currency = next(iter(currencies)) if currencies else self.config.default_currency

        # Only attach mtdCeilDeltaCents if EVERY covered month has a same-currency MTD statement; never mix currencies.
        mtd_deltas: list[int] = []
        any_mtd_provisional = False
        for m_str in covered_months:
            mtd_doc = self._get_mtd_doc(m_str)
            if mtd_doc is None:
                continue
            if mtd_doc.get("provisional"):
                any_mtd_provisional = True
            mtd_cur = mtd_doc.get("currency")
            if mtd_cur is not None and mtd_cur != currency:
                raise IntegrityError(
                    f"aufstellung currency mismatch between daily lines ({currency}) and MTD {m_str} ({mtd_cur})"
                )
            if "mtdCeilDeltaCents" in mtd_doc or "mtd_ceil_delta_cent" in mtd_doc:
                mtd_deltas.append(int(mtd_doc.get("mtdCeilDeltaCents", mtd_doc.get("mtd_ceil_delta_cent", 0))))
        mtd_ceil_delta_cents_opt: int | None = sum(mtd_deltas) if len(mtd_deltas) == len(covered_months) else None

        overhead_cents = {k: to_cents(overhead_exact[k]) for k in OVERHEAD_LINES}
        overhead_cents["total"] = sum(overhead_cents[k] for k in OVERHEAD_LINES)
        lines_out = []
        if level == "linie":
            for linie in sorted(by_line):
                lines_out.append({
                    "linie": linie,
                    "billedCostCents": to_cents(by_line[linie]["billed"]),
                    "effectiveCostCents": to_cents(by_line[linie]["effective"]),
                })

        monthly_ka6837 = [
            {
                "month": m_str,
                "aiModelCents": to_cents(monthly_ai_exact[m_str]),
                "cadence": privacy_gen.TIER_A_AI_HUMAN_CADENCE,
                "minCohortKRequired": privacy_gen.K_MINIMUM,
                "orgRosterKVerified": False,
            }
            for m_str in covered_months
        ]

        overall_provisional = (
            any_mtd_provisional
            or any(d["provisional"] for d in loaded_days)
            or any((today_utc - date.fromisoformat(d)).days <= RESTATE_DAYS for d in requested_dates)
        )

        resp = {
            "schemaVersion": SCHEMA_AUFSTELLUNG,
            "factory": self.config.factory,
            "installation": self.config.installation,
            "ebene": level,
            "von": von_s,
            "bis": bis_s,
            "currency": currency,
            "provisional": overall_provisional,
            "availableDates": available_dates,
            "availableMonths": available_months,
            "missingDates": missing_dates,
            "billedCostCents": to_cents(billed_exact),
            "effectiveCostCents": to_cents(effective_exact),
            "aiModelCents": to_cents(ai_model_exact),
            "overheadCents": overhead_cents,
            "mtdCeilDeltaCents": mtd_ceil_delta_cents_opt,
            "kursdifferenzCents": None,
            "monthlyKa6837": monthly_ka6837,
            "lines": lines_out,
            "ka6837Compliance": _ka6837_compliance_metadata(),
            "privacyPolicySha256": privacy_gen.VENDOR_POLICY_SHA256,
            "sources": sources_out,
        }
        reject_person_data(resp)
        return resp


class SvidReloader:
    """Strict TLS 1.3 mTLS SSLContext hot-reloader watching svid.pem, svid.key, and bundle.pem."""

    def __init__(self, cert_dir: str | Path):
        self._dir = Path(cert_dir)
        self._svid = self._dir / "svid.pem"
        self._key = self._dir / "svid.key"
        self._bundle = self._dir / "bundle.pem"
        self._lock = threading.Lock()
        self._last_stat: tuple | None = None
        self._ctx: ssl.SSLContext | None = None
        self._ctx, self._last_stat = self._load_fresh()

    def _stat_files(self) -> tuple:
        out = []
        for p in (self._svid, self._key, self._bundle):
            st = os.stat(p)
            out.append((st.st_mtime_ns, st.st_size, st.st_ino))
        return tuple(out)

    def _build_context(self) -> ssl.SSLContext:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.load_cert_chain(certfile=str(self._svid), keyfile=str(self._key))
        ctx.load_verify_locations(cafile=str(self._bundle))
        return ctx

    def _load_fresh(self) -> tuple[ssl.SSLContext, tuple]:
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                before = self._stat_files()
                ctx = self._build_context()
                after = self._stat_files()
                if before == after:
                    return ctx, after
            except (OSError, ssl.SSLError) as err:
                last_err = err
            if attempt < 2:
                time.sleep(0.05)
        if last_err is not None:
            raise last_err
        # Final attempt if files rotated during every retry
        stat_val = self._stat_files()
        return self._build_context(), stat_val

    def is_ready(self) -> bool:
        with self._lock:
            return self._ctx is not None

    def get_context(self) -> ssl.SSLContext:
        with self._lock:
            assert self._ctx is not None
            try:
                cur_stat = self._stat_files()
            except OSError as err:
                LOG.warning("svid stat failed, keeping last-good context: %s", type(err).__name__)
                return self._ctx
            if cur_stat == self._last_stat:
                return self._ctx
            try:
                new_ctx, new_stat = self._load_fresh()
            except (OSError, ssl.SSLError) as err:
                LOG.warning("svid reload failed transiently, keeping last-good context: %s", type(err).__name__)
                return self._ctx
            self._ctx = new_ctx
            self._last_stat = new_stat
            LOG.info("reloaded SPIFFE X.509-SVID and trust bundle")
            return self._ctx


def extract_peer_spiffe_id(cert: dict | None) -> str | None:
    """Return the unique SPIFFE URI SAN of a verified peer certificate, or None fail-closed."""
    if not isinstance(cert, dict):
        return None
    san = cert.get("subjectAltName")
    if not isinstance(san, (list, tuple)):
        return None
    uris = [val for kind, val in san if kind == "URI" and isinstance(val, str)]
    if len(uris) != 1:
        return None
    uri = uris[0]
    return uri if is_valid_spiffe_id(uri) else None


def _write_json(handler: http.server.BaseHTTPRequestHandler, status: int, payload: dict, extra_headers: dict[str, str] | None = None) -> None:
    body = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    if extra_headers:
        for k, v in extra_headers.items():
            handler.send_header(k, v)
    handler.end_headers()
    handler.wfile.write(body)


def _make_api_handler(
    reader: CostReader,
    allowed_spiffe_ids: frozenset[str],
    task_allowed_spiffe_ids: frozenset[str] = frozenset(),
):
    authorized_peers = allowed_spiffe_ids | task_allowed_spiffe_ids

    class ApiHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "kosten-api"
        sys_version = ""

        def log_message(self, format: str, *args) -> None:
            LOG.info("%s", format % args)

        def _authorize_peer(self) -> str | None:
            conn = self.connection
            if not isinstance(conn, ssl.SSLSocket):
                return None
            if conn.version() != "TLSv1.3":
                return None
            peer_id = extract_peer_spiffe_id(conn.getpeercert())
            if peer_id is None or peer_id not in authorized_peers:
                return None
            return peer_id

        def _handle(self, method: str) -> None:
            peer_id = self._authorize_peer()
            if peer_id is None:
                _write_json(self, 403, {"error": "forbidden", "detail": "peer SPIFFE ID not authorized"})
                return

            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            if path not in ("/v1/kosten/meta", "/v1/kosten/days", "/v1/kosten/aufstellung"):
                _write_json(self, 404, {"error": "not_found"})
                return
            if method != "GET":
                _write_json(self, 405, {"error": "method_not_allowed"}, extra_headers={"Allow": "GET"})
                return

            try:
                if path == "/v1/kosten/meta":
                    if parsed.query:
                        raise BadRequestError("unexpected query parameters on /v1/kosten/meta")
                    payload = reader.get_meta()
                elif path == "/v1/kosten/aufstellung":
                    params: dict[str, str] = {}
                    for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True):
                        if k not in VALID_AUFSTELLUNG_PARAMS:
                            raise BadRequestError(f"unsupported query parameter: {k}")
                        if k in params:
                            raise BadRequestError(f"duplicate query parameter: {k}")
                        params[k] = v
                    payload = reader.get_aufstellung(
                        ebene=params.get("ebene"),
                        von=params.get("von"),
                        bis=params.get("bis"),
                        caller_spiffe_id=peer_id,
                    )
                else:
                    params = {}
                    for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True):
                        if k not in VALID_QUERY_PARAMS:
                            raise BadRequestError(f"unsupported query parameter: {k}")
                        if k in params:
                            raise BadRequestError(f"duplicate query parameter: {k}")
                        params[k] = v
                    payload = reader.get_days(
                        ebene=params.get("ebene"),
                        von=params.get("von"),
                        bis=params.get("bis"),
                        stream=params.get("stream"),
                        caller_spiffe_id=peer_id,
                    )
                _write_json(self, 200, payload)
            except BadRequestError as err:
                _write_json(self, 400, {"error": "bad_request", "detail": str(err)})
            except ForbiddenError as err:
                _write_json(self, 403, {"error": "forbidden", "detail": str(err)})
            except IntegrityError as err:
                LOG.error("integrity error serving %s: %s", path, err)
                _write_json(self, 502, {"error": "upstream_integrity_error"})
            except StorageError as err:
                LOG.error("storage error serving %s: %s", path, err)
                _write_json(self, 502, {"error": "storage_unavailable"})
            except Exception as err:
                LOG.error("internal error serving %s: %s", path, type(err).__name__)
                _write_json(self, 500, {"error": "internal_error"})

        def do_GET(self) -> None:
            self._handle("GET")

        def do_POST(self) -> None:
            self._handle("POST")

        def do_PUT(self) -> None:
            self._handle("PUT")

        def do_DELETE(self) -> None:
            self._handle("DELETE")

        def do_PATCH(self) -> None:
            self._handle("PATCH")

        def do_HEAD(self) -> None:
            self._handle("HEAD")

        def do_OPTIONS(self) -> None:
            self._handle("OPTIONS")

    return ApiHandler


def _make_probe_handler(svid_reloader: SvidReloader):
    class ProbeHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "kosten-api"
        sys_version = ""

        def log_message(self, format: str, *args) -> None:
            return

        def _handle(self, method: str) -> None:
            path = urllib.parse.urlsplit(self.path).path
            if path not in ("/healthz", "/readyz"):
                _write_json(self, 404, {"error": "not_found"})
                return
            if method != "GET":
                _write_json(self, 405, {"error": "method_not_allowed"}, extra_headers={"Allow": "GET"})
                return
            if path == "/readyz" and not svid_reloader.is_ready():
                _write_json(self, 503, {"ok": False})
                return
            _write_json(self, 200, {"ok": True})

        def do_GET(self) -> None:
            self._handle("GET")

        def do_POST(self) -> None:
            self._handle("POST")

        def do_PUT(self) -> None:
            self._handle("PUT")

        def do_DELETE(self) -> None:
            self._handle("DELETE")

        def do_HEAD(self) -> None:
            self._handle("HEAD")

    return ProbeHandler


class ReloadingMTLSHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """Multi-threaded HTTP server wrapping each accepted TCP socket with the latest TLS 1.3 mTLS context."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], handler_cls, svid_reloader: SvidReloader):
        self.svid_reloader = svid_reloader
        super().__init__(server_address, handler_cls)

    def process_request_thread(self, request, client_address) -> None:
        tls_sock = None
        try:
            request.settimeout(SOCKET_TIMEOUT_SECONDS)
            ctx = self.svid_reloader.get_context()
            tls_sock = ctx.wrap_socket(request, server_side=True)
            tls_sock.settimeout(SOCKET_TIMEOUT_SECONDS)
            self.finish_request(tls_sock, client_address)
        except (ssl.SSLError, OSError):
            pass
        except Exception:
            self.handle_error(tls_sock or request, client_address)
        finally:
            self.shutdown_request(tls_sock or request)


class ProbeHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def parse_listen_addr(raw: str) -> tuple[str, int]:
    host, sep, port_s = raw.rpartition(":")
    if not sep or not port_s.isdigit():
        raise ValueError(f"invalid listen address {raw!r}; expected host:port")
    port = int(port_s)
    if not (0 <= port <= 65535):
        raise ValueError(f"invalid listen port {port}")
    return host.strip("[]") or "0.0.0.0", port


def _create_s3_client(config: ApiConfig):
    import boto3
    from botocore.config import Config

    session = boto3.Session(region_name=config.region)
    credentials = session.get_credentials()
    if credentials is None or credentials.method != "container-role":
        raise ValueError("kosten-api requires EKS Pod Identity (container-role)")
    boto_cfg = Config(connect_timeout=3, read_timeout=15, retries={"max_attempts": 2, "mode": "standard"})
    return session.client("s3", config=boto_cfg)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Read-only SPIFFE mTLS cost reader service (kosten-api).")
    parser.add_argument("--config", default="/etc/kosten-api/api-config.json", help="Path to api-config.json")
    parser.add_argument("--listen", default="0.0.0.0:8443", help="mTLS API listen address (host:port)")
    parser.add_argument("--probe-listen", default="0.0.0.0:8081", help="Plain HTTP kubelet probe listen address (host:port)")
    parser.add_argument("--cert-dir", default="/var/run/kosten/svid", help="Directory containing svid.pem, svid.key, bundle.pem")
    parser.add_argument(
        "--allowed-caller-spiffe-ids",
        default=None,
        help="Optional comma-separated override of allowed peer SPIFFE IDs (otherwise read from --config)",
    )
    parser.add_argument(
        "--task-allowed-caller-spiffe-ids",
        default=None,
        help="Optional comma-separated override of circuit-breaker SPIFFE IDs allowed to query ebene=task",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    args = parse_args(argv)

    cli_spiffe = None
    if args.allowed_caller_spiffe_ids is not None:
        cli_spiffe = [item.strip() for item in args.allowed_caller_spiffe_ids.split(",") if item.strip()]
    cli_task_spiffe = None
    if args.task_allowed_caller_spiffe_ids is not None:
        cli_task_spiffe = [item.strip() for item in args.task_allowed_caller_spiffe_ids.split(",") if item.strip()]

    config = load_config(
        args.config,
        cli_allowed_spiffe_ids=cli_spiffe,
        cli_task_allowed_spiffe_ids=cli_task_spiffe,
    )
    s3_client = _create_s3_client(config)
    svid_reloader = SvidReloader(args.cert_dir)
    reader = CostReader(config, s3_client)

    api_addr = parse_listen_addr(args.listen)
    probe_addr = parse_listen_addr(args.probe_listen)

    api_server = ReloadingMTLSHTTPServer(
        api_addr,
        _make_api_handler(reader, config.allowed_caller_spiffe_ids, config.task_allowed_caller_spiffe_ids),
        svid_reloader,
    )
    probe_server = ProbeHTTPServer(probe_addr, _make_probe_handler(svid_reloader))

    stop_event = threading.Event()

    def _handle_signal(signum: int, _frame) -> None:
        LOG.info("received signal %d, shutting down", signum)
        stop_event.set()
        threading.Thread(target=api_server.shutdown, daemon=True).start()
        threading.Thread(target=probe_server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    probe_thread = threading.Thread(target=probe_server.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True)
    probe_thread.start()
    LOG.info(
        "kosten-api listening on https://%s:%d (mTLS TLS 1.3) and http://%s:%d (probes) for factory=%s installation=%s",
        api_addr[0], api_addr[1], probe_addr[0], probe_addr[1], config.factory, config.installation,
    )
    try:
        api_server.serve_forever(poll_interval=0.5)
    finally:
        api_server.server_close()
        probe_server.shutdown()
        probe_server.server_close()
        probe_thread.join(timeout=3.0)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        print(f"kosten-api failed: {type(error).__name__}: {error}", file=sys.stderr)
        sys.exit(1)
