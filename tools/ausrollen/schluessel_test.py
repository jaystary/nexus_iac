#!/usr/bin/env python3
"""Guard against losing a key: a teardown plan leaves every KMS key out (AGENTS.md, "A destroy plan excludes every KMS key").

    python3 tools/ausrollen/schluessel_test.py

For every Terragrunt unit whose root declares an aws_kms_key, the unit rendered for `plan -destroy` of the example
installation must pass -exclude=aws_kms_key.<name> for each one. `make abbauen` runs destroy, which root.hcl and the units
treat as the same teardown (zerstoeren); the render can only show the plan form. Needs terragrunt on PATH (make pre-ci).
"""
import json
import os
import pathlib
import re
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
BEISPIEL = "nordwind"
ENV = dict(os.environ, INSTALLATION=BEISPIEL, KUBECONFIG="/dev/null")


def units():
    out = subprocess.run(["terragrunt", "find", "--no-tips"], cwd=ROOT, env=ENV, capture_output=True, text=True, check=True)
    return [ROOT / line.strip() for line in out.stdout.splitlines() if line.strip()]


def keys(unit):
    return sorted({name for tf in unit.glob("*.tf")
                   for name in re.findall(r'(?m)^resource\s+"aws_kms_key"\s+"(\w+)"', tf.read_text(encoding="utf-8"))})


def destroy_arguments(unit):
    out = subprocess.run(["terragrunt", "render", "--json", "--no-tips", "--non-interactive", "--", "plan", "-destroy"],
                         cwd=unit, env=ENV, capture_output=True, text=True, check=False)
    if out.returncode != 0:
        raise AssertionError(f"{unit.relative_to(ROOT)}: terragrunt render failed\n{out.stderr}")
    extra = json.loads(out.stdout)["terraform"]["extra_arguments"] or {}
    return [a for block in extra.values() if "plan" in (block["commands"] or []) for a in (block["arguments"] or [])]


class KeysStay(unittest.TestCase):
    def test_every_key_is_left_out_of_a_teardown(self):
        found = {unit: keys(unit) for unit in units()}
        found = {unit: names for unit, names in found.items() if names}
        self.assertTrue(found, "no unit declares an aws_kms_key; the guard would check nothing")
        for unit, names in found.items():
            arguments = destroy_arguments(unit)
            for name in names:
                self.assertIn(f"-exclude=aws_kms_key.{name}", arguments, unit.relative_to(ROOT))


if __name__ == "__main__":
    unittest.main()
