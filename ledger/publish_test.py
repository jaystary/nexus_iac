"""The publisher's checks without AWS: its input, the manifest, the months it builds and its refusal of a statement.

    python3 ledger/publish_test.py
"""

from datetime import date
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cloud_run as ledger  # noqa: E402
import publish  # noqa: E402

INPUT = {"installation": "nordwind", "factory": "werk", "account": "999988887777", "region": "eu-central-1",
         "natTyp": "t4g.nano", "deklaration": "https://git.example.org/nordwind/declarations.git", "zeitplan": "15 6 * * *"}
SNAPSHOT = {"manifest_sha256": "b" * 64, "billing_month": "2026-11", "manifest_last_modified": "2026-11-21T06:00:00+00:00"}


class Publisher(unittest.TestCase):
    def setUp(self):
        ledger.configure(INPUT)

    def test_input(self):
        self.assertEqual((ledger.BUCKET, ledger.EXPORT, ledger.RESULTS, ledger.WORKGROUP, ledger.RAW_SCHEMA, ledger.SCHEMA),
                         ("nordwind-999988887777-kosten", "nordwind-kosten", "s3://nordwind-999988887777-kosten/athena-results/",
                          "nordwind-kosten", "nordwind_kosten_roh", "nordwind_kosten"))
        for bad in ({**INPUT, "account": "12"}, {**INPUT, "installation": "Nord"}, {**INPUT, "extra": 1},
                    {k: v for k, v in INPUT.items() if k != "natTyp"}, {**INPUT, "natTyp": "t4g nano"}):
            with self.assertRaises(ValueError):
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

    def test_statement(self):
        lines = [["2026-11-20", "board-item", "alpha", "acme/declarations", "17", "USD", "0.37", "b" * 64],
                 ["2026-11-20", "unreferenced", "beta", "", "0", "USD", "0.2", "b" * 64],
                 ["2026-11-20", "idle", "", "", "0", "USD", "1.12", "b" * 64],
                 ["2026-11-20", "scad-residual", "", "", "0", "USD", "-0.02", "b" * 64]]
        docs = publish.statements(lines, [["2026-11-20", "USD", "1.67"]], SNAPSHOT, "2026-11-21T06:20:00+00:00", "2026-11-21", True)
        doc = docs["2026-11-20"]
        self.assertEqual((doc["provisional"], doc["rechnung"], doc["installation"]), (True, {"USD": "1.67"}, "nordwind"))
        self.assertEqual(doc["linien"][0], {"linie": "board-item", "stream": "alpha", "board_repo": "acme/declarations",
                                            "board_item": 17, "waehrung": "USD", "betrag": "0.37"})
        self.assertEqual(doc["linien"][2]["stream"], None)
        # W53: a day whose lines differ from the bill, or whose bill has no lines, is refused, and so is the whole month.
        for bills in ([["2026-11-20", "USD", "1.6700000101"]], [["2026-11-20", "USD", "1.67"], ["2026-11-20", "EUR", "1"]],
                      [["2026-11-20", "USD", "1.67"], ["2026-11-19", "USD", "1"]]):
            with self.subTest(bills), self.assertRaises(ValueError):
                publish.statements(lines, bills, SNAPSHOT, "2026-11-21T06:20:00+00:00", "2026-11-21", True)
        self.assertEqual(publish.statements(lines, [["2026-11-20", "USD", "1.670000001"]], SNAPSHOT, "s", "2026-11-21", False)
                         ["2026-11-20"]["provisional"], False)
        # Today is not complete: no statement.
        self.assertEqual(publish.statements(lines, [["2026-11-20", "USD", "1.67"]], SNAPSHOT, "s", "2026-11-20", True), {})
        with self.assertRaises(ValueError):
            publish.statements([[*lines[0][:1], "spread", *lines[0][2:]]], [["2026-11-20", "USD", "0.37"]], SNAPSHOT, "s", "2026-11-21", True)


if __name__ == "__main__":
    unittest.main()
