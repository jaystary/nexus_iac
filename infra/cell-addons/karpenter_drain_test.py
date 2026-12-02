#!/usr/bin/env python3
"""Offline data-loss and input guard tests for infra/cell-addons teardown (local.wegwerf, terraform_data.karpenter_drain,
declarative lifecycle { destroy = false } forgetting, and conditional partial-teardown import blocks).

Live drain and rebuild-after-teardown behaviour against a cluster is proven by probe teardown and rebuild
(tools/ausrollen/ausserhalb-iac.md, Teardown of an installation steps 2, 3, 6; A6.6 step 7; B6.2 step 5). Offline tests cover only
guards:
- Input guard (local.wegwerf and defaults): host.tf's exact konto_eigen / konto_eigner / kontoweit / wegwerf locals
  evaluated by the real pinned OpenTofu binary across the committed example (nordwind), kontoObjekte: vorhanden,
  kontoObjekte: eigen (owner, non-owner, missing/null/empty/non-string/invalid kontoweiteInstallation),
  omitted/null/permanent lebensdauer, impossible calendar dates, wiederaufbauVon, and unknown/null/missing kontoObjekte
  (all fail closed; no try() fallback on kontoweiteInstallation).
- Data-loss guard (prevent_destroy on permanent installations and on a flip back): terraform_data.karpenter_drain has
  count = local.wegwerf ? 1 : 0, prevent_destroy = true, depends_on = [helm_release.host], and helm_release.installation
  depends on it; real pinned Terragrunt generates abbau_override.tf ONLY during destroy / plan -destroy / apply -destroy
  of a throw-away installation (refusing permanent destroy and writing no override on normal plan/apply); real pinned
  OpenTofu proves a flip back (wegwerf true -> false) without override is blocked by prevent_destroy.
- Destroy-provisioner contract guard: the when = destroy local-exec provisioner references ONLY self.input.* (verified
  statically and by real pinned OpenTofu validate), has no HCL template interpolations/directives in its heredoc, and
  passes POSIX /bin/sh -n.
- Declarative addon forget & conditional import guard: zero after_hook, zero tofu state rm, zero -exclude on Helm
  releases; -suppress-forget-errors passed ONLY on apply/destroy when local.abbau is true (never on plan, never on
  permanent installations); abbau_override.tf sets destroy = false ONLY on Cilium, ESO, and the external-secrets
  namespace and validates against the real infra/cell-addons root under pinned OpenTofu 1.12.12; real pinned OpenTofu
  1.12.12 proves destroy/forget semantics (normal teardown, permanent refusal, non-standalone, failed destroy early
  forget + repeated destroy + active import blocks ignored on destroy); conditional import blocks adopt all three
  forgotten objects back on apply using read-only Namespace/ServiceAccount lookups (never reading Secrets) and fail
  closed on non-standalone / missing / mismatched objects.
"""

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
MAIN_TF = HERE / "main.tf"
CILIUM_TF = HERE / "cilium.tf"
HOST_TF = HERE / "host.tf"
INSTALLATION_TF = HERE / "installation.tf"
TERRAGRUNT_HCL = HERE / "terragrunt.hcl"
ACCOUNT = "infra/konten/999988887777.yaml"
MANIFEST = "infra/installationen/nordwind.yaml"
FREMD = ("kontoweiteInstallation", "scad", "budgetDeckel", "costAllocationTags", "loeschschutzAufgehoben")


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

    def test_committed_example_defaults_to_permanent(self):
        sys.path.insert(0, str(ROOT / "infra/installationen"))
        import check
        manifest = check.parse_yaml((ROOT / MANIFEST).read_text(encoding="utf-8"))
        konto = check.parse_yaml((ROOT / ACCOUNT).read_text(encoding="utf-8"))
        res = self.eval_wegwerf(manifest["metadata"]["name"], manifest["spec"], konto)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "false")

    def test_vorhanden_account_throwaway_permanent_defaults_rebuild_and_impossible_date(self):
        konto_vorhanden = {"spec": {"kontoObjekte": "vorhanden"}}
        # kontoObjekte: vorhanden carries no kontoweiteInstallation; an end date makes the installation throw-away.
        res = self.eval_wegwerf("nordwind", {"lebensdauer": "2099-12-31"}, konto_vorhanden)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "true")

        # Permanent, omitted, or null lebensdauer stays false (safe default).
        for spec in ({"lebensdauer": "dauerhaft"}, {}, {"lebensdauer": None}):
            with self.subTest(spec=spec):
                res = self.eval_wegwerf("nordwind", spec, konto_vorhanden)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(res.stdout.strip(), "false")

        # Impossible calendar date fails closed -> false.
        for bad_date in ("2026-02-31", "2026-99-99", "2026-02-29"):
            with self.subTest(bad_date=bad_date):
                res = self.eval_wegwerf("nordwind", {"lebensdauer": bad_date}, konto_vorhanden)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(res.stdout.strip(), "false")

        # Rebuild probe (wiederaufbauVon) is never standalone -> false.
        res = self.eval_wegwerf("nordwind", {"lebensdauer": "2099-12-31", "wiederaufbauVon": "suedwind"}, konto_vorhanden)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "false")

    def test_eigen_account_owner_non_owner_and_malformed_owner_fail_closed(self):
        konto_eigen = {"spec": {"kontoObjekte": "eigen", "kontoweiteInstallation": "nordwind"}}
        # Non-owner throw-away installation in an eigen account -> true.
        res = self.eval_wegwerf("suedwind", {"lebensdauer": "2099-12-31"}, konto_eigen)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "true")

        # Account owner (kontoweiteInstallation) -> false even if lebensdauer carries a date.
        res = self.eval_wegwerf("nordwind", {"lebensdauer": "2099-12-31"}, konto_eigen)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "false")

        # Eigen account with missing kontoweiteInstallation -> OpenTofu refuses (fail closed).
        res = self.eval_wegwerf("nordwind", {"lebensdauer": "2099-12-31"}, {"spec": {"kontoObjekte": "eigen"}})
        self.assertNotEqual(res.returncode, 0, "eigen account without kontoweiteInstallation must not evaluate cleanly")

        # Eigen account with null, empty, numeric, boolean, or malformed kontoweiteInstallation -> false (never true!).
        for bad_owner in (None, "", 123, True, "INVALID_NAME"):
            with self.subTest(bad_owner=bad_owner):
                res = self.eval_wegwerf(
                    "nordwind",
                    {"lebensdauer": "2099-12-31"},
                    {"spec": {"kontoObjekte": "eigen", "kontoweiteInstallation": bad_owner}},
                )
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(res.stdout.strip(), "false")

    def test_unknown_null_or_missing_konto_objekte_fails_closed(self):
        for bad in ("typo", "", None):
            with self.subTest(kontoObjekte=bad):
                res = self.eval_wegwerf("nordwind", {"lebensdauer": "2099-12-31"}, {"spec": {"kontoObjekte": bad}})
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(res.stdout.strip(), "false")

        # Missing kontoObjekte -> OpenTofu refuses (fail closed).
        res = self.eval_wegwerf("nordwind", {"lebensdauer": "2099-12-31"}, {"spec": {}})
        self.assertNotEqual(res.returncode, 0, "account without kontoObjekte must not evaluate cleanly")


