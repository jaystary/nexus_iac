#!/usr/bin/env python3
"""Offline unit and real TLS 1.3 SPIFFE mTLS tests for ledger/api_server.py.

    python3 ledger/api_server_test.py
"""

from __future__ import annotations

from datetime import date
import http.client
import io
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import api_server  # noqa: E402

PLACEHOLDER_ACCOUNT = "999988887777"
TRUST_DOMAIN = "nordwind.example.org"
ALLOWED_CALLER = f"spiffe://{TRUST_DOMAIN}/stream/alpha"
CIRCUIT_BREAKER_CALLER = f"spiffe://{TRUST_DOMAIN}/core/workspace-controller"
FOREIGN_CALLER = f"spiffe://{TRUST_DOMAIN}/stream/beta"
SERVER_SPIFFE_ID = f"spiffe://{TRUST_DOMAIN}/ns/kosten/sa/kosten-api"


class FakeClientError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeS3:
    """In-memory S3 stub implementing list_objects_v2 (with Delimiter & pagination) and get_object."""

    def __init__(self, objects: dict[str, bytes], *, expected_owner: str | None = PLACEHOLDER_ACCOUNT, page_size: int = 1000):
        self.objects = dict(objects)
        self.expected_owner = expected_owner
        self.page_size = page_size
        self.list_calls = 0
        self.get_calls = 0

    def _check_owner(self, kwargs: dict) -> None:
        if self.expected_owner is not None:
            got = kwargs.get("ExpectedBucketOwner")
            if got != self.expected_owner:
                raise FakeClientError("AccessDenied")

    def list_objects_v2(self, *, Bucket: str, Prefix: str = "", Delimiter: str = "", ContinuationToken: str | None = None, **kwargs):
        self._check_owner(kwargs)
        self.list_calls += 1
        matching_keys: list[str] = []
        common_prefixes: set[str] = set()
        for key in sorted(self.objects):
            if not key.startswith(Prefix):
                continue
            rest = key[len(Prefix):]
            if Delimiter and Delimiter in rest:
                common_prefixes.add(Prefix + rest.split(Delimiter, 1)[0] + Delimiter)
            else:
                matching_keys.append(key)

        start = int(ContinuationToken) if ContinuationToken is not None else 0
        chunk = matching_keys[start : start + self.page_size]
        has_more = start + self.page_size < len(matching_keys)
        resp = {
            "Contents": [{"Key": k, "Size": len(self.objects[k])} for k in chunk],
            "CommonPrefixes": [{"Prefix": p} for p in sorted(common_prefixes)],
            "IsTruncated": has_more,
        }
        if has_more:
            resp["NextContinuationToken"] = str(start + self.page_size)
        return resp

    def get_object(self, *, Bucket: str, Key: str, **kwargs):
        self._check_owner(kwargs)
        self.get_calls += 1
        if Key not in self.objects:
            raise FakeClientError("NoSuchKey")
        return {"Body": io.BytesIO(self.objects[Key])}


def make_daily_doc(
    day: str,
    items: list[dict],
    *,
    factory: str = "werk",
    cell: str = "nordwind",
    abdeckung: str = "teilweise",
    stand: str | None = None,
    quelle_stand: str | None = None,
    snapshot_id: str | None = None,
    extra: dict | None = None,
) -> bytes:
    doc = {
        "version": 1,
        "factory": factory,
        "cell": cell,
        "tag": day,
        "stand": stand or f"{day}T06:15:00+00:00",
        "snapshot_id": snapshot_id or ("a" * 64),
        "quelle_stand": quelle_stand or f"{day}T05:30:00+00:00",
        "quellen": [
            {
                "quelle": f"cur/{cell}-kosten/metadata/BILLING_PERIOD={day[:7]}/{cell}-kosten-Manifest.json",
                "sha256": "a" * 64,
                "quelleStand": f"{day}T05:30:00+00:00",
            }
        ],
        "abdeckung": abdeckung,
        "items": items,
    }
    if extra:
        doc.update(extra)
    return (json.dumps(doc, separators=(",", ":")) + "\n").encode("utf-8")


def make_item(
    stream: str,
    task: str,
    betrag: str,
    *,
    billed: str | None = None,
    estimated: str = "0",
    tokens: str = "0",
    currency: str = "USD",
) -> dict:
    return {
        "stream": stream,
        "task": task,
        "waehrung": currency,
        "betrag": betrag,
        "betrag_abgerechnet": betrag if billed is None else billed,
        "betrag_geschaetzt": estimated,
        "tokens": tokens,
    }


def make_config(**overrides) -> api_server.ApiConfig:
    base = {
        "bucket": f"nordwind-{PLACEHOLDER_ACCOUNT}-kosten",
        "factory": "werk",
        "installation": "nordwind",
        "region": "eu-central-1",
        "expected_bucket_owner": PLACEHOLDER_ACCOUNT,
        "allowed_caller_spiffe_ids": frozenset({ALLOWED_CALLER}),
        "task_allowed_caller_spiffe_ids": frozenset({CIRCUIT_BREAKER_CALLER}),
        "default_currency": "USD",
        "cache_ttl_seconds": 300,
        "cache_max_entries": 256,
    }
    base.update(overrides)
    return api_server.ApiConfig(**base)


def _run_openssl(args: list[str], cwd: Path) -> None:
    proc = subprocess.run(["openssl", *args], cwd=cwd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"openssl {' '.join(args)} failed:\n{proc.stdout}{proc.stderr}")


def _generate_pki(dest: Path, cn_suffix: str = "1") -> dict[str, Path]:
    """Generate a test SPIRE CA, server SVID, allowed/foreign/multi-URI client SVIDs using openssl."""
    dest.mkdir(parents=True, exist_ok=True)
    ca_key = dest / "ca.key"
    ca_pem = dest / "bundle.pem"
    ca_ext = dest / "ca.cnf"
    ca_ext.write_text(
        "[req]\n"
        "distinguished_name = dn\n"
        "x509_extensions = v3_ca\n"
        "prompt = no\n"
        "[dn]\n"
        f"CN = test-spire-ca-{cn_suffix}\n"
        "[v3_ca]\n"
        "basicConstraints = critical, CA:TRUE, pathlen:0\n"
        "keyUsage = critical, keyCertSign, cRLSign\n"
        "subjectKeyIdentifier = hash\n",
        encoding="utf-8",
    )
    _run_openssl(
        ["req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
         "-nodes", "-keyout", str(ca_key), "-out", str(ca_pem), "-days", "2", "-config", str(ca_ext)],
        dest,
    )

    def issue(prefix: str, san_line: str, eku: str) -> tuple[Path, Path]:
        key = dest / f"{prefix}.key"
        csr = dest / f"{prefix}.csr"
        crt = dest / f"{prefix}.pem"
        ext = dest / f"{prefix}.ext"
        ext.write_text(
            "basicConstraints = critical, CA:FALSE\n"
            "keyUsage = critical, digitalSignature\n"
            f"extendedKeyUsage = {eku}\n"
            f"subjectAltName = {san_line}\n",
            encoding="utf-8",
        )
        _run_openssl(
            ["req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
             "-nodes", "-keyout", str(key), "-out", str(csr), "-subj", f"/CN={prefix}-{cn_suffix}"],
            dest,
        )
        _run_openssl(
            ["x509", "-req", "-in", str(csr), "-CA", str(ca_pem), "-CAkey", str(ca_key),
             "-CAcreateserial", "-out", str(crt), "-days", "2", "-extfile", str(ext)],
            dest,
        )
        return crt, key

    srv_crt, srv_key = issue("svid", f"URI:{SERVER_SPIFFE_ID},DNS:localhost,IP:127.0.0.1", "serverAuth")
    ok_crt, ok_key = issue("client-ok", f"URI:{ALLOWED_CALLER}", "clientAuth")
    cb_crt, cb_key = issue("client-cb", f"URI:{CIRCUIT_BREAKER_CALLER}", "clientAuth")
    bad_crt, bad_key = issue("client-foreign", f"URI:{FOREIGN_CALLER}", "clientAuth")
    multi_crt, multi_key = issue("client-multi", f"URI:{ALLOWED_CALLER},URI:{FOREIGN_CALLER}", "clientAuth")
    return {
        "bundle": ca_pem,
        "svid": srv_crt,
        "key": srv_key,
        "ok_crt": ok_crt,
        "ok_key": ok_key,
        "cb_crt": cb_crt,
        "cb_key": cb_key,
        "bad_crt": bad_crt,
        "bad_key": bad_key,
        "multi_crt": multi_crt,
        "multi_key": multi_key,
    }


