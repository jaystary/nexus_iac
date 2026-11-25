"""Tests of the guard: one planted fault per rule, the baseline that only shrinks, and the repository itself."""

import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import guard  # noqa: E402

PLANTED = {
    "account": 'account = "123456789012"\n',
    "home-path": "cache = /Users/someone/.cache\n",
    "cell-name": 'name = "bau-eu-central-1-07"\n',
    "factory-name": 'factory = "pilot"\n',
    "repo-name": "repository: fabrik/sfa\n",
}


class Tree:
    """A git repository in a temporary directory with a baseline file."""

    def __init__(self, test, files, baseline=None):
        self.root = Path(tempfile.mkdtemp())
        test.addCleanup(shutil.rmtree, self.root)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        for rel, content in files.items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
        self.baseline = self.root / "tools/guard/baseline.json"
        if baseline is not None:
            self.baseline.parent.mkdir(parents=True, exist_ok=True)
            self.baseline.write_text(json.dumps(baseline), encoding="utf-8")

    def run(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = guard.main(["--root", str(self.root), *args])
        return code, out.getvalue()


class GuardTest(unittest.TestCase):
    def test_a_clean_tree_passes(self):
        digest = "sha256:" + "0123456789ab" * 5 + "1234"
        tree = Tree(self, {"infra/a.tf": f'account = "{guard.PLACEHOLDER}"\nimage = "x@{digest}"\n'}, {})
        self.assertEqual(tree.run(), (0, ""))

    def test_one_planted_fault_per_rule_fails(self):
        self.assertEqual(set(PLANTED), set(guard.RULES))
        for rule, content in PLANTED.items():
            with self.subTest(rule=rule):
                code, out = Tree(self, {"infra/a.tf": content}, {}).run()
                self.assertEqual(code, 1)
                self.assertIn(f"infra/a.tf:1: {rule}: ", out)

    def test_a_timestamp_in_a_pinned_image_tag_is_no_account_number(self):
        tag = "image: ghcr.io/example/postgresql:18.6-202610120828-system@sha256:" + "a" * 64 + "\n"
        self.assertEqual(Tree(self, {"values.yaml": tag}, {}).run(), (0, ""))
        bare = "timestamp: 202610120828\nunpinned: ghcr.io/example/postgresql:18.6-202610120828-system\n"
        code, out = Tree(self, {"values.yaml": bare}, {}).run()
        self.assertEqual(code, 1)
        self.assertEqual(out.count(": account: 202610120828"), 2)

    def test_names_pass_in_docs_but_private_data_does_not(self):
        self.assertEqual(Tree(self, {"docs/a.md": PLANTED["factory-name"] + PLANTED["cell-name"]}, {}).run()[0], 0)
        self.assertEqual(Tree(self, {"docs/a.md": PLANTED["account"]}, {}).run()[0], 1)
        self.assertEqual(Tree(self, {"docs/a.md": PLANTED["home-path"]}, {}).run()[0], 1)

    def test_the_baseline_allows_what_it_counts_and_no_more(self):
        files = {"infra/a.tf": PLANTED["factory-name"]}
        self.assertEqual(Tree(self, files, {"factory-name": {"infra/a.tf": 1}}).run()[0], 0)
        grown = Tree(self, {"infra/a.tf": PLANTED["factory-name"] * 2}, {"factory-name": {"infra/a.tf": 1}})
        self.assertEqual(grown.run()[0], 1)
        moved = Tree(self, {"infra/b.tf": PLANTED["factory-name"]}, {"factory-name": {"infra/a.tf": 1}})
        self.assertEqual(moved.run()[0], 1)

    def test_the_baseline_only_shrinks(self):
        tree = Tree(self, {"infra/a.tf": PLANTED["factory-name"]}, {"factory-name": {"infra/a.tf": 3, "infra/gone.tf": 1}})
        code, out = tree.run()
        self.assertEqual(code, 1)
        self.assertIn("run guard.py --update", out)
        self.assertEqual(tree.run("--update")[0], 0)
        self.assertEqual(json.loads(tree.baseline.read_text()), {"factory-name": {"infra/a.tf": 1}})
        self.assertEqual(tree.run()[0], 0)

    def test_update_never_admits_a_new_hit(self):
        tree = Tree(self, {"infra/a.tf": PLANTED["account"]}, {})
        self.assertEqual(tree.run("--update")[0], 1)
        self.assertEqual(json.loads(tree.baseline.read_text()), {})

    def test_what_it_cannot_read_is_a_finding_or_exit_2(self):
        code, out = Tree(self, {"infra/a.tf": b"\xff\xfe\x00name"}, {}).run()
        self.assertEqual(code, 1)
        self.assertIn("infra/a.tf:0: unreadable: ", out)
        self.assertEqual(Tree(self, {"infra/a.tf": "x\n"}).run()[0], 2)
        self.assertEqual(Tree(self, {"infra/a.tf": "x\n"}, {"account": {"infra/a.tf": "one"}}).run()[0], 2)
        with tempfile.TemporaryDirectory() as no_repository:
            (Path(no_repository) / "baseline.json").write_text("{}")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(guard.main(["--root", no_repository, "--baseline", str(Path(no_repository) / "baseline.json")]), 2)

    def test_the_repository_itself_passes(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = guard.main([])
        self.assertEqual((code, out.getvalue()), (0, ""))

    def test_testing_doc_fails_when_ci_job_is_removed(self):
        doc = "| Method | Where | Command | CI job |\n|---|---|---|---|\n| Guard | `tools/guard/` | `make pre-ci` | `pre-ci` |\n"
        wf = "name: pre-ci\njobs:\n  pre-ci:\n    runs-on: nexus-build\n"
        mk = "pre-ci:\n\tpython3 tools/guard/guard.py\ntoolchain:\n\techo fetch\n"
        self.assertEqual(
            Tree(self, {"docs/testing.md": doc, ".github/workflows/pre-ci.yml": wf, "Makefile": mk}, {}).run(),
            (0, ""),
        )
        # Job still appears in Command (`make pre-ci`) but is missing from CI job cell.
        without_job = doc.replace("| `pre-ci` |", "| none |")
        code, out = Tree(
            self, {"docs/testing.md": without_job, ".github/workflows/pre-ci.yml": wf, "Makefile": mk}, {}
        ).run()
        self.assertEqual(code, 1)
        self.assertIn("omits CI job `pre-ci`", out)

    def test_testing_doc_fails_when_target_is_named_elsewhere_without_make(self):
        doc = (
            "See `ausrollen` in prose.\n"
            "| Method | Where | Command | CI job |\n|---|---|---|---|\n"
            "| Guard | `tools/guard/` | `make pre-ci` | `pre-ci` |\n"
            "| Compare | `tools/ausrollen/vergleich.py` | `python3 tools/ausrollen/vergleich.py` | none |\n"
        )
        wf = "name: pre-ci\njobs:\n  pre-ci:\n    runs-on: nexus-build\n"
        mk = "pre-ci:\n\tpython3 tools/guard/guard.py\nausrollen:\n\tterragrunt run --all -- apply\n"
        code, out = Tree(
            self, {"docs/testing.md": doc, ".github/workflows/pre-ci.yml": wf, "Makefile": mk}, {}
        ).run()
        self.assertEqual(code, 1)
        self.assertIn("omits `make ausrollen` in `Command`", out)

    def test_testing_doc_fails_on_unparseable_workflow_and_unrun_python_test(self):
        doc = "| Method | Where | Command | CI job |\n|---|---|---|---|\n| Guard | `tools/guard/` | `make pre-ci` | `pre-ci` |\n"
        wf = "name: broken\nnot_jobs: []\n"
        mk = "# infra/a_test.py\npre-ci:\n\tpython3 tools/guard/guard.py\n"
        code, out = Tree(
            self,
            {"docs/testing.md": doc, ".github/workflows/pre-ci.yml": wf, "Makefile": mk, "infra/a_test.py": ""},
            {},
        ).run()
        self.assertEqual(code, 1)
        self.assertIn("no parseable jobs", out)
        self.assertIn("`infra/a_test.py` is not in `pre-ci` recipe", out)

    def test_testing_doc_fails_when_an_aws_row_cites_no_probe_record(self):
        doc = (
            "| Method | Claim | Where | Command | CI job |\n|---|---|---|---|---|\n"
            "| Guard | Tested: names | `tools/guard/` | `make pre-ci` | `pre-ci` |\n"
            "| Probe | Tested on AWS: bring-up ([record](probe-runs.md)) | `docs/SPEC.md` | `make ausrollen` | none |\n"
        )
        wf = "name: pre-ci\njobs:\n  pre-ci:\n    runs-on: nexus-build\n"
        mk = "pre-ci:\n\tpython3 tools/guard/guard.py\nausrollen:\n\tterragrunt run --all -- apply\n"
        files = {"docs/testing.md": doc, ".github/workflows/pre-ci.yml": wf, "Makefile": mk}
        self.assertEqual(Tree(self, files, {}).run(), (0, ""))
        files["docs/testing.md"] = doc.replace(" ([record](probe-runs.md))", "")
        code, out = Tree(self, files, {}).run()
        self.assertEqual(code, 1)
        self.assertIn("row `Probe` claims a test on AWS and does not cite `docs/probe-runs.md`", out)


if __name__ == "__main__":
    unittest.main()
