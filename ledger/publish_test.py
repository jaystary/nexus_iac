"""The publisher's checks without AWS: its input, the manifest, the months it builds, statements, MTD epic spend, and ConfigMap upsert.

    python3 ledger/publish_test.py
"""

from datetime import date
import io
import json
from pathlib import Path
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
        "fixture-fast": {"inputNano": 300, "cachedInputNano": 30, "outputNano": 500, "quelle": "fixture price page", "datum": "2026-11-01"},
    },
}
FX_USD_EUR = {"von": "USD", "nach": "EUR", "kurs": 0.92, "quelle": "ECB reference rate", "datum": "2026-11-01"}


def _line(tag, linie, kosten_art, im_cur, stream, repo, item, model, currency, betrag,
          in_tok="0", cached_tok="0", out_tok="0", tok="0", snap="b" * 64):
    return [tag, linie, kosten_art, "true" if im_cur else "false", stream, repo, str(item), model,
            currency, betrag, in_tok, cached_tok, out_tok, tok, snap]


class Publisher(unittest.TestCase):
    def setUp(self):
        ledger.configure(INPUT)

    def test_input(self):
        self.assertEqual((ledger.BUCKET, ledger.EXPORT, ledger.RESULTS, ledger.WORKGROUP, ledger.RAW_SCHEMA, ledger.SCHEMA),
                         ("nordwind-999988887777-kosten", "nordwind-kosten", "s3://nordwind-999988887777-kosten/athena-results/",
                          "nordwind-kosten", "nordwind_kosten_roh", "nordwind_kosten"))
        self.assertEqual((ledger.TARGET_CURRENCY, ledger.FX_RATE, ledger.MODEL_PRICES, ledger.PROVIDER_INVOICES),
                         ("USD", None, None, []))
        # Full valid input with EUR target, USD->EUR FX, USD price table, and provider invoice.
        ledger.configure({
            **INPUT,
            "waehrung": "EUR",
            "wechselkurs": FX_USD_EUR,
            "preise": PRICES,
            "provider_rechnungen": [
                {"monat": "2026-11", "provider": "hosted", "waehrung": "USD", "betrag": "12.50",
                 "quelle": "monthly invoice", "datum": "2026-12-02"},
            ],
        })
        self.assertEqual(ledger.TARGET_CURRENCY, "EUR")
        self.assertEqual(ledger.FX_RATE["kurs"], 0.92)
        self.assertEqual(ledger.MODEL_PRICES["modelle"]["fixture-fast"]["inputNano"], 300)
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
            # Price currency != target currency without matching FX must fail closed.
            {**INPUT, "waehrung": "EUR", "preise": PRICES},
            {**INPUT, "preise": {"waehrung": "USD", "modelle": {}}},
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

    def test_usage_inputs_accepts_txt_and_json_only(self):
        class FakeS3:
            def __init__(self, keys):
                self.keys = keys

            def list_objects_v2(self, **_):
                return {
                    "IsTruncated": False,
                    "Contents": [
                        {"Key": k, "ETag": '"deadbeef"', "LastModified": "2026-11-20T05:00:00Z"}
                        for k in self.keys
                    ],
                }

            def get_object(self, Key, **_):
                return {"Body": io.BytesIO(f'{{"k":"{Key}"}}\n'.encode())}

        ok = publish.usage_inputs(
            FakeS3([
                "model-usage/BILLING_PERIOD=2026-11/gw-logs_12345.txt",
                "model-usage/BILLING_PERIOD=2026-11/legacy.json",
            ]),
            "2026-11",
        )
        self.assertEqual([i["quelle"] for i in ok], [
            "model-usage/BILLING_PERIOD=2026-11/gw-logs_12345.txt",
            "model-usage/BILLING_PERIOD=2026-11/legacy.json",
        ])
        for bad_key in (
            "model-usage/BILLING_PERIOD=2026-11/bad.parquet",
            "model-usage/BILLING_PERIOD=2026-11/../escape.txt",
            "model-usage/BILLING_PERIOD=2026-11//double.json",
        ):
            with self.subTest(bad_key=bad_key), self.assertRaises(ValueError):
                publish.usage_inputs(FakeS3([bad_key]), "2026-11")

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
        # W54: in the restatement window the previous month is rebuilt; it is final from 14 days after its end.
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
        # Cloud lines sum to 0.30 + 0.05 + 0.02 + 0.20 + 1.12 - 0.02 = 1.67 USD; gateway model lines sum to 0.455 USD separately.
        docs = publish.statements(lines, [["2026-11-20", "USD", "1.67"]], SNAPSHOT, "2026-11-21T06:20:00+00:00", "2026-11-21", True)
        doc = docs["2026-11-20"]
        self.assertEqual((doc["provisional"], doc["rechnung"], doc["installation"]), (True, {"USD": "1.67"}, "nordwind"))
        self.assertEqual(doc["modell_kosten"], {"USD": "0.455"})
        self.assertEqual(doc["linien"][0], {
            "linie": "board-item", "stream": "alpha", "board_repo": "acme/declarations", "board_item": 17,
            "waehrung": "USD", "betrag": "0.3", "im_cur": True, "kosten_art": "compute",
        })
        self.assertEqual(doc["linien"][3]["model"], "fixture-fast")
        self.assertEqual(doc["linien"][3]["cached_input_tokens"], 500000)
        self.assertIsNone(doc["linien"][6]["stream"])

        # W53: a day whose cloud lines differ from the bill, or whose bill has no lines, is refused.
        for bills in (
            [["2026-11-20", "USD", "1.6700000101"]],
            [["2026-11-20", "USD", "1.67"], ["2026-11-20", "EUR", "1"]],
            [["2026-11-20", "USD", "1.67"], ["2026-11-19", "USD", "1"]],
        ):
            with self.subTest(bills=bills), self.assertRaises(ValueError):
                publish.statements(lines, bills, SNAPSHOT, "2026-11-21T06:20:00+00:00", "2026-11-21", True)
        self.assertEqual(publish.statements(lines, [["2026-11-20", "USD", "1.670000001"]], SNAPSHOT, "s", "2026-11-21", False)
                         ["2026-11-20"]["provisional"], False)
        # Today is not complete: no statement.
        self.assertEqual(publish.statements(lines, [["2026-11-20", "USD", "1.67"]], SNAPSHOT, "s", "2026-11-20", True), {})
        # Invalid linie or missing kosten_art on board-item refused.
        with self.assertRaises(ValueError):
            publish.statements([[*lines[0][:1], "spread", *lines[0][2:]]], [["2026-11-20", "USD", "0.3"]], SNAPSHOT, "s", "2026-11-21", True)
        with self.assertRaises(ValueError):
            publish.statements([[*lines[0][:2], "", *lines[0][3:]]], [["2026-11-20", "USD", "0.3"]], SNAPSHOT, "s", "2026-11-21", True)

    def test_workspace_cost_statement_and_mtd_exact_sum_and_fx(self):
        lines = [
            # Day 1 (2026-11-19): epic #17 on alpha (compute + volumes + snapshots + model + half-cent rounding 0.415 -> 42c)
            _line("2026-11-19", "board-item", "compute", True, "alpha", "acme/declarations", 17, "", "USD", "1.005"),
            _line("2026-11-19", "board-item", "volumes", True, "alpha", "acme/declarations", 17, "", "USD", "0.25"),
            _line("2026-11-19", "board-item", "snapshots", True, "alpha", "acme/declarations", 17, "", "USD", "0.02"),
            _line("2026-11-19", "board-item", "model", False, "alpha", "acme/declarations", 17, "fixture-fast", "USD", "0.415",
                  "1000000", "500000", "200000", "1700000"),
            # Day 1: unreferenced & overhead must NOT enter workspace-cost-statement/v1 rows
            _line("2026-11-19", "unreferenced", "compute", True, "beta", "", 0, "", "USD", "0.50"),
            _line("2026-11-19", "idle", "", True, "", "", 0, "", "USD", "0.10"),
            # Day 2 (2026-11-20): epic #17 also gets compute from a second workspace gamma + a credit on alpha; epic #23 gets model only
            _line("2026-11-20", "board-item", "compute", True, "gamma", "acme/declarations", 17, "", "USD", "2.00"),
            _line("2026-11-20", "board-item", "compute", True, "alpha", "acme/declarations", 17, "", "USD", "-0.005"),
            _line("2026-11-20", "board-item", "model", False, "alpha", "acme/declarations", 23, "fixture-fast", "USD", "0.20",
                  "500000", "0", "100000", "600000"),
        ]
        bills = [["2026-11-19", "USD", "1.875"], ["2026-11-20", "USD", "1.995"]]
        day_statements = publish.statements(lines, bills, SNAPSHOT, "2026-11-21T06:20:00+00:00", "2026-11-21", True)
        ws_days = publish.workspace_cost_statements(day_statements, SNAPSHOT, True, target_currency="USD")

        self.assertEqual(set(ws_days), {"2026-11-19", "2026-11-20"})
        d1 = ws_days["2026-11-19"]
        self.assertEqual(d1["schema"], "workspace-cost-statement/v1")
        # 1.005 -> 101c, 0.25 -> 25c, 0.02 -> 2c, 0.415 -> 42c (ROUND_HALF_UP); zero person/PSP fields.
        by_kind_d1 = {r["lineKind"]: r for r in d1["rows"]}
        self.assertEqual(by_kind_d1["compute"]["amountCents"], 101)
        self.assertEqual(by_kind_d1["volumes"]["amountCents"], 25)
        self.assertEqual(by_kind_d1["snapshots"]["amountCents"], 2)
        self.assertEqual(by_kind_d1["model"]["amountCents"], 42)
        self.assertEqual(by_kind_d1["model"]["cachedInputTokens"], 500000)
        for day_doc in ws_days.values():
            raw_json = json.dumps(day_doc).lower()
            for forbidden in ("person", "owner", "subject", "email", "psp", "kostenstelle"):
                self.assertNotIn(forbidden, raw_json)

        # Credit row on day 2: -0.005 -> -1c with isCredit=True.
        credit_rows = [r for r in ws_days["2026-11-20"]["rows"] if r["workspace"] == "alpha" and r["lineKind"] == "compute"]
        self.assertEqual(len(credit_rows), 1)
        self.assertEqual(credit_rows[0]["amountCents"], -1)
        self.assertIs(credit_rows[0]["isCredit"], True)

        # MTD epic spend: EXACT integer sum of daily rows, zero drift.
        comp = publish.provider_comparison(
            [["hosted", "USD", "0.615"]],
            [{"monat": "2026-11", "provider": "hosted", "waehrung": "USD", "betrag": "0.65", "quelle": "inv", "datum": "2026-12-01"}],
            "2026-11", "USD",
        )
        mtd = publish.mtd_epic_spend(
            ws_days, "2026-11", "USD", "2026-11-21T06:20:00+00:00", True,
            snapshot_id=SNAPSHOT["manifest_sha256"], prices=PRICES, provider_comp=comp,
        )
        self.assertEqual(mtd["schema"], "workspace-epic-spend/v1")
        self.assertEqual(mtd["throughDate"], "2026-11-20")
        daily_sum = sum(r["amountCents"] for d in ws_days.values() for r in d["rows"])
        self.assertEqual(mtd["totalCents"], daily_sum)
        self.assertEqual(sum(e["totalCents"] for e in mtd["epics"]), daily_sum)
        epic17 = next(e for e in mtd["epics"] if e["boardItem"] == 17)
        epic23 = next(e for e in mtd["epics"] if e["boardItem"] == 23)
        # Epic #17: compute 101 + 200 - 1 = 300, volumes 25, snapshots 2, model 42 => 369c
        self.assertEqual(epic17["byKind"], {"compute": 300, "volumes": 25, "snapshots": 2, "model": 42})
        self.assertEqual(epic17["totalCents"], 369)
        self.assertEqual(epic17["workspaces"], ["alpha", "gamma"])
        # Epic #23: model 20 => 20c
        self.assertEqual(epic23["byKind"], {"compute": 0, "volumes": 0, "snapshots": 0, "model": 20})
        self.assertEqual(epic23["totalCents"], 20)
        self.assertEqual(mtd["providerComparison"][0]["deltaCents"], 3)  # 65 - 62 = 3c

        # Currency conversion USD -> EUR succeeds with FX, fails closed without FX.
        with self.assertRaises(ValueError):
            publish.workspace_cost_statements(day_statements, SNAPSHOT, True, target_currency="EUR", fx=None)
        ws_eur = publish.workspace_cost_statements(day_statements, SNAPSHOT, True, target_currency="EUR", fx=FX_USD_EUR)
        mtd_eur = publish.mtd_epic_spend(ws_eur, "2026-11", "EUR", "2026-11-21T06:20:00+00:00", True, fx=FX_USD_EUR)
        self.assertEqual(mtd_eur["currency"], "EUR")
        self.assertEqual(mtd_eur["totalCents"], sum(r["amountCents"] for d in ws_eur.values() for r in d["rows"]))

        # Month-start empty MTD (before first bill arrives): epics = [], totalCents = 0, throughDate = None.
        empty = publish.mtd_epic_spend({}, "2026-12", "USD", "2026-12-01T06:15:00+00:00", True)
        self.assertEqual(empty["month"], "2026-12")
        self.assertEqual(empty["epics"], [])
        self.assertEqual(empty["totalCents"], 0)
        self.assertIsNone(empty["throughDate"])
        self.assertIsNone(empty["snapshotId"])

        # Cross-month statement rejected cleanly.
        with self.assertRaises(ValueError):
            publish.mtd_epic_spend(ws_days, "2026-12", "USD", "2026-12-01T06:15:00+00:00", True)

    def test_spend_configmap_upsert_create_unchanged_update(self):
        mtd1 = publish.mtd_epic_spend({}, "2026-12", "USD", "2026-12-01T06:15:00+00:00", True)
        mtd1_later = publish.mtd_epic_spend({}, "2026-12", "USD", "2026-12-01T07:15:00+00:00", True)
        mtd2 = {**mtd1, "totalCents": 100, "totalsByKind": {"compute": 100, "volumes": 0, "snapshots": 0, "model": 0},
                "epics": [{"boardRepo": "acme/declarations", "boardItem": 17, "workspaces": ["alpha"],
                           "byKind": {"compute": 100, "volumes": 0, "snapshots": 0, "model": 0}, "totalCents": 100}]}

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
                body["metadata"]["resourceVersion"] = "2"
                store["cm"] = body
                return body
            raise AssertionError(method)

        with tempfile.TemporaryDirectory() as tmp:
            tok = Path(tmp) / "token"
            tok.write_text("fixture-sa-token\n", encoding="utf-8")
            ca = Path(tmp) / "ca.crt"
            # 1) Create when 404
            self.assertEqual(publish.upsert_spend_configmap(mtd1, host="10.0.0.1", port="443",
                                                            token_path=tok, ca_path=ca, request_fn=fake_req), "created")
            # 2) Unchanged when only asOf changed (no PUT issued!)
            self.assertEqual(publish.upsert_spend_configmap(mtd1_later, host="10.0.0.1", port="443",
                                                            token_path=tok, ca_path=ca, request_fn=fake_req), "unchanged")
            # 3) Updated when epics changed (PUT with resourceVersion=1)
            self.assertEqual(publish.upsert_spend_configmap(mtd2, host="10.0.0.1", port="443",
                                                            token_path=tok, ca_path=ca, request_fn=fake_req), "updated")
            self.assertEqual([m for m, _ in calls], ["GET", "POST", "GET", "GET", "PUT"])
            self.assertEqual(json.loads(store["cm"]["data"]["mtd.json"])["totalCents"], 100)


if __name__ == "__main__":
    unittest.main()
