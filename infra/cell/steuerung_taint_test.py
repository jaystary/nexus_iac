#!/usr/bin/env python3
"""Offline guard for steuerung-ondemand startup taints in infra/cell/steuerung.tf (Refs #89).

Verifies with the real pinned OpenTofu binary (no AWS access, no stand-in server) that:
- steuerung_user_data renders a valid MIME multipart document carrying an application/node.eks.aws NodeConfig;
- spec.kubelet.flags sets --register-with-taints with BOTH <labelPrefix>/pool=steuerung:NoSchedule and
  node.cilium.io/agent-not-ready=true:NoSchedule so nodeadm appends it after EKS MNG's --register-with-taints flag
  and kubelet's last-flag-wins RegisterWithTaintsVar registers both taints atomically;
- spec.kubelet.config keeps podPidsLimit and omits registerWithTaints (which EKS's CLI flag overrides);
- aws_eks_node_group.steuerung retains its taint {} block so launch-template updates never recreate the node group.
"""

import base64
import email
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
STEUERUNG_TF = HERE / "steuerung.tf"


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
        raise AssertionError("unbalanced braces in steuerung.tf")
    return text[m.end():i - 1]


def render_steuerung_nodeconfig(locals_body, label_prefix, pod_pids_limit=4096):
    tofu = toolchain_bin("tofu")
    with tempfile.TemporaryDirectory() as td:
        work = pathlib.Path(td)
        (work / "main.tf").write_text(
            "locals {\n"
            "  spec = {\n"
            f'    knoten     = {{ podPidsLimit = {pod_pids_limit} }}\n'
            f'    workspaces = {{ labelPrefix = "{label_prefix}" }}\n'
            "  }\n"
            f"{locals_body}\n"
            "}\n"
            'output "user_data" {\n  value = local.steuerung_user_data\n}\n',
            encoding="utf-8",
        )
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TF_", "TG_", "TERRAGRUNT_"))}
        env["TF_IN_AUTOMATION"] = "1"
        subprocess.run([tofu, "init", "-input=false", "-no-color"], cwd=work, env=env, check=True, capture_output=True)
        subprocess.run([tofu, "apply", "-auto-approve", "-input=false", "-no-color"], cwd=work, env=env, check=True, capture_output=True)
        out = subprocess.run([tofu, "output", "-json", "user_data"], cwd=work, env=env, check=True, capture_output=True, text=True)
        encoded = json.loads(out.stdout)

    raw_mime = base64.b64decode(encoded)
    msg = email.message_from_bytes(raw_mime)
    if not msg.is_multipart():
        raise AssertionError("steuerung_user_data is not a MIME multipart document")
    node_configs = [
        yaml.safe_load(part.get_payload(decode=True).decode("utf-8"))
        for part in msg.walk()
        if part.get_content_type() == "application/node.eks.aws"
    ]
    if len(node_configs) != 1:
        raise AssertionError(f"expected 1 application/node.eks.aws part, got {len(node_configs)}")
    return node_configs[0]


class SteuerungStartupTaintGuard(unittest.TestCase):
    def test_nodeconfig_sets_both_taints_via_kubelet_flags_and_keeps_mng_taint(self):
        raw = STEUERUNG_TF.read_text(encoding="utf-8")
        locals_body = extract_block(raw, r"\blocals\s*\{")
        self.assertIsNotNone(locals_body, "locals block missing in infra/cell/steuerung.tf")

        for prefix, pids in (
            ("ws.nordwind.example.org", 4096),
            ("ws.suedwind.example.org", 8192),
        ):
            with self.subTest(prefix=prefix, pids=pids):
                nc = render_steuerung_nodeconfig(locals_body, prefix, pod_pids_limit=pids)
                self.assertEqual(nc["apiVersion"], "node.eks.aws/v1alpha1")
                self.assertEqual(nc["kind"], "NodeConfig")
                kubelet = nc["spec"]["kubelet"]
                self.assertEqual(kubelet["config"], {"podPidsLimit": pids})
                self.assertNotIn("registerWithTaints", kubelet["config"])
                self.assertEqual(
                    kubelet["flags"],
                    [f"--register-with-taints={prefix}/pool=steuerung:NoSchedule,node.cilium.io/agent-not-ready=true:NoSchedule"],
                )

        # Keep aws_eks_node_group.steuerung's taint {} block intact so applying only creates a new launch template version.
        mng = extract_block(raw, r'resource\s+"aws_eks_node_group"\s+"steuerung"\s*\{')
        self.assertIsNotNone(mng, "aws_eks_node_group.steuerung missing in infra/cell/steuerung.tf")
        taint = extract_block(mng, r"\btaint\s*\{")
        self.assertIsNotNone(taint, "taint block missing on aws_eks_node_group.steuerung")
        self.assertRegex(taint, r'key\s*=\s*local\.pool_label')
        self.assertRegex(taint, r'value\s*=\s*"steuerung"')
        self.assertRegex(taint, r'effect\s*=\s*"NO_SCHEDULE"')
        self.assertRegex(mng, r'version\s*=\s*aws_launch_template\.steuerung\.latest_version')


if __name__ == "__main__":
    unittest.main()
