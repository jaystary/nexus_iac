"""Data-loss guard for infra/spire/aws (docs/SPEC.md 4.5, 6.5; AGENTS.md).

Verifies with the real pinned Terragrunt binary (no AWS access) that:
- every aws_kms_key declared in infra/spire/aws/*.tf carries an uncommented prevent_destroy = true;
- destroy runs (plan -destroy, apply -destroy, destroy) for a throw-away installation pass -exclude=<addr> for every
  KMS key, while a normal plan passes no -exclude;
- a permanent installation (the example nordwind) refuses destroy, plan -destroy, and apply -destroy at Terragrunt's
  prevent_destroy;
- the DLM policy targets a single installation-unique tag (since DLM ORs target_tags), retains 48 hourly snapshots, and
  scopes IAM snapshot creation, tagging, and retention to this installation's volume, tags, and trust domain.
"""

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]
ACCOUNT = "infra/konten/999988887777.yaml"
MANIFEST = "infra/installationen/nordwind.yaml"
FREMD = ("kontoweiteInstallation", "scad", "budgetDeckel", "costAllocationTags", "loeschschutzAufgehoben")


def strip_comments(text):
    """Drop # and // comments outside double-quoted strings and /* */ blocks."""
    out, block = [], False
    for line in text.splitlines():
        if block:
            if "*/" not in line:
                continue
            line, block = line.split("*/", 1)[1], False
        if line.lstrip().startswith("/*"):
            block = "*/" not in line
            continue
        quotes, cut = 0, len(line)
        for i, ch in enumerate(line):
            if ch == '"' and (i == 0 or line[i - 1] != "\\"):
                quotes += 1
            elif quotes % 2 == 0 and (ch == "#" or line.startswith("//", i)):
                cut = i
                break
        out.append(line[:cut])
    return "\n".join(out)