class KarpenterDrainGuards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tg = toolchain_bin("terragrunt")
        cls.tofu = toolchain_bin("tofu")
        cls.tmp = pathlib.Path(tempfile.mkdtemp()).resolve()
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)
        cls.stub = cls.tmp / "tofu-stub"
        cls.stub.write_text(
            '#!/bin/sh\nif [ "$1" = "-version" ]; then echo "OpenTofu v1.12.12"; exit 0; fi\n'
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
        self.assertRegex(body, r"region\s*=\s*local\.spec\.region")
        self.assertRegex(body, r"api_host\s*=\s*local\.api_host")
        self.assertRegex(body, r"api_name\s*=\s*local\.api_name")
        self.assertRegex(body, r"api_ca_b64\s*=\s*data\.aws_eks_cluster\.cell\.certificate_authority\[0\]\.data")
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

    def test_destroy_provisioner_uses_only_self_input_and_passes_sh_syntax(self):
        raw = HOST_TF.read_text(encoding="utf-8")
        body = extract_block(raw, r'resource\s+"terraform_data"\s+"karpenter_drain"\s*\{')
        self.assertIsNotNone(body)
        prov = extract_block(body, r'provisioner\s+"local-exec"\s*\{')
        self.assertIsNotNone(prov, "local-exec provisioner missing in terraform_data.karpenter_drain")

        # Strip the <<-EOT body so only the provisioner's HCL attributes are inspected for forbidden references.
        prov_hcl = re.sub(
            r"command\s*=\s*<<-([A-Za-z_][A-Za-z0-9_]*)\n.*?\n[ \t]*\1\b",
            'command = ""',
            prov,
            flags=re.S,
        )
        prov_hcl = strip_comments(prov_hcl)
        self.assertRegex(prov_hcl, r"\bwhen\s*=\s*destroy\b")
        self.assertRegex(prov_hcl, r'interpreter\s*=\s*\[\s*"/bin/sh"\s*,\s*"-c"\s*\]')
        for forbidden in (r"\bvar\.", r"\blocal\.", r"\bdata\.", r"\bmodule\."):
            self.assertNotRegex(prov_hcl, forbidden, f"destroy provisioner must reference only self.input, found {forbidden}")
        env_body = extract_block(prov_hcl, r"environment\s*=\s*\{")
        self.assertIsNotNone(env_body, "environment block missing in destroy provisioner")
        env_lines = [line.strip() for line in env_body.splitlines() if line.strip()]
        self.assertTrue(env_lines)
        for line in env_lines:
            self.assertRegex(line, r"^[A-Z0-9_]+\s*=\s*self\.input\.[a-z0-9_]+$", f"non-self.input binding: {line}")

        script = extract_drain_command()
        self.assertNotIn("${", script, "HCL heredoc interpolation would diverge from raw POSIX sh or reference non-self values")
        self.assertNotIn("%{", script, "HCL heredoc directive would diverge from raw POSIX sh or reference non-self values")
        syntax = subprocess.run(["/bin/sh", "-n"], input=script, text=True, capture_output=True)
        self.assertEqual(syntax.returncode, 0, syntax.stderr)

    def test_drain_script_orders_child_apps_kernel_gateways_spiffe_and_pdbs_before_nodepools(self):
        """Guard the drain sequence order, protected control-plane namespaces, and real kubectl go-template in host.tf."""
        script = extract_drain_command()
        markers = [
            'patch_app host \'{"spec":{"syncPolicy":{"automated":null}}}\'',
            'wait_app_op host',
            'k -n argocd get applications.argoproj.io -o',
            'patch_app "$child_app" \'{"spec":{"syncPolicy":{"automated":null}}}\'',
            'wait_app_op "$child_app"',
            'k delete pushsecrets.external-secrets.io -A --all',
            'k -n argocd delete application.argoproj.io kernel --ignore-not-found --wait=true --timeout=300s',
            'adapter-*|scheduler-*|normen) k -n argocd delete application.argoproj.io "$child_app" --ignore-not-found --wait=true --timeout=300s ;;',
            'adapter-*|scheduler-*) k -n "$ns" delete deployments.apps --all --ignore-not-found --wait=true --timeout=300s ;;',
            'rule-store) k -n "$ns" delete deployment.apps normen-api normen-intake --ignore-not-found --wait=true --timeout=300s ;;',
            'kosten) k -n "$ns" delete deployment.apps kosten-api --ignore-not-found --wait=true --timeout=300s ;;',
            'k delete gateways.gateway.networking.k8s.io -A --all --ignore-not-found --wait=true --timeout=300s',
            'spiffe_pods=$(k get pods -A -o',
            'clear_workload_pdbs all',
            'k delete nodepools.karpenter.sh --all',
            'clear_workload_pdbs blocking',
            'k delete ec2nodeclasses.karpenter.k8s.aws --all',
        ]
        positions = []
        for marker in markers:
            pos = script.find(marker)
            self.assertNotEqual(pos, -1, f"missing required drain step: {marker}")
            positions.append((pos, marker))
        for (p1, m1), (p2, m2) in zip(positions, positions[1:]):
            self.assertLess(p1, p2, f"drain step out of order: {m1!r} must precede {m2!r}")
        # Control-plane namespaces stay protected; never read Secrets in the drain hook.
        self.assertIn("kube-system|external-secrets|argocd|karpenter) continue ;;", script)
        self.assertNotRegex(script, r"\bget\s+secrets?\b")

        # Validate the exact SPIFFE CSI pod go-template from host.tf with the real pinned kubectl binary (offline --local).
        # kubectl annotate --local visits each Pod in a PodList individually, so bind $p to . while keeping host.tf's exact body.
        m = re.search(r"spiffe_pods=\$\(k get pods -A -o '(go-template=[^']+)'\)", script)
        self.assertIsNotNone(m, "could not extract spiffe_pods go-template from host.tf")
        raw_tmpl = m.group(1)
        prefix = "go-template={{range $p := .items}}"
        self.assertTrue(raw_tmpl.startswith(prefix) and raw_tmpl.endswith("{{end}}"), raw_tmpl)
        per_pod_tmpl = "go-template={{with $p := .}}" + raw_tmpl[len(prefix):]
        pod_list = json.dumps({
            "apiVersion": "v1",
            "kind": "PodList",
            "items": [
                {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "no-status", "namespace": "core"}, "spec": {"volumes": [{"name": "s", "csi": {"driver": "csi.spiffe.io"}}]}},
                {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "other-csi", "namespace": "default"}, "spec": {"volumes": [{"name": "e", "emptyDir": {}}, {"name": "b", "csi": {"driver": "ebs.csi.aws.com"}}, {"name": "n", "csi": {}}]}},
                {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "completed-job", "namespace": "core"}, "spec": {"volumes": [{"name": "s", "csi": {"driver": "csi.spiffe.io"}}]}, "status": {"phase": "Succeeded"}},
                {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "terminating-exited", "namespace": "core", "deletionTimestamp": "2026-11-25T10:00:00Z"}, "spec": {"volumes": [{"name": "s", "csi": {"driver": "csi.spiffe.io"}}]}, "status": {"phase": "Succeeded"}},
                {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "model-gateway-0", "namespace": "core-gateway"}, "spec": {"volumes": [{"name": "s", "csi": {"driver": "csi.spiffe.io"}}]}, "status": {"phase": "Running"}},
            ],
        })
        kubectl = toolchain_bin("kubectl")
        res = subprocess.run(
            [kubectl, "annotate", "--local", "--dry-run=client", "-f", "-", "x=1", "-o", per_pod_tmpl],
            input=pod_list, text=True, capture_output=True, env={"KUBECONFIG": "/dev/null", "PATH": os.environ.get("PATH", "")},
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.splitlines(), ["core/no-status", "core/terminating-exited", "core-gateway/model-gateway-0"])

    def test_asleep_throwaway_refuses_every_destroy_form(self):
        """An installation with an end that sleeps is woken before its teardown (docs/SPEC.md 7.1): infra/root.hcl keeps
        prevent_destroy, so tofu never runs and no override is written."""
        asleep = self.tmp / "asleep-repo"
        shutil.copytree(self.tree, asleep)
        manifest = (asleep / MANIFEST).read_text(encoding="utf-8")
        self.assertIn('  lebensdauer: "2099-12-31"\n', manifest)
        (asleep / MANIFEST).write_text(manifest.replace('  lebensdauer: "2099-12-31"\n', '  lebensdauer: "2099-12-31"\n  betrieb: schlaf\n', 1),
                                       encoding="utf-8")
        for cmd in (["plan", "-destroy", "-lock=false"], ["apply", "-destroy"], ["destroy"]):
            res = self.run_tg(asleep, *cmd)
            self.assertNotEqual(res.returncode, 0, f"asleep throw-away nordwind allowed {cmd}")
            self.assertIn("prevent_destroy", res.stderr)
            self.assertNotIn("__ARGS__", res.stdout, f"{cmd} reached tofu")
        res = self.run_tg(asleep, "plan", "-lock=false")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("__NO_OVERRIDE__", res.stdout)

    def test_terragrunt_lifts_prevent_destroy_and_forgets_addons_only_on_throwaway_destroy(self):
        hcl = strip_comments(TERRAGRUNT_HCL.read_text(encoding="utf-8"))
        self.assertRegex(
            hcl,
            r'resource\s+"terraform_data"\s+"karpenter_drain"\s*\{\s*lifecycle\s*\{\s*prevent_destroy\s*=\s*false\s*\}\s*\}',
        )
        # Real Terragrunt: every destroy form on throw-away copy writes abbau_override.tf; NEVER passes -exclude=;
        # passes -suppress-forget-errors ONLY on apply -destroy and destroy (NEVER on plan -destroy).
        for cmd, want_suppress in (
            (["plan", "-destroy", "-lock=false"], False),
            (["apply", "-destroy"], True),
            (["destroy"], True),
        ):
            res = self.run_tg(self.tree, *cmd)
            self.assertEqual(res.returncode, 0, f"{cmd}: {res.stderr}")
            self.assertRegex(
                res.stdout,
                r'resource\s+"terraform_data"\s+"karpenter_drain"\s*\{\s*lifecycle\s*\{\s*prevent_destroy\s*=\s*false\s*\}\s*\}',
                f"{cmd} did not lift prevent_destroy on terraform_data.karpenter_drain",
            )
            args_line = next(l for l in res.stdout.splitlines() if l.startswith("__ARGS__:"))
            self.assertNotIn("-exclude=", args_line, cmd)
            if want_suppress:
                self.assertIn("-suppress-forget-errors", args_line, cmd)
            else:
                self.assertNotIn("-suppress-forget-errors", args_line, cmd)
        # Real Terragrunt: normal plan and apply do NOT generate abbau_override.tf and pass no -suppress-forget-errors or -exclude.
        for cmd in (["plan", "-lock=false"], ["apply", "-lock=false"]):
            res = self.run_tg(self.tree, *cmd)
            self.assertEqual(res.returncode, 0, f"{cmd}: {res.stderr}")
            self.assertIn("__NO_OVERRIDE__", res.stdout, cmd)
            args_line = next(l for l in res.stdout.splitlines() if l.startswith("__ARGS__:"))
            self.assertNotIn("-suppress-forget-errors", args_line, cmd)
            self.assertNotIn("-exclude=", args_line, cmd)
        # Real Terragrunt: permanent installation refuses every destroy form (using isolated copy, never writing into ROOT).
        for cmd in (["plan", "-destroy", "-lock=false"], ["apply", "-destroy"], ["destroy"]):
            res = self.run_tg(self.perm_tree, *cmd)
            self.assertNotEqual(res.returncode, 0, f"permanent nordwind allowed {cmd}")
            self.assertIn("prevent_destroy", res.stderr)

    def test_prevent_destroy_blocks_flip_back_and_tofu_validates_destroy_provisioner(self):
        """Run real pinned OpenTofu (no kubectl) on host.tf's exact terraform_data.karpenter_drain block to prove:
        - tofu validate accepts the destroy-time provisioner (enforcing self.input-only references);
        - wegwerf=false creates zero drain resources;
        - flipping wegwerf back true -> false without abbau_override.tf is refused by prevent_destroy;
        - plan -destroy is refused without abbau_override.tf and succeeds only with terragrunt.hcl's override."""
        raw = HOST_TF.read_text(encoding="utf-8")
        body = extract_block(raw, r'resource\s+"terraform_data"\s+"karpenter_drain"\s*\{')
        self.assertIsNotNone(body)
        # Keep count, input, provisioner "local-exec" (verbatim!), and lifecycle { prevent_destroy = true } intact.
        isolated_body = re.sub(r"(?m)^\s*depends_on\s*=.*$", "", body)
        isolated_body = isolated_body.replace("data.aws_eks_cluster.cell.certificate_authority[0].data", "var.api_ca_b64")
        work = pathlib.Path(tempfile.mkdtemp(dir=self.tmp))
        (work / "main.tf").write_text(
            'variable "wegwerf" { type = bool }\n'
            'variable "installation" { type = string }\n'
            'variable "region" { type = string }\n'
            'variable "api_host" { type = string }\n'
            'variable "api_name" { type = string }\n'
            'variable "api_ca_b64" { type = string }\n'
            'locals {\n'
            '  wegwerf  = var.wegwerf\n'
            '  spec     = { region = var.region }\n'
            '  api_host = var.api_host\n'
            '  api_name = var.api_name\n'
            '}\n'
            'resource "terraform_data" "karpenter_drain" {\n'
            + isolated_body
            + "\n}\n",
            encoding="utf-8",
        )
        base_vars = {
            "installation": "nordwind",
            "region": "eu-central-1",
            "api_host": "https://127.0.0.1:16443",
            "api_name": "example.gr7.eu-central-1.eks.amazonaws.com",
            "api_ca_b64": "LS0tLS1CRUdJTiBDRVJUSUZJQ0FURS0tLS0tCg==",
        }
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TF_", "TG_", "TERRAGRUNT_"))}
        env["TF_IN_AUTOMATION"] = "1"

        def run_tofu(*args):
            return subprocess.run([self.tofu, *args], cwd=work, env=env, capture_output=True, text=True)

        init = run_tofu("init", "-input=false", "-no-color")
        self.assertEqual(init.returncode, 0, init.stderr)
        val = run_tofu("validate", "-no-color")
        self.assertEqual(val.returncode, 0, val.stdout + val.stderr)

        # 1. Permanent (wegwerf = false): creates zero drain resources in state.
        perm_vars = work / "perm.tfvars.json"
        perm_vars.write_text(json.dumps({**base_vars, "wegwerf": False}), encoding="utf-8")
        res = run_tofu("apply", "-auto-approve", "-input=false", "-no-color", f"-var-file={perm_vars}")
        self.assertEqual(res.returncode, 0, res.stderr)
        listed = run_tofu("state", "list")
        self.assertEqual(listed.stdout.strip(), "")

        # 2. Throw-away (wegwerf = true): apply creates terraform_data.karpenter_drain[0] without invoking kubectl.
        throw_vars = work / "throw.tfvars.json"
        throw_vars.write_text(json.dumps({**base_vars, "wegwerf": True}), encoding="utf-8")
        res = run_tofu("apply", "-auto-approve", "-input=false", "-no-color", f"-var-file={throw_vars}")
        self.assertEqual(res.returncode, 0, res.stderr)
        listed = run_tofu("state", "list")
        self.assertEqual(listed.stdout.strip(), "terraform_data.karpenter_drain[0]")

        # 3. Flip back (wegwerf true -> false) without override MUST fail on prevent_destroy.
        flip_plan = run_tofu("plan", "-input=false", "-no-color", f"-var-file={perm_vars}")
        self.assertNotEqual(flip_plan.returncode, 0, "flip back wegwerf true -> false must be blocked by prevent_destroy")
        self.assertIn("prevent_destroy", flip_plan.stdout + flip_plan.stderr)

        # 4. Destroy plan without override MUST fail on prevent_destroy.
        no_override_destroy = run_tofu("plan", "-destroy", "-input=false", "-no-color", f"-var-file={throw_vars}")
        self.assertNotEqual(no_override_destroy.returncode, 0)
        self.assertIn("prevent_destroy", no_override_destroy.stdout + no_override_destroy.stderr)

        # 5. With terragrunt.hcl's abbau_override.tf lift, plan -destroy succeeds cleanly (still never invokes kubectl).
        (work / "abbau_override.tf").write_text(
            'resource "terraform_data" "karpenter_drain" {\n'
            "  lifecycle {\n"
            "    prevent_destroy = false\n"
            "  }\n"
            "}\n",
            encoding="utf-8",
        )
        with_override_destroy = run_tofu("plan", "-destroy", "-input=false", "-no-color", f"-var-file={throw_vars}")
        self.assertEqual(with_override_destroy.returncode, 0, with_override_destroy.stdout + with_override_destroy.stderr)
        self.assertIn("terraform_data.karpenter_drain[0]", with_override_destroy.stdout)