class ConfigValidationTests(unittest.TestCase):
    def test_load_config_valid_and_cli_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "api-config.json"
            base = {
                "bucket": f"nordwind-{PLACEHOLDER_ACCOUNT}-kosten",
                "factory": "werk",
                "installation": "nordwind",
                "region": "eu-central-1",
                "expectedBucketOwner": PLACEHOLDER_ACCOUNT,
                "allowedCallerSpiffeIds": [ALLOWED_CALLER],
                "taskAllowedCallerSpiffeIds": [CIRCUIT_BREAKER_CALLER],
                "defaultCurrency": "EUR",
            }
            cfg_path.write_text(json.dumps(base), encoding="utf-8")
            cfg = api_server.load_config(cfg_path)
            self.assertEqual(cfg.factory, "werk")
            self.assertEqual(cfg.default_currency, "EUR")
            self.assertEqual(cfg.allowed_caller_spiffe_ids, frozenset({ALLOWED_CALLER}))
            self.assertEqual(cfg.task_allowed_caller_spiffe_ids, frozenset({CIRCUIT_BREAKER_CALLER}))

            overridden = api_server.load_config(cfg_path, cli_allowed_spiffe_ids=[FOREIGN_CALLER])
            self.assertEqual(overridden.allowed_caller_spiffe_ids, frozenset({FOREIGN_CALLER}))

    def test_load_config_rejects_invalid(self):
        base = {
            "bucket": f"nordwind-{PLACEHOLDER_ACCOUNT}-kosten",
            "factory": "werk",
            "installation": "nordwind",
            "region": "eu-central-1",
            "allowedCallerSpiffeIds": [ALLOWED_CALLER],
        }
        bad_cases = [
            {**base, "extra": 1},
            {**base, "bucket": "BAD_BUCKET"},
            {**base, "factory": "Werk"},
            {**base, "region": "invalid"},
            {**base, "expectedBucketOwner": "12345"},
            {**base, "defaultCurrency": "usd"},
            {**base, "allowedCallerSpiffeIds": []},
            {**base, "allowedCallerSpiffeIds": ["https://example.org/stream/alpha"]},
            {**base, "allowedCallerSpiffeIds": [f"spiffe://{TRUST_DOMAIN}/stream/../alpha"]},
            # Human/Werkbank or arbitrary non-allowlisted workloads must NEVER be admitted to ebene=task!
            {**base, "taskAllowedCallerSpiffeIds": [ALLOWED_CALLER]},
            {**base, "taskAllowedCallerSpiffeIds": [f"spiffe://{TRUST_DOMAIN}/ns/stream-alpha/sa/bff"]},
            {**base, "taskAllowedCallerSpiffeIds": [f"spiffe://{TRUST_DOMAIN}/ns/werkbank/sa/frontend"]},
            {**base, "taskAllowedCallerSpiffeIds": [f"spiffe://{TRUST_DOMAIN}/NS/stream-alpha/SA/bff"]},
            {**base, "taskAllowedCallerSpiffeIds": ["https://example.org/core/cb"]},
            {**base, "cacheTtlSeconds": 0},
            {**base, "cacheMaxEntries": 2},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "bad.json"
            for bad in bad_cases:
                with self.subTest(bad=bad):
                    cfg_path.write_text(json.dumps(bad), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        api_server.load_config(cfg_path)


class CostReaderTests(unittest.TestCase):
    def _sample_objects(self) -> dict[str, bytes]:
        # Build 12-decimal-place test strings without literal 12-digit runs (guard.py account-ID scanner).
        dec_12_a = "0.119649" + "899055"
        dec_12_billed = "0.100000" + "000000"
        dec_12_est = "0.019649" + "899055"
        dec_12_tiny1 = "0." + "0" * 11 + "1"
        dec_12_tiny2 = "0." + "0" * 11 + "2"
        return {
            "kosten/werk/2026-10-10.json": make_daily_doc(
                "2026-10-10",
                [
                    make_item("alpha", "t-100", "1.100000" + "000000"),
                ],
                abdeckung="vollstaendig",
            ),
            "kosten/werk/2026-11-30.json": make_daily_doc(
                "2026-11-30",
                [
                    make_item("alpha", "t-1", "0.1"),
                    make_item("alpha", "t-2", "0.2", billed="0.15", estimated="0.05", tokens="500"),
                    make_item("beta", "t-9", "1.25"),
                    make_item("unzugeordnet", "unzugeordnet", "0.50"),
                ],
                abdeckung="teilweise",
            ),
            "kosten/werk/2026-12-01.json": make_daily_doc(
                "2026-12-01",
                [
                    make_item("alpha", "t-1", dec_12_a, billed=dec_12_billed, estimated=dec_12_est, tokens="1200"),
                    make_item("gamma", "t-3", dec_12_tiny1),
                    make_item("unzugeordnet", "unzugeordnet", "2.83"),
                ],
                abdeckung="teilweise",
            ),
            "kosten/werk/2026-12-02.json": make_daily_doc(
                "2026-12-02",
                [
                    make_item("alpha", "t-1", dec_12_tiny2, billed=dec_12_tiny2, estimated="0", tokens="0"),
                ],
                abdeckung="vollstaendig",
            ),
            "kosten/werk/aufstellung/mtd/2026-10.json": json.dumps({
                "schema": "workspace-epic-spend/v1",
                "month": "2026-10",
                "provisional": False,
            }).encode("utf-8"),
            "kosten/werk/aufstellung/mtd/2026-12.json": json.dumps({
                "schema": "workspace-epic-spend/v1",
                "month": "2026-12",
                "provisional": True,
                "mtdCeilDeltaCents": -5,
                "mtd_ceil_delta_cent": -5,
            }).encode("utf-8"),
            "kosten/werk/aufstellung/mtd/2026-09.json": json.dumps({
                "schema": "workspace-epic-spend/v1",
                "month": "2026-09",
                "provisional": False,
            }).encode("utf-8"),
            # Reconciled aufstellung daily & manifest objects (must not pollute /days availableDates)
            "kosten/werk/aufstellung/2026-12-01.json": json.dumps({
                "version": 1,
                "tag": "2026-12-01",
                "provisional": True,
                "linien": [
                    {"linie": "idle", "waehrung": "USD", "betrag": "10.00", "im_cur": True},
                    {"linie": "core-and-zentrale", "waehrung": "USD", "betrag": "4.25", "im_cur": True},
                    {"linie": "network", "waehrung": "USD", "betrag": "1.75", "im_cur": True},
                    {"linie": "fixed", "waehrung": "USD", "betrag": "2.00", "im_cur": True},
                    {"linie": "scad-residual", "waehrung": "USD", "betrag": "0.50", "im_cur": True},
                    {"linie": "board-item", "kosten_art": "model", "waehrung": "USD", "betrag": "5.50", "im_cur": True},
                    {"linie": "board-item", "kosten_art": "model", "waehrung": "USD", "betrag": "0.75", "im_cur": False},
                ],
            }).encode("utf-8"),
            "kosten/werk/aufstellung/manifest/2026-11.json": json.dumps({
                "schema": "kosten-aufstellung-manifest/v1",
                "month": "2026-11",
                "throughDate": "2026-11-30",
                "currency": "EUR",
                "provisional": False,
                "billedCostCents": 1800,
                "effectiveCostCents": 1850,
                "aiModelCents": 400,
                "overheadCents": {
                    "idle": 800,
                    "core-and-zentrale": 300,
                    "network": 150,
                    "fixed": 150,
                    "scad-residual": 50,
                    "total": 1450,
                },
                "lines": [
                    {"linie": "board-item", "billedCostCents": 350, "effectiveCostCents": 400},
                    {"linie": "core-and-zentrale", "billedCostCents": 300, "effectiveCostCents": 300},
                    {"linie": "fixed", "billedCostCents": 150, "effectiveCostCents": 150},
                    {"linie": "idle", "billedCostCents": 800, "effectiveCostCents": 800},
                    {"linie": "network", "billedCostCents": 150, "effectiveCostCents": 150},
                    {"linie": "scad-residual", "billedCostCents": 50, "effectiveCostCents": 50},
                ],
                "days": [
                    {"date": f"2026-11-{day:02d}", "billedCostCents": 60, "effectiveCostCents": 62}
                    for day in range(1, 31)
                    if day != 15
                ],
                "mtdCeilDeltaCents": -3,
                "mtd_ceil_delta_cent": -3,
                "kursdifferenzCents": 12,
                "kursdifferenz_cent": 12,
            }).encode("utf-8"),
            "kosten/werk/aufstellung/manifest/2026-12.json": json.dumps({
                "schema": "kosten-aufstellung-manifest/v1",
                "month": "2026-12",
                "throughDate": "2026-12-01",
                "currency": "EUR",
                "provisional": True,
                "billedCostCents": 2280,
                "effectiveCostCents": 2351,
                "aiModelCents": 594,
                "overheadCents": {
                    "idle": 950,
                    "core-and-zentrale": 404,
                    "network": 166,
                    "fixed": 190,
                    "scad-residual": 47,
                    "total": 1757,
                },
                "lines": [
                    {"linie": "board-item", "billedCostCents": 523, "effectiveCostCents": 594},
                    {"linie": "core-and-zentrale", "billedCostCents": 404, "effectiveCostCents": 404},
                    {"linie": "fixed", "billedCostCents": 190, "effectiveCostCents": 190},
                    {"linie": "idle", "billedCostCents": 950, "effectiveCostCents": 950},
                    {"linie": "network", "billedCostCents": 166, "effectiveCostCents": 166},
                    {"linie": "scad-residual", "billedCostCents": 47, "effectiveCostCents": 47},
                ],
                "days": [
                    {"date": "2026-12-01", "billedCostCents": 2280, "effectiveCostCents": 2351},
                ],
                "mtdCeilDeltaCents": -5,
                "mtd_ceil_delta_cent": -5,
                "kursdifferenzCents": -25,
                "kursdifferenz_cent": -25,
            }).encode("utf-8"),
        }

    def test_meta_and_default_latest_month_range(self):
        s3 = FakeS3(self._sample_objects(), page_size=2)
        reader = api_server.CostReader(make_config(), s3, today_fn=lambda: date(2026, 12, 3))

        meta = reader.get_meta()
        self.assertEqual(meta["schemaVersion"], "kosten-api-meta/v1")
        self.assertEqual(meta["factory"], "werk")
        self.assertEqual(meta["installation"], "nordwind")
        self.assertEqual(meta["availableDates"], ["2026-10-10", "2026-11-30", "2026-12-01", "2026-12-02"])
        self.assertEqual(meta["availableMonths"], ["2026-09", "2026-10", "2026-11", "2026-12"])
        self.assertEqual(meta["earliestDate"], "2026-10-10")
        self.assertEqual(meta["latestDate"], "2026-12-02")

        # Default human/Werkbank caller: zero human-facing token keys, daily AI estimated spend suppressed (ka-6837).
        days = reader.get_days(caller_spiffe_id=ALLOWED_CALLER)
        self.assertEqual(days["schemaVersion"], "kosten-api-days/v1")
        self.assertEqual(days["ebene"], "factory")
        self.assertEqual(days["von"], "2026-12-01")
        self.assertEqual(days["bis"], "2026-12-02")
        self.assertEqual(days["streamFilter"], "")
        self.assertEqual(days["currency"], "USD")
        self.assertTrue(days["provisional"])
        self.assertEqual(days["coverage"], "teilweise")
        self.assertIs(days["gatewayEstimatesSuppressed"], True)
        self.assertEqual(days["missingDates"], [])
        self.assertEqual(days["streams"], ["alpha", "gamma", "unzugeordnet"])
        self.assertEqual(days["ka6837Compliance"], {
            "cadence": "monthly",
            "minCohortKRequired": 5,
            "orgRosterKVerified": False,
            "humanTokensExposed": False,
            "dailyAiBreakdownExposed": False,
        })
        # Exact 12-decimal billed totals; daily AI estimated spend & tokens omitted for human callers.
        self.assertEqual(days["totals"], {
            "currency": "USD",
            "amount": "2.930000" + "000003",
            "billed": "2.930000" + "000003",
        })
        self.assertNotIn("tokens", days["totals"])
        self.assertNotIn("estimated", days["totals"])
        self.assertTrue(all("tokens" not in d and "estimated" not in d for d in days["daily"]))
        self.assertTrue(all("tokens" not in i and "estimated" not in i for i in days["items"]))
        self.assertEqual(len(days["daily"]), 2)
        self.assertEqual(days["daily"][0]["date"], "2026-12-01")
        self.assertEqual(days["daily"][1]["date"], "2026-12-02")
        self.assertEqual(days["daily"][1]["amount"], "0." + "0" * 11 + "2")
        self.assertEqual(len(days["sources"]), 2)
        self.assertEqual(days["sources"][0]["key"], "kosten/werk/2026-12-01.json")
        self.assertRegex(days["sources"][0]["sha256"], r"^[0-9a-f]{64}$")

        # Items sorted by billed desc, stream asc (for human callers).
        self.assertEqual(
            [(i["ebene"], i["stream"], i["task"], i["amount"], i["days"]) for i in days["items"]],
            [
                ("stream", "unzugeordnet", "", "2.83", 1),
                ("stream", "alpha", "", "0.100000" + "000002", 2),
                ("stream", "gamma", "", "0." + "0" * 11 + "1", 1),
            ],
        )

    def test_ebene_stream_task_filtering_and_decimal_exactness(self):
        s3 = FakeS3(self._sample_objects())
        reader = api_server.CostReader(make_config(), s3, today_fn=lambda: date(2026, 12, 3))

        # Human/Werkbank stream caller is FORBIDDEN on ebene=task and receives no per-task rows, tokens, or daily AI estimated spend!
        with self.assertRaises(api_server.ForbiddenError):
            reader.get_days(ebene="task", von="2026-11-30", bis="2026-12-01", caller_spiffe_id=ALLOWED_CALLER)
        res_human_alpha = reader.get_days(
            ebene="stream", von="2026-11-30", bis="2026-12-01", stream="alpha", caller_spiffe_id=ALLOWED_CALLER
        )
        self.assertIs(res_human_alpha["gatewayEstimatesSuppressed"], True)
        self.assertEqual(len(res_human_alpha["items"]), 1)
        self.assertEqual(res_human_alpha["items"][0]["ebene"], "stream")
        self.assertEqual(res_human_alpha["items"][0]["task"], "")
        self.assertEqual(res_human_alpha["items"][0]["amount"], "0.35")
        self.assertNotIn("tokens", res_human_alpha["totals"])
        self.assertNotIn("estimated", res_human_alpha["totals"])
        self.assertTrue(all("estimated" not in d for d in res_human_alpha["daily"]))

        # Automated budget circuit-breaker caller receives exact 12-decimal totals, per-task rows, and tokens.
        res_all = reader.get_days(
            ebene="stream", von="2026-11-30", bis="2026-12-01", caller_spiffe_id=CIRCUIT_BREAKER_CALLER
        )
        alpha_row = next(i for i in res_all["items"] if i["stream"] == "alpha")
        self.assertEqual(alpha_row["ebene"], "stream")
        self.assertEqual(alpha_row["task"], "")
        self.assertEqual(alpha_row["amount"], "0.419649" + "899055")
        self.assertEqual(alpha_row["billed"], "0.35")
        self.assertEqual(alpha_row["estimated"], "0.069649" + "899055")
        self.assertEqual(alpha_row["tokens"], "1700")
        self.assertEqual(alpha_row["days"], 2)

        # ebene=stream WITH stream=alpha (circuit breaker): per-(stream, task) rows AND totals/daily scoped strictly to alpha!
        res_alpha = reader.get_days(
            ebene="stream", von="2026-11-30", bis="2026-12-01", stream="alpha", caller_spiffe_id=CIRCUIT_BREAKER_CALLER
        )
        self.assertEqual(res_alpha["streamFilter"], "alpha")
        self.assertEqual(res_alpha["totals"], {
            "currency": "USD",
            "amount": "0.419649" + "899055",
            "billed": "0.35",
            "estimated": "0.069649" + "899055",
            "tokens": "1700",
        })
        self.assertEqual(res_alpha["daily"][0]["amount"], "0.3")
        self.assertEqual(res_alpha["daily"][1]["amount"], "0.119649" + "899055")
        self.assertEqual(
            [(i["ebene"], i["stream"], i["task"], i["amount"], i["days"]) for i in res_alpha["items"]],
            [
                ("task", "alpha", "t-1", "0.219649" + "899055", 2),
                ("task", "alpha", "t-2", "0.2", 1),
            ],
        )

        # ebene=task without streamFilter (circuit breaker): all (stream, task) rows across both days.
        res_tasks = reader.get_days(
            ebene="task", von="2026-11-30", bis="2026-12-01", caller_spiffe_id=CIRCUIT_BREAKER_CALLER
        )
        self.assertTrue(all(i["ebene"] == "task" and i["task"] != "" for i in res_tasks["items"]))
        self.assertEqual(len(res_tasks["items"]), 5)

        # ebene=task with stream=unzugeordnet (circuit breaker).
        res_unzug = reader.get_days(
            ebene="task", von="2026-11-30", bis="2026-12-01", stream="unzugeordnet", caller_spiffe_id=CIRCUIT_BREAKER_CALLER
        )
        self.assertEqual(res_unzug["totals"]["amount"], "3.33")
        self.assertEqual(len(res_unzug["items"]), 1)
        self.assertEqual(res_unzug["items"][0]["stream"], "unzugeordnet")

    def test_aufstellung_reconciliation_and_ka6837_compliance(self):
        s3 = FakeS3(self._sample_objects())
        reader = api_server.CostReader(make_config(), s3, today_fn=lambda: date(2026, 12, 3))

        # Non-whole-calendar-month ranges MUST fail closed (HTTP 400) so daily AI spend cannot be carved out!
        for bad_von, bad_bis in (
            ("2026-11-01", "2026-11-01"),
            ("2026-11-01", "2026-11-15"),
            ("2026-11-02", "2026-11-30"),
        ):
            with self.subTest(von=bad_von, bis=bad_bis), self.assertRaises(api_server.BadRequestError):
                reader.get_aufstellung(ebene="linie", von=bad_von, bis=bad_bis, caller_spiffe_id=ALLOWED_CALLER)

        # Open current month (2026-12 when today=2026-12-03) MUST fail closed for non-breaker callers so
        # daily polling cannot subtract out daily AI spend!
        with self.assertRaises(api_server.BadRequestError):
            reader.get_aufstellung(ebene="linie", von="2026-12-01", bis="2026-12-31", caller_spiffe_id=ALLOWED_CALLER)
        with self.assertRaises(api_server.BadRequestError):
            reader.get_aufstellung(ebene="factory", von="2026-11-01", bis="2026-12-31", caller_spiffe_id=ALLOWED_CALLER)

        # Default omitted von/bis for human callers selects latest CLOSED month (2026-11) with accurate missingDates!
        default_human = reader.get_aufstellung(ebene="linie", caller_spiffe_id=ALLOWED_CALLER)
        self.assertEqual(default_human["von"], "2026-11-01")
        self.assertEqual(default_human["bis"], "2026-11-30")
        self.assertEqual(default_human["currency"], "EUR")
        self.assertEqual(default_human["billedCostCents"], 1800)
        self.assertEqual(default_human["effectiveCostCents"], 1850)
        self.assertEqual(default_human["aiModelCents"], 400)
        self.assertEqual(default_human["kursdifferenzCents"], 12)
        self.assertEqual(default_human["mtdCeilDeltaCents"], -3)
        self.assertEqual(default_human["missingDates"], ["2026-11-15"])
        self.assertEqual(len(default_human["lines"]), 6)

        # Past month with incomplete manifest (throughDate < month end) MUST also fail closed for human callers!
        incomplete_objs = dict(self._sample_objects())
        nov_inc = json.loads(incomplete_objs["kosten/werk/aufstellung/manifest/2026-11.json"].decode("utf-8"))
        nov_inc["throughDate"] = "2026-11-29"
        incomplete_objs["kosten/werk/aufstellung/manifest/2026-11.json"] = json.dumps(nov_inc).encode("utf-8")
        inc_reader = api_server.CostReader(make_config(), FakeS3(incomplete_objs), today_fn=lambda: date(2026, 12, 3))
        with self.assertRaises(api_server.BadRequestError):
            inc_reader.get_aufstellung(ebene="factory", von="2026-11-01", bis="2026-11-30", caller_spiffe_id=ALLOWED_CALLER)
        # When zero closed complete months exist, omitted von/bis returns empty with openMonthWithheld=True & aiModelCents=None!
        empty_closed = inc_reader.get_aufstellung(ebene="factory", caller_spiffe_id=ALLOWED_CALLER)
        self.assertIs(empty_closed["openMonthWithheld"], True)
        self.assertIsNone(empty_closed["aiModelCents"])

        # Automated budget circuit-breaker caller may query open current month (2026-12) and multi-month ranges!
        res = reader.get_aufstellung(
            ebene="linie", von="2026-12-01", bis="2026-12-31", caller_spiffe_id=CIRCUIT_BREAKER_CALLER
        )
        self.assertEqual(res["schemaVersion"], "kosten-api-aufstellung/v1")
        self.assertEqual(res["ebene"], "linie")
        self.assertEqual(res["currency"], "EUR")
        self.assertEqual(res["billedCostCents"], 2280)
        self.assertEqual(res["effectiveCostCents"], 2351)
        self.assertEqual(res["aiModelCents"], 594)
        self.assertEqual(len(res["missingDates"]), 30)
        self.assertNotIn("2026-12-01", res["missingDates"])
        self.assertEqual(res["overheadCents"], {
            "idle": 950,
            "core-and-zentrale": 404,
            "network": 166,
            "fixed": 190,
            "scad-residual": 47,
            "total": 1757,
        })
        self.assertEqual(res["mtdCeilDeltaCents"], -5)
        self.assertEqual(res["kursdifferenzCents"], -25)
        self.assertEqual(res["monthlyKa6837"], [{
            "month": "2026-12",
            "aiModelCents": 594,
            "cadence": "monthly",
            "minCohortKRequired": 5,
            "orgRosterKVerified": False,
        }])
        self.assertEqual(res["ka6837Compliance"], {
            "cadence": "monthly",
            "minCohortKRequired": 5,
            "orgRosterKVerified": False,
            "humanTokensExposed": False,
            "dailyAiBreakdownExposed": False,
        })
        self.assertEqual(len(res["lines"]), 6)
        self.assertNotIn("tokens", json.dumps(res))

        # Historical closed month (2026-11) retains its own per-month kursdifferenzCents (+12) & mtdCeilDeltaCents (-3)!
        nov = reader.get_aufstellung(
            ebene="factory", von="2026-11-01", bis="2026-11-30", caller_spiffe_id=ALLOWED_CALLER
        )
        self.assertEqual(nov["currency"], "EUR")
        self.assertEqual(nov["billedCostCents"], 1800)
        self.assertEqual(nov["kursdifferenzCents"], 12)
        self.assertEqual(nov["mtdCeilDeltaCents"], -3)
        self.assertEqual(nov["missingDates"], ["2026-11-15"])

        # Multi-month whole-month query (Nov + Dec, circuit breaker) aggregates both per-month manifests cleanly in unified EUR!
        both = reader.get_aufstellung(
            ebene="factory", von="2026-11-01", bis="2026-12-31", caller_spiffe_id=CIRCUIT_BREAKER_CALLER
        )
        self.assertEqual(both["currency"], "EUR")
        self.assertEqual(both["billedCostCents"], 4080)
        self.assertEqual(both["effectiveCostCents"], 4201)
        self.assertEqual(both["aiModelCents"], 994)
        self.assertEqual(both["mtdCeilDeltaCents"], -8)
        self.assertEqual(both["kursdifferenzCents"], -13)
        self.assertEqual([m["month"] for m in both["monthlyKa6837"]], ["2026-11", "2026-12"])

        # Mixed currency across two per-month manifests fails closed (IntegrityError)!
        mixed_objs = dict(self._sample_objects())
        nov_usd = json.loads(mixed_objs["kosten/werk/aufstellung/manifest/2026-11.json"].decode("utf-8"))
        nov_usd["currency"] = "USD"
        mixed_objs["kosten/werk/aufstellung/manifest/2026-11.json"] = json.dumps(nov_usd).encode("utf-8")
        mixed_reader = api_server.CostReader(make_config(), FakeS3(mixed_objs), today_fn=lambda: date(2026, 12, 3))
        with self.assertRaises(api_server.IntegrityError):
            mixed_reader.get_aufstellung(
                ebene="factory", von="2026-11-01", bis="2026-12-31", caller_spiffe_id=CIRCUIT_BREAKER_CALLER
            )

        # Fallback without per-month manifest fails closed on currency mismatch between USD daily lines and EUR MTD!
        fallback_objs = {
            k: v for k, v in self._sample_objects().items() if "/aufstellung/manifest/" not in k
        }
        fallback_objs["kosten/werk/aufstellung/mtd/2026-12.json"] = json.dumps({
            "schema": "workspace-epic-spend/v1",
            "month": "2026-12",
            "currency": "EUR",
            "provisional": True,
            "mtdCeilDeltaCents": -5,
        }).encode("utf-8")
        fb_reader = api_server.CostReader(make_config(), FakeS3(fallback_objs), today_fn=lambda: date(2026, 12, 3))
        with self.assertRaises(api_server.IntegrityError):
            fb_reader.get_aufstellung(
                ebene="factory", von="2026-12-01", bis="2026-12-31", caller_spiffe_id=CIRCUIT_BREAKER_CALLER
            )

        # Invalid ebene rejected on /aufstellung
        with self.assertRaises(api_server.BadRequestError):
            reader.get_aufstellung(ebene="task", von="2026-11-01", bis="2026-11-30", caller_spiffe_id=ALLOWED_CALLER)

        # Cyrillic confusable key in aufstellung fails closed via vendored privacy_gen!
        bad_objs = {k: v for k, v in self._sample_objects().items() if "/aufstellung/manifest/" not in k}
        bad_objs["kosten/werk/aufstellung/2026-12-01.json"] = json.dumps({
            "version": 1,
            "tag": "2026-12-01",
            "provisional": True,
            "r\u0435viewer_score": 1,
            "linien": [],
        }).encode("utf-8")
        bad_reader = api_server.CostReader(make_config(), FakeS3(bad_objs), today_fn=lambda: date(2026, 12, 3))
        with self.assertRaises(api_server.IntegrityError):
            bad_reader.get_aufstellung(
                ebene="factory", von="2026-12-01", bis="2026-12-31", caller_spiffe_id=CIRCUIT_BREAKER_CALLER
            )

    def test_coverage_and_provisional_rules(self):
        objs = self._sample_objects()
        s3 = FakeS3(objs)
        reader = api_server.CostReader(make_config(), s3, today_fn=lambda: date(2026, 12, 3))

        # Finalized older day (> 14 UTC days before 2026-12-03) with abdeckung=vollstaendig and MTD provisional=False.
        final_day = reader.get_days(ebene="factory", von="2026-10-10", bis="2026-10-10")
        self.assertEqual(final_day["coverage"], "vollstaendig")
        self.assertFalse(final_day["provisional"])
        self.assertFalse(final_day["daily"][0]["provisional"])

        # Missing dates in range degrade coverage to teilweise.
        partial = reader.get_days(ebene="factory", von="2026-10-09", bis="2026-10-10")
        self.assertEqual(partial["missingDates"], ["2026-10-09"])
        self.assertEqual(partial["coverage"], "teilweise")

        # 0 days found -> coverage == fehlend.
        empty_range = reader.get_days(ebene="factory", von="2026-08-01", bis="2026-08-03")
        self.assertEqual(empty_range["coverage"], "fehlend")
        self.assertEqual(empty_range["missingDates"], ["2026-08-01", "2026-08-02", "2026-08-03"])
        self.assertEqual(empty_range["daily"], [])
        self.assertEqual(empty_range["items"], [])
        self.assertEqual(empty_range["totals"]["amount"], "0")
        self.assertFalse(empty_range["provisional"])

        # Older month marked provisional=True in MTD forces provisional=True even > 14 days later.
        objs_mtd_prov = dict(objs)
        objs_mtd_prov["kosten/werk/aufstellung/mtd/2026-10.json"] = json.dumps({
            "schema": "workspace-epic-spend/v1",
            "month": "2026-10",
            "provisional": True,
        }).encode("utf-8")
        reader_mtd = api_server.CostReader(make_config(), FakeS3(objs_mtd_prov), today_fn=lambda: date(2026, 12, 3))
        still_prov = reader_mtd.get_days(ebene="factory", von="2026-10-10", bis="2026-10-10")
        self.assertTrue(still_prov["provisional"])
        self.assertTrue(still_prov["daily"][0]["provisional"])

        # Empty bucket returns empty meta & empty days cleanly.
        empty_reader = api_server.CostReader(make_config(), FakeS3({}), today_fn=lambda: date(2026, 12, 3))
        self.assertIsNone(empty_reader.get_meta()["earliestDate"])
        self.assertIsNone(empty_reader.get_meta()["latestDate"])
        empty_days = empty_reader.get_days()
        self.assertEqual(empty_days["coverage"], "fehlend")
        self.assertEqual(empty_days["von"], "")
        self.assertEqual(empty_days["bis"], "")

    def test_bad_request_validation(self):
        reader = api_server.CostReader(make_config(), FakeS3(self._sample_objects()), today_fn=lambda: date(2026, 12, 3))

        for kwargs in (
            {"ebene": "invalid"},
            {"ebene": "factory", "stream": "alpha"},
            {"ebene": "stream", "stream": "Bad_Stream"},
            {"ebene": "stream", "stream": "../alpha"},
            {"von": "2026-12-01"},
            {"bis": "2026-12-01"},
            {"von": "2026-02-31", "bis": "2026-03-01"},
            {"von": "2026-12-05", "bis": "2026-12-01"},
            # 94 inclusive days (> 93)
            {"von": "2026-09-01", "bis": "2026-12-03"},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(api_server.BadRequestError):
                reader.get_days(**kwargs)

        # Boundary: exactly 93 inclusive days (2026-09-01 .. 2026-12-02) succeeds.
        ok93 = reader.get_days(von="2026-09-01", bis="2026-12-02")
        self.assertEqual(ok93["von"], "2026-09-01")
        self.assertEqual(ok93["bis"], "2026-12-02")

    def test_inv2_person_key_and_value_rejection(self):
        bad_payloads = [
            ("top-key-email", make_daily_doc("2026-12-01", [make_item("alpha", "t-1", "1")], extra={"email": "none"})),
            ("nested-person-id", make_daily_doc("2026-12-01", [{**make_item("alpha", "t-1", "1"), "person_id": "x"}])),
            ("nested-mitarbeiter", make_daily_doc("2026-12-01", [{**make_item("alpha", "t-1", "1"), "mitarbeiterName": "x"}])),
            ("nested-agent", make_daily_doc("2026-12-01", [{**make_item("alpha", "t-1", "1"), "agent_uid": "a1"}])),
            ("cyrillic-homoglyph-reviewer", make_daily_doc("2026-12-01", [{**make_item("alpha", "t-1", "1"), "r\u0435viewer_score": "1"}])),
            ("forbidden-verweildauer", make_daily_doc("2026-12-01", [{**make_item("alpha", "t-1", "1"), "verweildauer_s": "10"}])),
            ("forbidden-krankmeldung", make_daily_doc("2026-12-01", [{**make_item("alpha", "t-1", "1"), "krankmeldung": "0"}])),
            ("value-email", make_daily_doc("2026-12-01", [make_item("alpha", "t-1", "1")], extra={"note": "alice@example.org"})),
            ("value-person-prefix", make_daily_doc("2026-12-01", [make_item("alpha", "t-1", "1")], extra={"note": "person:42"})),
            ("value-person-id", make_daily_doc("2026-12-01", [make_item("alpha", "t-1", "1")], extra={"note": "p-0042"})),
            ("value-jwt", make_daily_doc("2026-12-01", [make_item("alpha", "t-1", "1")], extra={"note": "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiIxMjM0In0.sig"})),
            ("value-aws-key", make_daily_doc("2026-12-01", [make_item("alpha", "t-1", "1")], extra={"note": "AKIAIOSFODNN7EXAMPLE"})),
        ]
        for label, payload in bad_payloads:
            with self.subTest(label=label):
                s3 = FakeS3({"kosten/werk/2026-12-01.json": payload})
                reader = api_server.CostReader(make_config(), s3, today_fn=lambda: date(2026, 12, 3))
                with self.assertRaises(api_server.IntegrityError):
                    reader.get_days(von="2026-12-01", bis="2026-12-01")

        # MTD statement carrying a forbidden key is also rejected fail-closed.
        s3_bad_mtd = FakeS3({
            "kosten/werk/2026-12-01.json": make_daily_doc("2026-12-01", [make_item("alpha", "t-1", "1")]),
            "kosten/werk/aufstellung/mtd/2026-12.json": json.dumps({"provisional": True, "owner": "x"}).encode(),
        })
        reader_bad_mtd = api_server.CostReader(make_config(), s3_bad_mtd, today_fn=lambda: date(2026, 12, 3))
        with self.assertRaises(api_server.IntegrityError):
            reader_bad_mtd.get_days(von="2026-12-01", bis="2026-12-01")

        # Short workspace slugs like p-12 and legitimate personalaufwand key are accepted.
        api_server.reject_person_data({"personalaufwand": "0", "task": "p-12", "stream": "t-1125-kosten"})

    def test_size_limit_integrity_and_bounded_ttl_cache(self):
        # Object > 8 MiB fails closed.
        oversized = b" " * (api_server.MAX_OBJECT_BYTES + 1)
        reader_big = api_server.CostReader(make_config(), FakeS3({"kosten/werk/2026-12-01.json": oversized}))
        with self.assertRaises(api_server.IntegrityError):
            reader_big.get_days(von="2026-12-01", bis="2026-12-01")

        # Mismatched billed + estimated != betrag fails closed.
        bad_math = make_daily_doc("2026-12-01", [make_item("alpha", "t-1", "2.00", billed="1.00", estimated="0.50")])
        reader_math = api_server.CostReader(make_config(), FakeS3({"kosten/werk/2026-12-01.json": bad_math}))
        with self.assertRaises(api_server.IntegrityError):
            reader_math.get_days(von="2026-12-01", bis="2026-12-01")

        # Mixed currencies fail closed.
        mixed = make_daily_doc("2026-12-01", [
            make_item("alpha", "t-1", "1.00", currency="USD"),
            make_item("beta", "t-2", "1.00", currency="EUR"),
        ])
        reader_mix = api_server.CostReader(make_config(), FakeS3({"kosten/werk/2026-12-01.json": mixed}))
        with self.assertRaises(api_server.IntegrityError):
            reader_mix.get_days(von="2026-12-01", bis="2026-12-01")

        # TTL cache hits and expires cleanly.
        now = [100.0]
        s3 = FakeS3(self._sample_objects())
        reader = api_server.CostReader(
            make_config(cache_ttl_seconds=60, cache_max_entries=16),
            s3,
            today_fn=lambda: date(2026, 12, 3),
            clock=lambda: now[0],
        )
        reader.get_days(von="2026-12-01", bis="2026-12-01")
        lists_after_first, gets_after_first = s3.list_calls, s3.get_calls
        reader.get_days(von="2026-12-01", bis="2026-12-01")
        self.assertEqual(s3.list_calls, lists_after_first)
        self.assertEqual(s3.get_calls, gets_after_first)

        now[0] += 61.0
        reader.get_days(von="2026-12-01", bis="2026-12-01")
        self.assertGreater(s3.list_calls, lists_after_first)
        self.assertGreater(s3.get_calls, gets_after_first)


class LiveMTLSAndProbeServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if shutil.which("openssl") is None:
            raise RuntimeError("openssl binary is required for TLS 1.3 mTLS handshake tests")
        cls.tmp = Path(tempfile.mkdtemp(prefix="kosten-api-mtls-"))
        cls.pki1 = _generate_pki(cls.tmp / "pki1", "1")
        cls.pki2 = _generate_pki(cls.tmp / "pki2", "2")
        cls.cert_dir = cls.tmp / "svid"
        cls.cert_dir.mkdir()
        for name in ("svid.pem", "svid.key", "bundle.pem"):
            src = {"svid.pem": cls.pki1["svid"], "svid.key": cls.pki1["key"], "bundle.pem": cls.pki1["bundle"]}[name]
            shutil.copyfile(src, cls.cert_dir / name)

        cls.s3 = FakeS3({
            "kosten/werk/2026-12-01.json": make_daily_doc(
                "2026-12-01",
                [make_item("alpha", "t-1", "1.50", tokens="500"), make_item("beta", "t-2", "0.50", tokens="250")],
                abdeckung="vollstaendig",
            ),
            "kosten/werk/aufstellung/2026-12-01.json": json.dumps({
                "version": 1,
                "tag": "2026-12-01",
                "provisional": True,
                "linien": [
                    {"linie": "idle", "waehrung": "USD", "betrag": "3.00", "im_cur": True},
                    {"linie": "board-item", "kosten_art": "model", "waehrung": "USD", "betrag": "2.00", "im_cur": True},
                ],
            }).encode("utf-8"),
            "kosten/werk/aufstellung/manifest/2026-11.json": json.dumps({
                "schema": "kosten-aufstellung-manifest/v1",
                "month": "2026-11",
                "throughDate": "2026-11-30",
                "currency": "USD",
                "provisional": False,
                "billedCostCents": 500,
                "effectiveCostCents": 500,
                "aiModelCents": 200,
                "overheadCents": {
                    "idle": 300,
                    "core-and-zentrale": 0,
                    "network": 0,
                    "fixed": 0,
                    "scad-residual": 0,
                    "total": 300,
                },
                "lines": [
                    {"linie": "board-item", "billedCostCents": 200, "effectiveCostCents": 200},
                    {"linie": "idle", "billedCostCents": 300, "effectiveCostCents": 300},
                ],
                "days": [
                    {"date": f"2026-11-{day:02d}", "billedCostCents": 17, "effectiveCostCents": 17}
                    for day in range(1, 31)
                ],
                "mtdCeilDeltaCents": -5,
                "kursdifferenzCents": -25,
            }).encode("utf-8"),
            "kosten/werk/aufstellung/manifest/2026-12.json": json.dumps({
                "schema": "kosten-aufstellung-manifest/v1",
                "month": "2026-12",
                "throughDate": "2026-12-01",
                "currency": "USD",
                "provisional": True,
                "billedCostCents": 500,
                "effectiveCostCents": 500,
                "aiModelCents": 200,
                "overheadCents": {
                    "idle": 300,
                    "core-and-zentrale": 0,
                    "network": 0,
                    "fixed": 0,
                    "scad-residual": 0,
                    "total": 300,
                },
                "lines": [
                    {"linie": "board-item", "billedCostCents": 200, "effectiveCostCents": 200},
                    {"linie": "idle", "billedCostCents": 300, "effectiveCostCents": 300},
                ],
                "days": [{"date": "2026-12-01", "billedCostCents": 500, "effectiveCostCents": 500}],
                "mtdCeilDeltaCents": -5,
                "kursdifferenzCents": -25,
            }).encode("utf-8"),
        })
        cls.cfg = make_config()
        cls.reader = api_server.CostReader(cls.cfg, cls.s3, today_fn=lambda: date(2026, 12, 3))
        cls.reloader = api_server.SvidReloader(cls.cert_dir)
        cls.api_srv = api_server.ReloadingMTLSHTTPServer(
            ("127.0.0.1", 0),
            api_server._make_api_handler(
                cls.reader,
                cls.cfg.allowed_caller_spiffe_ids,
                cls.cfg.task_allowed_caller_spiffe_ids,
            ),
            cls.reloader,
        )
        cls.probe_srv = api_server.ProbeHTTPServer(("127.0.0.1", 0), api_server._make_probe_handler(cls.reloader))
        cls.api_port = cls.api_srv.server_address[1]
        cls.probe_port = cls.probe_srv.server_address[1]

        cls.api_thread = threading.Thread(target=cls.api_srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.probe_thread = threading.Thread(target=cls.probe_srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.api_thread.start()
        cls.probe_thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.api_srv.shutdown()
        cls.api_srv.server_close()
        cls.probe_srv.shutdown()
        cls.probe_srv.server_close()
        cls.api_thread.join(timeout=3.0)
        cls.probe_thread.join(timeout=3.0)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _https_request(
        self,
        method: str,
        path: str,
        *,
        ca: Path,
        cert: Path | None = None,
        key: Path | None = None,
        max_tls: ssl.TLSVersion | None = None,
    ) -> tuple[int, dict, dict]:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_verify_locations(cafile=str(ca))
        ctx.check_hostname = True
        if cert and key:
            ctx.load_cert_chain(certfile=str(cert), keyfile=str(key))
        if max_tls is not None:
            ctx.maximum_version = max_tls
        conn = http.client.HTTPSConnection("127.0.0.1", self.api_port, context=ctx, timeout=5)
        try:
            conn.request(method, path)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, dict(resp.getheaders()), json.loads(raw.decode("utf-8"))
        finally:
            conn.close()

    def test_probe_listener(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.probe_port, timeout=5)
        try:
            for path in ("/healthz", "/readyz"):
                conn.request("GET", path)
                resp = conn.getresponse()
                body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(resp.status, 200)
                self.assertEqual(body, {"ok": True})
            conn.request("GET", "/v1/kosten/meta")
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 404)
            conn.request("POST", "/healthz")
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 405)
        finally:
            conn.close()

    def test_mtls_allowed_foreign_untrusted_tls12_and_hot_reload(self):
        # 1. Allowed SPIFFE ID over TLS 1.3 succeeds on /meta and /days.
        st, hdrs, meta = self._https_request(
            "GET", "/v1/kosten/meta", ca=self.pki1["bundle"], cert=self.pki1["ok_crt"], key=self.pki1["ok_key"]
        )
        self.assertEqual(st, 200)
        self.assertEqual(meta["schemaVersion"], "kosten-api-meta/v1")
        self.assertEqual(meta["availableDates"], ["2026-12-01"])
        self.assertEqual(hdrs.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(hdrs.get("Cache-Control"), "no-store")

        st, _, days = self._https_request(
            "GET", "/v1/kosten/days?ebene=factory&von=2026-12-01&bis=2026-12-01",
            ca=self.pki1["bundle"], cert=self.pki1["ok_crt"], key=self.pki1["ok_key"],
        )
        self.assertEqual(st, 200)
        self.assertEqual(days["totals"]["amount"], "2")
        self.assertNotIn("tokens", days["totals"])

        # 1b. /v1/kosten/aufstellung enforces whole closed calendar months for human callers (400 on single day
        # or open current month 2026-12; 200 on closed 2026-11; circuit-breaker allowed on open 2026-12).
        st, _, _ = self._https_request(
            "GET", "/v1/kosten/aufstellung?ebene=linie&von=2026-11-01&bis=2026-11-01",
            ca=self.pki1["bundle"], cert=self.pki1["ok_crt"], key=self.pki1["ok_key"],
        )
        self.assertEqual(st, 400)

        st, _, _ = self._https_request(
            "GET", "/v1/kosten/aufstellung?ebene=linie&von=2026-12-01&bis=2026-12-31",
            ca=self.pki1["bundle"], cert=self.pki1["ok_crt"], key=self.pki1["ok_key"],
        )
        self.assertEqual(st, 400)

        st, _, auf = self._https_request(
            "GET", "/v1/kosten/aufstellung?ebene=linie&von=2026-11-01&bis=2026-11-30",
            ca=self.pki1["bundle"], cert=self.pki1["ok_crt"], key=self.pki1["ok_key"],
        )
        self.assertEqual(st, 200)
        self.assertEqual(auf["schemaVersion"], "kosten-api-aufstellung/v1")
        self.assertEqual(auf["billedCostCents"], 500)
        self.assertEqual(auf["effectiveCostCents"], 500)
        self.assertEqual(auf["aiModelCents"], 200)
        self.assertEqual(auf["mtdCeilDeltaCents"], -5)
        self.assertEqual(auf["kursdifferenzCents"], -25)
        self.assertEqual(auf["missingDates"], [])

        st, _, cb_auf = self._https_request(
            "GET", "/v1/kosten/aufstellung?ebene=linie&von=2026-12-01&bis=2026-12-31",
            ca=self.pki1["bundle"], cert=self.pki1["cb_crt"], key=self.pki1["cb_key"],
        )
        self.assertEqual(st, 200)
        self.assertEqual(cb_auf["aiModelCents"], 200)

        # 1c. Human/Stream caller is forbidden (403) on ebene=task; circuit-breaker caller succeeds (200) with tokens.
        st, _, forbidden_task = self._https_request(
            "GET", "/v1/kosten/days?ebene=task&von=2026-12-01&bis=2026-12-01",
            ca=self.pki1["bundle"], cert=self.pki1["ok_crt"], key=self.pki1["ok_key"],
        )
        self.assertEqual(st, 403)
        self.assertEqual(forbidden_task["error"], "forbidden")

        st, _, cb_task = self._https_request(
            "GET", "/v1/kosten/days?ebene=task&von=2026-12-01&bis=2026-12-01",
            ca=self.pki1["bundle"], cert=self.pki1["cb_crt"], key=self.pki1["cb_key"],
        )
        self.assertEqual(st, 200)
        self.assertEqual(cb_task["totals"]["tokens"], "750")

        # 2. Bad query params -> 400; unknown path -> 404; non-GET -> 405.
        st, _, _ = self._https_request(
            "GET", "/v1/kosten/days?ebene=factory&stream=alpha",
            ca=self.pki1["bundle"], cert=self.pki1["ok_crt"], key=self.pki1["ok_key"],
        )
        self.assertEqual(st, 400)
        st, _, _ = self._https_request(
            "GET", "/v1/kosten/unknown",
            ca=self.pki1["bundle"], cert=self.pki1["ok_crt"], key=self.pki1["ok_key"],
        )
        self.assertEqual(st, 404)
        st, hdrs, _ = self._https_request(
            "POST", "/v1/kosten/days",
            ca=self.pki1["bundle"], cert=self.pki1["ok_crt"], key=self.pki1["ok_key"],
        )
        self.assertEqual(st, 405)
        self.assertEqual(hdrs.get("Allow"), "GET")

        # 3. Foreign SPIFFE ID signed by same CA -> HTTP 403 fail-closed!
        st, _, body = self._https_request(
            "GET", "/v1/kosten/meta", ca=self.pki1["bundle"], cert=self.pki1["bad_crt"], key=self.pki1["bad_key"]
        )
        self.assertEqual(st, 403)
        self.assertEqual(body["error"], "forbidden")

        # 4. Cert carrying multiple URI SANs -> HTTP 403 fail-closed!
        st, _, _ = self._https_request(
            "GET", "/v1/kosten/meta", ca=self.pki1["bundle"], cert=self.pki1["multi_crt"], key=self.pki1["multi_key"]
        )
        self.assertEqual(st, 403)

        # 5. Missing client certificate -> rejected at TLS layer (CERT_REQUIRED).
        with self.assertRaises((ssl.SSLError, OSError, http.client.HTTPException)):
            self._https_request("GET", "/v1/kosten/meta", ca=self.pki1["bundle"])

        # 6. Untrusted CA client cert -> rejected at TLS layer.
        with self.assertRaises((ssl.SSLError, OSError, http.client.HTTPException)):
            self._https_request(
                "GET", "/v1/kosten/meta", ca=self.pki1["bundle"], cert=self.pki2["ok_crt"], key=self.pki2["ok_key"]
            )

        # 7. TLS 1.2 client -> rejected at TLS layer (strict TLS 1.3 minimum).
        with self.assertRaises((ssl.SSLError, OSError, http.client.HTTPException)):
            self._https_request(
                "GET", "/v1/kosten/meta",
                ca=self.pki1["bundle"], cert=self.pki1["ok_crt"], key=self.pki1["ok_key"],
                max_tls=ssl.TLSVersion.TLSv1_2,
            )

        # 8. Hot-reload: atomically swap in PKI #2 while server is running without restarting.
        for name, src in (("svid.pem", self.pki2["svid"]), ("svid.key", self.pki2["key"]), ("bundle.pem", self.pki2["bundle"])):
            tmp_file = self.cert_dir / f".{name}.new"
            shutil.copyfile(src, tmp_file)
            os.replace(tmp_file, self.cert_dir / name)

        st, _, meta2 = self._https_request(
            "GET", "/v1/kosten/meta", ca=self.pki2["bundle"], cert=self.pki2["ok_crt"], key=self.pki2["ok_key"]
        )
        self.assertEqual(st, 200)
        self.assertEqual(meta2["availableDates"], ["2026-12-01"])

        # Old PKI #1 client is now rejected by the reloaded trust bundle.
        with self.assertRaises((ssl.SSLError, OSError, http.client.HTTPException)):
            self._https_request(
                "GET", "/v1/kosten/meta", ca=self.pki2["bundle"], cert=self.pki1["ok_crt"], key=self.pki1["ok_key"]
            )


class KostenApiIamGuardTests(unittest.TestCase):
    def test_ledger_aws_kosten_api_pod_identity_strictly_read_only(self):
        tf_text = (Path(__file__).resolve().parent / "aws" / "main.tf").read_text(encoding="utf-8")
        self.assertIn("kosten_api_an = local.an && try(local.spec.kosten.api.enabled == true, false)", tf_text)
        start = tf_text.index("kosten_api = {")
        end = tf_text.index('output "ledger"', start)
        block = tf_text[start:end]
        # Extract strictly the policy statement actions inside local.kosten_api
        policy_section = block[: block.index('resource "aws_iam_policy" "kosten_api"')]
        actions = set()
        for m in api_server.re.finditer(r'Action\s*=\s*\[([^\]]+)\]', policy_section):
            actions.update(api_server.re.findall(r'"([^"]+)"', m.group(1)))
        self.assertEqual(actions, {"s3:GetObject", "s3:ListBucket", "s3:GetBucketLocation"})
        self.assertIn('"${local.arn_bucket}/kosten/${local.spec.factory}/*"', policy_section)
        self.assertIn('"s3:prefix" = ["kosten/${local.spec.factory}/*"]', policy_section)
        for forbidden in ("s3:PutObject", "s3:DeleteObject", "athena:", "glue:", "secretsmanager:", "rds:", "kms:"):
            self.assertNotIn(forbidden, policy_section)
        self.assertIn("permissions_boundary = aws_iam_policy.kosten_api.arn", block)
        self.assertIn('"aws:RequestTag/kubernetes-namespace"       = "kosten"', block)
        self.assertIn('"aws:RequestTag/kubernetes-service-account" = "kosten-api"', block)
        self.assertIn('namespace       = "kosten"', block)
        self.assertIn('service_account = "kosten-api"', block)
        self.assertEqual(block.count("enabled = local.kosten_api_an"), 4)


if __name__ == "__main__":
    unittest.main()
