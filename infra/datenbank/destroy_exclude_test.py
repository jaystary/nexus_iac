#!/usr/bin/env python3
"""Data-loss and least-privilege guard for infra/datenbank (docs/SPEC.md 4.11, 6.7, 6.11; Issues #13, #45).

Verifies with the real pinned Terragrunt and OpenTofu binaries (no AWS access) that:
- aws_db_instance.zentrale, aws_s3_bucket.kern_blobs, aws_kms_key.kern_signer, and aws_kms_key_policy.kern_signer all
  carry uncommented prevent_destroy = true in infra/datenbank/*.tf;
- a permanent installation (nordwind, standalone or with spec.core) refuses destroy, plan -destroy, and apply -destroy at
  Terragrunt's prevent_destroy, and a normal plan keeps prevent_destroy = true in abbau_override.tf for DB + blob bucket;
- a throw-away installation lifts prevent_destroy = false in abbau_override.tf ONLY during destroy / plan -destroy /
  apply -destroy for DB + blob bucket (NEVER for aws_kms_key.kern_signer or aws_kms_key_policy.kern_signer), passes
  -exclude=aws_kms_key.kern_signer and -exclude=aws_kms_key_policy.kern_signer on all three destroy forms, and passes
  no -exclude on normal plan;
- aws_kms_key_policy.kern_signer has no dependency path onto aws_iam_role.kern_blobs, aws_iam_policy.kern_blobs, or
  aws_s3_bucket.kern_blobs in OpenTofu's real dependency graph, so excluding the key policy on teardown keeps both Deny
  statements on the retained key without preventing teardown of the role, IAM policy, or S3 blob bucket;
- the kernel blob bucket is versioned, KMS-encrypted, public-access-blocked, TLS-only, and accessed solely via EKS Pod
  Identity (zero static IAM access keys, least-privilege s3:ListBucket/GetObject/PutObject, no s3:DeleteObject);
- the kernel signing KMS key is asymmetric ECC_NIST_EDWARDS25519 / SIGN_VERIFY, gated on local.has_core, grants only
  kms:Sign (with ED25519_SHA_512) on that single key ARN to the kernel node's Pod Identity role (no kms:*, no
  kms:GetPublicKey on the pod role, no wildcard Resource), and its key policy explicitly admits local.kern_blobs_role_arn
  for kms:Sign while denying kms:Sign to every other principal (ArnNotEquals aws:PrincipalArn) and denying
  kms:CreateGrant unconditionally.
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


def typed_blocks(kind, btype):
    """Addresses (<btype>.<name>) and uncommented block bodies for resource/data blocks across infra/datenbank/*.tf."""
    found = []
    pattern = re.compile(rf'{re.escape(kind)}\s+"{re.escape(btype)}"\s+"([A-Za-z0-9_-]+)"\s*\{{')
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
            found.append((f"{btype}.{match.group(1)}", code[start:i - 1]))
    return found


def resource_blocks(rtype):
    """Addresses (<rtype>.<name>) and uncommented block bodies across infra/datenbank/*.tf."""
    return typed_blocks("resource", rtype)


def data_blocks(dtype):
    """Addresses (<dtype>.<name>) and uncommented block bodies across infra/datenbank/*.tf."""
    return typed_blocks("data", dtype)


def nested_blocks(body, bname):
    """Uncommented bodies of nested HCL blocks `<bname> { ... }` inside a parent block body."""
    found = []
    pattern = re.compile(rf'(?m)^\s*{re.escape(bname)}\s*\{{')
    for match in pattern.finditer(body):
        start, depth, i = match.end(), 1, match.end()
        while i < len(body) and depth > 0:
            if body[i] == "{":
                depth += 1
            elif body[i] == "}":
                depth -= 1
            i += 1
        found.append(body[start:i - 1])
    return found


class DatenbankDestroyGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tg = terragrunt_bin()
        cls.tmp = pathlib.Path(tempfile.mkdtemp()).resolve()
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)
        # Stub records tofu argv to ARGV_LOG and prints generated abbau_override.tf so tests inspect both.
        cls.stub = cls.tmp / "tofu-stub"
        cls.stub.write_text(
            '#!/bin/sh\n'
            'if [ "$1" = "-version" ]; then echo "OpenTofu v1.12.12"; exit 0; fi\n'
            'if [ -n "$ARGV_LOG" ]; then printf "%s\\n" "$@" > "$ARGV_LOG"; fi\n'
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
        argv_log = dl / "argv.log"
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TG_", "TERRAGRUNT_", "TF_"))}
        env["INSTALLATION"] = "nordwind"
        env["ARGV_LOG"] = str(argv_log)
        res = subprocess.run(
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
        res.argv = argv_log.read_text(encoding="utf-8").splitlines() if argv_log.is_file() else []
        return res

    def test_db_kern_blob_bucket_and_signer_kms_key_and_policy_have_prevent_destroy(self):
        dbs = resource_blocks("aws_db_instance")
        buckets = resource_blocks("aws_s3_bucket")
        keys = resource_blocks("aws_kms_key")
        key_policies = resource_blocks("aws_kms_key_policy")
        self.assertIn("aws_db_instance.zentrale", [a for a, _ in dbs])
        self.assertIn("aws_s3_bucket.kern_blobs", [a for a, _ in buckets])
        self.assertIn("aws_kms_key.kern_signer", [a for a, _ in keys])
        self.assertIn("aws_kms_key_policy.kern_signer", [a for a, _ in key_policies])
        for addr, body in dbs + buckets + keys + key_policies:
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
        self.assertIn('resource "aws_s3_bucket" "kern_subject_deks"', res.stdout)
        self.assertNotIn("aws_kms_key", res.stdout, "abbau_override.tf must never touch aws_kms_key or aws_kms_key_policy")
        self.assertNotIn("prevent_destroy = false", res.stdout)
        self.assertEqual(res.stdout.count("prevent_destroy = true"), 3)
        self.assertFalse([a for a in res.argv if a.startswith("-exclude=")], res.argv)

    def test_throwaway_lifts_prevent_destroy_only_for_db_and_bucket_and_excludes_kms_key_and_policy(self):
        res = self.run_tg(self.tree, "plan", "-lock=false")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn("prevent_destroy = false", res.stdout)
        self.assertEqual(res.stdout.count("prevent_destroy = true"), 3)
        self.assertFalse([a for a in res.argv if a.startswith("-exclude=")], res.argv)

        excluded = [addr for addr, _ in resource_blocks("aws_kms_key") + resource_blocks("aws_kms_key_policy")]
        self.assertEqual(
            excluded,
            [
                "aws_kms_key.kern_signer",
                "aws_kms_key.kern_identity_link_dek",
                "aws_kms_key_policy.kern_signer",
                "aws_kms_key_policy.kern_identity_link_dek",
            ],
        )
        for cmd in (["plan", "-destroy", "-lock=false"], ["apply", "-destroy"], ["destroy"]):
            res = self.run_tg(self.tree, *cmd)
            self.assertEqual(res.returncode, 0, f"{cmd}: {res.stderr}")
            self.assertIn('resource "aws_db_instance" "zentrale"', res.stdout)
            self.assertIn('resource "aws_s3_bucket" "kern_blobs"', res.stdout)
            self.assertIn('resource "aws_s3_bucket" "kern_subject_deks"', res.stdout)
            self.assertNotIn("aws_kms_key", res.stdout, f"{cmd} must never lift prevent_destroy on aws_kms_key or aws_kms_key_policy")
            self.assertNotIn("prevent_destroy = true", res.stdout)
            self.assertEqual(res.stdout.count("prevent_destroy = false"), 3)
            for addr in excluded:
                self.assertIn(f"-exclude={addr}", res.argv, f"{cmd} did not exclude {addr}: {res.argv}")

    def test_kern_blobs_and_kms_signer_least_privilege_and_zero_static_keys(self):
        code = strip_comments((HERE / "main.tf").read_text(encoding="utf-8"))
        self.assertNotIn("aws_iam_access_key", code, "static S3 IAM access keys are forbidden")
        buckets = dict(resource_blocks("aws_s3_bucket"))
        self.assertNotIn(
            "object_lock_enabled",
            buckets["aws_s3_bucket.kern_blobs"],
            "aws_s3_bucket.kern_blobs must not set object_lock_enabled (forces replacement on existing buckets)",
        )
        lock_blocks = dict(resource_blocks("aws_s3_bucket_object_lock_configuration"))
        self.assertIn("aws_s3_bucket_object_lock_configuration.kern_blobs", lock_blocks)
        lock_body = lock_blocks["aws_s3_bucket_object_lock_configuration.kern_blobs"]
        for required in (
            'count               = local.has_core ? 1 : 0',
            'bucket              = aws_s3_bucket.kern_blobs[0].id',
            'object_lock_enabled = "Enabled"',
            'for_each = local.kern_blobs_retention ? [1] : []',
            'mode = (local.spec.typ == "prod" && !var.endet) ? "COMPLIANCE" : "GOVERNANCE"',
            'days = (local.spec.typ == "prod" && !var.endet) ? 365 : 1',
            'depends_on = [aws_s3_bucket_versioning.kern_blobs]',
        ):
            self.assertIn(required, lock_body, f"aws_s3_bucket_object_lock_configuration.kern_blobs missing {required}")
        self.assertIn(
            '!local.has_core || local.spec.typ != "prod" || local.kern_blobs_retention',
            code,
            "infra/datenbank/main.tf must refuse spec.core.blobRetention: false on spec.typ: prod",
        )
        self.assertIn(
            '!local.has_core || local.spec.typ != "prod" || !try(local.spec.core.kernelReady, false) || local.kernel_supports_trust_keys',
            code,
            "infra/datenbank/main.tf must gate spec.typ: prod + spec.core.kernelReady: true on pinned NC-0b kernel_supports_trust_keys",
        )

        bucket_policies = dict(resource_blocks("aws_s3_bucket_policy"))
        bp_body = bucket_policies["aws_s3_bucket_policy.kern_blobs"]
        for required in (
            'Sid       = "DenyInsecureTransport"',
            '"aws:SecureTransport" = "false"',
            'Sid       = "DenyPutObjectWithoutIfNoneMatch"',
            'Null = { "s3:if-none-match" = "true" }',
            'Sid       = "DenyPutObjectNonStarIfNoneMatch"',
            'StringNotEquals = { "s3:if-none-match" = "*" }',
            'Sid       = "DenyBlobDestruction"',
            '"s3:DeleteObject"',
            '"s3:DeleteObjectVersion"',
            '"s3:BypassGovernanceRetention"',
            '"s3:PutObjectRetention"',
            '"s3:PutObjectLegalHold"',
            'var.endet ? { Condition = { ArnEquals = { "aws:PrincipalArn" = local.kern_blobs_role_arn } } } : {}',
        ):
            self.assertIn(required, bp_body, f"aws_s3_bucket_policy.kern_blobs missing {required}")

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
            'Sid      = "BlobObjectsRead"',
            'Action   = ["s3:GetObject"]',
            'Sid       = "BlobObjectsWriteOnce"',
            'Action    = ["s3:PutObject"]',
            'Condition = { StringEquals = { "s3:if-none-match" = "*" } }',
            '"kms:Decrypt", "kms:GenerateDataKey*", "kms:DescribeKey"',
            '"kms:ViaService" = "s3.${local.spec.region}.amazonaws.com"',
            'resource "aws_eks_pod_identity_association" "kern_blobs"',
        ):
            self.assertIn(required, code, f"missing kernel blob guard/scoping: {required}")

        # Verify asymmetric Ed25519 KMS signing key, least-privilege IAM policy, and explicit key policy.
        kms_blocks = dict(resource_blocks("aws_kms_key"))
        signer_key_body = kms_blocks["aws_kms_key.kern_signer"]
        for required in (
            "count                    = local.has_core ? 1 : 0",
            'customer_master_key_spec = "ECC_NIST_EDWARDS25519"',
            'key_usage                = "SIGN_VERIFY"',
            "prevent_destroy = true",
        ):
            self.assertIn(required, signer_key_body, f"aws_kms_key.kern_signer missing {required}")
        self.assertNotIn("enable_key_rotation = true", signer_key_body, "asymmetric KMS keys do not support automatic rotation")
        self.assertNotIn("deletion_window_in_days", signer_key_body, "OpenTofu never deletes kern_signer; teardown schedules deletion manually")

        iam_blocks = dict(resource_blocks("aws_iam_policy"))
        pod_policy_body = iam_blocks["aws_iam_policy.kern_blobs"]
        self.assertNotIn("s3:DeleteObject", pod_policy_body, "content-addressed kernel blobs must not grant DeleteObject")
        self.assertNotIn("s3:BypassGovernanceRetention", pod_policy_body, "pod role must not bypass governance retention")
        self.assertNotIn("s3:PutObjectRetention", pod_policy_body, "pod role must not alter object retention")
        for required in (
            'Sid       = "KernelSignerKmsSign"',
            'Action    = ["kms:Sign"]',
            'Resource  = [aws_kms_key.kern_signer[0].arn]',
            '"kms:SigningAlgorithm" = "ED25519_SHA_512"',
        ):
            self.assertIn(required, pod_policy_body, f"aws_iam_policy.kern_blobs missing {required}")
        for forbidden in ('"kms:*"', '"kms:GetPublicKey"', '"kms:Verify"', '"kms:ScheduleKeyDeletion"', 'Resource  = ["*"]', 'Resource = ["*"]'):
            self.assertNotIn(forbidden, pod_policy_body, f"aws_iam_policy.kern_blobs must not grant {forbidden}")

        role_blocks = dict(resource_blocks("aws_iam_role"))
        self.assertIn("aws_iam_role.kern_blobs", role_blocks)
        self.assertIn("name                 = local.kern_blobs_role_name", role_blocks["aws_iam_role.kern_blobs"])
        self.assertIn("self.arn == local.kern_blobs_role_arn", role_blocks["aws_iam_role.kern_blobs"])

        key_policy_blocks = dict(resource_blocks("aws_kms_key_policy"))
        self.assertIn("aws_kms_key_policy.kern_signer", key_policy_blocks)
        key_policy_body = key_policy_blocks["aws_kms_key_policy.kern_signer"]
        self.assertIn("key_id = aws_kms_key.kern_signer[0].id", key_policy_body)
        self.assertRegex(key_policy_body, r"(?m)^\s*prevent_destroy\s*=\s*true\b")
        key_doc_blocks = dict(data_blocks("aws_iam_policy_document"))
        self.assertIn("aws_iam_policy_document.kern_signer_key", key_doc_blocks)
        key_doc_body = key_doc_blocks["aws_iam_policy_document.kern_signer_key"]
        # Key policy must stay independent of kern_blobs IAM/S3 resources so -exclude on destroy never retains them.
        for forbidden_ref in ("aws_iam_role.kern_blobs", "aws_iam_policy.kern_blobs", "aws_s3_bucket.kern_blobs"):
            self.assertNotIn(forbidden_ref, key_doc_body, f"kern_signer_key must not depend on {forbidden_ref}")
            self.assertNotIn(forbidden_ref, key_policy_body, f"aws_kms_key_policy.kern_signer must not depend on {forbidden_ref}")
        stmts = {}
        for stmt in nested_blocks(key_doc_body, "statement"):
            m = re.search(r'(?m)^\s*sid\s*=\s*"([^"]+)"', stmt)
            self.assertIsNotNone(m, f"kern_signer_key statement missing sid: {stmt}")
            stmts[m.group(1)] = stmt
        self.assertIn("EnableAccountIAMPermissions", stmts)
        allow_sign = stmts["AllowKernelNodeSign"]
        for required in (
            'actions   = ["kms:Sign"]',
            'identifiers = ["arn:aws:iam::${local.spec.account}:root"]',
            'test     = "ArnEquals"',
            'variable = "aws:PrincipalArn"',
            "values   = [local.kern_blobs_role_arn]",
            'test     = "StringEquals"',
            'variable = "kms:SigningAlgorithm"',
            'values   = ["ED25519_SHA_512"]',
        ):
            self.assertIn(required, allow_sign, f"AllowKernelNodeSign missing {required}")

        # Explicit Deny on kms:Sign for every principal except the kernel node pod role, plus unconditional Deny on kms:CreateGrant.
        self.assertIn("DenyNonKernelNodeSign", stmts)
        deny_sign = stmts["DenyNonKernelNodeSign"]
        for required in (
            'effect    = "Deny"',
            'actions   = ["kms:Sign"]',
            'resources = ["*"]',
            'type        = "AWS"',
            'identifiers = ["*"]',
            'test     = "ArnNotEquals"',
            'variable = "aws:PrincipalArn"',
            "values   = [local.kern_blobs_role_arn]",
        ):
            self.assertIn(required, deny_sign, f"DenyNonKernelNodeSign missing {required}")

        self.assertIn("DenyCreateGrant", stmts)
        deny_grant = stmts["DenyCreateGrant"]
        for required in (
            'effect    = "Deny"',
            'actions   = ["kms:CreateGrant"]',
            'resources = ["*"]',
            'type        = "AWS"',
            'identifiers = ["*"]',
        ):
            self.assertIn(required, deny_grant, f"DenyCreateGrant missing {required}")
        self.assertEqual(nested_blocks(deny_grant, "condition"), [], "DenyCreateGrant must be unconditional (no exception)")

        self.assertIn('data "aws_kms_public_key" "kern_signer"', code)
        self.assertIn('module "kern_signer_pubkey"', code)
        self.assertIn('output "kern_signer"', code)

        # Verify Store-2 per-subject DEK wrapping KMS key & non-WORM unversioned DEK bucket (Issue #189, MF-8, OD-5).
        self.assertIn("aws_kms_key.kern_identity_link_dek", kms_blocks)
        dek_key_body = kms_blocks["aws_kms_key.kern_identity_link_dek"]
        for required in (
            "count                    = local.has_authority_store ? 1 : 0",
            'customer_master_key_spec = "SYMMETRIC_DEFAULT"',
            'key_usage                = "ENCRYPT_DECRYPT"',
            "enable_key_rotation      = true",
            "prevent_destroy = true",
        ):
            self.assertIn(required, dek_key_body, f"aws_kms_key.kern_identity_link_dek missing {required}")
        self.assertNotIn("deletion_window_in_days", dek_key_body, "OpenTofu never deletes kern_identity_link_dek")

        self.assertIn("aws_kms_key_policy.kern_identity_link_dek", key_policy_blocks)
        dek_kp_body = key_policy_blocks["aws_kms_key_policy.kern_identity_link_dek"]
        self.assertIn("key_id = aws_kms_key.kern_identity_link_dek[0].id", dek_kp_body)
        self.assertIn("policy = module.store2_policy[0].dek_kms_key_policy_json", dek_kp_body)
        self.assertRegex(dek_kp_body, r"(?m)^\s*prevent_destroy\s*=\s*true\b")
        for forbidden_ref in (
            "aws_iam_role.kern_blobs",
            "aws_iam_policy.kern_blobs",
            "aws_s3_bucket.kern_blobs",
            "aws_s3_bucket.kern_subject_deks",
        ):
            self.assertNotIn(forbidden_ref, dek_kp_body, f"aws_kms_key_policy.kern_identity_link_dek must not depend on {forbidden_ref}")

        self.assertIn("aws_s3_bucket.kern_subject_deks", buckets)
        deks_bucket_body = buckets["aws_s3_bucket.kern_subject_deks"]
        self.assertIn("count         = local.has_authority_store ? 1 : 0", deks_bucket_body)
        self.assertIn("bucket        = local.kern_deks_bucket_name", deks_bucket_body)
        self.assertIn("prevent_destroy = true", deks_bucket_body)
        self.assertIn("self.arn == local.kern_deks_bucket_arn", deks_bucket_body)
        self.assertNotIn("object_lock_enabled", deks_bucket_body, "kern_subject_deks must stay non-WORM for GDPR Art. 17 shredding")
        self.assertNotIn("aws_s3_bucket_versioning.kern_subject_deks", dict(resource_blocks("aws_s3_bucket_versioning")))
        self.assertNotIn("aws_s3_bucket_object_lock_configuration.kern_subject_deks", lock_blocks)
        self.assertIn("aws_s3_bucket_policy.kern_subject_deks", bucket_policies)
        self.assertIn('output "kern_authority_store"', code)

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
            "      commit: f029db9fb24acba94939d5f102b5b64f750a9443\n"
            "      version: 0.2.17\n"
            "      digest: sha256:" + "a" * 64 + "\n"
            "    kernelImage:\n"
            "      tag: 0.2.17-f029db9\n"
            "      digest: sha256:7dc24950de5310f086519646c7d29163df42903143c5ae09e4258fd37f25d07e\n"
            "    signer:\n"
            "      kms: true\n"
            "      key: node-1\n"
            "    authorityStore:\n"
            "      enabled: true\n"
        )
        # Permanent + spec.core still refuses destroy.
        perm_core = self.tmp / "perm-core"
        shutil.copytree(self.tree, perm_core)
        shutil.copyfile(ROOT / ACCOUNT, perm_core / ACCOUNT)
        (perm_core / MANIFEST).write_text((ROOT / MANIFEST).read_text(encoding="utf-8") + core_block, encoding="utf-8")
        res = self.run_tg(perm_core, "plan", "-destroy", "-lock=false")
        self.assertNotEqual(res.returncode, 0, "permanent spec.core manifest allowed destroy")
        self.assertIn("prevent_destroy", res.stderr)

        # Throw-away + spec.core lifts prevent_destroy on destroy, excludes both KMS keys + policies, and validates with real tofu.
        throw_core = self.tmp / "throw-core"
        shutil.copytree(self.tree, throw_core)
        (throw_core / MANIFEST).write_text((self.tree / MANIFEST).read_text(encoding="utf-8") + core_block, encoding="utf-8")
        res = self.run_tg(throw_core, "plan", "-destroy", "-lock=false")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.count("prevent_destroy = false"), 3)
        self.assertNotIn("aws_kms_key", res.stdout)
        for excluded_addr in (
            "aws_kms_key.kern_signer",
            "aws_kms_key_policy.kern_signer",
            "aws_kms_key.kern_identity_link_dek",
            "aws_kms_key_policy.kern_identity_link_dek",
        ):
            self.assertIn(f"-exclude={excluded_addr}", res.argv)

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

        # Prove against real OpenTofu's dependency graph (local backend copy) that excluding aws_kms_key_policy.kern_signer
        # or aws_kms_key_policy.kern_identity_link_dek cannot transitively retain IAM roles/policies, S3 buckets, or RDS.
        graph_repo = self.tmp / "graph-core"
        shutil.copytree(throw_core, graph_repo)
        db_main = graph_repo / "infra/datenbank/main.tf"
        db_main.write_text(re.sub(r'backend\s+"s3"\s*\{[^}]*\}', 'backend "local" {}', db_main.read_text(encoding="utf-8"), count=1), encoding="utf-8")
        genv = os.environ.copy()
        genv["TF_DATA_DIR"] = str(self.tmp / "tf-data-graph")
        genv["TF_PLUGIN_CACHE_DIR"] = str(pathlib.Path(toolchain).parent / "plugins")
        subprocess.run([tofu, "-chdir=" + str(graph_repo / "infra/datenbank"), "init", "-input=false", "-lockfile=readonly", "-no-color"], check=True, env=genv, capture_output=True)
        graph_res = subprocess.run([tofu, "-chdir=" + str(graph_repo / "infra/datenbank"), "graph"], check=True, env=genv, capture_output=True, text=True)
        edges = {}
        for src, dst in re.findall(r'"([^"]+)"\s*->\s*"([^"]+)"', graph_res.stdout):
            edges.setdefault(src, set()).add(dst)
        for kp, expected_key in (
            ("aws_kms_key_policy.kern_signer", "aws_kms_key.kern_signer"),
            ("aws_kms_key_policy.kern_identity_link_dek", "aws_kms_key.kern_identity_link_dek"),
        ):
            start = next((n for n in edges if kp in n), None)
            self.assertIsNotNone(start, f"{kp} missing from OpenTofu graph: {sorted(edges)}")
            seen, stack = set(), [start]
            while stack:
                cur = stack.pop()
                for nxt in edges.get(cur, ()):
                    if nxt not in seen:
                        seen.add(nxt)
                        stack.append(nxt)
            self.assertTrue(any(expected_key in n for n in seen), f"expected {expected_key} in deps of {kp}: {sorted(seen)}")
            for leaked in (
                "aws_iam_role.kern_blobs",
                "aws_iam_policy.kern_blobs",
                "aws_s3_bucket.kern_blobs",
                "aws_s3_bucket.kern_subject_deks",
                "aws_s3_bucket_policy.kern_blobs",
                "aws_s3_bucket_policy.kern_subject_deks",
                "aws_db_instance.zentrale",
            ):
                self.assertFalse(any(leaked in n for n in seen), f"{kp} transitively depends on {leaked}: {sorted(seen)}")


if __name__ == "__main__":
    unittest.main()