EXPECTED_FORGOTTEN_RESOURCES = {
    ("helm_release", "cilium"),
    ("helm_release", "external_secrets"),
    ("kubernetes_namespace_v1", "external_secrets"),
}

EXPECTED_DESTROYED_RESOURCES = {
    ("kubernetes_namespace_v1", "argocd"),
    ("helm_release", "argocd"),
    ("helm_release", "host"),
    ("terraform_data", "karpenter_drain"),
    ("helm_release", "installation"),
}


def parse_override_lifecycles(override_text):
    """Parse resource blocks in abbau_override.tf into {(rtype, name): {key: value}} for lifecycle attributes."""
    code = strip_comments(override_text)
    out = {}
    for m in re.finditer(r'resource\s+"([^"]+)"\s+"([^"]+)"\s*\{', code):
        key = (m.group(1), m.group(2))
        body = extract_block(code[m.start():], r'resource\s+"[^"]+"\s+"[^"]+"\s*\{')
        lc = extract_block(body, r"lifecycle\s*\{")
        if lc is None:
            raise AssertionError(f"missing lifecycle block in override for {key}")
        attrs = {}
        for line in lc.splitlines():
            line = line.strip()
            if not line:
                continue
            k, v = [p.strip() for p in line.split("=", 1)]
            attrs[k] = v
        out[key] = attrs
    return out


