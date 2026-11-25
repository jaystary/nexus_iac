#!/usr/bin/env python3
"""Offline tests for throw-away detection (local.wegwerf) and destroy-time drain in infra/cell-addons.

Verifies:
- local.wegwerf in host.tf evaluated by the real pinned OpenTofu binary across kontoObjekte: vorhanden, kontoObjekte:
  eigen (owner, non-owner, missing/null/empty/non-string/invalid kontoweiteInstallation), unknown/missing/null
  kontoObjekte, permanent lebensdauer, impossible calendar dates, and wiederaufbauVon (fail-closed).
- HCL structure and ordering: terraform_data.karpenter_drain exists in host.tf with count = local.wegwerf ? 1 : 0,
  prevent_destroy = true, depends_on = [helm_release.host], helm_release.installation depends on
  terraform_data.karpenter_drain, and terragrunt.hcl lifts prevent_destroy = false on terraform_data.karpenter_drain
  and passes -exclude for ESO/Cilium on destroy, plan -destroy, and apply -destroy of a throw-away installation only
  (checked with the real pinned Terragrunt binary on isolated copies so ROOT is never written to).
- Real OpenTofu execution: extracting the resource into an isolated root (without external providers) and running
  tofu apply + tofu destroy proves self.input.{installation,region,api_host,api_name,api_ca_b64} reach the destroy-time
  local-exec provisioner and generate a valid isolated kubeconfig (verified with yaml.safe_load).
- Behavioral tests: running the exact extracted POSIX /bin/sh destroy command against a fake kubectl + sleep stub
  covers full drain ordering (pause Application/host automated sync -> terminate active/retrying operation via
  status.operationState.phase=Terminating -> wait up to 660 s for .operation to clear -> delete PushSecrets -> delete
  NodePools -> poll NodeClaims -> delete EC2NodeClasses), stale Running phase without .operation (no deadlock), retry
  backoff clobber race, uninitialized operationState wait, stray recovery/fail-closed, retry idempotency, missing CRDs
  on aborted first apply, operation and NodeClaim timeouts (including timeout diagnostics for NodeClaims,
  karpenter.sh/do-not-disrupt pods, and zero-disruption PodDisruptionBudgets), empty input guard, temp kubeconfig
  cleanup, fail-closed on kubectl errors at every stage, and real pinned kubectl evaluation of the exact jsonpath and
  go-template expressions extracted from host.tf.
"""

import http.server
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest

import yaml

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
HOST_TF = HERE / "host.tf"
INSTALLATION_TF = HERE / "installation.tf"
TERRAGRUNT_HCL = HERE / "terragrunt.hcl"
ACCOUNT = "infra/konten/999988887777.yaml"
MANIFEST = "infra/installationen/nordwind.yaml"
FREMD = ("kontoweiteInstallation", "scad", "budgetDeckel", "costAllocationTags", "loeschschutzAufgehoben")

DEFAULT_INPUT = {
    "INST": "ostwind",
    "REGION": "eu-central-1",
    "API_HOST": "https://127.0.0.1:16443",
    "API_NAME": "example.gr7.eu-central-1.eks.amazonaws.com",
    "API_CA_B64": "LS0tLS1CRUdJTiBDRVJUSUZJQ0FURS0tLS0tCg==",
}


def strip_comments(text):
    """Drop # and // comments outside double-quoted strings, heredocs, and /* */ blocks."""
    out = []
    block = False
    heredoc = None
    for line in text.splitlines():
        if heredoc is not None:
            out.append(line)
            if line.strip() == heredoc:
                heredoc = None
            continue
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
        cleaned = line[:cut]
        hd = re.search(r"<<-?([A-Za-z_][A-Za-z0-9_]*)\s*$", cleaned)
        if hd:
            heredoc = hd.group(1)
        out.append(cleaned)
    return "\n".join(out)


def extract_block(text, header_regex):
    """Return the balanced-brace body of the first HCL block matching header_regex (ending at '{'), skipping strings,
    comments, and heredocs so shell braces/quotes inside heredocs never skew brace depth."""
    m = re.search(header_regex, text, re.S)
    if not m:
        return None
    start = m.end()
    depth = 1
    i = start
    n = len(text)
    in_str = False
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
            i += 1
            continue
        if ch == "#" or text.startswith("//", i):
            nl = text.find("\n", i)
            i = n if nl == -1 else nl + 1
            continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if text.startswith("<<", i):
            hd = re.match(r"<<-?([A-Za-z_][A-Za-z0-9_]*)[ \t]*\n", text[i:])
            if hd:
                marker = hd.group(1)
                i += hd.end()
                while i < n:
                    nl = text.find("\n", i)
                    line = text[i:] if nl == -1 else text[i:nl]
                    i = n if nl == -1 else nl + 1
                    if line.strip() == marker:
                        break
                continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        i += 1
    if depth != 0:
        raise AssertionError("unbalanced braces while extracting HCL block")
    return text[start:i - 1]


def extract_drain_command():
    """Extract the exact <<-EOT destroy-time shell command from terraform_data.karpenter_drain in host.tf."""
    raw = HOST_TF.read_text(encoding="utf-8")
    body = extract_block(raw, r'resource\s+"terraform_data"\s+"karpenter_drain"\s*\{')
    if body is None:
        raise AssertionError("terraform_data.karpenter_drain missing in host.tf")
    m = re.search(
        r'provisioner\s+"local-exec"\s*\{.*?command\s*=\s*<<-([A-Za-z_][A-Za-z0-9_]*)\n(.*?)\n[ \t]*\1\b',
        body,
        re.S,
    )
    if not m:
        raise AssertionError("could not extract <<-EOT command from terraform_data.karpenter_drain in host.tf")
    return textwrap.dedent(m.group(2))


def extract_wegwerf_locals():
    """Extract the exact konto_eigen, konto_eigner, kontoweit, and wegwerf assignments from host.tf."""
    code = strip_comments(HOST_TF.read_text(encoding="utf-8"))
    lines = []
    for name in ("konto_eigen", "konto_eigner", "kontoweit", "wegwerf"):
        m = re.search(rf"(?m)^\s*{name}\s*=\s*.+$", code)
        if not m:
            raise AssertionError(f"local.{name} not found in infra/cell-addons/host.tf")
        lines.append(m.group(0).strip())
    return "\n".join(lines)


def toolchain_bin(name):
    """Prefer the repository's pinned toolchain binary over any system binary on PATH."""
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


def copy_repo(dest):
    """Copy tracked and untracked non-ignored files from ROOT into an isolated git repo at dest."""
    files = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        check=True, capture_output=True,
    ).stdout.decode("utf-8").split("\0")
    for rel in filter(None, files):
        if (ROOT / rel).is_file():
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / rel, dest / rel)
    subprocess.run(["git", "init", "-q", str(dest)], check=True)


