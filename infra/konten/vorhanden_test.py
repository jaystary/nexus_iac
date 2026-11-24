"""Guard against changing objects of another owner (docs/SPEC.md 4.12, kontoObjekte).

An account whose account-wide objects another repository wrote (state bucket, budget, cost tags, cost report) carries
kontoObjekte: vorhanden. Then the units infra/konto and ledger/aws are excluded from every run of every installation of
that account, so nothing here plans a change to those objects. The test asks the real Terragrunt for the units of the
example installation, once in the example account and once in the same account with kontoObjekte: vorhanden. It reads
files only and reaches no AWS."""

import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
ACCOUNT = "infra/konten/999988887777.yaml"
UNITS = {"infra/konto", "ledger/aws"}

_spec = importlib.util.spec_from_file_location("konten_check", HERE / "check.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)


def units(tree, command):
    """The units Terragrunt queues for `run --all <command>` of the example installation in this tree; a unit whose
    exclude block holds is not among them."""
    out = subprocess.run(
        ["terragrunt", "find", "--json", "--exclude", "--queue-construct-as", command, "--no-color"],
        cwd=tree, env={**os.environ, "INSTALLATION": "nordwind"}, check=True, capture_output=True, text=True).stdout
    return {unit["path"] for unit in json.loads(out)}


class Vorhanden(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # A copy of the checkout as its own repository (the units find their root with git), with the example account
        # turned into one whose objects belong to someone else. JSON is YAML, so the units read the file as it is.
        cls.tree = pathlib.Path(tempfile.mkdtemp())
        cls.addClassCleanup(shutil.rmtree, cls.tree, True)
        files = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                               check=True, capture_output=True).stdout.decode("utf-8").split("\0")
        for rel in filter(None, files):
            if (ROOT / rel).is_file():
                (cls.tree / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / rel, cls.tree / rel)
        subprocess.run(["git", "init", "-q", str(cls.tree)], check=True)
        cls.konto = check.installationen.parse_yaml((ROOT / ACCOUNT).read_text(encoding="utf-8"))
        for key in check.FREMD:
            cls.konto["spec"].pop(key, None)
        cls.konto["spec"]["kontoObjekte"] = "vorhanden"
        (cls.tree / ACCOUNT).write_text(json.dumps(cls.konto), encoding="utf-8")

    def test_the_account_file_passes_the_lint(self):
        schema = json.loads(check.SCHEMA.read_text(encoding="utf-8"))
        self.assertEqual(check.validate(self.konto, schema), [])
        self.assertEqual(self.konto["spec"]["stateBucket"]["name"], "nordwind-999988887777-state")

    def test_the_lint_refuses_an_account_object_beside_vorhanden(self):
        schema = json.loads(check.SCHEMA.read_text(encoding="utf-8"))
        konto = {**self.konto, "spec": {**self.konto["spec"], "kontoweiteInstallation": "nordwind"}}
        self.assertEqual(check.validate(konto, schema), ["$.spec: kontoweiteInstallation is not named with kontoObjekte vorhanden"])

    def test_the_teardown_rule_decides_by_the_end_date(self):
        # No installation owns the account's objects here, so only the end date makes one a throw-away installation.
        ende = check.installationen.ende_grund
        doc = {"metadata": {"name": "probe"}, "spec": {"lebensdauer": "2026-12-31"}}
        self.assertIsNone(ende(doc, self.konto))
        self.assertIn("dauerhaft", ende({**doc, "spec": {"lebensdauer": "dauerhaft"}}, self.konto))
        self.assertIn("kontoweiteInstallation", ende(doc, {"spec": {}}))

    def test_no_run_reaches_the_account_units(self):
        for command in ("plan", "apply", "destroy"):
            found = units(self.tree, command)
            self.assertIn("infra/cell", found, command)
            self.assertEqual(found & UNITS, set(), command)

    def test_the_example_account_runs_them(self):
        # The control: without the key both units run, so it is the key that excludes them.
        self.assertEqual(units(ROOT, "plan") & UNITS, UNITS)


if __name__ == "__main__":
    unittest.main()
