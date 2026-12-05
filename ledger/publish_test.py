"""The publisher's checks without AWS: its input, the manifest, the months it builds, statements, MTD epic spend, and ConfigMap upsert.

    python3 ledger/publish_test.py
"""

from datetime import date
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cloud_run as ledger  # noqa: E402
import publish  # noqa: E402

INPUT = {"installation": "nordwind", "factory": "werk", "account": "999988887777", "region": "eu-central-1",
         "natTyp": "t4g.nano", "deklaration": "https://git.example.org/nordwind/declarations.git", "zeitplan": "15 6 * * *"}
SNAPSHOT = {"manifest_sha256": "b" * 64, "billing_month": "2026-11", "manifest_last_modified": "2026-11-21T06:00:00+00:00"}
PRICES = {
    "waehrung": "USD",
    "modelle": {
        "fixture-fast": {"inputNano": 300, "cachedInputNano": 6, "outputNano": 1200, "quelle": "fixture price page", "datum": "2026-11-02"},
    },
}
FX_USD_EUR = {"von": "USD", "nach": "EUR", "kurs": 0.92, "quelle": "ECB reference rate", "datum": "2026-11-01"}


def _line(tag, linie, kosten_art, im_cur, stream, repo, item, model, currency, betrag,
          in_tok="0", cached_tok="0", out_tok="0", tok="0", snap="b" * 64):
    return [tag, linie, kosten_art, "true" if im_cur else "false", stream, repo, str(item), model,
            currency, betrag, in_tok, cached_tok, out_tok, tok, snap]


def _refused(tag, linie, stream, repo, item, model, calls, in_tok="100", cached_tok="0", out_tok="20", tok="120", snap="b" * 64):
    return [tag, linie, stream, repo, str(item), model, str(calls), in_tok, cached_tok, out_tok, tok, snap]


