#!/usr/bin/env python3
"""Offline self-test and input-validation guard for tools/ausrollen/person_check.py (Issue #111)."""

import contextlib
import io
import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import person_check  # noqa: E402


class PersonCheckTest(unittest.TestCase):
    def test_selftest_passes_all_69_checks(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = person_check.main(["--selftest"])
        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue().strip(), "ok selftest: 69 checks")

    def test_missing_required_flags_refused(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
            person_check.parse_args([])
        self.assertEqual(ctx.exception.code, 2)

    def test_lead_requires_factory_and_other_stream(self):
        base = [
            "--entry", "127.0.0.1:9443",
            "--domain", "streams.example.invalid",
            "--identity-url", "https://keycloak.zentrale.svc.cluster.local:8443",
            "--realm", "example",
            "--ca", "/dev/null",
            "--stream", "alpha",
            "--member", "member-a",
            "--outsider", "outsider-a",
            "--lead", "lead-a",
        ]
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
            person_check.parse_args(base)
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("--factory", err.getvalue())
        self.assertIn("--other-stream", err.getvalue())

    def test_apply_refuses_unfilled_registry_placeholder(self):
        with tempfile.TemporaryDirectory() as td:
            man = pathlib.Path(td) / "app.yaml"
            man.write_text("apiVersion: v1\nkind: Namespace\nmetadata:\n  name: web\n# <registry>\n", encoding="utf-8")
            base = [
                "--entry", "127.0.0.1:9443",
                "--domain", "streams.example.invalid",
                "--identity-url", "https://keycloak.zentrale.svc.cluster.local:8443",
                "--realm", "example",
                "--ca", "/dev/null",
                "--stream", "alpha",
                "--member", "member-a",
                "--outsider", "outsider-a",
                "--apply", str(man),
            ]
            err = io.StringIO()
            with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                person_check.parse_args(base)
            self.assertEqual(ctx.exception.code, 2)
            self.assertIn("<registry>", err.getvalue())

    def test_valid_arguments_and_app_manifest_parse_cleanly(self):
        app_path = HERE / "person_check_app.yaml"
        self.assertTrue(app_path.is_file())
        with tempfile.TemporaryDirectory() as td:
            filled = pathlib.Path(td) / "filled.yaml"
            filled.write_text(
                app_path.read_text(encoding="utf-8").replace(
                    "<registry>", "999988887777.dkr.ecr.eu-central-1.amazonaws.com/example"
                ),
                encoding="utf-8",
            )
            parsed = person_check.parse_args([
                "--entry", "127.0.0.1:9443",
                "--domain", "streams.example.invalid",
                "--identity-url", "https://keycloak.zentrale.svc.cluster.local:8443",
                "--realm", "example",
                "--ca", "/dev/null",
                "--stream", "alpha",
                "--member", "member-a",
                "--outsider", "outsider-a",
                "--lead", "lead-a",
                "--factory", "example-factory",
                "--other-stream", "beta",
                "--app-domain", "apps.example.invalid",
                "--apply", str(filled),
            ])
        self.assertEqual(parsed.connect_host, "connect.streams.example.invalid")
        self.assertIsNone(parsed.stream_ca_pem)
        self.assertEqual(len(parsed.apply_docs), 3)


if __name__ == "__main__":
    unittest.main()
