#!/usr/bin/env python3
"""Guard against losing a key: every teardown leaves every KMS key out (AGENTS.md, "A destroy plan excludes every KMS key").

    python3 tools/ausrollen/schluessel_test.py

Each unit that declares an aws_kms_key, or names one in a removed block (tofu destroy ignores removed blocks and would
delete it), runs through Terragrunt for the three teardown forms the Makefile and a hand run use (destroy, plan -destroy,
apply -destroy) against a throw-away copy of the example installation, with a stand-in for tofu that only records its
arguments. Each form must pass -exclude=aws_kms_key.<name> for every key. It fails closed: no key found, a key outside a
unit, a run that fails or a stand-in that was never called stop it. Needs terragrunt on PATH (make pre-ci); nothing
reaches AWS.
"""
import hashlib
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
BEISPIEL = "nordwind"
PROBE = "schluesseltest"
FORMEN = (["destroy"], ["plan", "-destroy"], ["apply", "-destroy"])
KEY = re.compile(r'(?m)^\s*resource\s+"aws_kms_key"\s+"([A-Za-z0-9_-]+)"|^\s*from\s*=\s*aws_kms_key\.([A-Za-z0-9_-]+)')
FAKE_TOFU = """#!/bin/sh
case "$1" in version|-version|--version) echo "OpenTofu v1.12.12"; exit 0;; esac
echo "$*" >>"$FAKE_LOG"
"""


def git_files(pattern):
    out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", pattern], cwd=ROOT,
                         capture_output=True, text=True, check=True)
    return [ROOT / p for p in out.stdout.split("\0") if p]


def keys_by_unit(env):
    out = subprocess.run(["terragrunt", "find", "--no-tips"], cwd=ROOT, env=env, capture_output=True, text=True, check=True)
    units = sorted((ROOT / line.strip() for line in out.stdout.splitlines() if line.strip()), key=lambda u: -len(u.parts))
    found = {}
    for tf in git_files("*.tf"):
        names = [a or b for a, b in KEY.findall(tf.read_text(encoding="utf-8"))]
        if not names:
            continue
        owner = next((u for u in units if u in tf.parents), None)
        if owner is None:
            raise AssertionError(f"{tf.relative_to(ROOT)} declares a KMS key outside every unit; the guard cannot see its teardown")
        found.setdefault(owner, set()).update(names)
    return found


class KeysStay(unittest.TestCase):
    def test_every_key_is_left_out_of_every_teardown(self):
        manifest = ROOT / "infra" / "installationen" / f"{PROBE}.yaml"
        cache = pathlib.Path.home() / ".cache" / "terragrunt-units" / hashlib.sha1(str(ROOT).encode()).hexdigest()[:8] / PROBE
        text = (ROOT / "infra" / "installationen" / f"{BEISPIEL}.yaml").read_text(encoding="utf-8")
        # Only an installation with an end may be torn down (root.hcl prevent_destroy), so the copy gets one.
        probe = text.replace(f"  name: {BEISPIEL}\n", f"  name: {PROBE}\n").replace("  lebensdauer: dauerhaft\n", '  lebensdauer: "2099-01-01"\n')
        self.assertNotEqual(probe.count("2099-01-01"), 0, "the example manifest no longer has the line this guard rewrites")
        with tempfile.TemporaryDirectory() as tmp:
            tofu = pathlib.Path(tmp) / "tofu"
            tofu.write_text(FAKE_TOFU, encoding="utf-8")
            tofu.chmod(0o755)
            env = {k: v for k, v in os.environ.items() if not k.startswith("AWS_")}
            env.update(INSTALLATION=PROBE, KUBECONFIG="/dev/null", AWS_EC2_METADATA_DISABLED="true",
                       AWS_ACCESS_KEY_ID="none", AWS_SECRET_ACCESS_KEY="none")
            manifest.write_text(probe, encoding="utf-8")
            try:
                found = keys_by_unit(env)
                self.assertTrue(found, "no unit declares an aws_kms_key; the guard would check nothing")
                for unit, names in sorted(found.items()):
                    for form in FORMEN:
                        log = pathlib.Path(tmp) / "log"
                        log.write_text("", encoding="utf-8")
                        run = subprocess.run(["terragrunt", "run", "--no-auto-init", "--tf-path", str(tofu), "--non-interactive",
                                              "--no-tips", "--log-level", "error", "--", *form], cwd=unit,
                                             env=dict(env, FAKE_LOG=str(log)), capture_output=True, text=True, check=False)
                        where = f"{unit.relative_to(ROOT)} {' '.join(form)}"
                        self.assertEqual(run.returncode, 0, f"{where}: {run.stderr}")
                        args = log.read_text(encoding="utf-8").split()
                        self.assertTrue(args, f"{where}: tofu was never called")
                        for name in sorted(names):
                            self.assertIn(f"-exclude=aws_kms_key.{name}", args, where)
            finally:
                manifest.unlink(missing_ok=True)
                shutil.rmtree(cache, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