# Fake kubectl driven by a JSON state file ($STATE_FILE), validating the ephemeral kubeconfig YAML on every call
# and logging every invocation to $CALL_LOG.
FAKE_KUBECTL_BODY = """
import json
import os
import pathlib
import sys
import yaml

args = sys.argv[1:]
log_path = pathlib.Path(os.environ["CALL_LOG"])
with log_path.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(args) + "\\n")

state_path = pathlib.Path(os.environ["STATE_FILE"])
state = json.loads(state_path.read_text(encoding="utf-8"))

def save():
    state_path.write_text(json.dumps(state), encoding="utf-8")

# Require explicit --kubeconfig <path> --context <inst> so ambient KUBECONFIG is never trusted.
if len(args) < 5 or args[0] != "--kubeconfig" or args[2] != "--context":
    print(f"expected --kubeconfig <path> --context <inst>, got: {args}", file=sys.stderr)
    sys.exit(2)

kc_path = pathlib.Path(args[1])
ctx = args[3]
if ctx != state["expected_context"]:
    print(f"wrong context {ctx!r}, expected {state['expected_context']!r}", file=sys.stderr)
    sys.exit(1)

if not kc_path.is_file():
    print(f"kubeconfig missing at {kc_path}", file=sys.stderr)
    sys.exit(2)

# Record kubeconfig path so the caller can verify trap cleanup removed it after exit.
state["last_kubeconfig"] = str(kc_path)
if not state.get("kubeconfig_checked"):
    kc = yaml.safe_load(kc_path.read_text(encoding="utf-8"))
    exp = state["expected_kubeconfig"]
    assert kc["current-context"] == exp["installation"], kc
    cluster = kc["clusters"][0]["cluster"]
    assert cluster["server"] == exp["api_host"], cluster
    assert cluster["tls-server-name"] == exp["api_name"], cluster
    assert cluster["certificate-authority-data"] == exp["api_ca_b64"], cluster
    ex = kc["users"][0]["user"]["exec"]
    assert ex["apiVersion"] == "client.authentication.k8s.io/v1beta1", ex
    assert ex["command"] == "aws", ex
    assert ex["args"] == ["eks", "get-token", "--cluster-name", exp["installation"], "--region", exp["region"]], ex
    state["kubeconfig_checked"] = True
    save()

rest = args[4:]

fail_on = state.get("fail_on", {})
def maybe_fail(key):
    count = fail_on.get(key)
    if count is None:
        return
    if count == 0:
        print(f"simulated kubectl error at {key}", file=sys.stderr)
        sys.exit(1)
    fail_on[key] = count - 1
    save()

if rest[:2] == ["get", "crd"] and len(rest) >= 3:
    crd = rest[2]
    maybe_fail(f"get_crd:{crd}")
    if crd in state.get("crds", []):
        print(f"customresourcedefinition.apiextensions.k8s.io/{crd}")
    elif "--ignore-not-found" not in rest:
        print(f'Error from server (NotFound): customresourcedefinitions.apiextensions.k8s.io "{crd}" not found', file=sys.stderr)
        sys.exit(1)
    sys.exit(0)

if rest[:4] == ["-n", "argocd", "get", "application.argoproj.io"] and len(rest) >= 5:
    name = rest[4]
    if name != "host":
        print(f"unexpected application name {name!r}", file=sys.stderr)
        sys.exit(2)
    jp = next((a for a in rest if a.startswith("jsonpath=")), None)
    if jp == "jsonpath={.operation}":
        maybe_fail("get_app_host_op")
        state["op_get_count"] = state.get("op_get_count", 0) + 1
        if state.get("host_app_op") and state.get("host_app_phase") == "Terminating" and not state.get("stuck_op"):
            rem = state.get("terminate_polls_remaining", 0)
            if rem <= 0:
                state["host_app_op"] = False
                state["host_app_phase"] = "Failed"
            else:
                state["terminate_polls_remaining"] = rem - 1
        save()
        if state.get("host_app_op"):
            print('{"sync":{"revision":"abc"}}')
        sys.exit(0)
    if jp == "jsonpath={.status.operationState.phase}":
        maybe_fail("get_app_host_phase")
        polls = state.get("op_phase_polls", 0)
        state["op_phase_polls"] = polls + 1
        init_polls = state.get("op_init_polls", 0)
        if init_polls > 0 and polls >= init_polls and state.get("host_app_phase", "") == "":
            state["host_app_phase"] = "Running"
        save()
        if state.get("host_app_phase"):
            print(state["host_app_phase"])
        sys.exit(0)
    if jp == "jsonpath={.status.operationState.message}":
        maybe_fail("get_app_host_message")
        if state.get("host_app_message"):
            print(state["host_app_message"])
        sys.exit(0)
    if jp is not None:
        print(f"unexpected application jsonpath {jp!r}", file=sys.stderr)
        sys.exit(2)
    maybe_fail("get_app_host")
    if state.get("host_app_exists", False):
        print("application.argoproj.io/host")
    elif "--ignore-not-found" not in rest:
        print(f'Error from server (NotFound): applications.argoproj.io "{name}" not found', file=sys.stderr)
        sys.exit(1)
    sys.exit(0)

if rest[:4] == ["-n", "argocd", "patch", "application.argoproj.io"] and len(rest) >= 5:
    if rest[4] != "host":
        print(f"unexpected patch target {rest[4]!r}", file=sys.stderr)
        sys.exit(2)
    if "--subresource=status" in rest or "--subresource" in rest:
        print("Application CRD has subresources: {}; --subresource is invalid", file=sys.stderr)
        sys.exit(2)
    if "-p" not in rest:
        print(f"patch missing -p: {rest}", file=sys.stderr)
        sys.exit(2)
    payload = json.loads(rest[rest.index("-p") + 1])
    if "operation" in payload:
        print(f"patch must never directly null .operation: {payload}", file=sys.stderr)
        sys.exit(2)
    if not state.get("host_app_exists", False):
        print('Error from server (NotFound): applications.argoproj.io "host" not found', file=sys.stderr)
        sys.exit(1)
    if payload == {"spec": {"syncPolicy": {"automated": None}}}:
        maybe_fail("patch_app_host_pause")
        state["host_app_paused"] = True
        save()
        print("application.argoproj.io/host patched")
        sys.exit(0)
    if payload == {"status": {"operationState": {"phase": "Terminating"}}}:
        maybe_fail("patch_app_host_terminate")
        if not state.get("host_app_op") or state.get("host_app_phase") != "Running":
            print(f"invalid Terminating patch when op={state.get('host_app_op')} phase={state.get('host_app_phase')!r}", file=sys.stderr)
            sys.exit(2)
        state["terminate_patch_count"] = state.get("terminate_patch_count", 0) + 1
        if state.get("clobber_terminate_once") and state["terminate_patch_count"] == 1:
            # Simulate appcontroller.go:1746-1759: mid-flight failure transitions back to Running retry backoff.
            state["host_app_phase"] = "Running"
        else:
            state["host_app_phase"] = "Terminating"
        save()
        print("application.argoproj.io/host patched")
        sys.exit(0)
    print(f"unexpected patch payload: {payload}", file=sys.stderr)
    sys.exit(2)

if rest[:2] == ["delete", "pushsecrets.external-secrets.io"]:
    maybe_fail("delete_pushsecrets")
    if "pushsecrets.external-secrets.io" not in state.get("crds", []):
        print('error: the server does not have a resource type "pushsecrets"', file=sys.stderr)
        sys.exit(1)
    if "-A" not in rest:
        print(f"delete pushsecrets missing -A: {rest}", file=sys.stderr)
        sys.exit(2)
    state["delete_pushsecrets_calls"] = state.get("delete_pushsecrets_calls", 0) + 1
    recreate_after = state.get("recreate_pushsecret_after_deletes", 0)
    if state["delete_pushsecrets_calls"] <= recreate_after:
        state["pushsecrets"] = ["pushsecret.external-secrets.io/keycloak-db"]
    else:
        state["pushsecrets"] = []
    save()
    sys.exit(0)

if rest[:2] == ["get", "pushsecrets.external-secrets.io"]:
    if "-A" not in rest:
        print(f"get pushsecrets missing -A: {rest}", file=sys.stderr)
        sys.exit(2)
    maybe_fail("get_pushsecrets")
    for ps in state.get("pushsecrets", []):
        print(ps)
    sys.exit(0)

if rest[:2] == ["delete", "nodepools.karpenter.sh"]:
    maybe_fail("delete_nodepools")
    if "nodepools.karpenter.sh" not in state.get("crds", []):
        print('error: the server does not have a resource type "nodepools"', file=sys.stderr)
        sys.exit(1)
    state["delete_nodepools_calls"] = state.get("delete_nodepools_calls", 0) + 1
    recreate_after = state.get("recreate_nodepool_after_deletes", 0)
    if state["delete_nodepools_calls"] <= recreate_after:
        state["nodepools"] = ["nodepool.karpenter.sh/shared"]
    else:
        state["nodepools"] = []
    save()
    sys.exit(0)

if rest[:2] == ["get", "nodepools.karpenter.sh"]:
    maybe_fail("get_nodepools")
    for np in state.get("nodepools", []):
        print(np)
    sys.exit(0)

if rest[:2] == ["delete", "nodeclaims.karpenter.sh"]:
    maybe_fail("delete_nodeclaims")
    state["delete_nodeclaims_calls"] = state.get("delete_nodeclaims_calls", 0) + 1
    save()
    sys.exit(0)

if rest[:2] == ["get", "nodeclaims.karpenter.sh"]:
    if "-o" in rest and "wide" in rest:
        maybe_fail("diag_nodeclaims_wide")
        for line in state.get("diag_nodeclaims_wide", ["NAME   TYPE        ZONE            NODE          READY", "shared-stuck   m7g.large   eu-central-1a   ip-10-0-1-5   True"]):
            print(line)
        sys.exit(0)
    maybe_fail("get_nodeclaims")
    polls = state.get("nodeclaim_polls", [])
    idx = state.get("nodeclaim_poll_idx", 0)
    state["nodeclaim_poll_idx"] = idx + 1
    save()
    if state.get("stuck_nodeclaims"):
        for nc in state["stuck_nodeclaims"]:
            print(nc)
    elif idx < len(polls):
        for nc in polls[idx]:
            print(nc)
    sys.exit(0)

if rest[:2] == ["get", "pods"]:
    if "-A" not in rest or not any("karpenter.sh/do-not-disrupt" in a for a in rest):
        print(f"unexpected get pods diagnostic call: {rest}", file=sys.stderr)
        sys.exit(2)
    maybe_fail("diag_do_not_disrupt_pods")
    for line in state.get("diag_do_not_disrupt_pods", []):
        print(line)
    sys.exit(0)

if rest[:2] == ["get", "poddisruptionbudgets.policy"]:
    if "-A" not in rest or not any("disruptionsAllowed==0" in a for a in rest):
        print(f"unexpected get pdb diagnostic call: {rest}", file=sys.stderr)
        sys.exit(2)
    maybe_fail("diag_zero_pdbs")
    for line in state.get("diag_zero_pdbs", []):
        print(line)
    sys.exit(0)

if rest[:2] == ["delete", "ec2nodeclasses.karpenter.k8s.aws"]:
    maybe_fail("delete_ec2nodeclasses")
    if "ec2nodeclasses.karpenter.k8s.aws" not in state.get("crds", []):
        print('error: the server does not have a resource type "ec2nodeclasses"', file=sys.stderr)
        sys.exit(1)
    state["delete_ec2nodeclasses_calls"] = state.get("delete_ec2nodeclasses_calls", 0) + 1
    recreate_after = state.get("recreate_ec2nodeclass_after_deletes", 0)
    if state["delete_ec2nodeclasses_calls"] <= recreate_after:
        state["ec2nodeclasses"] = ["ec2nodeclass.karpenter.k8s.aws/default"]
    else:
        state["ec2nodeclasses"] = []
    save()
    sys.exit(0)

if rest[:2] == ["get", "ec2nodeclasses.karpenter.k8s.aws"]:
    maybe_fail("get_ec2nodeclasses")
    for nc in state.get("ec2nodeclasses", []):
        print(nc)
    sys.exit(0)

print(f"unhandled fake kubectl invocation: {args}", file=sys.stderr)
sys.exit(2)
"""