class Publisher(unittest.TestCase):
    def setUp(self):
        ledger.configure(INPUT)

    def test_input(self):
        self.assertEqual((ledger.BUCKET, ledger.EXPORT, ledger.RESULTS, ledger.WORKGROUP, ledger.RAW_SCHEMA, ledger.SCHEMA),
                         ("nordwind-999988887777-kosten", "nordwind-kosten", "s3://nordwind-999988887777-kosten/athena-results/",
                          "nordwind-kosten", "nordwind_kosten_roh", "nordwind_kosten"))
        self.assertEqual((ledger.TARGET_CURRENCY, ledger.FX_RATE, ledger.MODEL_PRICES, ledger.PROVIDER_INVOICES),
                         ("USD", None, None, []))
        ledger.configure({
            **INPUT,
            "waehrung": "EUR",
            "wechselkurs": [
                {"von": "USD", "nach": "EUR", "kurs": 0.90, "quelle": "ECB Nov 1", "datum": "2026-11-01"},
                {"von": "USD", "nach": "EUR", "kurs": 0.95, "quelle": "ECB Nov 20", "datum": "2026-11-20"},
            ],
            "preise": {
                "waehrung": "USD",
                "modelle": {
                    "fixture-fast": [
                        {"inputNano": 300, "cachedInputNano": 6, "outputNano": 1200, "quelle": "p1", "datum": "2026-11-02"},
                        {"inputNano": 400, "cachedInputNano": 10, "outputNano": 1500, "quelle": "p2", "datum": "2026-11-20"},
                    ],
                },
            },
            "provider_rechnungen": [
                {"monat": "2026-11", "provider": "hosted", "waehrung": "USD", "betrag": "12.50",
                 "quelle": "monthly invoice", "datum": "2026-12-02"},
            ],
        })
        self.assertEqual(ledger.TARGET_CURRENCY, "EUR")
        self.assertEqual(ledger.active_fx(ledger.FX_RATE, "2026-11-19")["kurs"], 0.90)
        self.assertEqual(ledger.active_fx(ledger.FX_RATE, "2026-11-20")["kurs"], 0.95)
        # R2: dates preceding earliest declared datum fall back to earliest declared entry (never break days 1..N-1 or restatement).
        self.assertEqual(ledger.active_fx(ledger.FX_RATE, "2026-10-31")["kurs"], 0.90)
        self.assertEqual(ledger.active_model_price(ledger.MODEL_PRICES["modelle"]["fixture-fast"], "2026-11-19")["inputNano"], 300)
        self.assertEqual(ledger.active_model_price(ledger.MODEL_PRICES["modelle"]["fixture-fast"], "2026-11-20")["inputNano"], 400)
        self.assertEqual(ledger.active_model_price(ledger.MODEL_PRICES["modelle"]["fixture-fast"], "2026-10-31")["inputNano"], 300)
        self.assertEqual(len(ledger.PROVIDER_INVOICES), 1)

        for bad in (
            {**INPUT, "account": "12"},
            {**INPUT, "installation": "Nord"},
            {**INPUT, "extra": 1},
            {k: v for k, v in INPUT.items() if k != "natTyp"},
            {**INPUT, "natTyp": "t4g nano"},
            {**INPUT, "waehrung": "GBP"},
            {**INPUT, "wechselkurs": {**FX_USD_EUR, "von": "USD", "nach": "USD"}},
            {**INPUT, "wechselkurs": {**FX_USD_EUR, "kurs": 0}},
            {**INPUT, "wechselkurs": {**FX_USD_EUR, "kurs": True}},
            {**INPUT, "wechselkurs": {**FX_USD_EUR, "datum": "2026-02-31"}},
            {**INPUT, "wechselkurs": []},
            {**INPUT, "wechselkurs": [FX_USD_EUR, FX_USD_EUR]},
            {**INPUT, "wechselkurs": [FX_USD_EUR, {**FX_USD_EUR, "von": "EUR", "nach": "USD", "datum": "2026-11-10"}]},
            {**INPUT, "waehrung": "EUR", "preise": PRICES},
            {**INPUT, "preise": {"waehrung": "USD", "modelle": {}}},
            {**INPUT, "preise": {"waehrung": "USD", "modelle": {"m": []}}},
            {**INPUT, "preise": {"waehrung": "USD", "modelle": {"m": [
                {"inputNano": 1, "cachedInputNano": 0, "outputNano": 0, "quelle": "q", "datum": "2026-11-01"},
                {"inputNano": 2, "cachedInputNano": 0, "outputNano": 0, "quelle": "q", "datum": "2026-11-01"},
            ]}}},
            {**INPUT, "preise": {"waehrung": "USD", "modelle": {"m": {"inputNano": -1, "cachedInputNano": 0, "outputNano": 0, "quelle": "q", "datum": "2026-11-01"}}}},
            {**INPUT, "preise": {"waehrung": "USD", "modelle": {"m": {"inputNano": 1, "cachedInputNano": 0, "outputNano": 0, "quelle": "q", "datum": "2026-02-30"}}}},
            {**INPUT, "provider_rechnungen": [
                {"monat": "2026-11", "provider": "hosted", "waehrung": "USD", "betrag": "1", "quelle": "a", "datum": "2026-12-01"},
                {"monat": "2026-11", "provider": "hosted", "waehrung": "USD", "betrag": "2", "quelle": "b", "datum": "2026-12-01"},
            ]},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ledger.configure(bad)
        with self.assertRaises(ValueError):
            ledger.configure({**INPUT, "cur_exclusions": [{"eks_cluster": "nordwind", "task": "t", "starts_after": "2026-11-19T04:00:00Z",
                                                            "ends_before": "2026-11-19T05:00:00Z", "grund": "own installation"}]})

    def test_manifest(self):
        key = "cur/nordwind-kosten/data/BILLING_PERIOD=2026-10/nordwind-kosten-00001.snappy.parquet"
        other = key.replace("00001", "00002")
        data = json.dumps({"dataFiles": [other, "s3://nordwind-999988887777-kosten/" + key],
                           "additionalOutputFiles": ["s3://different-bucket/helper.parquet"]}).encode()
        first = ledger.prepare_manifest(data, "2026-10-31T06:00:00Z")
        self.assertEqual(first, ledger.prepare_manifest(data, "2026-10-31T06:00:00Z"))
        self.assertEqual((first["billing_month"], first["source_stand"], len(first["snapshot_id"]), first["cell"], first["nat_typ"]),
                         ("2026-10", "2026-10-31 06:00:00", 64, "nordwind", "t4g.nano"))
        self.assertEqual(first["cur_files"], ["s3://nordwind-999988887777-kosten/" + key, "s3://nordwind-999988887777-kosten/" + other])
        for name, value in {
            "empty": {}, "wrong bucket": {"files": ["s3://foreign/" + key]},
            "wrong export": {"files": [key.replace("cur/nordwind-kosten/", "cur/foreign/")]},
            "traversal": {"files": [key.replace("/data/", "/data/../")]},
            "duplicate": {"files": [key, "s3://nordwind-999988887777-kosten/" + key]},
            "mixed format": {"files": [key, "cur/nordwind-kosten/data/file.csv.gz"]},
            "mixed months": {"files": [key, other.replace("2026-10", "2026-09")]},
            "invalid month": {"files": [key.replace("2026-10", "2026-13")]}, "non-object": [key],
        }.items():
            with self.subTest(name), self.assertRaises(ValueError):
                ledger.prepare_manifest(json.dumps(value).encode(), "2026-10-31T06:00:00Z")
        with self.assertRaises(ValueError):
            ledger.prepare_manifest(b" " * (ledger.MAX_MANIFEST + 1), "2026-10-31T06:00:00Z")

    def test_usage_snapshot_paginated_live_traffic_safe_and_aggregate_provenance(self):
        class FakeS3:
            def __init__(self, pages_by_prefix):
                self.pages_by_prefix = pages_by_prefix

            def list_objects_v2(self, Prefix, ContinuationToken=None, **_):
                pages = self.pages_by_prefix.get(Prefix, [[]])
                idx = int(ContinuationToken) if ContinuationToken is not None else 0
                contents = [
                    {"Key": k, "ETag": '"deadbeef"', "Size": 16, "LastModified": ts}
                    for k, ts in pages[idx]
                ]
                has_more = idx + 1 < len(pages)
                out = {"IsTruncated": has_more, "Contents": contents}
                if has_more:
                    out["NextContinuationToken"] = str(idx + 1)
                return out

        fake = FakeS3({
            "model-usage/BILLING_PERIOD=2026-11/": [
                # Page 0: completed day objects + cross-midnight flush at 00:35Z (included under today=2026-11-21 + 2h margin)
                [
                    ("model-usage/BILLING_PERIOD=2026-11/gw-logs_1.txt.gz", "2026-11-20T05:00:00Z"),
                    ("model-usage/BILLING_PERIOD=2026-11/gw-logs_2.txt", "2026-11-21T00:35:00Z"),
                ],
                # Page 1: legacy .json + live traffic during 06:15Z CronJob run (MUST be ignored so current month publishes!)
                [
                    ("model-usage/BILLING_PERIOD=2026-11/legacy.json", "2026-11-20T06:00:00Z"),
                    ("model-usage/BILLING_PERIOD=2026-11/gw-live-during-run.txt.gz", "2026-11-21T06:15:12Z"),
                ],
            ],
            "model-usage/BILLING_PERIOD=2026-12/": [
                [
                    # 25-min cross-month call flushed at 00:25Z on Dec 1 (>5 min, M6!) + later Dec 2 traffic
                    ("model-usage/BILLING_PERIOD=2026-12/gw-logs_spill.txt.gz", "2026-12-01T00:25:00Z"),
                    ("model-usage/BILLING_PERIOD=2026-12/gw-logs_later.txt.gz", "2026-12-02T12:00:00Z"),
                ],
            ],
        })
        # M3: current-month run on 2026-11-21 ignores live 06:15Z traffic and never scans 2026-12.
        live_snap = ledger.usage_snapshot(fake, "2026-11", today="2026-11-21")
        self.assertEqual(live_snap["objects"], 3)
        # Adding another live object at 06:16Z mid-run leaves usage_snapshot identical!
        fake.pages_by_prefix["model-usage/BILLING_PERIOD=2026-11/"][1].append(
            ("model-usage/BILLING_PERIOD=2026-11/gw-live-2.txt.gz", "2026-11-21T06:16:00Z")
        )
        self.assertEqual(ledger.usage_snapshot(fake, "2026-11", today="2026-11-21"), live_snap)
        # M4: single aggregate provenance entry (never per-object explosion past MAX_INPUTS).
        prov = publish.usage_provenance(live_snap)
        self.assertEqual(len(prov), 1)
        self.assertEqual(prov[0]["quelle"], "model-usage/BILLING_PERIOD=2026-11/")
        self.assertEqual(prov[0]["objekte"], 3)
        # M6: restatement rebuild on 2026-12-05 includes all of Nov + Dec 1 00:25Z spill, excludes Dec 2 traffic.
        restate_snap = ledger.usage_snapshot(fake, "2026-11", today="2026-12-05")
        self.assertEqual(restate_snap["objects"], 6)  # 5 in Nov + 1 spill in Dec

        # Year-turn (2026-12 -> 2027-01): restatement rebuild reads 2027-01 spill cleanly.
        yearturn_fake = FakeS3({
            "model-usage/BILLING_PERIOD=2026-12/": [[("model-usage/BILLING_PERIOD=2026-12/gw-dec.txt.gz", "2026-12-31T23:50:00Z")]],
            "model-usage/BILLING_PERIOD=2027-01/": [[
                ("model-usage/BILLING_PERIOD=2027-01/gw-spill.txt.gz", "2027-01-01T00:25:00Z"),
                ("model-usage/BILLING_PERIOD=2027-01/gw-jan2.txt.gz", "2027-01-02T05:00:00Z"),
            ]],
        })
        yt_snap = ledger.usage_snapshot(yearturn_fake, "2026-12", today="2027-01-05")
        self.assertEqual(yt_snap["objects"], 2)

        for bad_key in (
            "model-usage/BILLING_PERIOD=2026-11/bad.parquet",
            "model-usage/BILLING_PERIOD=2026-11/../escape.txt",
            "model-usage/BILLING_PERIOD=2026-11//double.json",
        ):
            with self.subTest(bad_key=bad_key), self.assertRaises(ValueError):
                ledger.usage_snapshot(FakeS3({"model-usage/BILLING_PERIOD=2026-11/": [[(bad_key, "2026-11-20T05:00:00Z")]]}), "2026-11")

    def test_documents_accepts_gateway_task_charset_and_rejects_invalid(self):
        # NIAC-2 MF1: collector.yaml:322 admits OTLP task values matching ^[A-Za-z0-9._:/#-]{1,128}$ (slashes, colons,
        # uppercase, hashes, >63 chars); publish.documents + check_document must accept them without aborting publishing,
        # while keeping strict NAME + <=63 validation on stream and rejecting invalid task strings.
        snap = {
            **SNAPSHOT,
            "manifest_key": "cur/nordwind-kosten/metadata/BILLING_PERIOD=2026-11/nordwind-kosten-Manifest.json",
        }
        inputs = [{"quelle": "model-usage/BILLING_PERIOD=2026-11/", "sha256": "a" * 64, "quelleStand": "2026-11-21T00:10:00+00:00", "objekte": 3}]
        valid_tasks = ("ops/review", "run:1", "Epic#42", "Advisor.v1_check", "A" * 128, "unzugeordnet", "task-a")
        rows = [
            ["2026-11-20", "alpha", task, "USD", "0.10", "0", "0.10", "1000", snap["manifest_sha256"]]
            for task in valid_tasks
        ]
        docs = publish.documents(rows, "werk", snap, inputs, "2026-11-21T06:20:00+00:00", "2026-11-21")
        self.assertEqual([item["task"] for item in docs["2026-11-20"]["items"]], list(valid_tasks))
        self.assertEqual(docs["2026-11-20"]["abdeckung"], "teilweise")

        for bad_stream, bad_task in (
            ("alpha", ""),
            ("alpha", "a" * 129),
            ("alpha", "bad task"),
            ("alpha", "bad;task"),
            ("Alpha", "ops/review"),
            ("bad/stream", "ops/review"),
            ("a" * 64, "ops/review"),
        ):
            with self.subTest(stream=bad_stream, task=bad_task), self.assertRaisesRegex(ValueError, "daily cost row identity"):
                publish.documents(
                    [["2026-11-20", bad_stream, bad_task, "USD", "0.10", "0", "0.10", "1000", snap["manifest_sha256"]]],
                    "werk", snap, inputs, "2026-11-21T06:20:00+00:00", "2026-11-21",
                )

    def test_a_failed_month_does_not_stop_the_next(self):
        def run(month, provisional):
            if month == "2026-10":
                raise ValueError("statement differs from the bill")
            return {"month": month, "provisional": provisional, "status": "succeeded"}

        evidence, failed = publish.each_month([("2026-10", True), ("2026-11", True)], run)
        self.assertEqual(failed, ["2026-10"])
        self.assertEqual([e["status"] for e in evidence], ["failed", "succeeded"])
        self.assertEqual(evidence[0]["error"], "ValueError: statement differs from the bill")

        def stop(month, provisional):
            raise publish.Interrupted("signal 15")

        with self.assertRaises(publish.Interrupted):
            publish.each_month([("2026-10", True), ("2026-11", True)], stop)

    def test_months(self):
        self.assertEqual(publish.months(date(2026, 11, 5)), [("2026-10", True), ("2026-11", True)])
        self.assertEqual(publish.months(date(2026, 11, 14)), [("2026-10", True), ("2026-11", True)])
        self.assertEqual(publish.months(date(2026, 11, 15)), [("2026-10", False), ("2026-11", True)])
        self.assertEqual(publish.months(date(2026, 11, 16)), [("2026-11", True)])
        self.assertEqual(publish.months(date(2026, 11, 1)), [("2026-10", True)])
        self.assertEqual(publish.months(date(2027, 1, 3)), [("2026-12", True), ("2027-01", True)])

    def test_statement_cloud_and_gateway_model_reconciliation(self):
        lines = [
            _line("2026-11-20", "board-item", "compute", True, "alpha", "acme/declarations", 17, "", "USD", "0.30"),
            _line("2026-11-20", "board-item", "volumes", True, "alpha", "acme/declarations", 17, "", "USD", "0.05"),
            _line("2026-11-20", "board-item", "snapshots", True, "alpha", "acme/declarations", 17, "", "USD", "0.02"),
            _line("2026-11-20", "board-item", "model", False, "alpha", "acme/declarations", 17, "fixture-fast", "USD", "0.415",
                  "1000000", "500000", "200000", "1700000"),
            _line("2026-11-20", "unreferenced", "compute", True, "beta", "", 0, "", "USD", "0.20"),
            _line("2026-11-20", "unreferenced", "model", False, "beta", "", 0, "fixture-fast", "USD", "0.04",
                  "100000", "0", "20000", "120000"),
            _line("2026-11-20", "idle", "", True, "", "", 0, "", "USD", "1.12"),
            _line("2026-11-20", "scad-residual", "", True, "", "", 0, "", "USD", "-0.02"),
        ]
        refused = [_refused("2026-11-20", "board-item", "delta", "acme/declarations", 99, "unknown-model", 2)]
        docs = publish.statements(lines, [["2026-11-20", "USD", "1.67"]], SNAPSHOT, "2026-11-21T06:20:00+00:00",
                                  "2026-11-21", True, refused_rows=refused)
        doc = docs["2026-11-20"]
        self.assertEqual((doc["provisional"], doc["rechnung"], doc["installation"]), (True, {"USD": "1.67"}, "nordwind"))
        self.assertEqual(doc["modell_kosten"], {"USD": "0.455"})
        self.assertEqual(doc["refused"][0]["calls"], 2)
        self.assertNotIn("betrag", doc["refused"][0])
        self.assertEqual(doc["linien"][0], {
            "linie": "board-item", "stream": "alpha", "board_repo": "acme/declarations", "board_item": 17,
            "waehrung": "USD", "betrag": "0.3", "im_cur": True, "kosten_art": "compute",
        })
        self.assertEqual(doc["linien"][3]["model"], "fixture-fast")
        self.assertEqual(doc["linien"][3]["cached_input_tokens"], 500000)
        self.assertIsNone(doc["linien"][6]["stream"])

        for bills in (
            [["2026-11-20", "USD", "1.6700000101"]],
            [["2026-11-20", "USD", "1.67"], ["2026-11-20", "EUR", "1"]],
            [["2026-11-20", "USD", "1.67"], ["2026-11-19", "USD", "1"]],
        ):
            with self.subTest(bills=bills), self.assertRaises(ValueError):
                publish.statements(lines, bills, SNAPSHOT, "2026-11-21T06:20:00+00:00", "2026-11-21", True)
        self.assertEqual(publish.statements(lines, [["2026-11-20", "USD", "1.670000001"]], SNAPSHOT, "s", "2026-11-21", False)
                         ["2026-11-20"]["provisional"], False)
        self.assertEqual(publish.statements(lines, [["2026-11-20", "USD", "1.67"]], SNAPSHOT, "s", "2026-11-20", True), {})
        with self.assertRaises(ValueError):
            publish.statements([[*lines[0][:1], "spread", *lines[0][2:]]], [["2026-11-20", "USD", "0.3"]], SNAPSHOT, "s", "2026-11-21", True)
        with self.assertRaises(ValueError):
            publish.statements([[*lines[0][:2], "", *lines[0][3:]]], [["2026-11-20", "USD", "0.3"]], SNAPSHOT, "s", "2026-11-21", True)

    def test_workspace_cost_statement_mtd_exact_ceil_refused_and_effective_fx(self):
        # Include sub-cent daily model charges on epic #23 ($0.004 on Nov 19 + $0.004 on Nov 20 = $0.008 -> 1c in MTD, never 0c!)
        # AND refused unpriced calls on epic #99 (0 priced rows, must flag epic #99 complete=False while #17 and #23 stay complete=True).
        lines = [
            _line("2026-11-19", "board-item", "compute", True, "alpha", "acme/declarations", 17, "", "USD", "1.005"),
            _line("2026-11-19", "board-item", "volumes", True, "alpha", "acme/declarations", 17, "", "USD", "0.25"),
            _line("2026-11-19", "board-item", "snapshots", True, "alpha", "acme/declarations", 17, "", "USD", "0.02"),
            _line("2026-11-19", "board-item", "model", False, "alpha", "acme/declarations", 17, "fixture-fast", "USD", "0.415",
                  "1000000", "500000", "200000", "1700000"),
            _line("2026-11-19", "board-item", "model", False, "alpha", "acme/declarations", 23, "fixture-fast", "USD", "0.004",
                  "10000", "0", "1000", "11000"),
            _line("2026-11-19", "unreferenced", "compute", True, "beta", "", 0, "", "USD", "0.50"),
            _line("2026-11-19", "idle", "", True, "", "", 0, "", "USD", "0.10"),
            _line("2026-11-20", "board-item", "compute", True, "gamma", "acme/declarations", 17, "", "USD", "2.00"),
            _line("2026-11-20", "board-item", "compute", True, "alpha", "acme/declarations", 17, "", "USD", "-0.005"),
            _line("2026-11-20", "board-item", "model", False, "alpha", "acme/declarations", 23, "fixture-fast", "USD", "0.004",
                  "10000", "0", "1000", "11000"),
        ]
        refused = [
            _refused("2026-11-20", "board-item", "delta", "acme/declarations", 99, "unpriced-x", 2),
            _refused("2026-11-20", "unreferenced", "unzugeordnet", "", 0, "unpriced-y", 1),
        ]
        bills = [["2026-11-19", "USD", "1.875"], ["2026-11-20", "USD", "1.995"]]
        day_statements = publish.statements(lines, bills, SNAPSHOT, "2026-11-21T06:20:00+00:00", "2026-11-21", True, refused_rows=refused)
        ws_days = publish.workspace_cost_statements(day_statements, SNAPSHOT, True, target_currency="USD")

        self.assertEqual(set(ws_days), {"2026-11-19", "2026-11-20"})
        # statementRef hashes canonical day rows + refused (<= 128 chars, distinct per day, changes if day rows change).
        ref1 = ws_days["2026-11-19"]["statementRef"]
        ref2 = ws_days["2026-11-20"]["statementRef"]
        self.assertNotEqual(ref1, ref2)
        self.assertTrue(ref1.startswith(f"2026-11-19:{SNAPSHOT['manifest_sha256'][:16]}:"))
        self.assertLessEqual(len(ref1), 128)
        # Mutating a day's model amount changes statementRef even with the same CUR manifest!
        day_statements_alt = publish.statements(
            [lines[0], *lines[1:3], _line("2026-11-19", "board-item", "model", False, "alpha", "acme/declarations", 17, "fixture-fast", "USD", "0.500", "1000000", "500000", "200000", "1700000"), *lines[4:]],
            bills, SNAPSHOT, "2026-11-21T06:20:00+00:00", "2026-11-21", True, refused_rows=refused,
        )
        ws_days_alt = publish.workspace_cost_statements(day_statements_alt, SNAPSHOT, True, target_currency="USD")
        self.assertNotEqual(ws_days_alt["2026-11-19"]["statementRef"], ref1)

        # Daily rows: check exact cents, cached tokens, credit marker, and zero person/PSP fields.
        d1 = ws_days["2026-11-19"]
        self.assertEqual(d1["schema"], "workspace-cost-statement/v1")
        by_kind_17 = {r["lineKind"]: r for r in d1["rows"] if r["boardItem"] == 17}
        self.assertEqual(by_kind_17["compute"]["amountCents"], 101)
        self.assertEqual(by_kind_17["volumes"]["amountCents"], 25)
        self.assertEqual(by_kind_17["snapshots"]["amountCents"], 2)
        self.assertEqual(by_kind_17["model"]["amountCents"], 42)
        self.assertEqual(by_kind_17["model"]["cachedInputTokens"], 500000)
        credit_rows = [r for r in ws_days["2026-11-20"]["rows"] if r["workspace"] == "alpha" and r["lineKind"] == "compute"]
        self.assertEqual(len(credit_rows), 1)
        self.assertEqual(credit_rows[0]["amountCents"], -1)
        self.assertIs(credit_rows[0]["isCredit"], True)
        for day_doc in ws_days.values():
            raw_json = json.dumps(day_doc).lower()
            for forbidden in ("person", "owner", "subject", "email", "psp", "kostenstelle"):
                self.assertNotIn(forbidden, raw_json)
        self.assertEqual(ws_days["2026-11-20"]["refused"][0]["boardItem"], 99)
        self.assertNotIn("amountCents", ws_days["2026-11-20"]["refused"][0])

        comp = publish.provider_comparison(
            [["hosted", "USD", "0.423"]],
            [{"monat": "2026-11", "provider": "hosted", "waehrung": "USD", "betrag": "0.45", "quelle": "inv", "datum": "2026-12-01"}],
            "2026-11", "USD",
        )
        mtd = publish.mtd_epic_spend(
            ws_days, "2026-11", "USD", "2026-11-21T06:20:00+00:00", True,
            snapshot_id=SNAPSHOT["manifest_sha256"], prices=PRICES, provider_comp=comp,
            source_statements=day_statements, checked_at="2026-11-21T06:21:00+00:00", as_of_date="2026-11-21",
        )
        self.assertEqual(mtd["schema"], "workspace-epic-spend/v1")
        self.assertEqual((mtd["throughDate"], mtd["billThrough"]), ("2026-11-20", "2026-11-20"))
        self.assertEqual(mtd["checkedAt"], "2026-11-21T06:21:00+00:00")
        self.assertIs(mtd["complete"], False)
        # 2 refused calls on epic #99 + 1 unreferenced refused call (stream='unzugeordnet') = 3 total.
        self.assertEqual(mtd["refusedCalls"], 3)
        self.assertEqual((mtd["computeCents"], mtd["volumesCents"], mtd["snapshotsCents"], mtd["modelCents"]), (300, 25, 2, 43))
        self.assertEqual((mtd["inputTokens"], mtd["cachedInputTokens"], mtd["outputTokens"]), (1020000, 500000, 202000))
        self.assertEqual(mtd["providerComparison"][0]["deltaCents"], 3)
        self.assertEqual(mtd["priceTable"], {
            "currency": "USD",
            "models": {
                "fixture-fast": {
                    "inputNano": 300,
                    "cachedInputNano": 6,
                    "outputNano": 1200,
                    "source": "fixture price page",
                    "date": "2026-11-02",
                },
            },
        })

        epic17 = next(e for e in mtd["epics"] if e["boardItem"] == 17)
        epic23 = next(e for e in mtd["epics"] if e["boardItem"] == 23)
        epic99 = next(e for e in mtd["epics"] if e["boardItem"] == 99)
        # Epic #17: exact compute = 1.005 + 2.00 - 0.005 = 3.00 -> 300c; model = 0.415 -> ceil = 42c; complete=True!
        self.assertEqual(epic17, {
            "boardRepo": "acme/declarations",
            "boardItem": 17,
            "workspaces": ["alpha", "gamma"],
            "computeCents": 300,
            "volumesCents": 25,
            "snapshotsCents": 2,
            "modelCents": 42,
            "totalCents": 369,
            "inputTokens": 1000000,
            "cachedInputTokens": 500000,
            "outputTokens": 200000,
            "complete": True,
            "refusedCalls": 0,
        })
        # Epic #23: exact model = 0.004 + 0.004 = 0.008 -> ROUND_CEILING = 1c (sub-cent daily charges NEVER lost!).
        self.assertEqual(epic23, {
            "boardRepo": "acme/declarations",
            "boardItem": 23,
            "workspaces": ["alpha"],
            "computeCents": 0,
            "volumesCents": 0,
            "snapshotsCents": 0,
            "modelCents": 1,
            "totalCents": 1,
            "inputTokens": 20000,
            "cachedInputTokens": 0,
            "outputTokens": 2000,
            "complete": True,
            "refusedCalls": 0,
        })
        # Epic #99: only refused calls -> totalCents=0, complete=False, refusedCalls=2 (controller fails closed for #99 only!).
        self.assertEqual(epic99, {
            "boardRepo": "acme/declarations",
            "boardItem": 99,
            "workspaces": ["delta"],
            "computeCents": 0,
            "volumesCents": 0,
            "snapshotsCents": 0,
            "modelCents": 0,
            "totalCents": 0,
            "inputTokens": 0,
            "cachedInputTokens": 0,
            "outputTokens": 0,
            "complete": False,
            "refusedCalls": 2,
        })
        self.assertEqual(mtd["totalCents"], 370)

        # M7 + R2: effective-dated FX (0.90 on Nov 19, 0.95 on Nov 20) converts each day at its own active rate,
        # AND a single mid-month datum (2026-11-20) still converts earlier day 2026-11-19 via earliest-entry fallback!
        fx_sched = [
            {"von": "USD", "nach": "EUR", "kurs": 0.90, "quelle": "ECB Nov 1", "datum": "2026-11-01"},
            {"von": "USD", "nach": "EUR", "kurs": 0.95, "quelle": "ECB Nov 20", "datum": "2026-11-20"},
        ]
        with self.assertRaises(ValueError):
            publish.workspace_cost_statements(day_statements, SNAPSHOT, True, target_currency="EUR", fx=None)
        ws_eur = publish.workspace_cost_statements(day_statements, SNAPSHOT, True, target_currency="EUR", fx=fx_sched)
        # Nov 19 volumes 0.25 USD * 0.90 = 0.225 EUR -> 23c; Nov 20 gamma compute 2.00 USD * 0.95 = 1.90 EUR -> 190c.
        d19_vol = next(r for r in ws_eur["2026-11-19"]["rows"] if r["lineKind"] == "volumes")
        d20_gamma = next(r for r in ws_eur["2026-11-20"]["rows"] if r["workspace"] == "gamma")
        self.assertEqual(d19_vol["amountCents"], 23)
        self.assertEqual(d20_gamma["amountCents"], 190)
        mtd_eur = publish.mtd_epic_spend(
            ws_eur, "2026-11", "EUR", "2026-11-21T06:20:00+00:00", True,
            fx=fx_sched, prices=PRICES, source_statements=day_statements, as_of_date="2026-11-20",
        )
        self.assertEqual(mtd_eur["currency"], "EUR")
        # Epic #17 EUR exact: compute 1.005*0.90 + (2.00-0.005)*0.95 = 0.9045 + 1.89525 = 2.79975 -> ceil 280c;
        # volumes 0.25*0.90 = 0.225 -> ceil 23c; snapshots 0.02*0.90 = 0.018 -> ceil 2c; model 0.415*0.90 = 0.3735 -> ceil 38c;
        # Epic #23 EUR exact: 0.004*0.90 + 0.004*0.95 = 0.0074 -> ceil 1c. Total = 280+23+2+38+1 = 344c.
        self.assertEqual((mtd_eur["computeCents"], mtd_eur["volumesCents"], mtd_eur["snapshotsCents"], mtd_eur["modelCents"], mtd_eur["totalCents"]),
                         (280, 23, 2, 39, 344))
        # Active FX on 2026-11-20 is 0.95: 300 * 0.95 = 285, 6 * 0.95 = 5.70 -> ceil 6, 1200 * 0.95 = 1140.
        self.assertEqual(mtd_eur["exchangeRate"], {
            "from": "USD", "to": "EUR", "rate": 0.95, "source": "ECB Nov 20", "date": "2026-11-20",
        })
        self.assertEqual(mtd_eur["priceTable"], {
            "currency": "EUR",
            "models": {
                "fixture-fast": {
                    "inputNano": 285,
                    "cachedInputNano": 6,
                    "outputNano": 1140,
                    "source": "fixture price page",
                    "date": "2026-11-02",
                },
            },
        })
        # R2 mid-month single datum (2026-11-20) converts earlier day 2026-11-19 using the earliest declared entry.
        fx_mid = {"von": "USD", "nach": "EUR", "kurs": 0.95, "quelle": "ECB mid-month", "datum": "2026-11-20"}
        ws_eur_mid = publish.workspace_cost_statements(day_statements, SNAPSHOT, True, target_currency="EUR", fx=fx_mid)
        d19_vol_mid = next(r for r in ws_eur_mid["2026-11-19"]["rows"] if r["lineKind"] == "volumes")
        self.assertEqual(d19_vol_mid["amountCents"], 24)  # 0.25 * 0.95 = 0.2375 -> 24c

        # Month-start empty MTD (before first bill arrives): epics = [], all counters 0, complete = True, checkedAt set.
        empty = publish.mtd_epic_spend({}, "2026-12", "USD", "2026-12-01T06:15:00+00:00", True, checked_at="2026-12-01T06:15:00+00:00")
        self.assertEqual(empty["month"], "2026-12")
        self.assertEqual(empty["epics"], [])
        self.assertEqual((empty["computeCents"], empty["volumesCents"], empty["snapshotsCents"], empty["modelCents"], empty["totalCents"]), (0, 0, 0, 0, 0))
        self.assertEqual((empty["inputTokens"], empty["cachedInputTokens"], empty["outputTokens"]), (0, 0, 0))
        self.assertIs(empty["complete"], True)
        self.assertEqual(empty["refusedCalls"], 0)
        self.assertEqual(empty["checkedAt"], "2026-12-01T06:15:00+00:00")
        self.assertIsNone(empty["throughDate"])
        self.assertIsNone(empty["billThrough"])
        self.assertIsNone(empty["snapshotId"])

        with self.assertRaises(ValueError):
            publish.mtd_epic_spend(ws_days, "2026-12", "USD", "2026-12-01T06:15:00+00:00", True)

    def test_spend_configmap_upsert_liveness_checked_at_and_missing_ca_refused(self):
        mtd1 = publish.mtd_epic_spend({}, "2026-12", "USD", "2026-12-01T06:15:00+00:00", True, checked_at="2026-12-01T06:15:00+00:00")
        mtd1_same_check = publish.mtd_epic_spend({}, "2026-12", "USD", "2026-12-01T06:15:05+00:00", True, checked_at="2026-12-01T06:15:00+00:00")
        mtd1_next_run = publish.mtd_epic_spend({}, "2026-12", "USD", "2026-12-01T07:15:00+00:00", True, checked_at="2026-12-01T07:15:00+00:00")

        store = {}
        calls = []

        def fake_req(url, token, _ctx, method="GET", body=None):
            calls.append((method, url))
            self.assertEqual(token, "fixture-sa-token")
            if method == "GET":
                if "cm" not in store:
                    raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
                return store["cm"]
            if method == "POST":
                body["metadata"]["resourceVersion"] = "1"
                store["cm"] = body
                return body
            if method == "PUT":
                self.assertEqual(body["metadata"]["resourceVersion"], store["cm"]["metadata"]["resourceVersion"])
                body["metadata"]["resourceVersion"] = str(int(body["metadata"]["resourceVersion"]) + 1)
                store["cm"] = body
                return body
            raise AssertionError(method)

        with tempfile.TemporaryDirectory() as tmp:
            tok = Path(tmp) / "token"
            tok.write_text("fixture-sa-token\n", encoding="utf-8")
            missing_ca = Path(tmp) / "missing-ca.crt"
            with self.assertRaisesRegex(ValueError, "ServiceAccount CA bundle missing"):
                publish.upsert_spend_configmap(mtd1, host="10.0.0.1", port="443",
                                               token_path=tok, ca_path=missing_ca, request_fn=fake_req)
            ca = Path(tmp) / "ca.crt"
            key = Path(tmp) / "ca.key"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                 "-nodes", "-keyout", str(key), "-out", str(ca), "-days", "1", "-subj", "/CN=fixture-ca"],
                check=True, capture_output=True,
            )
            self.assertEqual(publish.upsert_spend_configmap(mtd1, host="10.0.0.1", port="443",
                                                            token_path=tok, ca_path=ca, request_fn=fake_req), "created")
            # Same checkedAt -> unchanged; advancing checkedAt -> updated so controller sees fresh liveness!
            self.assertEqual(publish.upsert_spend_configmap(mtd1_same_check, host="10.0.0.1", port="443",
                                                            token_path=tok, ca_path=ca, request_fn=fake_req), "unchanged")
            self.assertEqual(publish.upsert_spend_configmap(mtd1_next_run, host="10.0.0.1", port="443",
                                                            token_path=tok, ca_path=ca, request_fn=fake_req), "updated")
            self.assertEqual([m for m, _ in calls], ["GET", "POST", "GET", "GET", "PUT"])
            self.assertEqual(store["cm"]["metadata"]["annotations"]["fabrik.example.org/checked-at"], "2026-12-01T07:15:00+00:00")
            # S3 _stable_doc still treats mtd1 and mtd1_next_run as identical to prevent S3 version bloat.
            self.assertEqual(publish._stable_doc(mtd1), publish._stable_doc(mtd1_next_run))

    def test_glue_iam_views_match_cloud_run_and_dbt_models(self):
        # Drift guard: ledger/aws/main.tf local.views (both aws_iam_policy.publisher and its permissions_boundary)
        # must stay identical to ledger/cloud_run.py VIEWS and ledger/models/*.sql (Refs #106, #108).
        ledger_dir = Path(__file__).resolve().parent
        tf_text = (ledger_dir / "aws" / "main.tf").read_text(encoding="utf-8")
        # Strip HCL comments (#, //, /* ... */) outside quoted strings before matching local.views.
        code_lines, in_block = [], False
        for line in tf_text.splitlines():
            if in_block:
                if "*/" not in line:
                    continue
                line, in_block = line.split("*/", 1)[1], False
            out, in_str, i = [], False, 0
            while i < len(line):
                ch = line[i]
                if in_str:
                    out.append(ch)
                    if ch == "\\" and i + 1 < len(line):
                        out.append(line[i + 1])
                        i += 2
                        continue
                    if ch == '"':
                        in_str = False
                elif ch == '"':
                    in_str = True
                    out.append(ch)
                elif ch == "#" or line.startswith("//", i):
                    break
                elif line.startswith("/*", i):
                    end = line.find("*/", i + 2)
                    if end == -1:
                        in_block = True
                        break
                    i = end + 2
                    continue
                else:
                    out.append(ch)
                i += 1
            code_lines.append("".join(out))
        stripped = "\n".join(code_lines)
        match = re.search(r"\bviews\s*=\s*\[(.*?)\]", stripped, re.S)
        self.assertIsNotNone(match, "local.views list not found in ledger/aws/main.tf")
        tf_views = re.findall(r'"([^"]+)"', match.group(1))
        self.assertEqual(len(tf_views), len(set(tf_views)), f"duplicate view(s) in ledger/aws/main.tf: {tf_views}")
        self.assertEqual(set(tf_views), ledger.VIEWS)

        dbt_models = {p.stem for p in (ledger_dir / "models").glob("*.sql")}
        self.assertEqual(dbt_models, ledger.VIEWS)

        # Ensure local.views feeds view_glue, both GlueLesen and Views statements, and the publisher role's permissions_boundary.
        self.assertRegex(stripped, r'view_glue\s*=\s*concat\(.*for\s+v\s+in\s+local\.views\s*:\s*"\$\{local\.glue\}:table/\$\{local\.view_schema\}/\$\{v\}"')
        self.assertRegex(stripped, r'Sid\s*=\s*"GlueLesen"[^\n]*Resource\s*=\s*distinct\(concat\(local\.raw_glue,\s*local\.view_glue\)\)')
        self.assertRegex(stripped, r'Sid\s*=\s*"Views"[^\n]*Resource\s*=\s*local\.view_glue')
        self.assertRegex(stripped, r'permissions_boundary\s*=\s*aws_iam_policy\.publisher\.arn')

    def test_h26_real_spend_metering_isolated_from_enterprise_test_postings(self):
        # H26 (NIAC-3, Issue #121): ledger/ meters real AWS CUR + real model spend identically on bau/exp
        # simulation installations while holding zero access or ingestion path to RDS enterprise/testdaten postings.
        ledger_dir = Path(__file__).resolve().parent
        tf_text = (ledger_dir / "aws" / "main.tf").read_text(encoding="utf-8")
        # Publisher activation depends strictly on spec.kosten (never disabled by spec.typ or spec.core.simMode).
        self.assertRegex(tf_text, r"an\s*=\s*try\(local\.spec\.kosten,\s*null\)\s*!=\s*null")
        self.assertNotIn("simMode", tf_text)
        # Zero RDS permissions, zero enterprise/adapter secret access, strictly two raw tables (cur_rows, model_usage).
        self.assertNotRegex(tf_text, r"\brds:")
        self.assertNotIn("adapter-", tf_text)
        self.assertNotIn("enterprise-owner-db", tf_text)
        self.assertNotIn("enterprise-api-db", tf_text)
        self.assertNotIn("catalog-writer-db", tf_text)
        self.assertNotIn("enterprise-seal-key", tf_text)
        self.assertNotIn("enterprise-assertion-keys", tf_text)
        self.assertNotIn("adapter-assertion-keys", tf_text)
        self.assertNotIn("testdaten", tf_text.lower())

        sources_text = (ledger_dir / "models" / "sources.yml").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"identifier:\s*([a-z0-9_]+)", sources_text), ["cur_rows", "model_usage"])
        for sql_file in sorted((ledger_dir / "models").glob("*.sql")):
            sql_text = sql_file.read_text(encoding="utf-8").lower()
            self.assertNotIn("testdaten", sql_text, sql_file.name)
            self.assertNotIn("enterprise", sql_text, sql_file.name)
        publish_text = (ledger_dir / "publish.py").read_text(encoding="utf-8").lower()
        self.assertNotIn("testdaten", publish_text)
        self.assertNotIn("psycopg", publish_text)

        # Functional proof: a non-prod exp simulation cell still publishes exact real AWS + model spend statements.
        snap = {
            "billing_month": "2026-11",
            "manifest_key": "cur/sim-exp-kosten/metadata/BILLING_PERIOD=2026-11/sim-exp-kosten-Manifest.json",
            "manifest_sha256": "b" * 64,
            "manifest_last_modified": "2026-11-26T06:00:00+00:00",
        }
        orig_cell, orig_factory = ledger.CELL, ledger.FACTORY
        try:
            ledger.CELL, ledger.FACTORY = "sim-exp", "werk"
            line_rows = [
                ["2026-11-25", "board-item", "compute", "true", "alpha", "werk/board", "7", "", "USD", "1.25", "0", "0", "0", "0", snap["manifest_sha256"]],
                ["2026-11-25", "board-item", "model", "false", "alpha", "werk/board", "7", "fixture-fast", "USD", "0.04", "1000", "0", "500", "1500", snap["manifest_sha256"]],
            ]
            bill_rows = [["2026-11-25", "USD", "1.25"]]
            st = publish.statements(line_rows, bill_rows, snap, "2026-11-26T06:15:00+00:00", "2026-11-26", True)
            ws_days = publish.workspace_cost_statements(st, snap, True, target_currency="USD")
            mtd = publish.mtd_epic_spend(ws_days, "2026-11", "USD", "2026-11-26T06:15:00+00:00", True,
                                         snapshot_id=snap["manifest_sha256"], source_statements=st)
            self.assertEqual(mtd["installation"], "sim-exp")
            self.assertEqual(mtd["computeCents"], 125)
            self.assertEqual(mtd["modelCents"], 4)
            self.assertEqual(mtd["totalCents"], 129)
            self.assertTrue(mtd["complete"])
        finally:
            ledger.CELL, ledger.FACTORY = orig_cell, orig_factory

    def test_signed_mtd_ceil_delta_negative_counterexample_and_aufstellung_manifest(self):
        # Exact counterexample: 10 daily rows of $0.005 (0.5c) each -> each day ROUND_HALF_UP = 1c (sum = 10c),
        # while monthly exact sum = $0.050 -> ROUND_CEILING = 5c -> signed mtd_ceil_delta_cent == -5!
        lines = [
            _line(f"2026-11-{day:02d}", "board-item", "model", False, "alpha", "acme/declarations", 17, "fixture-fast",
                  "USD", "0.005", "1000", "0", "200", "1200")
            for day in range(1, 11)
        ] + [
            _line(f"2026-11-{day:02d}", "idle", "", True, "", "", 0, "", "USD", "1.00")
            for day in range(1, 11)
        ]
        bills = [[f"2026-11-{day:02d}", "USD", "1.00"] for day in range(1, 11)]
        day_statements = publish.statements(lines, bills, SNAPSHOT, "2026-11-21T06:20:00+00:00", "2026-11-21", True)
        ws_days = publish.workspace_cost_statements(day_statements, SNAPSHOT, True, target_currency="USD")
        mtd = publish.mtd_epic_spend(
            ws_days, "2026-11", "USD", "2026-11-21T06:20:00+00:00", True,
            snapshot_id=SNAPSHOT["manifest_sha256"], source_statements=day_statements, as_of_date="2026-11-21",
        )
        self.assertEqual(mtd["totalCents"], 5)
        self.assertEqual(mtd["mtd_ceil_delta_cent"], -5)
        self.assertEqual(mtd["mtdCeilDeltaCents"], -5)

        manifest = publish.aufstellung_manifest(
            "2026-11", "werk", day_statements, ws_days, mtd, SNAPSHOT, "2026-11-21T06:20:00+00:00", True,
            target_currency="USD", as_of_date="2026-11-21",
        )
        self.assertEqual(manifest["schema"], "kosten-aufstellung-manifest/v1")
        self.assertEqual(manifest["closeDate"], "2026-11-30")
        self.assertEqual(manifest["billedCostCents"], 1000)
        self.assertEqual(manifest["effectiveCostCents"], 1005)
        self.assertEqual(manifest["aiModelCents"], 5)
        self.assertEqual(manifest["overheadCents"]["idle"], 1000)
        self.assertEqual(manifest["overheadCents"]["total"], 1000)
        self.assertEqual(manifest["lines"], [
            {"linie": "board-item", "billedCostCents": 0, "effectiveCostCents": 5},
            {"linie": "idle", "billedCostCents": 1000, "effectiveCostCents": 1000},
        ])
        self.assertEqual(manifest["mtd_ceil_delta_cent"], -5)
        self.assertEqual(manifest["mtdCeilDeltaCents"], -5)
        self.assertEqual(manifest["kursdifferenz_cent"], 0)
        self.assertEqual(len(manifest["days"]), 10)
        self.assertTrue(all("aiModelCents" not in d for d in manifest["days"]))
        self.assertEqual(manifest["ka6837Compliance"], {
            "cadence": "monthly",
            "minCohortKRequired": 5,
            "orgRosterKVerified": False,
            "humanTokensExposed": False,
            "dailyAiBreakdownExposed": False,
        })

        # Multi-rate FX produces signed non-zero kursdifferenz_cent reconciling daily FX vs billing-month-end close FX.
        # Include a Dec 1 FX rate (0.80) and pass a Dec 5 run date to verify November restatement STILL closes on 2026-11-30 (0.95)!
        fx_sched = [
            {"von": "USD", "nach": "EUR", "kurs": 0.90, "quelle": "ECB Nov 1", "datum": "2026-11-01"},
            {"von": "USD", "nach": "EUR", "kurs": 0.95, "quelle": "ECB Nov 6", "datum": "2026-11-06"},
            {"von": "USD", "nach": "EUR", "kurs": 0.80, "quelle": "ECB Dec 1", "datum": "2026-12-01"},
        ]
        ws_eur = publish.workspace_cost_statements(day_statements, SNAPSHOT, True, target_currency="EUR", fx=fx_sched)
        mtd_eur = publish.mtd_epic_spend(
            ws_eur, "2026-11", "EUR", "2026-12-05T06:20:00+00:00", True,
            snapshot_id=SNAPSHOT["manifest_sha256"], fx=fx_sched, source_statements=day_statements, as_of_date="2026-11-30",
        )
        manifest_eur = publish.aufstellung_manifest(
            "2026-11", "werk", day_statements, ws_eur, mtd_eur, SNAPSHOT, "2026-12-05T06:20:00+00:00", True,
            target_currency="EUR", fx=fx_sched, as_of_date="2026-12-05",
        )
        # Days 1-5 at 0.90 (5.025*0.90=4.5225) + days 6-10 at 0.95 (5.025*0.95=4.77375) = 9.29625 EUR -> 930c
        # Close FX strictly at 2026-11-30 rate (0.95, ignoring Dec 1's 0.80!) on all 10.05 USD = 9.5475 EUR -> 955c -> -25c.
        self.assertEqual(manifest_eur["closeDate"], "2026-11-30")
        self.assertEqual(manifest_eur["currency"], "EUR")
        self.assertEqual(manifest_eur["effectiveCostCents"], 930)
        self.assertEqual(manifest_eur["kursdifferenz_cent"], -25)
        self.assertEqual(manifest_eur["kursdifferenzCents"], -25)

        # publish() fails closed on any privacy-policy/v2 violation (including Cyrillic homoglyphs).
        class DummyS3:
            def get_object(self, **_):
                raise RuntimeError("should not reach S3")

        with self.assertRaises(ValueError):
            publish.publish(DummyS3(), {"kosten/werk/bad.json": {"r\u0435viewer_score": 1}})


if __name__ == "__main__":
    unittest.main()