class DeclarativeAddonForgetAndImportGuards(unittest.TestCase):
    """Guard tests for declarative OpenTofu 1.12 lifecycle { destroy = false } forgetting, -suppress-forget-errors,
    infra/root.hcl endet fail-closed behavior, and conditional import blocks in infra/cell-addons."""

    @classmethod
    def setUpClass(cls):
        cls.tg = toolchain_bin("terragrunt")
        cls.tofu = toolchain_bin("tofu")
        cls.tmp = pathlib.Path(tempfile.mkdtemp()).resolve()
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)

        cls.perm_tree = cls.tmp / "perm-repo"
        copy_repo(cls.perm_tree)

        cls.throw_tree = cls.tmp / "throw-repo"
        copy_repo(cls.throw_tree)
        sys.path.insert(0, str(ROOT / "infra/installationen"))
        import check
        konto = check.parse_yaml((ROOT / ACCOUNT).read_text(encoding="utf-8"))
        for key in FREMD:
            konto["spec"].pop(key, None)
        konto["spec"]["kontoObjekte"] = "vorhanden"
        (cls.throw_tree / ACCOUNT).write_text(json.dumps(konto), encoding="utf-8")
        manifest = (ROOT / MANIFEST).read_text(encoding="utf-8").replace(
            "  lebensdauer: dauerhaft\n", '  lebensdauer: "2099-12-31"\n', 1
        )
        (cls.throw_tree / MANIFEST).write_text(manifest, encoding="utf-8")

        cls.stub = cls.tmp / "tofu-declarative-stub"
        cls.stub.write_text(
            '#!/bin/sh\n'
            'if [ "$1" = "-version" ]; then echo "OpenTofu v1.12.12"; exit 0; fi\n'
            'printf "CALL:%s|WS=%s|DIR=%s\\n" "$*" "${TF_WORKSPACE:-}" "${TF_DATA_DIR:-}" >>"$STUB_LOG"\n'
            'if [ -f abbau_override.tf ]; then cp abbau_override.tf "$STUB_OVERRIDE_OUT"; fi\n'
            'exit 0\n',
            encoding="utf-8",
        )
        cls.stub.chmod(0o755)

    def render_cell_addons(self, repo):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TG_", "TERRAGRUNT_", "TF_"))}
        env["INSTALLATION"] = "nordwind"
        env["KUBECONFIG"] = "/dev/null"
        res = subprocess.run(
            [
                self.tg, "render",
                "--working-dir", str(repo / "infra/cell-addons"),
                "--json", "--non-interactive", "--no-tips",
            ],
            cwd=repo,
            env=env,
            capture_output=True, text=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        return json.loads(res.stdout)

    def run_tg(self, repo, *tf_args):
        dl = pathlib.Path(tempfile.mkdtemp(dir=self.tmp))
        log = dl / "calls.log"
        log.write_text("", encoding="utf-8")
        override_out = dl / "override.tf"
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TG_", "TERRAGRUNT_", "TF_"))}
        env.update(
            INSTALLATION="nordwind",
            KUBECONFIG="/dev/null",
            STUB_LOG=str(log),
            STUB_OVERRIDE_OUT=str(override_out),
        )
        res = subprocess.run(
            [
                self.tg, "run",
                "--working-dir", str(repo / "infra/cell-addons"),
                "--no-auto-init", "--non-interactive", "--no-tips",
                "--tf-forward-stdout", "--log-level", "error",
                "--tf-path", str(self.stub),
                "--download-dir", str(dl / "cache"),
                "--", *tf_args,
            ],
            cwd=repo,
            env=env,
            capture_output=True, text=True,
        )
        calls = [line for line in log.read_text(encoding="utf-8").splitlines() if line]
        override = override_out.read_text(encoding="utf-8") if override_out.is_file() else None
        return res, calls, override

    def test_terragrunt_render_declarative_forget_and_zero_state_rm_hook(self):
        hcl_raw = strip_comments(TERRAGRUNT_HCL.read_text(encoding="utf-8"))
        self.assertNotIn("after_hook", hcl_raw)
        self.assertNotIn("state rm", hcl_raw)
        self.assertNotIn("eso_bleibt", hcl_raw)
        self.assertNotIn("-exclude=helm_release.", hcl_raw)

        for label, repo, want_prevent in (
            ("permanent", self.perm_tree, True),
            ("throwaway", self.throw_tree, False),
        ):
            with self.subTest(kind=label):
                rendered = self.render_cell_addons(repo)
                self.assertIs(rendered.get("prevent_destroy"), want_prevent)
                tf = rendered.get("terraform", {})
                # Zero after_hook (no shell touching state) and zero helm_release -exclude.
                self.assertFalse(tf.get("after_hook"), f"unexpected after_hook in {label}: {tf.get('after_hook')}")
                extra = tf.get("extra_arguments", {})
                self.assertNotIn("eso_bleibt", extra)
                for ea_name, ea in extra.items():
                    for arg in ea.get("arguments") or []:
                        self.assertFalse(arg.startswith("-exclude="), f"unexpected -exclude in {ea_name}: {arg}")
                self.assertIn("abbau_forget", extra)
                self.assertEqual(extra["abbau_forget"]["commands"], ["apply", "destroy"])
                self.assertNotIn("plan", extra["abbau_forget"]["commands"])
                # Non-destroy render NEVER passes -suppress-forget-errors and keeps abbau_override.tf disabled.
                self.assertEqual(extra["abbau_forget"].get("arguments") or [], [])
                abbau_gen = rendered["generate"]["abbau"]
                self.assertIs(abbau_gen["disable"], True)

    def test_terragrunt_gating_override_contents_root_hcl_fail_closed_and_real_validate(self):
        # Permanent installation refuses every destroy form and never invokes tofu.
        for cmd in (["plan", "-destroy", "-lock=false"], ["apply", "-destroy"], ["destroy"]):
            res, calls, override = self.run_tg(self.perm_tree, *cmd)
            self.assertNotEqual(res.returncode, 0, f"permanent nordwind allowed {cmd}")
            self.assertIn("prevent_destroy", res.stderr)
            self.assertEqual(calls, [], f"permanent {cmd} invoked tofu: {calls}")
            self.assertIsNone(override)

        # Malformed account/manifest inputs fail closed in infra/root.hcl (prevent_destroy = true, tofu never called).
        sys.path.insert(0, str(ROOT / "infra/installationen"))
        import check
        base_konto = check.parse_yaml((ROOT / ACCOUNT).read_text(encoding="utf-8"))
        for label, konto_patch, date_val in (
            ("null_owner", {"kontoObjekte": "eigen", "kontoweiteInstallation": None}, "2099-12-31"),
            ("bool_owner", {"kontoObjekte": "eigen", "kontoweiteInstallation": True}, "2099-12-31"),
            ("account_owner_with_date", {"kontoObjekte": "eigen", "kontoweiteInstallation": "nordwind"}, "2099-12-31"),
            ("unknown_konto_objekte", {"kontoObjekte": "typo"}, "2099-12-31"),
            ("impossible_date", {"kontoObjekte": "vorhanden"}, "2026-02-31"),
        ):
            with self.subTest(malformed=label):
                bad_tree = self.tmp / f"bad-{label}"
                shutil.copytree(self.throw_tree, bad_tree)
                k = json.loads(json.dumps(base_konto))
                for key in FREMD:
                    k["spec"].pop(key, None)
                k["spec"].update(konto_patch)
                (bad_tree / ACCOUNT).write_text(json.dumps(k), encoding="utf-8")
                m = (ROOT / MANIFEST).read_text(encoding="utf-8").replace(
                    "  lebensdauer: dauerhaft\n", f'  lebensdauer: "{date_val}"\n', 1
                )
                (bad_tree / MANIFEST).write_text(m, encoding="utf-8")
                res, calls, override = self.run_tg(bad_tree, "destroy")
                self.assertNotEqual(res.returncode, 0, f"malformed {label} allowed destroy")
                self.assertIn("prevent_destroy", res.stderr)
                self.assertEqual(calls, [], f"malformed {label} invoked tofu: {calls}")
                self.assertIsNone(override)

        # Throw-away normal plan and apply: no override, no -suppress-forget-errors, no -exclude.
        for cmd in (["plan", "-lock=false"], ["apply", "-lock=false"]):
            res, calls, override = self.run_tg(self.throw_tree, *cmd)
            self.assertEqual(res.returncode, 0, f"{cmd}: {res.stderr}")
            self.assertEqual(len(calls), 1, calls)
            self.assertNotIn("-suppress-forget-errors", calls[0])
            self.assertNotIn("-exclude=", calls[0])
            self.assertIsNone(override)

        # Throw-away plan -destroy: writes abbau_override.tf, NEVER passes -suppress-forget-errors (plan rejects it).
        res, calls, override_plan = self.run_tg(self.throw_tree, "plan", "-destroy", "-lock=false")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(len(calls), 1, calls)
        self.assertNotIn("-suppress-forget-errors", calls[0])
        self.assertNotIn("-exclude=", calls[0])
        self.assertIsNotNone(override_plan)

        # Throw-away apply -destroy and destroy: writes abbau_override.tf AND passes -suppress-forget-errors, zero -exclude.
        for cmd in (["apply", "-destroy"], ["destroy"]):
            res, calls, override = self.run_tg(self.throw_tree, *cmd)
            self.assertEqual(res.returncode, 0, f"{cmd}: {res.stderr}")
            self.assertEqual(len(calls), 1, calls)
            self.assertIn("-suppress-forget-errors", calls[0], cmd)
            self.assertNotIn("-exclude=", calls[0], cmd)
            self.assertEqual(override, override_plan)

        # Inspect every block in generated abbau_override.tf: destroy = false ONLY on the 3 forgotten add-ons.
        lifecycles = parse_override_lifecycles(override_plan)
        self.assertEqual(set(lifecycles.keys()), EXPECTED_FORGOTTEN_RESOURCES | EXPECTED_DESTROYED_RESOURCES)
        for key in EXPECTED_FORGOTTEN_RESOURCES:
            self.assertEqual(lifecycles[key], {"prevent_destroy": "false", "destroy": "false"}, key)
        for key in EXPECTED_DESTROYED_RESOURCES:
            self.assertEqual(lifecycles[key], {"prevent_destroy": "false"}, key)
        for rtype, _ in lifecycles:
            self.assertFalse(rtype.startswith("aws_"), f"AWS resource must never appear in abbau_override.tf: {rtype}")

        # Validate the REAL infra/cell-addons root with the exact generated abbau_override.tf under pinned OpenTofu 1.12.12.
        val_repo = self.tmp / "validate-override-repo"
        shutil.copytree(self.throw_tree, val_repo)
        (val_repo / "infra/cell-addons/abbau_override.tf").write_text(override_plan, encoding="utf-8")
        toolchain = pathlib.Path(self.tofu).resolve().parents[1]
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TF_", "TG_", "TERRAGRUNT_"))}
        env.update(
            TF_DATA_DIR=str(self.tmp / "val-override-data"),
            TF_WORKSPACE="nordwind",
            TF_IN_AUTOMATION="1",
            TF_PLUGIN_CACHE_DIR=str(toolchain.parent / "plugins"),
            KUBECONFIG="/dev/null",
        )
        init = subprocess.run(
            [self.tofu, f"-chdir={val_repo / 'infra/cell-addons'}", "init", "-backend=false", "-input=false", "-lockfile=readonly", "-no-color"],
            env=env, capture_output=True, text=True,
        )
        self.assertEqual(init.returncode, 0, init.stderr)
        val = subprocess.run(
            [self.tofu, f"-chdir={val_repo / 'infra/cell-addons'}", "validate", "-no-color"],
            env=env, capture_output=True, text=True,
        )
        self.assertEqual(val.returncode, 0, val.stdout + val.stderr)

    def test_pinned_tofu_1_12_destroy_forget_permanent_failed_destroy_and_import_semantics(self):
        """Prove OpenTofu 1.12.12 lifecycle { destroy = false }, -suppress-forget-errors, permanent prevent_destroy,
        failed-destroy early forget + repeated destroy, and active import blocks on local workspace state."""
        ver = subprocess.run([self.tofu, "version"], capture_output=True, text=True, check=True).stdout
        self.assertIn("OpenTofu v1.12.", ver, f"expected pinned OpenTofu 1.12.x, got: {ver}")

        work = pathlib.Path(tempfile.mkdtemp(dir=self.tmp))
        log = work / "destroy.log"
        fail_flag = work / "fail_normal"
        (work / "main.tf").write_text(
            'variable "standalone" {\n  type    = bool\n  default = true\n}\n'
            'variable "active_import" {\n  type    = bool\n  default = false\n}\n'
            'resource "terraform_data" "cilium" {\n'
            '  input = "cilium"\n'
            f'  provisioner "local-exec" {{\n    when    = destroy\n    command = "echo DESTROY_CILIUM >> {log}"\n  }}\n'
            '  lifecycle {\n    prevent_destroy = true\n  }\n'
            '}\n'
            'resource "terraform_data" "external_secrets_ns" {\n'
            '  count = var.standalone ? 1 : 0\n'
            '  input = "external-secrets"\n'
            f'  provisioner "local-exec" {{\n    when    = destroy\n    command = "echo DESTROY_ESO_NS >> {log}"\n  }}\n'
            '  lifecycle {\n    prevent_destroy = true\n  }\n'
            '}\n'
            'resource "terraform_data" "external_secrets" {\n'
            '  count      = var.standalone ? 1 : 0\n'
            '  input      = terraform_data.external_secrets_ns[0].output\n'
            '  depends_on = [terraform_data.cilium]\n'
            f'  provisioner "local-exec" {{\n    when    = destroy\n    command = "echo DESTROY_ESO >> {log}"\n  }}\n'
            '  lifecycle {\n    prevent_destroy = true\n  }\n'
            '}\n'
            'resource "terraform_data" "host" {\n'
            f'  input      = "{fail_flag}"\n'
            '  depends_on = [terraform_data.cilium, terraform_data.external_secrets]\n'
            '  provisioner "local-exec" {\n'
            '    when    = destroy\n'
            f'    command = "if [ -f ${{self.input}} ]; then echo FAIL_HOST >> {log}; exit 1; else echo DESTROY_HOST >> {log}; fi"\n'
            '  }\n'
            '  lifecycle {\n    prevent_destroy = true\n  }\n'
            '}\n'
            'import {\n'
            '  for_each = var.active_import ? toset(["kube-system/cilium"]) : toset([])\n'
            '  to       = terraform_data.cilium\n'
            '  id       = each.value\n'
            '}\n'
            'import {\n'
            '  for_each = var.standalone && var.active_import ? toset(["external-secrets"]) : toset([])\n'
            '  to       = terraform_data.external_secrets_ns[0]\n'
            '  id       = each.value\n'
            '}\n'
            'import {\n'
            '  for_each = var.standalone && var.active_import ? toset(["external-secrets/external-secrets"]) : toset([])\n'
            '  to       = terraform_data.external_secrets[0]\n'
            '  id       = each.value\n'
            '}\n',
            encoding="utf-8",
        )
        override_text = (
            'resource "terraform_data" "cilium" {\n  lifecycle {\n    prevent_destroy = false\n    destroy         = false\n  }\n}\n'
            'resource "terraform_data" "external_secrets_ns" {\n  lifecycle {\n    prevent_destroy = false\n    destroy         = false\n  }\n}\n'
            'resource "terraform_data" "external_secrets" {\n  lifecycle {\n    prevent_destroy = false\n    destroy         = false\n  }\n}\n'
            'resource "terraform_data" "host" {\n  lifecycle {\n    prevent_destroy = false\n  }\n}\n'
        )
        override_path = work / "abbau_override.tf"
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TF_", "TG_", "TERRAGRUNT_"))}
        env.update(TF_DATA_DIR=str(work / "tf-data"), TF_IN_AUTOMATION="1")

        def run_tofu(*args, workspace="nordwind"):
            e = dict(env)
            if workspace is not None:
                e["TF_WORKSPACE"] = workspace
            return subprocess.run([self.tofu, *args], cwd=work, env=e, capture_output=True, text=True)

        self.assertEqual(run_tofu("init", "-input=false", "-no-color", workspace="default").returncode, 0)
        self.assertEqual(run_tofu("workspace", "new", "nordwind", workspace=None).returncode, 0)

        # 1. Standalone apply creates all 4 resources; active import blocks on already-managed state plan No changes.
        r = run_tofu("apply", "-auto-approve", "-input=false", "-no-color")
        self.assertEqual(r.returncode, 0, r.stderr)
        p_noop = run_tofu("plan", "-detailed-exitcode", "-input=false", "-no-color", "-var=active_import=true")
        self.assertEqual(p_noop.returncode, 0, p_noop.stdout + p_noop.stderr)

        # 2. Permanent installation (no override): plan -destroy refuses on prevent_destroy and touches nothing.
        p_perm = run_tofu("plan", "-destroy", "-input=false", "-no-color")
        self.assertNotEqual(p_perm.returncode, 0)
        self.assertIn("prevent_destroy", p_perm.stdout + p_perm.stderr)

        # 3. With override: plan -destroy rejects -suppress-forget-errors, succeeds without it (1 to destroy, 3 to forget).
        override_path.write_text(override_text, encoding="utf-8")
        p_bad_flag = run_tofu("plan", "-destroy", "-suppress-forget-errors", "-input=false", "-no-color")
        self.assertNotEqual(p_bad_flag.returncode, 0)
        p_ok = run_tofu("plan", "-destroy", "-input=false", "-no-color")
        self.assertEqual(p_ok.returncode, 0, p_ok.stdout + p_ok.stderr)
        self.assertIn("1 to destroy, 3 to forget", p_ok.stdout)

        # 4. destroy WITHOUT -suppress-forget-errors exits non-zero (forgotten-instance safety error).
        d_no_flag = run_tofu("destroy", "-auto-approve", "-input=false", "-no-color")
        self.assertNotEqual(d_no_flag.returncode, 0)
        self.assertIn("-suppress-forget-errors", d_no_flag.stdout + d_no_flag.stderr)

        # 5. Reset & test destroy -suppress-forget-errors: exits 0, empties state, invokes ZERO deletes on the 3 forgotten resources.
        override_path.unlink()
        log.unlink(missing_ok=True)
        self.assertEqual(run_tofu("apply", "-auto-approve", "-input=false", "-no-color").returncode, 0)
        override_path.write_text(override_text, encoding="utf-8")
        d_ok = run_tofu("destroy", "-auto-approve", "-suppress-forget-errors", "-input=false", "-no-color")
        self.assertEqual(d_ok.returncode, 0, d_ok.stdout + d_ok.stderr)
        self.assertEqual(run_tofu("state", "list").stdout.splitlines(), [])
        self.assertEqual(log.read_text(encoding="utf-8").splitlines(), ["DESTROY_HOST"])

        # 6. apply -destroy -suppress-forget-errors behaves identically.
        override_path.unlink()
        log.unlink(missing_ok=True)
        self.assertEqual(run_tofu("apply", "-auto-approve", "-input=false", "-no-color").returncode, 0)
        override_path.write_text(override_text, encoding="utf-8")
        ad_ok = run_tofu("apply", "-destroy", "-auto-approve", "-suppress-forget-errors", "-input=false", "-no-color")
        self.assertEqual(ad_ok.returncode, 0, ad_ok.stdout + ad_ok.stderr)
        self.assertEqual(run_tofu("state", "list").stdout.splitlines(), [])
        self.assertEqual(log.read_text(encoding="utf-8").splitlines(), ["DESTROY_HOST"])

        # 7. Non-standalone (wiederaufbauVon, count = 0 on ESO): destroy -suppress-forget-errors exits 0 and empties state.
        override_path.unlink()
        log.unlink(missing_ok=True)
        self.assertEqual(run_tofu("apply", "-auto-approve", "-input=false", "-no-color", "-var=standalone=false").returncode, 0)
        override_path.write_text(override_text, encoding="utf-8")
        ns_ok = run_tofu("destroy", "-auto-approve", "-suppress-forget-errors", "-input=false", "-no-color", "-var=standalone=false")
        self.assertEqual(ns_ok.returncode, 0, ns_ok.stdout + ns_ok.stderr)
        self.assertEqual(run_tofu("state", "list").stdout.splitlines(), [])
        self.assertEqual(log.read_text(encoding="utf-8").splitlines(), ["DESTROY_HOST"])

        # 8. Failed-destroy case: downstream failure leaves ONLY the failed resource in state (the 3 destroy = false
        #    entries are already forgotten early without invoking delete); repeated destroy -suppress-forget-errors
        #    cleans up the remainder; and plan -destroy / destroy ignore active import blocks when state is empty.
        override_path.unlink()
        log.unlink(missing_ok=True)
        self.assertEqual(run_tofu("apply", "-auto-approve", "-input=false", "-no-color").returncode, 0)
        fail_flag.write_text("1", encoding="utf-8")
        override_path.write_text(override_text, encoding="utf-8")
        d_fail = run_tofu("destroy", "-auto-approve", "-suppress-forget-errors", "-input=false", "-no-color")
        self.assertNotEqual(d_fail.returncode, 0)
        self.assertEqual(run_tofu("state", "list").stdout.splitlines(), ["terraform_data.host"])
        self.assertEqual(log.read_text(encoding="utf-8").splitlines(), ["FAIL_HOST"])

        fail_flag.unlink()
        d_retry = run_tofu(
            "destroy", "-auto-approve", "-suppress-forget-errors", "-input=false", "-no-color", "-var=active_import=true"
        )
        self.assertEqual(d_retry.returncode, 0, d_retry.stdout + d_retry.stderr)
        self.assertEqual(run_tofu("state", "list").stdout.splitlines(), [])
        self.assertEqual(log.read_text(encoding="utf-8").splitlines(), ["FAIL_HOST", "DESTROY_HOST"])

        # Empty state + active import blocks: plan -destroy and destroy -suppress-forget-errors both succeed cleanly.
        p_empty = run_tofu("plan", "-destroy", "-input=false", "-no-color", "-var=active_import=true")
        self.assertEqual(p_empty.returncode, 0, p_empty.stdout + p_empty.stderr)
        d_empty = run_tofu(
            "destroy", "-auto-approve", "-suppress-forget-errors", "-input=false", "-no-color", "-var=active_import=true"
        )
        self.assertEqual(d_empty.returncode, 0, d_empty.stdout + d_empty.stderr)

    def test_conditional_import_blocks_for_forgotten_addons(self):
        """Verify conditional import blocks for all 3 forgotten add-ons: IDs, standalone gating, zero Secret reads,
        and real OpenTofu 1.12 evaluation of their exact for_each expressions."""
        main_code = strip_comments(MAIN_TF.read_text(encoding="utf-8"))
        cilium_code = strip_comments(CILIUM_TF.read_text(encoding="utf-8"))
        combined = main_code + "\n" + cilium_code

        # Never read a Kubernetes Secret via kubernetes_resources (AGENTS.md: no Secret values in OpenTofu state).
        for m in re.finditer(r'data\s+"kubernetes_resources"\s+"([^"]+)"\s*\{', combined):
            body = extract_block(combined[m.start():], r'data\s+"kubernetes_resources"\s+"[^"]+"\s*\{')
            self.assertNotRegex(body, r'kind\s*=\s*"Secret"', f"data.kubernetes_resources.{m.group(1)} must not read Secret")

        # Verify the 3 data lookups exist with expected kinds, selectors, and standalone gating.
        eso_ns_data = extract_block(main_code, r'data\s+"kubernetes_resources"\s+"external_secrets_namespace"\s*\{')
        self.assertIsNotNone(eso_ns_data)
        self.assertRegex(eso_ns_data, r"count\s*=\s*local\.standalone\s*\?\s*1\s*:\s*0")
        self.assertRegex(eso_ns_data, r'kind\s*=\s*"Namespace"')
        self.assertRegex(eso_ns_data, r'field_selector\s*=\s*"metadata\.name=external-secrets"')

        eso_rel_data = extract_block(main_code, r'data\s+"kubernetes_resources"\s+"external_secrets_release"\s*\{')
        self.assertIsNotNone(eso_rel_data)
        self.assertRegex(eso_rel_data, r"count\s*=\s*local\.standalone\s*\?\s*1\s*:\s*0")
        self.assertRegex(eso_rel_data, r'kind\s*=\s*"ServiceAccount"')
        self.assertRegex(eso_rel_data, r'namespace\s*=\s*"external-secrets"')
        self.assertRegex(eso_rel_data, r'field_selector\s*=\s*"metadata\.name=external-secrets"')
        self.assertRegex(eso_rel_data, r'label_selector\s*=\s*"app\.kubernetes\.io/managed-by=Helm"')

        cil_rel_data = extract_block(cilium_code, r'data\s+"kubernetes_resources"\s+"cilium_release"\s*\{')
        self.assertIsNotNone(cil_rel_data)
        self.assertNotRegex(cil_rel_data, r"\bcount\s*=", "cilium_release lookup must run on both standalone and wiederaufbauVon")
        self.assertRegex(cil_rel_data, r'kind\s*=\s*"ServiceAccount"')
        self.assertRegex(cil_rel_data, r'namespace\s*=\s*"kube-system"')
        self.assertRegex(cil_rel_data, r'field_selector\s*=\s*"metadata\.name=cilium"')
        self.assertRegex(cil_rel_data, r'label_selector\s*=\s*"app\.kubernetes\.io/managed-by=Helm"')

        # Extract the exact import blocks by target resource address.
        imports = {}
        for m in re.finditer(r"import\s*\{", combined):
            body = extract_block(combined[m.start():], r"import\s*\{")
            to_m = re.search(r"(?m)^\s*to\s*=\s*(\S+)\s*$", body)
            id_m = re.search(r"(?m)^\s*id\s*=\s*(\S+)\s*$", body)
            fe_m = re.search(r"(?s)for_each\s*=\s*(.+?)\n\s*to\s*=", body)
            self.assertIsNotNone(to_m, body)
            self.assertIsNotNone(id_m, body)
            self.assertIsNotNone(fe_m, body)
            self.assertEqual(id_m.group(1), "each.value")
            imports[to_m.group(1)] = fe_m.group(1).strip()

        for target in (
            "kubernetes_namespace_v1.external_secrets[0]",
            "helm_release.external_secrets[0]",
            "helm_release.cilium",
        ):
            self.assertIn(target, imports, f"missing conditional import block for {target}")

        # Evaluate the exact for_each expressions from main.tf and cilium.tf using real pinned OpenTofu 1.12.12.
        eso_ns_expr = imports["kubernetes_namespace_v1.external_secrets[0]"].replace(
            "data.kubernetes_resources.external_secrets_namespace", "var.eso_ns_data"
        )
        eso_rel_expr = imports["helm_release.external_secrets[0]"].replace(
            "data.kubernetes_resources.external_secrets_release", "var.eso_rel_data"
        )
        cil_rel_expr = imports["helm_release.cilium"].replace(
            "data.kubernetes_resources.cilium_release", "var.cil_rel_data"
        )
        eval_dir = pathlib.Path(tempfile.mkdtemp(dir=self.tmp))
        (eval_dir / "main.tf").write_text(
            'variable "standalone" { type = bool }\n'
            'variable "eso_ns_data" { type = any }\n'
            'variable "eso_rel_data" { type = any }\n'
            'variable "cil_rel_data" { type = any }\n'
            'locals {\n  standalone = var.standalone\n}\n'
            f'output "eso_ns" {{\n  value = sort(tolist({eso_ns_expr}))\n}}\n'
            f'output "eso_rel" {{\n  value = sort(tolist({eso_rel_expr}))\n}}\n'
            f'output "cil_rel" {{\n  value = sort(tolist({cil_rel_expr}))\n}}\n',
            encoding="utf-8",
        )
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TF_", "TG_", "TERRAGRUNT_"))}
        env["TF_IN_AUTOMATION"] = "1"
        init = subprocess.run([self.tofu, "init", "-input=false", "-no-color"], cwd=eval_dir, env=env, capture_output=True, text=True)
        self.assertEqual(init.returncode, 0, init.stderr)

        def eval_imports(standalone, eso_ns_objs, eso_rel_objs, cil_rel_objs):
            case = pathlib.Path(tempfile.mkdtemp(dir=self.tmp))
            tfvars = case / "case.tfvars.json"
            state = case / "terraform.tfstate"
            tfvars.write_text(
                json.dumps({
                    "standalone": standalone,
                    "eso_ns_data": [{"objects": eso_ns_objs}] if standalone else [],
                    "eso_rel_data": [{"objects": eso_rel_objs}] if standalone else [],
                    "cil_rel_data": {"objects": cil_rel_objs},
                }),
                encoding="utf-8",
            )
            r = subprocess.run(
                [self.tofu, "apply", "-auto-approve", "-input=false", "-no-color", f"-state={state}", f"-var-file={tfvars}"],
                cwd=eval_dir, env=env, capture_output=True, text=True,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            out = subprocess.run(
                [self.tofu, "output", "-json", f"-state={state}"],
                cwd=eval_dir, env=env, capture_output=True, text=True, check=True,
            )
            return {k: v["value"] for k, v in json.loads(out.stdout).items()}

        sa_eso = {"metadata": {"name": "external-secrets", "annotations": {"meta.helm.sh/release-name": "external-secrets", "meta.helm.sh/release-namespace": "external-secrets"}}}
        sa_cil = {"metadata": {"name": "cilium", "annotations": {"meta.helm.sh/release-name": "cilium", "meta.helm.sh/release-namespace": "kube-system"}}}
        sa_wrong = {"metadata": {"name": "cilium", "annotations": {"meta.helm.sh/release-name": "other", "meta.helm.sh/release-namespace": "kube-system"}}}

        # Empty cluster (both [] and null objects) -> no imports.
        for empty in ([], None):
            self.assertEqual(eval_imports(True, empty, empty, empty), {"eso_ns": [], "eso_rel": [], "cil_rel": []})

        # Partial teardown on standalone cluster -> imports all three with exact provider import IDs.
        self.assertEqual(
            eval_imports(True, [{"metadata": {"name": "external-secrets"}}], [sa_eso], [sa_cil]),
            {"eso_ns": ["external-secrets"], "eso_rel": ["external-secrets/external-secrets"], "cil_rel": ["kube-system/cilium"]},
        )

        # Wrong or missing Helm annotations -> fail closed (no import).
        self.assertEqual(
            eval_imports(True, [], [sa_wrong], [{"metadata": {"name": "cilium"}}]),
            {"eso_ns": [], "eso_rel": [], "cil_rel": []},
        )

        # wiederaufbauVon (standalone = false, count = 0 on ESO lookups) -> imports ONLY Cilium, zero index errors.
        self.assertEqual(
            eval_imports(False, [], [], [sa_cil]),
            {"eso_ns": [], "eso_rel": [], "cil_rel": ["kube-system/cilium"]},
        )


if __name__ == "__main__":
    unittest.main()