def write_fake_bin(bin_dir):
    """Write fake kubectl (using sys.executable) and instant fake sleep into bin_dir."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    kubectl = bin_dir / "kubectl"
    kubectl.write_text(f"#!{sys.executable}\n{FAKE_KUBECTL_BODY}", encoding="utf-8")
    kubectl.chmod(0o755)
    sleep_bin = bin_dir / "sleep"
    sleep_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    sleep_bin.chmod(0o755)


class WegwerfEvaluationTests(unittest.TestCase):
    """Evaluate host.tf's exact konto_eigen / konto_eigner / kontoweit / wegwerf locals via real pinned OpenTofu."""

    @classmethod
    def setUpClass(cls):
        cls.tofu = toolchain_bin("tofu")
        cls.tmp = pathlib.Path(tempfile.mkdtemp()).resolve()
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)
        cls.work = cls.tmp / "wegwerf"
        cls.work.mkdir()
        exprs = extract_wegwerf_locals()
        (cls.work / "main.tf").write_text(
            'variable "installation" { type = string }\n'
            'variable "spec" { type = any }\n'
            'variable "konto" { type = any }\n'
            'locals {\n'
            '  spec       = var.spec\n'
            '  konto      = var.konto\n'
            '  standalone = !contains(keys(local.spec), "wiederaufbauVon")\n'
            + textwrap.indent(exprs, "  ")
            + '\n}\n'
            'output "wegwerf" {\n'
            '  value = local.wegwerf\n'
            '}\n',
            encoding="utf-8",
        )
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TF_", "TG_", "TERRAGRUNT_"))}
        env["TF_IN_AUTOMATION"] = "1"
        init = subprocess.run([cls.tofu, "init", "-input=false", "-no-color"], cwd=cls.work, env=env,
                              capture_output=True, text=True)
        assert init.returncode == 0, init.stderr
        cls.env = env

    def eval_wegwerf(self, installation, spec, konto):
        case_dir = pathlib.Path(tempfile.mkdtemp(dir=self.tmp))
        tfvars = case_dir / "case.tfvars.json"
        state = case_dir / "terraform.tfstate"
        tfvars.write_text(json.dumps({"installation": installation, "spec": spec, "konto": konto}), encoding="utf-8")
        res = subprocess.run(
            [self.tofu, "apply", "-auto-approve", "-input=false", "-no-color", f"-state={state}", f"-var-file={tfvars}"],
            cwd=self.work, env=self.env, capture_output=True, text=True,
        )
        if res.returncode != 0:
            return res
        return subprocess.run(
            [self.tofu, "output", "-no-color", f"-state={state}", "-raw", "wegwerf"],
            cwd=self.work, env=self.env, capture_output=True, text=True,
        )

    def test_no_fallback_to_installation_for_kontoweite_installation(self):
        raw = strip_comments(HOST_TF.read_text(encoding="utf-8"))
        self.assertNotIn("try(local.konto.spec.kontoweiteInstallation", raw)

    def test_vorhanden_account_throwaway_permanent_rebuild_and_impossible_date(self):
        konto_vorhanden = {"spec": {"kontoObjekte": "vorhanden"}}
        # Exact ostwind regression case: kontoObjekte: vorhanden has no kontoweiteInstallation.
        res = self.eval_wegwerf("ostwind", {"lebensdauer": "2099-12-31"}, konto_vorhanden)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "true")

        # Permanent installation in a vorhanden account stays false.
        res = self.eval_wegwerf("nordwind", {"lebensdauer": "dauerhaft"}, konto_vorhanden)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "false")

        # Impossible calendar date fails closed -> false.
        for bad_date in ("2026-02-31", "2026-99-99", "2026-02-29"):
            with self.subTest(bad_date=bad_date):
                res = self.eval_wegwerf("ostwind", {"lebensdauer": bad_date}, konto_vorhanden)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(res.stdout.strip(), "false")

        # Rebuild probe (wiederaufbauVon) is never standalone -> false.
        res = self.eval_wegwerf("ostwind", {"lebensdauer": "2099-12-31", "wiederaufbauVon": "nordwind"}, konto_vorhanden)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "false")

    def test_eigen_account_owner_non_owner_and_malformed_owner_fail_closed(self):
        konto_eigen = {"spec": {"kontoObjekte": "eigen", "kontoweiteInstallation": "nordwind"}}
        # Non-owner throw-away installation in an eigen account -> true.
        res = self.eval_wegwerf("ostwind", {"lebensdauer": "2099-12-31"}, konto_eigen)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "true")

        # Account owner (kontoweiteInstallation) -> false even if lebensdauer carries a date.
        res = self.eval_wegwerf("nordwind", {"lebensdauer": "2099-12-31"}, konto_eigen)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "false")

        # Eigen account with missing kontoweiteInstallation -> OpenTofu refuses (fail closed).
        res = self.eval_wegwerf("ostwind", {"lebensdauer": "2099-12-31"}, {"spec": {"kontoObjekte": "eigen"}})
        self.assertNotEqual(res.returncode, 0, "eigen account without kontoweiteInstallation must not evaluate cleanly")

        # Eigen account with null, empty, numeric, boolean, or malformed kontoweiteInstallation -> false (never true!).
        for bad_owner in (None, "", 123, True, "INVALID_NAME"):
            with self.subTest(bad_owner=bad_owner):
                res = self.eval_wegwerf(
                    "ostwind",
                    {"lebensdauer": "2099-12-31"},
                    {"spec": {"kontoObjekte": "eigen", "kontoweiteInstallation": bad_owner}},
                )
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(res.stdout.strip(), "false")

    def test_unknown_null_or_missing_konto_objekte_fails_closed(self):
        for bad in ("typo", "", None):
            with self.subTest(kontoObjekte=bad):
                res = self.eval_wegwerf("ostwind", {"lebensdauer": "2099-12-31"}, {"spec": {"kontoObjekte": bad}})
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(res.stdout.strip(), "false")

        # Missing kontoObjekte -> OpenTofu refuses (fail closed).
        res = self.eval_wegwerf("ostwind", {"lebensdauer": "2099-12-31"}, {"spec": {}})
        self.assertNotEqual(res.returncode, 0, "account without kontoObjekte must not evaluate cleanly")


