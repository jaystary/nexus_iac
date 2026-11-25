#!/usr/bin/env python3
"""Offline guard tests for partial-teardown reruns (`make abbauen` rerun, Refs #14).

Verifies with the real pinned Terragrunt and OpenTofu 1.12 binaries (no AWS access, no stand-in HTTP server) that:
- infra/forgejo-sicherung, infra/zentrale/wurzel, and infra/zentrale/keycloak pass abbau = true ONLY during
  throw-away destroy / plan -destroy / apply -destroy, pass abbau = false on normal plan / apply, and refuse every
  destroy form on permanent installations;
- infra/forgejo-sicherung destroy plan of the committed example (nordwind) succeeds with no matching EBS volume
  (both on empty state and with a stale data.aws_ebs_volume.forgejo state entry, plus -exclude=aws_kms_key.sicherung),
  while normal plan/apply with abbau = true is refused by precondition;
- infra/zentrale/wurzel skips data.aws_db_instance.zentrale, data.helm_template.zentrale, data.terraform_remote_state.cell,
  and data.kubernetes_resources.datenknoten under abbau = true and refuses normal apply with abbau = true;
- infra/zentrale/keycloak tolerates absent Certificate/keycloak-tls + CertificateRequest and skips
  ephemeral.aws_secretsmanager_secret_version.keycloak_admin ONLY under abbau = true (keeping strict checks under
  abbau = false), refuses apply with abbau = true, and keycloak/keycloak 5.10.0 cleanly plans empty destroy with null
  credentials and CA (initial_login = false).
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


def copy_repo(dest):
    files = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        check=True, capture_output=True,
    ).stdout.decode("utf-8").split("\0")
    for rel in filter(None, files):
        if (ROOT / rel).is_file():
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / rel, dest / rel)
    subprocess.run(["git", "init", "-q", str(dest)], check=True)


class TeardownRerunGuards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tg = toolchain_bin("terragrunt")
        cls.tofu = toolchain_bin("tofu")
        cls.plugins = str(pathlib.Path(cls.tofu).resolve().parents[2] / "plugins")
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

        cls.stub = cls.tmp / "tofu-stub"
        cls.stub.write_text(
            '#!/bin/sh\n'
            'if [ "$1" = "-version" ]; then echo "OpenTofu v1.12.12"; exit 0; fi\n'
            'printf "__ABBAU__=%s\\n" "${TF_VAR_abbau:-<unset>}"\n',
            encoding="utf-8",
        )
        cls.stub.chmod(0o755)

    def run_tg(self, repo, unit, *tf_args, extra_path=None):
        dl = pathlib.Path(tempfile.mkdtemp(dir=self.tmp))
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TG_", "TERRAGRUNT_", "TF_"))}
        env.update(INSTALLATION="nordwind", KUBECONFIG="/dev/null", KEYCLOAK_PROXY="http://127.0.0.1:18443")
        if extra_path:
            env["PATH"] = f"{extra_path}:{env.get('PATH', '')}"
        return subprocess.run(
            [
                self.tg, "run",
                "--working-dir", str(repo / unit),
                "--no-auto-init", "--non-interactive", "--no-tips",
                "--tf-forward-stdout", "--log-level", "error",
                "--tf-path", str(self.stub),
                "--download-dir", str(dl),
                "--", *tf_args,
            ],
            cwd=repo, env=env, capture_output=True, text=True,
        )

    def test_terragrunt_passes_abbau_only_on_throwaway_destroy(self):
        # Minimal kubectl stub returning NotFound so infra/zentrale/keycloak's teardown before_hook exits 0 on rerun.
        kc_bin = self.tmp / "kc-notfound-bin"
        kc_bin.mkdir(exist_ok=True)
        kc_kubectl = kc_bin / "kubectl"
        kc_kubectl.write_text('#!/bin/sh\necho "Error from server (NotFound): deployments.apps \\"keycloak\\" not found" >&2\nexit 1\n', encoding="utf-8")
        kc_kubectl.chmod(0o755)

        for unit in ("infra/forgejo-sicherung", "infra/zentrale/wurzel", "infra/zentrale/keycloak"):
            with self.subTest(unit=unit):
                if unit == "infra/zentrale/keycloak":
                    # Non-destroy render verifies inputs.abbau = false without invoking keycloak_ready against a live cluster.
                    env = {k: v for k, v in os.environ.items() if not k.startswith(("TG_", "TERRAGRUNT_", "TF_"))}
                    env.update(INSTALLATION="nordwind", KUBECONFIG="/dev/null", KEYCLOAK_PROXY="http://127.0.0.1:18443")
                    rend = subprocess.run(
                        [self.tg, "render", "--working-dir", str(self.throw_tree / unit), "--json", "--non-interactive", "--no-tips"],
                        cwd=self.throw_tree, env=env, capture_output=True, text=True,
                    )
                    self.assertEqual(rend.returncode, 0, rend.stderr)
                    self.assertIs(json.loads(rend.stdout)["inputs"]["abbau"], False)
                else:
                    for cmd in (["plan", "-lock=false"], ["apply", "-lock=false"]):
                        res = self.run_tg(self.throw_tree, unit, *cmd)
                        self.assertEqual(res.returncode, 0, f"{unit} {cmd}: {res.stderr}")
                        self.assertIn("__ABBAU__=false", res.stdout, f"{unit} {cmd}")
                extra_path = str(kc_bin) if unit == "infra/zentrale/keycloak" else None
                for cmd in (["plan", "-destroy", "-lock=false"], ["apply", "-destroy"], ["destroy"]):
                    res = self.run_tg(self.throw_tree, unit, *cmd, extra_path=extra_path)
                    self.assertEqual(res.returncode, 0, f"{unit} {cmd}: {res.stderr}")
                    self.assertIn("__ABBAU__=true", res.stdout, f"{unit} {cmd}")
                    # Permanent installation refuses every destroy form.
                    perm = self.run_tg(self.perm_tree, unit, *cmd, extra_path=extra_path)
                    self.assertNotEqual(perm.returncode, 0, f"permanent {unit} allowed {cmd}")
                    self.assertIn("prevent_destroy", perm.stderr)

    def test_forgejo_sicherung_destroy_plan_succeeds_without_volume_and_refuses_apply_with_abbau(self):
        """Real OpenTofu 1.12 destroy plan of the example (nordwind) with no matching EBS volume succeeds cleanly
        (both empty state and stale data.aws_ebs_volume.forgejo state entry), while normal plan with abbau=true fails."""
        work_repo = pathlib.Path(tempfile.mkdtemp(dir=self.tmp)) / "repo"
        shutil.copytree(ROOT / "infra/forgejo-sicherung", work_repo / "infra/forgejo-sicherung")
        shutil.copytree(ROOT / "infra/installationen", work_repo / "infra/installationen")
        shutil.copyfile(ROOT / "infra/tags.yaml", work_repo / "infra/tags.yaml")
        fs = work_repo / "infra/forgejo-sicherung"
        txt = re.sub(r'backend "s3" \{[^}]*\}', "", (fs / "main.tf").read_text(encoding="utf-8"))
        txt = re.sub(r"allowed_account_ids\s*=\s*\[[^\]]*\]", "", txt)
        (fs / "main.tf").write_text(txt, encoding="utf-8")
        # Local backend + offline AWS config pointing EC2 at an unreachable port (max_retries=0) so any EC2 query fails fast.
        (fs / "offline_override.tf").write_text(
            'terraform {\n  backend "local" {}\n}\n'
            'provider "aws" {\n'
            '  region                      = "eu-central-1"\n'
            '  access_key                  = "test"\n'
            '  secret_key                  = "test"\n'
            '  max_retries                 = 0\n'
            '  skip_credentials_validation = true\n'
            '  skip_metadata_api_check     = true\n'
            '  skip_requesting_account_id  = true\n'
            '  endpoints {\n'
            '    ec2 = "http://127.0.0.1:1"\n'
            '  }\n'
            '}\n',
            encoding="utf-8",
        )
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TF_", "TG_", "TERRAGRUNT_"))}
        env.update(TF_IN_AUTOMATION="1", TF_PLUGIN_CACHE_DIR=self.plugins)
        subprocess.run([self.tofu, "init", "-input=false", "-no-color"], cwd=fs, env=env, check=True, capture_output=True)
        subprocess.run([self.tofu, "workspace", "new", "nordwind"], cwd=fs, env=env, check=True, capture_output=True)

        # 1. Empty state destroy plan with abbau=true and -exclude=aws_kms_key.sicherung -> exits 0, zero EC2 calls.
        r_empty = subprocess.run(
            [self.tofu, "plan", "-destroy", "-exclude=aws_kms_key.sicherung", "-var=installation=nordwind", "-var=endet=true", "-var=abbau=true", "-no-color"],
            cwd=fs, env=env, capture_output=True, text=True,
        )
        self.assertEqual(r_empty.returncode, 0, r_empty.stdout + r_empty.stderr)
        self.assertIn("No changes", r_empty.stdout)

        # 2. Stale state holding data.aws_ebs_volume.forgejo (from an earlier run) -> abbau=true still skips EC2 and exits 0.
        state_file = fs / "terraform.tfstate.d/nordwind/terraform.tfstate"
        state_file.write_text(
            json.dumps({
                "version": 4,
                "terraform_version": "1.12.12",
                "serial": 2,
                "lineage": "00000000-0000-0000-0000-00000000000a",
                "outputs": {},
                "resources": [{
                    "mode": "data",
                    "type": "aws_ebs_volume",
                    "name": "forgejo",
                    "provider": 'provider["registry.opentofu.org/hashicorp/aws"]',
                    "instances": [{
                        "schema_version": 0,
                        "attributes": {
                            "id": "vol-0123456789abcdef0",
                            "encrypted": True,
                            "volume_type": "gp3",
                            "kms_key_id": "arn:aws:kms:eu-central-1:999988887777:key/11111111-1111-1111-1111-11111111111a",
                            "tags": {},
                        },
                    }],
                }],
            }),
            encoding="utf-8",
        )
        r_stale = subprocess.run(
            [self.tofu, "plan", "-destroy", "-exclude=aws_kms_key.sicherung", "-var=installation=nordwind", "-var=endet=true", "-var=abbau=true", "-no-color"],
            cwd=fs, env=env, capture_output=True, text=True,
        )
        self.assertEqual(r_stale.returncode, 0, r_stale.stdout + r_stale.stderr)
        self.assertIn("No changes", r_stale.stdout)

        # 3. First teardown with a managed resource in state (-refresh=false): plan -destroy succeeds without tripping
        #    !var.abbau preconditions, while workspace mismatch or endet=false fails closed on data.aws_region.current.
        state_file.write_text(
            json.dumps({
                "version": 4,
                "terraform_version": "1.12.12",
                "serial": 3,
                "lineage": "00000000-0000-0000-0000-00000000000a",
                "outputs": {},
                "resources": [{
                    "mode": "managed",
                    "type": "aws_ec2_tag",
                    "name": "ziel",
                    "provider": 'provider["registry.opentofu.org/hashicorp/aws"]',
                    "instances": [{
                        "schema_version": 0,
                        "attributes": {"id": "vol-0123456789abcdef0,fabrik:forgejo-sicherung", "resource_id": "vol-0123456789abcdef0", "key": "fabrik:forgejo-sicherung", "value": "vol-0123456789abcdef0"},
                    }],
                }],
            }),
            encoding="utf-8",
        )
        r_first = subprocess.run(
            [self.tofu, "plan", "-destroy", "-refresh=false", "-var=installation=nordwind", "-var=endet=true", "-var=abbau=true", "-no-color"],
            cwd=fs, env=env, capture_output=True, text=True,
        )
        self.assertEqual(r_first.returncode, 0, r_first.stdout + r_first.stderr)
        self.assertIn("1 to destroy", r_first.stdout)

        # 4. Safety: workspace mismatch, abbau without endet, and normal plan with abbau=true MUST fail closed.
        subprocess.run([self.tofu, "workspace", "new", "other"], cwd=fs, env=env, check=True, capture_output=True)
        r_wrong_ws = subprocess.run(
            [self.tofu, "plan", "-refresh=false", "-var=installation=nordwind", "-var=endet=true", "-var=abbau=true", "-no-color"],
            cwd=fs, env=env, capture_output=True, text=True,
        )
        self.assertNotEqual(r_wrong_ws.returncode, 0)
        self.assertIn("The workspace is the installation itself.", r_wrong_ws.stdout + r_wrong_ws.stderr)
        subprocess.run([self.tofu, "workspace", "select", "nordwind"], cwd=fs, env=env, check=True, capture_output=True)

        r_perm_abbau = subprocess.run(
            [self.tofu, "plan", "-refresh=false", "-var=installation=nordwind", "-var=endet=false", "-var=abbau=true", "-no-color"],
            cwd=fs, env=env, capture_output=True, text=True,
        )
        self.assertNotEqual(r_perm_abbau.returncode, 0)
        self.assertIn("abbau is true only for a throw-away installation", r_perm_abbau.stdout + r_perm_abbau.stderr)

        r_apply = subprocess.run(
            [self.tofu, "plan", "-refresh=false", "-var=installation=nordwind", "-var=endet=true", "-var=abbau=true", "-no-color"],
            cwd=fs, env=env, capture_output=True, text=True,
        )
        self.assertNotEqual(r_apply.returncode, 0)
        self.assertIn("abbau=true is allowed only on throw-away teardown", r_apply.stdout + r_apply.stderr)

    def test_zentrale_wurzel_and_keycloak_abbau_guards(self):
        """Guard that zentrale/wurzel skips RDS + helm_template under abbau=true, and zentrale/keycloak tolerates
        absent keycloak-tls + skips keycloak_admin ONLY under abbau=true while refusing apply with abbau=true."""
        wurzel = (ROOT / "infra/zentrale/wurzel/main.tf").read_text(encoding="utf-8")
        lesen = (ROOT / "infra/zentrale/wurzel/lesen.tf").read_text(encoding="utf-8")
        self.assertRegex(wurzel, r'data\s+"aws_db_instance"\s+"zentrale"\s*\{\s*count\s*=\s*var\.abbau\s*\?\s*0\s*:\s*1')
        self.assertRegex(wurzel, r'data\s+"helm_template"\s+"zentrale"\s*\{\s*count\s*=\s*var\.abbau\s*\?\s*0\s*:\s*1')
        self.assertIn("count     = !var.abbau && local.grundlage_vor_forgejo ? 1 : 0", wurzel)
        self.assertIn("count          = !var.abbau && try(local.eingabe.datenknoten, false) ? 1 : 0", lesen)
        self.assertIn("condition     = !var.abbau || var.endet", wurzel)
        self.assertIn("abbau=true is allowed only on throw-away teardown", wurzel)

        kc = (ROOT / "infra/zentrale/keycloak/main.tf").read_text(encoding="utf-8")
        self.assertIn("condition     = !var.abbau || var.endet", kc)
        self.assertIn("|| (var.abbau && (self.objects == null ? 0 : length(self.objects)) == 0)", kc)
        self.assertIn("condition = (var.abbau && local.zertifikat == null) ||", kc)
        self.assertRegex(
            kc,
            r'ephemeral\s+"aws_secretsmanager_secret_version"\s+"keycloak_admin"\s*\{\s*count\s*=\s*var\.abbau\s*&&\s*local\.zertifikat\s*==\s*null\s*\?\s*0\s*:\s*1',
        )
        self.assertIn("abbau=true is allowed only on throw-away teardown", kc)

        # Prove real keycloak/keycloak 5.10.0 provider plans an empty destroy with null credentials and CA (initial_login=false).
        kc_dir = pathlib.Path(tempfile.mkdtemp(dir=self.tmp)) / "kc"
        kc_dir.mkdir()
        shutil.copyfile(ROOT / "infra/zentrale/keycloak/.terraform.lock.hcl", kc_dir / ".terraform.lock.hcl")
        (kc_dir / "main.tf").write_text(
            'terraform {\n'
            '  required_providers {\n'
            '    keycloak = { source = "keycloak/keycloak", version = "5.10.0" }\n'
            '  }\n'
            '}\n'
            'variable "abbau" {\n'
            '  type    = bool\n'
            '  default = true\n'
            '}\n'
            'provider "keycloak" {\n'
            '  url                 = "https://keycloak.zentrale.svc.cluster.local:8443"\n'
            '  root_ca_certificate = null\n'
            '  initial_login       = false\n'
            '  client_id           = "admin-cli"\n'
            '  username            = null\n'
            '  password            = null\n'
            '}\n'
            'import {\n'
            '  to = keycloak_realm.realm\n'
            '  id = "example"\n'
            '}\n'
            'resource "keycloak_realm" "realm" {\n'
            '  realm = "example"\n'
            '  lifecycle {\n'
            '    precondition {\n'
            '      condition     = !var.abbau\n'
            '      error_message = "abbau=true is allowed only on throw-away teardown"\n'
            '    }\n'
            '  }\n'
            '}\n',
            encoding="utf-8",
        )
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TF_", "TG_", "TERRAGRUNT_"))}
        env.update(TF_IN_AUTOMATION="1", TF_PLUGIN_CACHE_DIR=self.plugins)
        subprocess.run([self.tofu, "init", "-input=false", "-no-color"], cwd=kc_dir, env=env, check=True, capture_output=True)
        r_kc = subprocess.run([self.tofu, "plan", "-destroy", "-no-color"], cwd=kc_dir, env=env, capture_output=True, text=True)
        self.assertEqual(r_kc.returncode, 0, r_kc.stdout + r_kc.stderr)
        self.assertIn("No changes", r_kc.stdout)


if __name__ == "__main__":
    unittest.main()