def terragrunt_bin():
    """Prefer the repository's pinned toolchain terragrunt over any system binary on PATH."""
    toolchain = subprocess.run(
        [sys.executable, str(ROOT / "tools/toolchain/fetch.py"), "--dir"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    pinned = pathlib.Path(toolchain) / "bin" / "terragrunt"
    if pinned.is_file():
        return str(pinned)
    found = shutil.which("terragrunt")
    if found:
        return found
    raise RuntimeError(f"terragrunt not found at {pinned} or on PATH")


def kms_keys():
    """Addresses (aws_kms_key.<name>) and uncommented block bodies of every aws_kms_key across infra/spire/aws/*.tf."""
    found = []
    for path in sorted(HERE.glob("*.tf")):
        code = strip_comments(path.read_text(encoding="utf-8"))
        for match in re.finditer(r'resource\s+"aws_kms_key"\s+"([A-Za-z0-9_-]+)"\s*\{', code):
            start, depth, i = match.end(), 1, match.end()
            while i < len(code) and depth > 0:
                if code[i] == "{":
                    depth += 1
                elif code[i] == "}":
                    depth -= 1
                i += 1
            found.append((f"aws_kms_key.{match.group(1)}", code[start:i - 1]))
    return found


class SpireDestroyExclude(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tg = terragrunt_bin()
        cls.tmp = pathlib.Path(tempfile.mkdtemp()).resolve()
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)
        cls.stub = cls.tmp / "tofu-stub"
        cls.stub.write_text(
            '#!/bin/sh\nif [ "$1" = "-version" ]; then echo "OpenTofu v1.12.12"; exit 0; fi\nprintf "%s\\n" "$@"\n',
            encoding="utf-8",
        )
        cls.stub.chmod(0o755)
        cls.tree = cls.tmp / "repo"
        files = subprocess.run(
            ["git", "-C", str(ROOT), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            check=True, capture_output=True,
        ).stdout.decode("utf-8").split("\0")
        for rel in filter(None, files):
            if (ROOT / rel).is_file():
                (cls.tree / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / rel, cls.tree / rel)
        subprocess.run(["git", "init", "-q", str(cls.tree)], check=True)
        # Turn the example copy into a throw-away installation so Terragrunt allows destroy and evaluates zerstoeren.
        sys.path.insert(0, str(ROOT / "infra/installationen"))
        import check
        konto = check.parse_yaml((ROOT / ACCOUNT).read_text(encoding="utf-8"))
        for key in FREMD:
            konto["spec"].pop(key, None)
        konto["spec"]["kontoObjekte"] = "vorhanden"
        (cls.tree / ACCOUNT).write_text(json.dumps(konto), encoding="utf-8")
        manifest = (ROOT / MANIFEST).read_text(encoding="utf-8").replace(
            "  lebensdauer: dauerhaft\n", '  lebensdauer: "2026-12-31"\n', 1
        )
        (cls.tree / MANIFEST).write_text(manifest, encoding="utf-8")

    def run_tg(self, repo, *tf_args):
        dl = pathlib.Path(tempfile.mkdtemp(dir=self.tmp))
        # Strip inherited TG_/TERRAGRUNT_/TF_ overrides so ambient shell state cannot alter Terragrunt's arguments.
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TG_", "TERRAGRUNT_", "TF_"))}
        env["INSTALLATION"] = "nordwind"
        return subprocess.run(
            [
                self.tg, "run",
                "--working-dir", str(repo / "infra/spire/aws"),
                "--no-auto-init", "--non-interactive", "--no-tips",
                "--tf-forward-stdout", "--log-level", "error",
                "--tf-path", str(self.stub),
                "--download-dir", str(dl),
                "--", *tf_args,
            ],
            cwd=repo,
            env=env,
            capture_output=True, text=True,
        )

    def test_every_kms_key_has_prevent_destroy(self):
        keys = kms_keys()
        self.assertIn("aws_kms_key.secrets", [addr for addr, _ in keys])
        for addr, body in keys:
            self.assertRegex(body, r"(?m)^\s*prevent_destroy\s*=\s*true\b", f"{addr} lacks prevent_destroy = true")

    def test_destroy_commands_exclude_every_kms_key(self):
        keys = [addr for addr, _ in kms_keys()]
        self.assertTrue(keys)
        for cmd in (["plan", "-destroy", "-lock=false"], ["apply", "-destroy"], ["destroy"]):
            res = self.run_tg(self.tree, *cmd)
            self.assertEqual(res.returncode, 0, f"{cmd}: {res.stderr}")
            argv = res.stdout.splitlines()
            for addr in keys:
                self.assertIn(f"-exclude={addr}", argv, f"{cmd} did not exclude {addr}: {argv}")

    def test_normal_plan_does_not_exclude_kms_keys(self):
        res = self.run_tg(self.tree, "plan", "-lock=false")
        self.assertEqual(res.returncode, 0, res.stderr)
        argv = res.stdout.splitlines()
        self.assertFalse([a for a in argv if a.startswith("-exclude=")], argv)

    def test_permanent_example_refuses_destroy(self):
        for cmd in (["plan", "-destroy", "-lock=false"], ["apply", "-destroy"], ["destroy"]):
            res = self.run_tg(ROOT, *cmd)
            self.assertNotEqual(res.returncode, 0, f"permanent nordwind allowed {cmd}")
            self.assertIn("prevent_destroy", res.stderr)

    def test_dlm_policy_single_target_tag_and_installation_scope(self):
        code = strip_comments((HERE / "main.tf").read_text(encoding="utf-8"))
        # DLM ORs target_tags, so target_tags must carry exactly one key-value pair (even on one line).
        m = re.search(r"target_tags\s*=\s*\{([^}]*)\}", code)
        self.assertIsNotNone(m, "target_tags block missing")
        body = m.group(1)
        self.assertEqual(body.count("="), 1, f"DLM ORs multiple target_tags: {body!r}")
        self.assertIn('"fabrik.example.org/installation-pvc"', body)
        self.assertIn("retain_rule { count = 48 }", code)
        self.assertIn('interval_unit = "HOURS"', code)
        # Verify IAM conditions on volume snapshot, snapshot creation/tagging, boundary, and deletion (comments stripped).
        for required in (
            '"ec2:ResourceTag/fabrik.example.org/installation"',
            '"ec2:ResourceTag/fabrik.example.org/installation-pvc"',
            '"ec2:ResourceTag/kubernetes.io/created-for/pvc/namespace"',
            '"ec2:ResourceTag/kubernetes.io/created-for/pvc/name"',
            '"ec2:CreateAction"',
            '"aws:RequestTag/fabrik.example.org/installation"',
            '"ec2:ResourceTag/aws:dlm:lifecycle-policy-id"',
            '"ec2:ResourceTag/fabrik.example.org/trust-domain"',
        ):
            self.assertIn(required, code, f"missing IAM scope condition {required}")


if __name__ == "__main__":
    unittest.main()
