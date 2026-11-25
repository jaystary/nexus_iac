#!/usr/bin/env python3
"""Data-loss and least-privilege guard for infra/datenbank (docs/SPEC.md 4.11, 6.7, 6.11; Issue #13).

Verifies with the real pinned Terragrunt binary (no AWS access) that:
- aws_db_instance.zentrale and aws_s3_bucket.kern_blobs both carry uncommented prevent_destroy = true in infra/datenbank/*.tf;
- a permanent installation (nordwind, standalone or with spec.core) refuses destroy, plan -destroy, and apply -destroy at
  Terragrunt's prevent_destroy, and a normal plan keeps prevent_destroy = true in abbau_override.tf for both resources;
- a throw-away installation lifts prevent_destroy = false in abbau_override.tf ONLY during destroy / plan -destroy /
  apply -destroy, while a normal plan keeps prevent_destroy = true for both resources;
- the kernel blob bucket is versioned, KMS-encrypted, public-access-blocked, TLS-only, and accessed solely via EKS Pod
  Identity (zero static IAM access keys, least-privilege s3:ListBucket/GetObject/PutObject, no s3:DeleteObject).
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
ROOT = HERE.parents[1]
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


def resource_blocks(rtype):
    """Addresses (<rtype>.<name>) and uncommented block bodies across infra/datenbank/*.tf."""
    found = []
    pattern = re.compile(rf'resource\s+"{re.escape(rtype)}"\s+"([A-Za-z0-9_-]+)"\s*\{{')
    for path in sorted(HERE.glob("*.tf")):
        if path.name == "abbau_override.tf":
            continue
        code = strip_comments(path.read_text(encoding="utf-8"))
        for match in pattern.finditer(code):
            start, depth, i = match.end(), 1, match.end()
            while i < len(code) and depth > 0:
                if code[i] == "{":
                    depth += 1
                elif code[i] == "}":
                    depth -= 1
                i += 1
            found.append((f"{rtype}.{match.group(1)}", code[start:i - 1]))
    return found


class DatenbankDestroyGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tg = terragrunt_bin()
        cls.tmp = pathlib.Path(tempfile.mkdtemp()).resolve()
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)
        # Stub prints the generated abbau_override.tf next to the unit so tests inspect what Terragrunt wrote.
        cls.stub = cls.tmp / "tofu-stub"
        cls.stub.write_text(
            '#!/bin/sh\n'
            'if [ "$1" = "-version" ]; then echo "OpenTofu v1.11.7"; exit 0; fi\n'
            'if [ -f abbau_override.tf ]; then cat abbau_override.tf; fi\n',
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
        # Turn the example copy into a throw-away installation so Terragrunt allows destroy and evaluates abbau.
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
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TG_", "TERRAGRUNT_", "TF_"))}
        env["INSTALLATION"] = "nordwind"
        return subprocess.run(
            [
                self.tg, "run",
                "--working-dir", str(repo / "infra/datenbank"),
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

    def test_db_and_kern_blob_bucket_have_prevent_destroy(self):
        dbs = resource_blocks("aws_db_instance")
        buckets = resource_blocks("aws_s3_bucket")
        self.assertIn("aws_db_instance.zentrale", [a for a, _ in dbs])
        self.assertIn("aws_s3_bucket.kern_blobs", [a for a, _ in buckets])
        for addr, body in dbs + buckets:
            self.assertRegex(body, r"(?m)^\s*prevent_destroy\s*=\s*true\b", f"{addr} lacks prevent_destroy = true")

    def test_permanent_example_refuses_destroy_and_keeps_prevent_destroy_on_plan(self):
        # Never write generated files into the real checkout; copy permanent repo into a temp directory.
        perm = self.tmp / "perm"
        shutil.copytree(self.tree, perm)
        shutil.copyfile(ROOT / ACCOUNT, perm / ACCOUNT)
        shutil.copyfile(ROOT / MANIFEST, perm / MANIFEST)

        for cmd in (["plan", "-destroy", "-lock=false"], ["apply", "-destroy"], ["destroy"]):
            res = self.run_tg(perm, *cmd)
            self.assertNotEqual(res.returncode, 0, f"permanent nordwind allowed {cmd}")
            self.assertIn("prevent_destroy", res.stderr)

        res = self.run_tg(perm, "plan", "-lock=false")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('resource "aws_s3_bucket" "kern_blobs"', res.stdout)
        self.assertNotIn("prevent_destroy = false", res.stdout)
        self.assertEqual(res.stdout.count("prevent_destroy = true"), 2)

    def test_throwaway_lifts_prevent_destroy_only_during_destroy(self):
        res = self.run_tg(self.tree, "plan", "-lock=false")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn("prevent_destroy = false", res.stdout)
        self.assertEqual(res.stdout.count("prevent_destroy = true"), 2)

        for cmd in (["plan", "-destroy", "-lock=false"], ["apply", "-destroy"], ["destroy"]):
            res = self.run_tg(self.tree, *cmd)
            self.assertEqual(res.returncode, 0, f"{cmd}: {res.stderr}")
            self.assertIn('resource "aws_db_instance" "zentrale"', res.stdout)
            self.assertIn('resource "aws_s3_bucket" "kern_blobs"', res.stdout)
            self.assertNotIn("prevent_destroy = true", res.stdout)
            self.assertEqual(res.stdout.count("prevent_destroy = false"), 2)

    def test_kern_blobs_encryption_pod_identity_and_zero_static_keys(self):
        code = strip_comments((HERE / "main.tf").read_text(encoding="utf-8"))
        self.assertNotIn("aws_iam_access_key", code, "static S3 IAM access keys are forbidden")
        self.assertNotIn("s3:DeleteObject", code, "content-addressed kernel blobs must not grant DeleteObject")
        for required in (
            'count         = local.has_core ? 1 : 0',
            'force_destroy = var.endet',
            'status = "Enabled"',
            'sse_algorithm     = "aws:kms"',
            'bucket_key_enabled = true',
            '"aws:SecureTransport" = "false"',
            'identifiers = ["pods.eks.amazonaws.com"]',
            'actions = ["sts:AssumeRole", "sts:TagSession"]',
            'variable = "aws:RequestTag/eks-cluster-arn"',
            'variable = "aws:RequestTag/kubernetes-namespace"',
            'variable = "aws:RequestTag/kubernetes-service-account"',
            '"s3:ListBucket"',
            '"s3:GetObject", "s3:PutObject"',
            '"kms:Decrypt", "kms:GenerateDataKey*", "kms:DescribeKey"',
            '"kms:ViaService" = "s3.${local.spec.region}.amazonaws.com"',
            'resource "aws_eks_pod_identity_association" "kern_blobs"',
        ):
            self.assertIn(required, code, f"missing kernel blob guard/scoping: {required}")

    def test_core_enabled_manifest_preserves_destroy_guard_and_validates_override(self):
        # Verify the destroy guard holds identically when spec.core is declared and the generated abbau_override.tf
        # validates cleanly with the real pinned OpenTofu binary.
        core_block = (
            "  core:\n"
            "    kernelReady: false\n"
            "    kernelAudience: nexus-kernel\n"
            "    kernelPath: core/kernel\n"
            "    controllerPath: core/workspace-controller\n"
            "    tokenProxyPath: /oidc/token\n"
            "    usageKinds:\n"
            "      cpu:\n"
            "        name: workspace-cpu\n"
            "        unit: mcpu-s\n"
            "      memory:\n"
            "        name: workspace-memory\n"
            "        unit: mib-s\n"
            "      storage:\n"
            "        name: workspace-storage\n"
            "        unit: gib-h\n"
            "      ownNode:\n"
            "        name: workspace-own-node\n"
            "        unit: node-s\n"
            "    kernelChart:\n"
            "      version: 0.1.0\n"
            "      digest: sha256:" + "a" * 64 + "\n"
            "    kernelImage:\n"
            "      tag: 0.1.0\n"
            "      digest: sha256:" + "b" * 64 + "\n"
            "    keyList:\n"
            "      digest: sha256:145e329db0d47e16b6903afbb9cc4b872f26f4f80a79e35885f9bdc56a1ad1a4\n"
            "      list:\n"
            "        keys:\n"
            "          - id: node-1\n"
            "            scheme: ed25519\n"
            "            public: 22d10810db610559ff9bb65c36c44244832d024d996ed2fc1a11e34a68618add\n"
            "            kinds:\n"
            "              - gate\n"
            "            from: \"1970-01-01T00:00:00Z\"\n"
        )
        # Permanent + spec.core still refuses destroy.
        perm_core = self.tmp / "perm-core"
        shutil.copytree(self.tree, perm_core)
        shutil.copyfile(ROOT / ACCOUNT, perm_core / ACCOUNT)
        (perm_core / MANIFEST).write_text((ROOT / MANIFEST).read_text(encoding="utf-8") + core_block, encoding="utf-8")
        res = self.run_tg(perm_core, "plan", "-destroy", "-lock=false")
        self.assertNotEqual(res.returncode, 0, "permanent spec.core manifest allowed destroy")
        self.assertIn("prevent_destroy", res.stderr)

        # Throw-away + spec.core lifts prevent_destroy on destroy and validates with real tofu.
        throw_core = self.tmp / "throw-core"
        shutil.copytree(self.tree, throw_core)
        (throw_core / MANIFEST).write_text((self.tree / MANIFEST).read_text(encoding="utf-8") + core_block, encoding="utf-8")
        res = self.run_tg(throw_core, "plan", "-destroy", "-lock=false")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.count("prevent_destroy = false"), 2)

        toolchain = subprocess.run(
            [sys.executable, str(ROOT / "tools/toolchain/fetch.py"), "--dir"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        tofu = str(pathlib.Path(toolchain) / "bin" / "tofu")
        env = os.environ.copy()
        env["TF_DATA_DIR"] = str(self.tmp / "tf-data-validate")
        env["TF_WORKSPACE"] = "nordwind"
        env["TF_PLUGIN_CACHE_DIR"] = str(pathlib.Path(toolchain).parent / "plugins")
        (throw_core / "infra/datenbank/abbau_override.tf").write_text(res.stdout, encoding="utf-8")
        subprocess.run([tofu, "-chdir=" + str(throw_core / "infra/datenbank"), "init", "-backend=false", "-input=false", "-lockfile=readonly", "-no-color"], check=True, env=env, capture_output=True)
        val = subprocess.run([tofu, "-chdir=" + str(throw_core / "infra/datenbank"), "validate", "-no-color"], env=env, capture_output=True, text=True)
        self.assertEqual(val.returncode, 0, val.stdout + val.stderr)


if __name__ == "__main__":
    unittest.main()
