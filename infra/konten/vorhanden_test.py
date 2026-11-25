"""Guard against changing objects of another owner (docs/SPEC.md 4.12, kontoObjekte).

An account whose account-wide objects another repository wrote (state bucket, budget, deletion protection, cost tags)
carries kontoObjekte: vorhanden. Then infra/konto runs only for the costAllocationTagsInstallation the account file names
and writes nothing but the cost tag keys it lists; without them it is excluded from every run. The cost ledger is per
installation (infra/cell's export and ledger/aws follow spec.kosten of the manifest in either kind of account), and no
teardown reaches infra/konto. The test asks the real Terragrunt for the units and the real OpenTofu for the switches, for
the example installation, once in the example account and once in the same account with kontoObjekte: vorhanden. It
reads files only and reaches no AWS: OpenTofu runs with a local backend and without credentials."""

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
MANIFEST = "infra/installationen/nordwind.yaml"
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


def console(tree, data, expression, root="cell", args=()):
    """What OpenTofu evaluates for expression in infra/<root> of this tree for the example installation: a local backend,
    the data directory data, no AWS credentials or profile, so a provider that wanted AWS would fail the test."""
    cell = tree / "infra" / root
    (cell / "backend_override.tf").write_text('terraform {\n  backend "local" {}\n}\n', encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AWS_", "TF_")) or k == "TF_PLUGIN_CACHE_DIR"}
    env.update(TF_DATA_DIR=str(data), TF_IN_AUTOMATION="1", AWS_CONFIG_FILE=os.devnull, AWS_SHARED_CREDENTIALS_FILE=os.devnull)

    def tofu(*args, given=None):
        return subprocess.run(["tofu", f"-chdir={cell}", *args], env=env, input=given, check=True,
                              capture_output=True, text=True).stdout

    if not (data / "providers").is_dir():
        tofu("init", "-input=false", "-lockfile=readonly", "-no-color")
        tofu("workspace", "new", "nordwind")
    return tofu("console", "-no-color", *args, given=expression).strip()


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
        for key in (*check.FREMD, "costAllocationTags"):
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

    def test_the_lint_takes_the_keys_this_repository_adds_with_their_installation(self):
        schema = json.loads(check.SCHEMA.read_text(encoding="utf-8"))
        tags = {"eksNamespace": {"schluessel": "aws:eks:namespace"}}
        both = {**self.konto, "spec": {**self.konto["spec"], "costAllocationTags": tags, "costAllocationTagsInstallation": "nordwind"}}
        self.assertEqual(check.validate(both, schema), [])
        alone = {**self.konto, "spec": {**self.konto["spec"], "costAllocationTags": tags}}
        self.assertEqual(check.validate(alone, schema), ["$.spec: costAllocationTags and costAllocationTagsInstallation go together with kontoObjekte vorhanden"])

    def test_the_lint_wants_every_key_in_an_account_of_ours(self):
        schema = json.loads(check.SCHEMA.read_text(encoding="utf-8"))
        eigen = check.installationen.parse_yaml((ROOT / ACCOUNT).read_text(encoding="utf-8"))
        self.assertEqual(check.validate(eigen, schema), [])
        self.assertEqual(sorted(eigen["spec"]["costAllocationTags"]), sorted(check.TAGS))
        del eigen["spec"]["costAllocationTags"]["installationPvc"]
        self.assertEqual(check.validate(eigen, schema), ["$.spec.costAllocationTags: installationPvc missing"])

    def test_the_teardown_rule_decides_by_the_end_date(self):
        # No installation owns the account's objects here, so only the end date makes one a throw-away installation.
        ende = check.installationen.ende_grund
        doc = {"metadata": {"name": "probe"}, "spec": {"lebensdauer": "2026-12-31"}}
        self.assertIsNone(ende(doc, self.konto))
        self.assertIn("dauerhaft", ende({**doc, "spec": {"lebensdauer": "dauerhaft"}}, self.konto))
        self.assertIn("kontoweiteInstallation", ende(doc, {"spec": {"kontoObjekte": "eigen"}}))
        # An account file without the key is no account of another owner: the installation is kept.
        self.assertIn("spec.kontoObjekte", ende(doc, {"spec": {}}))

    def test_no_run_reaches_the_account_unit_without_tags(self):
        for command in ("plan", "apply", "destroy"):
            found = units(self.tree, command)
            self.assertIn("infra/cell", found, command)
            self.assertNotIn("infra/konto", found, command)
        # The installation's own ledger runs in such an account too.
        self.assertIn("ledger/aws", units(self.tree, "plan"))

    def test_the_applying_installation_writes_only_its_tag_keys(self):
        konto = {**self.konto, "spec": {**self.konto["spec"], "costAllocationTagsInstallation": "nordwind",
                 "costAllocationTags": {"installationPvc": {"schluessel": "fabrik.example.org/installation-pvc"}}}}
        vorhanden = (self.tree / ACCOUNT).read_text(encoding="utf-8")
        self.addCleanup((self.tree / ACCOUNT).write_text, vorhanden, encoding="utf-8")
        (self.tree / ACCOUNT).write_text(json.dumps(konto), encoding="utf-8")
        self.assertIn("infra/konto", units(self.tree, "plan"))
        # No teardown reaches a tag key. `terragrunt find` does not evaluate the run's command, so the declaration is read:
        # the unit's exclude holds on every destroy (root.hcl zerstoeren), and every tag object keeps prevent_destroy.
        unit = (ROOT / "infra" / "konto" / "terragrunt.hcl").read_text(encoding="utf-8")
        self.assertIn("if      = include.root.locals.zerstoeren || !(", unit)
        budget = (ROOT / "infra" / "konto" / "budget.tf").read_text(encoding="utf-8")
        tag = budget.split('resource "aws_ce_cost_allocation_tag" "account" {')[1].split("\n}\n")[0]
        self.assertIn("prevent_destroy = true", tag)
        # Every resource of infra/konto but the tag objects is switched off by local.eigen.
        for path in sorted((ROOT / "infra" / "konto").glob("*.tf")):
            for block in path.read_text(encoding="utf-8").split("\nresource ")[1:]:
                if not block.startswith('"aws_ce_cost_allocation_tag"'):
                    self.assertIn("local.eigen", block.split("\n}\n")[0], f"{path.name}: {block.splitlines()[0]}")
        data = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, data, True)
        given = "jsonencode([local.eigen, keys(local.cost_tags), local.tag_eigner])"
        out = console(self.tree, data, given, root="konto", args=(f"-var=konto_datei=../konten/{pathlib.Path(ACCOUNT).name}",))
        self.assertEqual(json.loads(json.loads(out)), [False, ["fabrik.example.org/installation-pvc"], "nordwind"])

    def test_the_cost_report_follows_the_manifest_in_such_an_account(self):
        # Every resource of kosten.tf is switched by local.kosten, which OpenTofu evaluates from the inputs alone.
        kosten = (ROOT / "infra" / "cell" / "kosten.tf").read_text(encoding="utf-8")
        self.assertEqual(kosten.count("\nresource "), kosten.count("enabled = local.kosten"))
        data = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, data, True)
        self.assertEqual(console(self.tree, data, "local.kosten"), "true")
        # The control: the same manifest without spec.kosten makes no report, so it is the manifest that decides.
        manifest = (self.tree / MANIFEST).read_text(encoding="utf-8")
        self.addCleanup((self.tree / MANIFEST).write_text, manifest, encoding="utf-8")
        doc = check.installationen.parse_yaml(manifest)
        del doc["spec"]["kosten"]
        (self.tree / MANIFEST).write_text(json.dumps(doc), encoding="utf-8")
        self.assertEqual(console(self.tree, data, "local.kosten"), "false")

    def test_the_example_account_runs_them(self):
        # The control: without the key both units run, so it is the key that excludes them.
        self.assertEqual(units(ROOT, "plan") & UNITS, UNITS)


if __name__ == "__main__":
    unittest.main()