class KarpenterDrainStaticAndTerragrunt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tg = toolchain_bin("terragrunt")
        cls.tofu = toolchain_bin("tofu")
        cls.tmp = pathlib.Path(tempfile.mkdtemp()).resolve()
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)
        cls.stub = cls.tmp / "tofu-stub"
        cls.stub.write_text(
            '#!/bin/sh\nif [ "$1" = "-version" ]; then echo "OpenTofu v1.11.7"; exit 0; fi\n'
            'echo "__ARGS__:$*"\n'
            'if [ -f abbau_override.tf ]; then cat abbau_override.tf; else echo "__NO_OVERRIDE__"; fi\n',
            encoding="utf-8",
        )
        cls.stub.chmod(0o755)
        # Isolated permanent copy so Terragrunt's generate "registry" never writes into ROOT.
        cls.perm_tree = cls.tmp / "perm-repo"
        copy_repo(cls.perm_tree)
        # Isolated throw-away copy (vorhanden account + end date).
        cls.tree = cls.tmp / "throwaway-repo"
        copy_repo(cls.tree)
        sys.path.insert(0, str(ROOT / "infra/installationen"))
        import check
        konto = check.parse_yaml((ROOT / ACCOUNT).read_text(encoding="utf-8"))
        for key in FREMD:
            konto["spec"].pop(key, None)
        konto["spec"]["kontoObjekte"] = "vorhanden"
        (cls.tree / ACCOUNT).write_text(json.dumps(konto), encoding="utf-8")
        manifest = (ROOT / MANIFEST).read_text(encoding="utf-8").replace(
            "  lebensdauer: dauerhaft\n", '  lebensdauer: "2099-12-31"\n', 1
        )
        (cls.tree / MANIFEST).write_text(manifest, encoding="utf-8")

    def run_tg(self, repo, *tf_args):
        dl = pathlib.Path(tempfile.mkdtemp(dir=self.tmp))
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TG_", "TERRAGRUNT_", "TF_"))}
        env["INSTALLATION"] = "nordwind"
        return subprocess.run(
            [
                self.tg, "run",
                "--working-dir", str(repo / "infra/cell-addons"),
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

    def test_host_tf_declares_karpenter_drain_only_for_wegwerf(self):
        code = strip_comments(HOST_TF.read_text(encoding="utf-8"))
        body = extract_block(code, r'resource\s+"terraform_data"\s+"karpenter_drain"\s*\{')
        self.assertIsNotNone(body, "terraform_data.karpenter_drain missing in infra/cell-addons/host.tf")
        self.assertRegex(body, r"count\s*=\s*local\.wegwerf\s*\?\s*1\s*:\s*0")
        self.assertRegex(body, r"installation\s*=\s*var\.installation")
        self.assertRegex(body, r"api_host\s*=\s*local\.api_host")
        self.assertRegex(body, r"api_name\s*=\s*local\.api_name")
        self.assertRegex(body, r"api_ca_b64\s*=\s*data\.aws_eks_cluster\.cell\.certificate_authority\[0\]\.data")
        self.assertRegex(body, r"when\s*=\s*destroy\b")
        self.assertRegex(body, r'interpreter\s*=\s*\[\s*"/bin/sh"\s*,\s*"-c"\s*\]')
        self.assertRegex(body, r"INST\s*=\s*self\.input\.installation")
        self.assertRegex(body, r"prevent_destroy\s*=\s*true\b")
        self.assertRegex(body, r"depends_on\s*=\s*\[\s*helm_release\.host\s*\]")

    def test_installation_depends_on_karpenter_drain(self):
        code = strip_comments(INSTALLATION_TF.read_text(encoding="utf-8"))
        body = extract_block(code, r'resource\s+"helm_release"\s+"installation"\s*\{')
        self.assertIsNotNone(body, "helm_release.installation missing in infra/cell-addons/installation.tf")
        deps = re.search(r"depends_on\s*=\s*\[([^\]]+)\]", body, re.S)
        self.assertIsNotNone(deps, "depends_on missing on helm_release.installation")
        items = [x.strip() for x in deps.group(1).split(",") if x.strip()]
        self.assertIn("helm_release.host", items)
        self.assertIn("terraform_data.karpenter_drain", items)

    def test_terragrunt_lifts_prevent_destroy_and_excludes_eso_cilium_only_on_throwaway_destroy(self):
        hcl = strip_comments(TERRAGRUNT_HCL.read_text(encoding="utf-8"))
        self.assertRegex(
            hcl,
            r'resource\s+"terraform_data"\s+"karpenter_drain"\s*\{\s*lifecycle\s*\{\s*prevent_destroy\s*=\s*false\s*\}\s*\}',
        )
        # Real Terragrunt: every destroy form on throw-away copy writes abbau_override.tf AND passes -exclude for ESO/Cilium.
        for cmd in (["plan", "-destroy", "-lock=false"], ["apply", "-destroy"], ["destroy"]):
            res = self.run_tg(self.tree, *cmd)
            self.assertEqual(res.returncode, 0, f"{cmd}: {res.stderr}")
            self.assertRegex(
                res.stdout,
                r'resource\s+"terraform_data"\s+"karpenter_drain"\s*\{\s*lifecycle\s*\{\s*prevent_destroy\s*=\s*false\s*\}\s*\}',
                f"{cmd} did not lift prevent_destroy on terraform_data.karpenter_drain",
            )
            args_line = next(l for l in res.stdout.splitlines() if l.startswith("__ARGS__:"))
            self.assertIn("-exclude=helm_release.external_secrets", args_line, cmd)
            self.assertIn("-exclude=helm_release.cilium", args_line, cmd)
        # Real Terragrunt: normal plan and apply do NOT generate abbau_override.tf and pass no -exclude.
        for cmd in (["plan", "-lock=false"], ["apply", "-lock=false"]):
            res = self.run_tg(self.tree, *cmd)
            self.assertEqual(res.returncode, 0, f"{cmd}: {res.stderr}")
            self.assertIn("__NO_OVERRIDE__", res.stdout, cmd)
            args_line = next(l for l in res.stdout.splitlines() if l.startswith("__ARGS__:"))
            self.assertNotIn("-exclude=", args_line, cmd)
        # Real Terragrunt: permanent installation refuses every destroy form (using isolated copy, never writing into ROOT).
        for cmd in (["plan", "-destroy", "-lock=false"], ["apply", "-destroy"], ["destroy"]):
            res = self.run_tg(self.perm_tree, *cmd)
            self.assertNotEqual(res.returncode, 0, f"permanent nordwind allowed {cmd}")
            self.assertIn("prevent_destroy", res.stderr)

    def test_real_tofu_apply_and_destroy_passes_self_input_and_ephemeral_kubeconfig(self):
        """Run real pinned OpenTofu apply+destroy on terraform_data.karpenter_drain with a stubbed kubectl."""
        raw = HOST_TF.read_text(encoding="utf-8")
        body = extract_block(raw, r'resource\s+"terraform_data"\s+"karpenter_drain"\s*\{')
        self.assertIsNotNone(body)
        standalone_body = re.sub(r"(?m)^\s*count\s*=.*$", "", body)
        standalone_body = re.sub(r"(?m)^\s*depends_on\s*=.*$", "", standalone_body)
        standalone_body = re.sub(r"lifecycle\s*\{[^}]*\}", "", standalone_body, flags=re.S)
        standalone_body = standalone_body.replace("local.spec.region", "var.region")
        standalone_body = standalone_body.replace("local.api_host", "var.api_host")
        standalone_body = standalone_body.replace("local.api_name", "var.api_name")
        standalone_body = standalone_body.replace("data.aws_eks_cluster.cell.certificate_authority[0].data", "var.api_ca_b64")
        work = pathlib.Path(tempfile.mkdtemp(dir=self.tmp))
        (work / "main.tf").write_text(
            'variable "installation" { type = string }\n'
            'variable "region" { type = string }\n'
            'variable "api_host" { type = string }\n'
            'variable "api_name" { type = string }\n'
            'variable "api_ca_b64" { type = string }\n'
            'resource "terraform_data" "karpenter_drain" {\n'
            + standalone_body
            + "\n}\n",
            encoding="utf-8",
        )
        bin_dir = work / "bin"
        write_fake_bin(bin_dir)
        call_log = work / "calls.jsonl"
        call_log.write_text("", encoding="utf-8")
        tfvars = work / "vars.tfvars.json"
        conn = {
            "installation": "probeinst",
            "region": "eu-central-1",
            "api_host": "https://127.0.0.1:17443",
            "api_name": "probe.gr7.eu-central-1.eks.amazonaws.com",
            "api_ca_b64": "LS0tLS1CRUdJTiBDRVJUSUZJQ0FURS0tLS0tCg==",
        }
        tfvars.write_text(json.dumps(conn), encoding="utf-8")
        state_file = work / "state.json"
        state_file.write_text(json.dumps({
            "expected_context": "probeinst",
            "expected_kubeconfig": conn,
            "crds": [
                "applications.argoproj.io",
                "pushsecrets.external-secrets.io",
                "nodepools.karpenter.sh",
                "nodeclaims.karpenter.sh",
                "ec2nodeclasses.karpenter.k8s.aws",
            ],
            "host_app_exists": True,
            "host_app_op": True,
            "host_app_phase": "Running",
            "pushsecrets": [],
            "nodepools": [],
            "nodeclaim_polls": [["nodeclaim.karpenter.sh/shared-1"], []],
            "ec2nodeclasses": [],
        }), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TF_", "TG_", "TERRAGRUNT_"))}
        env.update(
            PATH=f"{bin_dir}:{env.get('PATH', '')}",
            KUBECONFIG="/nonexistent/must-be-ignored",
            CALL_LOG=str(call_log),
            STATE_FILE=str(state_file),
            TF_IN_AUTOMATION="1",
        )
        init = subprocess.run([self.tofu, "init", "-input=false", "-no-color"], cwd=work, env=env, capture_output=True, text=True)
        self.assertEqual(init.returncode, 0, init.stderr)
        apply = subprocess.run(
            [self.tofu, "apply", "-auto-approve", "-input=false", "-no-color", f"-var-file={tfvars}"],
            cwd=work, env=env, capture_output=True, text=True,
        )
        self.assertEqual(apply.returncode, 0, apply.stderr)
        # Apply must NOT invoke the destroy-time provisioner.
        self.assertEqual(call_log.read_text(encoding="utf-8").strip(), "")
        destroy = subprocess.run(
            [self.tofu, "destroy", "-auto-approve", "-input=false", "-no-color", f"-var-file={tfvars}"],
            cwd=work, env=env, capture_output=True, text=True,
        )
        self.assertEqual(destroy.returncode, 0, f"stdout:\n{destroy.stdout}\nstderr:\n{destroy.stderr}")
        calls = [json.loads(line) for line in call_log.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertTrue(calls, "tofu destroy did not invoke destroy-time provisioner")
        self.assertTrue(all(c[2:4] == ["--context", "probeinst"] for c in calls), calls)
        # Ephemeral kubeconfig directory must be cleaned up by trap EXIT.
        final_state = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertTrue(final_state.get("kubeconfig_checked"))
        self.assertTrue(final_state.get("host_app_paused"))
        self.assertEqual(final_state.get("terminate_patch_count"), 1)
        self.assertFalse(pathlib.Path(final_state["last_kubeconfig"]).exists())

    def test_drain_heredoc_has_no_hcl_interpolation_sequences(self):
        script = extract_drain_command()
        self.assertNotIn("${", script, "HCL heredoc interpolation would diverge from raw POSIX sh")
        self.assertNotIn("%{", script, "HCL heredoc directive would diverge from raw POSIX sh")

    def test_real_kubectl_evaluates_exact_operation_and_diagnostic_expressions(self):
        """Run the exact jsonpath and go-template flags extracted from host.tf against the real pinned kubectl binary."""
        kubectl = toolchain_bin("kubectl")
        script = extract_drain_command()
        pod_tpl = re.search(r"k get pods -A -o '([^']+)'", script)
        pdb_jp = re.search(r"k get poddisruptionbudgets\.policy -A -o '([^']+)'", script)
        op_jp = re.search(r"application\.argoproj\.io host --ignore-not-found -o (jsonpath='\{\.operation\}')", script)
        phase_jp = re.search(r"application\.argoproj\.io host --ignore-not-found -o (jsonpath='\{\.status\.operationState\.phase\}')", script)
        msg_jp = re.search(r"application\.argoproj\.io host --ignore-not-found -o (jsonpath='\{\.status\.operationState\.message\}')", script)
        self.assertIsNotNone(pod_tpl, "missing do-not-disrupt pods diagnostic command in host.tf")
        self.assertIsNotNone(pdb_jp, "missing zero-disruption PDB diagnostic command in host.tf")
        self.assertIsNotNone(op_jp, "missing .operation jsonpath query in host.tf")
        self.assertIsNotNone(phase_jp, "missing .status.operationState.phase jsonpath query in host.tf")
        self.assertIsNotNone(msg_jp, "missing .status.operationState.message jsonpath query in host.tf")
        op_fmt = op_jp.group(1).replace("'", "")
        phase_fmt = phase_jp.group(1).replace("'", "")
        msg_fmt = msg_jp.group(1).replace("'", "")

        fixtures = {
            "pods": {
                "apiVersion": "v1",
                "kind": "PodList",
                "items": [
                    {"metadata": {"name": "no-annotations", "namespace": "default"}, "spec": {"nodeName": "node-1"}},
                    {"metadata": {"name": "other-annotation", "namespace": "default", "annotations": {"a": "b"}}, "spec": {"nodeName": "node-1"}},
                    {"metadata": {"name": "forgejo-0", "namespace": "zentrale", "annotations": {"karpenter.sh/do-not-disrupt": "true"}}, "spec": {"nodeName": "node-2"}},
                    {"metadata": {"name": "pending-pod", "namespace": "core", "annotations": {"karpenter.sh/do-not-disrupt": "true"}}, "spec": {}},
                ],
            },
            "pdbs": {
                "apiVersion": "policy/v1",
                "kind": "PodDisruptionBudgetList",
                "items": [
                    {"metadata": {"name": "ok-pdb", "namespace": "default"}, "status": {"disruptionsAllowed": 1, "currentHealthy": 2, "desiredHealthy": 1}},
                    {"metadata": {"name": "keycloak-pdb", "namespace": "zentrale"}, "status": {"disruptionsAllowed": 0, "currentHealthy": 1, "desiredHealthy": 1}},
                    {"metadata": {"name": "empty-status", "namespace": "kube-system"}, "status": {}},
                ],
            },
            "app": {
                "apiVersion": "argoproj.io/v1alpha1",
                "kind": "Application",
                "metadata": {"name": "host", "namespace": "argocd"},
                "operation": {"sync": {"revision": "abc"}},
                "status": {"operationState": {"phase": "Running", "message": "syncing"}},
            },
        }

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                p = self.path.split("?", 1)[0]
                routes = {
                    "/api": {"kind": "APIVersions", "versions": ["v1"]},
                    "/api/v1": {"kind": "APIResourceList", "groupVersion": "v1", "resources": [
                        {"name": "pods", "namespaced": True, "kind": "Pod", "verbs": ["get", "list"]},
                    ]},
                    "/apis": {"kind": "APIGroupList", "apiVersion": "v1", "groups": [
                        {"name": "policy", "versions": [{"groupVersion": "policy/v1", "version": "v1"}], "preferredVersion": {"groupVersion": "policy/v1", "version": "v1"}},
                        {"name": "argoproj.io", "versions": [{"groupVersion": "argoproj.io/v1alpha1", "version": "v1alpha1"}], "preferredVersion": {"groupVersion": "argoproj.io/v1alpha1", "version": "v1alpha1"}},
                    ]},
                    "/apis/policy/v1": {"kind": "APIResourceList", "apiVersion": "v1", "groupVersion": "policy/v1", "resources": [
                        {"name": "poddisruptionbudgets", "namespaced": True, "kind": "PodDisruptionBudget", "verbs": ["get", "list"]},
                    ]},
                    "/apis/argoproj.io/v1alpha1": {"kind": "APIResourceList", "apiVersion": "v1", "groupVersion": "argoproj.io/v1alpha1", "resources": [
                        {"name": "applications", "singularName": "application", "namespaced": True, "kind": "Application", "verbs": ["get", "list", "patch"]},
                    ]},
                    "/api/v1/pods": fixtures["pods"],
                    "/apis/policy/v1/poddisruptionbudgets": fixtures["pdbs"],
                    "/apis/argoproj.io/v1alpha1/namespaces/argocd/applications/host": fixtures["app"],
                }
                if p not in routes:
                    self.send_response(404)
                    self.end_headers()
                    return
                body = json.dumps(routes[p]).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

        srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        kc = self.tmp / "real-kubectl.yaml"
        kc.write_text(
            f"apiVersion: v1\nkind: Config\ncurrent-context: test\n"
            f"clusters:\n- name: test\n  cluster:\n    server: http://127.0.0.1:{srv.server_address[1]}\n"
            f"contexts:\n- name: test\n  context:\n    cluster: test\n    user: test\n"
            f"users:\n- name: test\n  user:\n    token: dummy\n",
            encoding="utf-8",
        )

        def krun(*args):
            return subprocess.run(
                [kubectl, "--kubeconfig", str(kc), "--context", "test", *args],
                capture_output=True, text=True,
            )

        # 1. Active .operation / phase / message -> non-empty; absent .operation and .status -> empty (exit 0).
        res = krun("-n", "argocd", "get", "application.argoproj.io", "host", "--ignore-not-found", "-o", op_fmt)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(res.stdout.strip(), res.stdout)
        res = krun("-n", "argocd", "get", "application.argoproj.io", "host", "--ignore-not-found", "-o", phase_fmt)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout, "Running")
        res = krun("-n", "argocd", "get", "application.argoproj.io", "host", "--ignore-not-found", "-o", msg_fmt)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout, "syncing")
        fixtures["app"].pop("operation")
        fixtures["app"].pop("status")
        for fmt in (op_fmt, phase_fmt, msg_fmt):
            res = krun("-n", "argocd", "get", "application.argoproj.io", "host", "--ignore-not-found", "-o", fmt)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout, "")

        # 2. Pods go-template prints only do-not-disrupt pods, handles nil annotations and missing nodeName.
        res = krun("get", "pods", "-A", "-o", pod_tpl.group(1))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(
            res.stdout.splitlines(),
            [
                "zentrale/forgejo-0 node=node-2 karpenter.sh/do-not-disrupt=true",
                "core/pending-pod node=<unscheduled> karpenter.sh/do-not-disrupt=true",
            ],
        )

        # 3. PDB jsonpath prints only disruptionsAllowed == 0, skips >0 and empty status.
        res = krun("get", "poddisruptionbudgets.policy", "-A", "-o", pdb_jp.group(1))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.splitlines(), ["zentrale/keycloak-pdb disruptionsAllowed=0 currentHealthy=1 desiredHealthy=1"])

        # 4. Empty lists exit 0 with empty output.
        fixtures["pods"]["items"] = []
        fixtures["pdbs"]["items"] = []
        self.assertEqual(krun("get", "pods", "-A", "-o", pod_tpl.group(1)).returncode, 0)
        self.assertEqual(krun("get", "poddisruptionbudgets.policy", "-A", "-o", pdb_jp.group(1)).returncode, 0)


