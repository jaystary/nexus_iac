#!/usr/bin/env python3
"""Offline SHA-256 parity and NFKC / UTS #39 confusable tests for vendored ledger privacy policy.

    python3 ledger/privacy_policy_test.py
"""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import privacy_gen  # noqa: E402


class VendoredPrivacyPolicyTests(unittest.TestCase):
    def test_vendor_policy_sha256_pin_and_structure(self) -> None:
        digest = privacy_gen.verify_vendor_policy_digest()
        self.assertEqual(digest, privacy_gen.VENDOR_POLICY_SHA256)
        policy = privacy_gen.parse_vendor_policy()

        self.assertEqual(policy["schemaVersion"], "privacy-policy/v2")
        self.assertEqual(policy["kMinimum"], 5)
        self.assertIs(policy["requireBetriebsvereinbarung"], True)
        self.assertEqual(policy["tierAAiHumanCadence"], "monthly")
        self.assertEqual(policy["unicodeNormalizationPythonGo"], "NFKC_UTS39_CONFUSABLE_ASCII_FOLD")
        self.assertEqual(policy["sqlRustKeyEnforcement"], "STRICT_ASCII_ALLOWLIST_DENY_UNKNOWN_FIELDS")

        self.assertEqual(frozenset(policy["allowedOverheadProcessFamilies"]), privacy_gen.ALLOWED_OVERHEAD_PROCESS_FAMILIES)
        self.assertEqual(frozenset(policy["forbiddenArt9AndHrEventTypes"]), privacy_gen.FORBIDDEN_ART9_AND_HR_EVENT_TYPES)
        self.assertEqual(frozenset(policy["forbiddenPersonExactKeys"]), privacy_gen.FORBIDDEN_PERSON_EXACT_KEYS)
        self.assertEqual(frozenset(policy["forbiddenSurveillanceKeys"]), privacy_gen.FORBIDDEN_SURVEILLANCE_KEYS)
        self.assertEqual(frozenset(policy["forbiddenTimingKeys"]), privacy_gen.FORBIDDEN_TIMING_KEYS)
        self.assertEqual(frozenset(policy["explicitSafeAccountingKeys"]), privacy_gen.EXPLICIT_SAFE_ACCOUNTING_KEYS)

    def test_tampered_vendor_policy_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tampered = Path(tmp) / "privacy-policy.vendor.yaml"
            tampered.write_text(
                privacy_gen.VENDOR_POLICY_PATH.read_text(encoding="utf-8") + "# tampered\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                privacy_gen.verify_vendor_policy_digest(tampered)

    def test_nfkc_uts39_confusable_and_surveillance_keys_fail_closed(self) -> None:
        hostile_keys = [
            "r\u0435viewer_score",  # Cyrillic small ie
            "p\u0435rson_id",       # Cyrillic small ie
            "\u03bfwner",           # Greek small omicron
            "\uff50\uff45\uff52\uff53\uff4f\uff4e",  # Fullwidth "person"
            "p\u200berson",         # Zero-width space smuggling
            "revi\u00adewer",       # Soft hyphen smuggling
            "dw\u0435ll_ms",        # Cyrillic surveillance key
            "verweildauer",
            "bearbeitungszeit",
            "leistungsbewertung",
            "krankenstand",
            "kirchensteuer",
            "schwerbehinderung",
            "t_tx_ms",
            "t_admit_ms",
            "intra_day_index",
            "tlog_leaf_index",
            "contributor_id",
            "contributor",
            "krankmeldung",
            "non_ascii_\u4e2d",     # Unmapped non-ASCII fails closed
        ]
        for key in hostile_keys:
            with self.subTest(key=key):
                flagged, reason = privacy_gen.is_forbidden_key(key)
                self.assertTrue(flagged, f"expected {key!r} to be forbidden")
                self.assertTrue(reason)
                with self.assertRaises(ValueError):
                    privacy_gen.scan_json_privacy({key: "x"})

    def test_explicit_safe_accounting_keys_and_clean_ledger_keys_allowed(self) -> None:
        clean = {
            "personalaufwand": 1000,
            "personalbewegung": 0,
            "personalkosten_cent": 250000,
            "personentage": 12,
            "billedCostCents": 125,
            "effectiveCostCents": 130,
            "mtdCeilDeltaCents": -5,
            "kursdifferenzCents": 0,
            "art": "rechnung",
        }
        privacy_gen.scan_json_privacy(clean)

    def test_art9_hr_event_type_values_rejected(self) -> None:
        for ev in ("krankmeldung", "krankmeldung-verlaengert", "eau-bereit", "personalantrag"):
            with self.subTest(ev=ev), self.assertRaises(ValueError):
                privacy_gen.scan_json_privacy({"art": ev})

    def test_sql_macro_syncs_vendor_policy_keys(self) -> None:
        sql = (HERE / "macros" / "privacy.sql").read_text(encoding="utf-8").lower()
        for safe_key in privacy_gen.EXPLICIT_SAFE_ACCOUNTING_KEYS:
            self.assertIn(safe_key, sql)
        for token in (
            "mitarbeiter",
            "employee",
            "reviewer",
            "contributor",
            "verweildauer",
            "bearbeitungszeit",
            "leistungsbewertung",
            "krankenstand",
            "kirchensteuer",
            "schwerbehinderung",
            "t_tx_ms",
            "intra_day_index",
            "tlog_leaf_index",
            "krankmeldung",
            "[^ -~]",
        ):
            self.assertIn(token, sql, f"ledger/macros/privacy.sql missing {token!r}")


if __name__ == "__main__":
    unittest.main()
