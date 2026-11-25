#!/usr/bin/env python3
"""Offline IAM policy and permissions-boundary guard for Karpenter in infra/cell/karpenter.tf (Refs #14).

Verifies with the real pinned OpenTofu binary (no AWS access, no stand-in server) that:
- AllowInstanceProfileRead grants iam:GetInstanceProfile on BOTH the declared instance profile
  (<installation>-karpenter-node) AND Karpenter v1.15.0's legacy generated profile pattern (<installation>_*,
  aws/karpenter-provider-aws@v1.15.0 pkg/apis/v1/ec2nodeclass.go LegacyInstanceProfileName);
- BOTH aws_iam_role_policy.karpenter and aws_iam_policy.karpenter_boundary share local.karpenter_statements, and
  karpenter_boundary keeps iam:GetInstanceProfile in eks_regional_deny's NotAction;
- neither policy allows iam:GetInstanceProfile on *, instance-profile/*, or foreign installation profiles, and neither
  grants instance-profile mutation actions (Create/Delete/AddRole/RemoveRole).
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
KARPENTER_TF = HERE / "karpenter.tf"


def toolchain_bin(name):
    toolchain = subprocess.run(
        [sys.executable, str(ROOT / "tools/toolchain/fetch.py"), "--dir"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    pinned = pathlib.Path(toolchain) / "bin" / name
    if pinned.is_file():
        return str(pinned)
    found = shutil.which(name)
    if found:
        return found
    raise RuntimeError(f"{name} not found at {pinned} or on PATH")


def extract_block(text, header_regex):
    m = re.search(header_regex, text, re.S)
    if not m:
        return None
    i = m.end()
    depth, in_str = 1, False
    n = len(text)
    while i < n and depth > 0:
        ch = text[i]
        if in_str:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
        elif ch == "#" or text.startswith("//", i):
            nl = text.find("\n", i)
            i = n if nl == -1 else nl + 1
            continue
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        i += 1
    if depth != 0:
        raise AssertionError("unbalanced braces in karpenter.tf")
    return text[m.end():i - 1]


class KarpenterInstanceProfileReadGuard(unittest.TestCase):
    def test_controller_and_boundary_allow_declared_and_legacy_profile_reads_only(self):
        raw = KARPENTER_TF.read_text(encoding="utf-8")
        # Both role policy and permissions boundary must share local.karpenter_statements, and boundary must exempt
        # iam:GetInstanceProfile from the regional deny statement.
        role_pol = extract_block(raw, r'resource\s+"aws_iam_role_policy"\s+"karpenter"\s*\{')
        boundary = extract_block(raw, r'resource\s+"aws_iam_policy"\s+"karpenter_boundary"\s*\{')
        self.assertIsNotNone(role_pol)
        self.assertIsNotNone(boundary)
        self.assertIn("Statement = local.karpenter_statements", role_pol)
        self.assertIn("Statement = concat(local.karpenter_statements,", boundary)
        not_action = re.search(r"NotAction\s*=\s*\[([^\]]+)\]", boundary)
        self.assertIsNotNone(not_action, "eks_regional_deny NotAction missing in karpenter_boundary")
        self.assertIn('"iam:GetInstanceProfile"', not_action.group(1))

        # Extract the statement dict block containing Sid = "AllowInstanceProfileRead".
        m = re.search(r"\{\s*\n[ \t]*Sid\s*=\s*\"AllowInstanceProfileRead\".*?\n[ \t]*\},", raw, re.S)
        self.assertIsNotNone(m, "AllowInstanceProfileRead statement missing in infra/cell/karpenter.tf")
        stmt_hcl = m.group(0).rstrip(",")

        # Verify no write actions on instance profiles appear anywhere in karpenter.tf.
        for forbidden in (
            "iam:CreateInstanceProfile",
            "iam:DeleteInstanceProfile",
            "iam:AddRoleToInstanceProfile",
            "iam:RemoveRoleFromInstanceProfile",
            "iam:TagInstanceProfile",
        ):
            self.assertNotIn(forbidden, raw)

        tofu = toolchain_bin("tofu")
        with tempfile.TemporaryDirectory() as td:
            work = pathlib.Path(td)
            (work / "main.tf").write_text(
                'locals {\n'
                '  name = "nordwind"\n'
                '  spec = { account = "999988887777" }\n'
                '  aws_iam_instance_profile_arn = "arn:aws:iam::999988887777:instance-profile/nordwind-karpenter-node"\n'
                f'  stmt = {stmt_hcl.replace("aws_iam_instance_profile.karpenter_node.arn", "local.aws_iam_instance_profile_arn")}\n'
                '}\n'
                'output "stmt" {\n  value = local.stmt\n}\n',
                encoding="utf-8",
            )
            env = {k: v for k, v in os.environ.items() if not k.startswith(("TF_", "TG_", "TERRAGRUNT_"))}
            env["TF_IN_AUTOMATION"] = "1"
            subprocess.run([tofu, "init", "-input=false", "-no-color"], cwd=work, env=env, check=True, capture_output=True)
            subprocess.run([tofu, "apply", "-auto-approve", "-input=false", "-no-color"], cwd=work, env=env, check=True, capture_output=True)
            out = subprocess.run([tofu, "output", "-json", "stmt"], cwd=work, env=env, check=True, capture_output=True, text=True)
            stmt = json.loads(out.stdout)

        self.assertEqual(stmt["Sid"], "AllowInstanceProfileRead")
        self.assertEqual(stmt["Effect"], "Allow")
        self.assertEqual(stmt["Action"], "iam:GetInstanceProfile")
        resources = stmt["Resource"]
        self.assertEqual(
            resources,
            [
                "arn:aws:iam::999988887777:instance-profile/nordwind-karpenter-node",
                "arn:aws:iam::999988887777:instance-profile/nordwind_*",
            ],
        )
        # Never wildcard across the account or match foreign installations (installation names never contain '_').
        for r in resources:
            self.assertNotEqual(r, "*")
            self.assertFalse(r.endswith(":instance-profile/*"))
            self.assertIn("999988887777:instance-profile/nordwind", r)


if __name__ == "__main__":
    unittest.main()
