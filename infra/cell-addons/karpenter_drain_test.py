#!/usr/bin/env python3
"""Offline data-loss and input guard tests for local.wegwerf and terraform_data.karpenter_drain in infra/cell-addons.

Live drain behaviour against a cluster is proven by probe teardown (tools/ausrollen/ausserhalb-iac.md, Abbau einer
Cell steps 1, 2, 4; A6.6 step 7; B6.2 step 5). Offline tests cover only guards:
- Input guard (local.wegwerf and defaults): host.tf's exact konto_eigen / konto_eigner / kontoweit / wegwerf locals
  evaluated by the real pinned OpenTofu binary across the committed example (nordwind), kontoObjekte: vorhanden,
  kontoObjekte: eigen (owner, non-owner, missing/null/empty/non-string/invalid kontoweiteInstallation),
  omitted/null/permanent lebensdauer, impossible calendar dates, wiederaufbauVon, and unknown/null/missing kontoObjekte
  (all fail closed; no try() fallback on kontoweiteInstallation).
- Data-loss guard (prevent_destroy on permanent installations and on a flip back): terraform_data.karpenter_drain has
  count = local.wegwerf ? 1 : 0, prevent_destroy = true, depends_on = [helm_release.host], and helm_release.installation
  depends on it; real pinned Terragrunt lifts prevent_destroy = false and passes -exclude for ESO/Cilium ONLY during
  destroy / plan -destroy / apply -destroy of a throw-away installation (refusing permanent destroy and writing no
  override on normal plan/apply); real pinned OpenTofu proves a flip back (wegwerf true -> false) without override is
  blocked by prevent_destroy.
- Destroy-provisioner contract guard: the when = destroy local-exec provisioner references ONLY self.input.* (verified
  statically and by real pinned OpenTofu validate), has no HCL template interpolations/directives in its heredoc, and
  passes POSIX /bin/sh -n.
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


if __name__ == "__main__":
    unittest.main()