class KarpenterDrainBehavior(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.script = extract_drain_command()
        cls.tmp = pathlib.Path(tempfile.mkdtemp()).resolve()
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)
        cls.bin_dir = cls.tmp / "bin"
        write_fake_bin(cls.bin_dir)

    def run_drain(self, state, env_overrides=None):
        work = pathlib.Path(tempfile.mkdtemp(dir=self.tmp))
        call_log = work / "calls.jsonl"
        call_log.write_text("", encoding="utf-8")
        state_file = work / "state.json"
        inp = {**DEFAULT_INPUT, **(env_overrides or {})}
        payload = {
            "expected_context": inp["INST"],
            "expected_kubeconfig": {
                "installation": inp["INST"],
                "region": inp["REGION"],
                "api_host": inp["API_HOST"],
                "api_name": inp["API_NAME"],
                "api_ca_b64": inp["API_CA_B64"],
            },
            **state,
        }
        state_file.write_text(json.dumps(payload), encoding="utf-8")
        env = dict(os.environ)
        env["PATH"] = f"{self.bin_dir}:{env.get('PATH', '')}"
        env["KUBECONFIG"] = "/nonexistent/must-be-ignored"
        env.update(inp)
        env["CALL_LOG"] = str(call_log)
        env["STATE_FILE"] = str(state_file)
        res = subprocess.run(["/bin/sh", "-c", self.script], env=env, capture_output=True, text=True)
        calls = [json.loads(line) for line in call_log.read_text(encoding="utf-8").splitlines() if line.strip()]
        final_state = json.loads(state_file.read_text(encoding="utf-8"))
        if final_state.get("last_kubeconfig"):
            self.assertFalse(pathlib.Path(final_state["last_kubeconfig"]).exists(), "ephemeral kubeconfig leaked")
        return res, calls, final_state

    def test_empty_connection_input_fails_before_invoking_kubectl(self):
        for key in DEFAULT_INPUT:
            with self.subTest(missing=key):
                res, calls, _ = self.run_drain({"crds": []}, env_overrides={key: ""})
                self.assertNotEqual(res.returncode, 0)
                self.assertEqual(calls, [])

    def test_normal_drain_order_pause_terminate_op_pushsecrets_nodepools_nodeclaims_ec2nodeclasses(self):
        res, calls, final_state = self.run_drain({
            "crds": [
                "applications.argoproj.io",
                "pushsecrets.external-secrets.io",
                "nodepools.karpenter.sh",
                "nodeclaims.karpenter.sh",
                "ec2nodeclasses.karpenter.k8s.aws",
            ],
            "host_app_exists": True,
            "host_app_op": True,
            "host_app_phase": "Running",
            "terminate_polls_remaining": 1,
            "pushsecrets": [],
            "nodepools": [],
            # Initial check sees 1 NodeClaim; poll 1 still sees it; poll 2 is empty.
            "nodeclaim_polls": [
                ["nodeclaim.karpenter.sh/shared-abc12"],
                ["nodeclaim.karpenter.sh/shared-abc12"],
                [],
            ],
            "ec2nodeclasses": [],
        })
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(final_state.get("kubeconfig_checked"))
        self.assertTrue(final_state.get("host_app_paused"))
        self.assertEqual(final_state.get("terminate_patch_count"), 1)

        patch_indices = [i for i, c in enumerate(calls) if c[4:8] == ["-n", "argocd", "patch", "application.argoproj.io"]]
        self.assertEqual(len(patch_indices), 2, calls)
        pause_idx, term_idx = patch_indices
        op_get_indices = [i for i, c in enumerate(calls) if c[4:8] == ["-n", "argocd", "get", "application.argoproj.io"] and "jsonpath={.operation}" in c]
        del_ps_idx = next(i for i, c in enumerate(calls) if c[4:6] == ["delete", "pushsecrets.external-secrets.io"])
        del_np_idx = next(i for i, c in enumerate(calls) if c[4:6] == ["delete", "nodepools.karpenter.sh"])
        get_nc_indices = [i for i, c in enumerate(calls) if c[4:6] == ["get", "nodeclaims.karpenter.sh"]]
        del_nc_idx = next(i for i, c in enumerate(calls) if c[4:6] == ["delete", "nodeclaims.karpenter.sh"])
        del_ec2nc_idx = next(i for i, c in enumerate(calls) if c[4:6] == ["delete", "ec2nodeclasses.karpenter.k8s.aws"])

        # Exact ordering: pause automated sync -> check .operation -> patch Terminating -> wait .operation clear ->
        # delete PushSecrets -> delete NodePools -> inspect/delete/poll NodeClaims -> delete EC2NodeClasses.
        self.assertEqual(len(op_get_indices), 3)
        self.assertLess(pause_idx, op_get_indices[0])
        self.assertLess(op_get_indices[0], term_idx)
        self.assertLess(term_idx, op_get_indices[-1])
        self.assertLess(op_get_indices[-1], del_ps_idx)
        self.assertLess(del_ps_idx, del_np_idx)
        self.assertLess(del_np_idx, get_nc_indices[0])
        self.assertLess(get_nc_indices[0], del_nc_idx)
        self.assertLess(del_nc_idx, get_nc_indices[1])
        self.assertEqual(len(get_nc_indices), 3)
        self.assertLess(get_nc_indices[-1], del_ec2nc_idx)

        # Verify exact patch payloads (never null .operation directly; terminate via status.operationState.phase).
        self.assertIn("--type=merge", calls[pause_idx])
        self.assertIn('{"spec":{"syncPolicy":{"automated":null}}}', calls[pause_idx])
        self.assertIn("--type=merge", calls[term_idx])
        self.assertIn('{"status":{"operationState":{"phase":"Terminating"}}}', calls[term_idx])
        # Verify flags on all delete calls.
        for flag in ("-A", "--all", "--ignore-not-found", "--wait=true", "--timeout=300s"):
            self.assertIn(flag, calls[del_ps_idx])
        for flag in ("--all", "--ignore-not-found", "--wait=true", "--timeout=600s"):
            self.assertIn(flag, calls[del_np_idx])
        for flag in ("--all", "--ignore-not-found", "--wait=false"):
            self.assertIn(flag, calls[del_nc_idx])
        for flag in ("--all", "--ignore-not-found", "--wait=true", "--timeout=300s"):
            self.assertIn(flag, calls[del_ec2nc_idx])

    def test_stale_running_phase_without_operation_does_not_deadlock(self):
        """A stranded status.operationState.phase=Running with .operation=null must not deadlock teardown."""
        res, calls, final_state = self.run_drain({
            "crds": ["applications.argoproj.io", "pushsecrets.external-secrets.io"],
            "host_app_exists": True,
            "host_app_op": False,
            "host_app_phase": "Running",
            "pushsecrets": [],
        })
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(final_state.get("host_app_paused"))
        self.assertEqual(final_state.get("terminate_patch_count", 0), 0)
        self.assertEqual(final_state.get("op_get_count"), 1)
        self.assertTrue([c for c in calls if c[4:6] == ["delete", "pushsecrets.external-secrets.io"]], calls)

    def test_retry_backoff_clobber_race_repatches_terminating_and_succeeds(self):
        """If an in-flight failed sync transitions back into Running retry backoff after the first Terminating patch
        (argoproj/argo-cd@v3.6.1 appcontroller.go:1746-1759), the loop re-asserts Terminating and succeeds."""
        res, _, final_state = self.run_drain({
            "crds": ["applications.argoproj.io", "pushsecrets.external-secrets.io"],
            "host_app_exists": True,
            "host_app_op": True,
            "host_app_phase": "Running",
            "clobber_terminate_once": True,
            "pushsecrets": [],
        })
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(final_state.get("terminate_patch_count"), 2)
        self.assertFalse(final_state.get("host_app_op"))

    def test_uninitialized_operation_state_waits_before_patching_terminating(self):
        """When .operation is set before the controller writes status.operationState, wait until phase=Running before
        patching Terminating so status.operationState is never created incomplete."""
        res, _, final_state = self.run_drain({
            "crds": ["applications.argoproj.io", "pushsecrets.external-secrets.io"],
            "host_app_exists": True,
            "host_app_op": True,
            "host_app_phase": "",
            "op_init_polls": 2,
            "pushsecrets": [],
        })
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(final_state.get("terminate_patch_count"), 1)
        self.assertFalse(final_state.get("host_app_op"))

    def test_preexisting_terminating_operation_waits_without_repatching(self):
        """If an operation is already in phase=Terminating on entry, wait for .operation to clear without re-patching."""
        res, _, final_state = self.run_drain({
            "crds": ["applications.argoproj.io", "pushsecrets.external-secrets.io"],
            "host_app_exists": True,
            "host_app_op": True,
            "host_app_phase": "Terminating",
            "terminate_polls_remaining": 1,
            "pushsecrets": [],
        })
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(final_state.get("host_app_paused"))
        self.assertEqual(final_state.get("terminate_patch_count", 0), 0)
        self.assertFalse(final_state.get("host_app_op"))

    def test_stuck_operation_waits_full_660s_and_fails_closed_with_diagnostics(self):
        res, calls, final_state = self.run_drain({
            "crds": ["applications.argoproj.io", "pushsecrets.external-secrets.io"],
            "host_app_exists": True,
            "host_app_op": True,
            "host_app_phase": "Running",
            "host_app_message": "controller unavailable",
            "stuck_op": True,
        })
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("Application/host operation", res.stderr)
        self.assertIn("phase=Terminating", res.stderr)
        self.assertIn("message=controller unavailable", res.stderr)
        # 1 Terminating patch on poll 0; 660 s / 2 s + 1 = 331 polls of .operation; never proceeds to delete.
        self.assertEqual(final_state.get("terminate_patch_count"), 1)
        self.assertEqual(final_state.get("op_get_count"), 331)
        self.assertFalse([c for c in calls if "delete" in c], calls)

    def test_stray_objects_recovered_once_and_persistent_fail_closed(self):
        cases = [
            ("pushsecrets.external-secrets.io", "recreate_pushsecret_after_deletes", "pushsecret.external-secrets.io/keycloak-db",
             ("-A", "--all", "--ignore-not-found", "--wait=true", "--timeout=300s")),
            ("nodepools.karpenter.sh", "recreate_nodepool_after_deletes", "nodepool.karpenter.sh/shared",
             ("--all", "--ignore-not-found", "--wait=true", "--timeout=600s")),
            ("ec2nodeclasses.karpenter.k8s.aws", "recreate_ec2nodeclass_after_deletes", "ec2nodeclass.karpenter.k8s.aws/default",
             ("--all", "--ignore-not-found", "--wait=true", "--timeout=300s")),
        ]
        for kind, toggle, obj_name, flags in cases:
            with self.subTest(kind=kind):
                res, calls, _ = self.run_drain({
                    "crds": ["applications.argoproj.io", kind],
                    "host_app_exists": True,
                    toggle: 1,
                })
                self.assertEqual(res.returncode, 0, res.stderr)
                del_calls = [c for c in calls if c[4:6] == ["delete", kind]]
                self.assertEqual(len(del_calls), 2)
                for call in del_calls:
                    for flag in flags:
                        self.assertIn(flag, call)

                res, _, _ = self.run_drain({
                    "crds": ["applications.argoproj.io", kind],
                    "host_app_exists": True,
                    toggle: 5,
                })
                self.assertNotEqual(res.returncode, 0)
                self.assertIn(obj_name, res.stderr)

    def test_retry_idempotency_when_host_app_gone_and_zero_objects(self):
        res, calls, _ = self.run_drain({
            "crds": [
                "applications.argoproj.io",
                "pushsecrets.external-secrets.io",
                "nodepools.karpenter.sh",
                "nodeclaims.karpenter.sh",
                "ec2nodeclasses.karpenter.k8s.aws",
            ],
            "host_app_exists": False,
            "pushsecrets": [],
            "nodepools": [],
            "nodeclaim_polls": [[]],
            "ec2nodeclasses": [],
        })
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse([c for c in calls if "patch" in c], calls)
        self.assertFalse([c for c in calls if c[4:6] == ["delete", "nodeclaims.karpenter.sh"]], calls)
        self.assertEqual(len([c for c in calls if c[4:6] == ["delete", "pushsecrets.external-secrets.io"]]), 1)
        self.assertEqual(len([c for c in calls if c[4:6] == ["delete", "nodepools.karpenter.sh"]]), 1)
        self.assertEqual(len([c for c in calls if c[4:6] == ["delete", "ec2nodeclasses.karpenter.k8s.aws"]]), 1)

    def test_missing_crds_on_aborted_first_apply_exits_cleanly(self):
        # Case A: Argo CD CRD present, ESO PushSecret and Karpenter CRDs absent.
        res, calls, _ = self.run_drain({
            "crds": ["applications.argoproj.io"],
            "host_app_exists": False,
        })
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse([c for c in calls if "delete" in c or "patch" in c], calls)

        # Case B: No CRDs installed at all.
        res, calls, _ = self.run_drain({"crds": []})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse([c for c in calls if "delete" in c or "patch" in c], calls)

        # Case C: Only PushSecret CRD installed (Karpenter CRDs absent).
        res, calls, _ = self.run_drain({
            "crds": ["applications.argoproj.io", "pushsecrets.external-secrets.io"],
            "host_app_exists": True,
            "pushsecrets": [],
        })
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(len([c for c in calls if c[4:6] == ["delete", "pushsecrets.external-secrets.io"]]), 1)
        self.assertFalse([c for c in calls if c[4:6] == ["delete", "nodepools.karpenter.sh"]], calls)
        self.assertFalse([c for c in calls if c[4:6] == ["delete", "ec2nodeclasses.karpenter.k8s.aws"]], calls)

    def test_stuck_nodeclaim_times_out_prints_diagnostics_and_fails_closed(self):
        res, calls, _ = self.run_drain({
            "crds": [
                "applications.argoproj.io",
                "pushsecrets.external-secrets.io",
                "nodepools.karpenter.sh",
                "nodeclaims.karpenter.sh",
                "ec2nodeclasses.karpenter.k8s.aws",
            ],
            "host_app_exists": True,
            "pushsecrets": [],
            "nodepools": [],
            "stuck_nodeclaims": ["nodeclaim.karpenter.sh/shared-stuck"],
            "diag_nodeclaims_wide": [
                "NAME           TYPE        ZONE            NODE          READY",
                "shared-stuck   m7g.large   eu-central-1a   ip-10-0-1-5   True",
            ],
            "diag_do_not_disrupt_pods": [
                "zentrale/forgejo-0 node=ip-10-0-1-5 karpenter.sh/do-not-disrupt=true",
            ],
            "diag_zero_pdbs": [
                "zentrale/keycloak-pdb disruptionsAllowed=0 currentHealthy=1 desiredHealthy=1",
            ],
            "ec2nodeclasses": [],
        })
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("nodeclaim.karpenter.sh/shared-stuck", res.stderr)
        self.assertIn("--- remaining NodeClaims ---", res.stderr)
        self.assertIn("shared-stuck   m7g.large", res.stderr)
        self.assertIn("--- pods with karpenter.sh/do-not-disrupt ---", res.stderr)
        self.assertIn("zentrale/forgejo-0 node=ip-10-0-1-5 karpenter.sh/do-not-disrupt=true", res.stderr)
        self.assertIn("--- PodDisruptionBudgets with disruptionsAllowed=0 ---", res.stderr)
        self.assertIn("zentrale/keycloak-pdb disruptionsAllowed=0", res.stderr)
        # 1 initial check + 120 polls (600 s / 5 s) = 121 -o name calls, plus 1 -o wide diagnostic call; never proceeds to EC2NodeClasses.
        name_nc_calls = [c for c in calls if c[4:6] == ["get", "nodeclaims.karpenter.sh"] and "name" in c]
        wide_nc_calls = [c for c in calls if c[4:6] == ["get", "nodeclaims.karpenter.sh"] and "wide" in c]
        self.assertEqual(len(name_nc_calls), 121)
        self.assertEqual(len(wide_nc_calls), 1)
        self.assertFalse([c for c in calls if c[4:6] == ["delete", "ec2nodeclasses.karpenter.k8s.aws"]], calls)

        # Even if one diagnostic query fails, subsequent diagnostic sections still run and the script exits non-zero.
        res, _, _ = self.run_drain({
            "crds": ["nodeclaims.karpenter.sh"],
            "stuck_nodeclaims": ["nodeclaim.karpenter.sh/shared-stuck"],
            "fail_on": {"diag_do_not_disrupt_pods": 0},
            "diag_zero_pdbs": ["zentrale/keycloak-pdb disruptionsAllowed=0 currentHealthy=1 desiredHealthy=1"],
        })
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("zentrale/keycloak-pdb disruptionsAllowed=0", res.stderr)

    def test_kubectl_transport_errors_fail_closed_at_every_stage(self):
        base = {
            "crds": [
                "applications.argoproj.io",
                "pushsecrets.external-secrets.io",
                "nodepools.karpenter.sh",
                "nodeclaims.karpenter.sh",
                "ec2nodeclasses.karpenter.k8s.aws",
            ],
            "host_app_exists": True,
            "host_app_op": True,
            "host_app_phase": "Running",
            "terminate_polls_remaining": 1,
            "pushsecrets": [],
            "nodepools": [],
            "nodeclaim_polls": [["nodeclaim.karpenter.sh/shared-1"], []],
            "ec2nodeclasses": [],
        }
        for stage in (
            "get_crd:applications.argoproj.io",
            "get_app_host",
            "patch_app_host_pause",
            "get_app_host_op",
            "get_app_host_phase",
            "patch_app_host_terminate",
            "get_crd:pushsecrets.external-secrets.io",
            "delete_pushsecrets",
            "get_pushsecrets",
            "get_crd:nodepools.karpenter.sh",
            "delete_nodepools",
            "get_nodepools",
            "get_crd:nodeclaims.karpenter.sh",
            "get_nodeclaims",
            "delete_nodeclaims",
            "get_crd:ec2nodeclasses.karpenter.k8s.aws",
            "delete_ec2nodeclasses",
            "get_ec2nodeclasses",
        ):
            with self.subTest(stage=stage):
                res, _, _ = self.run_drain({**base, "fail_on": {stage: 0}})
                self.assertNotEqual(res.returncode, 0, f"stage {stage} did not fail closed")
                self.assertIn(f"simulated kubectl error at {stage}", res.stderr)

        # Also verify mid-poll transport errors fail closed instead of terminating loops cleanly.
        for stage in ("get_app_host_op", "get_app_host_phase", "get_nodeclaims"):
            with self.subTest(mid_poll=stage):
                res, _, _ = self.run_drain({**base, "fail_on": {stage: 1}})
                self.assertNotEqual(res.returncode, 0)
                self.assertIn(f"simulated kubectl error at {stage}", res.stderr)


if __name__ == "__main__":
    unittest.main()
