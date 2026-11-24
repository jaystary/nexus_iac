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


if __name__ == "__main__":
    unittest.main()
