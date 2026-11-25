#!/usr/bin/env python3
"""Offline guards for plan-time evaluation of data.helm_template.{argocd,external_secrets,cilium} in infra/cell-addons.

Root cause of the OpenTofu 1.11 deferral (Refs #14):
- provider "helm" depends on ephemeral.aws_ecr_authorization_token.registry.
- In OpenTofu, a data source with custom conditions (lifecycle { postcondition }) inspects its full transitive
  n.Dependencies (dependenciesHavePendingChanges), whereas one without custom conditions (data.helm_template.cilium)
  inspects only explicit depends_on.
- OpenTofu 1.11 wrote a pending plan change for ephemeral resources (n.writeChange), which deferred
  data.helm_template.argocd and data.helm_template.external_secrets[0] to apply ("depends on a resource or a module
  with changes pending") and skipped their self.manifest postconditions at plan time.
- OpenTofu 1.12 (PR #3897) removed pending plan changes for ephemeral resources, so all three renders and both
  postconditions execute at plan time and unchanged plans converge to "No changes".

This test enforces the contract offline using the real pinned OpenTofu 1.12 binary and real pinned aws/helm providers:
1. infra/cell-addons/main.tf keeps required_version >= 1.12.0, validate = false, zero depends_on, and all security
   postconditions on data.helm_template.{argocd,external_secrets}; cilium.tf keeps validate = false and zero depends_on
   on data.helm_template.cilium.
2. Real `tofu graph -type=plan` on an isolated copy of tracked infra/ files confirms zero managed-resource ancestors for
   data.helm_template.{argocd,external_secrets,cilium}.
3. Real `tofu plan` (locked against infra/cell-addons/.terraform.lock.hcl with ephemeral.aws_ecr_authorization_token
   feeding provider "helm" + data.aws_eks_cluster) proves steady-state `plan -detailed-exitcode` exits 0 ("No changes"),
   plans with an unrelated managed-resource update still read both templates at plan time, and manifest violations fail
   closed at plan time (rc=1, postcondition failed).
"""

import base64
import http.server
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
MAIN_TF = HERE / "main.tf"
CILIUM_TF = HERE / "cilium.tf"
LOCKFILE = HERE / ".terraform.lock.hcl"
OBJECTS_CHART = HERE / "objects"

sys.path.insert(0, str(HERE))
import karpenter_drain_test as kdt  # noqa: E402


def toolchain_dir():
    return pathlib.Path(
        subprocess.run(
            [sys.executable, str(ROOT / "tools/toolchain/fetch.py"), "--dir"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    )


def clean_tofu_env(tc_dir, scratch_dir):
    cache_dir = pathlib.Path(os.environ.get("TF_PLUGIN_CACHE_DIR") or str(tc_dir.parent / "plugins"))
    cache_dir.mkdir(parents=True, exist_ok=True)
    helm_base = pathlib.Path(scratch_dir) / "helm"
    for sub in ("config", "cache", "data"):
        (helm_base / sub).mkdir(parents=True, exist_ok=True)
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("TF_", "TG_", "TERRAGRUNT_", "AWS_", "HELM_", "KUBE"))
    }
    env.update(
        {
            "TF_IN_AUTOMATION": "1",
            "TF_PLUGIN_CACHE_DIR": str(cache_dir),
            "AWS_CONFIG_FILE": os.devnull,
            "AWS_SHARED_CREDENTIALS_FILE": os.devnull,
            "AWS_EC2_METADATA_DISABLED": "true",
            "AWS_IGNORE_CONFIGURED_ENDPOINT_URLS": "true",
            "HELM_CONFIG_HOME": str(helm_base / "config"),
            "HELM_CACHE_HOME": str(helm_base / "cache"),
            "HELM_DATA_HOME": str(helm_base / "data"),
            "PATH": f"{tc_dir / 'bin'}:{env.get('PATH', '')}",
        }
    )
    return env, cache_dir


def parse_provider_versions(main_tf_text):
    """Read pinned aws and helm versions directly from infra/cell-addons/main.tf."""
    code = kdt.strip_comments(main_tf_text)
    tf_block = kdt.extract_block(code, r"terraform\s*\{")
    req_block = kdt.extract_block(tf_block or "", r"required_providers\s*\{") or ""
    versions = {}
    for name in ("aws", "helm", "kubernetes"):
        m = re.search(rf'\b{name}\s*=\s*\{{[^}}]*version\s*=\s*"([^"]+)"', req_block)
        if m:
            versions[name] = m.group(1)
    return versions


def extract_lockfile_stanzas(lockfile_text, sources):
    """Extract exact provider stanzas for the requested registry sources from .terraform.lock.hcl."""
    parts = []
    for src in sources:
        header = rf'provider\s+"{re.escape(src)}"\s*\{{'
        body = kdt.extract_block(lockfile_text, header)
        if body is None:
            raise AssertionError(f"provider {src!r} missing from {LOCKFILE}")
        parts.append(f'provider "{src}" {{{body}}}\n')
    return "\n".join(parts)


def providers_cached(cache_dir, providers):
    """Return True when every (source, version) has a binary cached under cache_dir."""
    for src, ver in providers:
        ver_dir = cache_dir / src / ver
        if not ver_dir.is_dir() or not any(p.is_file() for p in ver_dir.rglob("terraform-provider-*")):
            return False
    return True


def init_args(cache_dir, providers):
    args = ["init", "-input=false", "-lockfile=readonly", "-no-color"]
    if providers_cached(cache_dir, providers):
        args.append(f"-plugin-dir={cache_dir}")
    return args


def copy_tracked_infra(dest):
    """Copy only git-tracked files under infra/ so gitignored local manifests/accounts/plans are never copied."""
    out = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z", "--", "infra"],
        check=True,
        capture_output=True,
    ).stdout
    for rel in filter(None, out.decode("utf-8").split("\0")):
        src = ROOT / rel
        if src.is_file():
            dst = dest / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)


class _MockAWSHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        if length:
            self.rfile.read(length)
        tok = base64.b64encode(b"AWS:offline-test-token").decode("ascii")
        body = json.dumps(
            {
                "authorizationData": [
                    {
                        "authorizationToken": tok,
                        "expiresAt": 1999999999,
                        "proxyEndpoint": "https://999988887777.dkr.ecr.eu-central-1.amazonaws.com",
                    }
                ]
            }
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/x-amz-json-1.1")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        ca = base64.b64encode(b"-----BEGIN CERTIFICATE-----\nTEST\n-----END CERTIFICATE-----\n").decode("ascii")
        body = json.dumps(
            {
                "cluster": {
                    "name": "nordwind",
                    "arn": "arn:aws:eks:eu-central-1:999988887777:cluster/nordwind",
                    "createdAt": 1700000000.0,
                    "version": "1.32",
                    "endpoint": "https://example.eks.amazonaws.com",
                    "roleArn": "arn:aws:iam::999988887777:role/eks",
                    "status": "ACTIVE",
                    "certificateAuthority": {"data": ca},
                    "platformVersion": "eks.1",
                    "resourcesVpcConfig": {
                        "subnetIds": ["subnet-1"],
                        "securityGroupIds": ["sg-1"],
                        "clusterSecurityGroupId": "sg-2",
                        "vpcId": "vpc-1",
                        "endpointPublicAccess": False,
                        "endpointPrivateAccess": True,
                        "publicAccessCidrs": [],
                    },
                    "identity": {
                        "oidc": {
                            "issuer": "https://oidc.eks.eu-central-1.amazonaws.com/id/EXAMPLE0000000000000000000000000"
                        }
                    },
                    "logging": {"clusterLogging": []},
                    "tags": {},
                }
            }
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _parse_dot_edges(dot_text):
    """Parse directed edges `"src" -> "dst"` from OpenTofu DOT output, handling escaped quotes."""
    edges = []
    node_re = r'"((?:[^"\\]|\\.)*)"'
    for m in re.finditer(rf"{node_re}\s*->\s*{node_re}", dot_text):
        src = m.group(1).replace('\\"', '"')
        dst = m.group(2).replace('\\"', '"')
        edges.append((src, dst))
    return edges


class HelmTemplatePlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tc_dir = toolchain_dir()
        cls.tofu = str(cls.tc_dir / "bin" / "tofu")
        if not pathlib.Path(cls.tofu).is_file():
            cls.tofu = kdt.toolchain_bin("tofu")
        cls.tmp = tempfile.mkdtemp(prefix="helm-template-plan-test-")
        cls.env, cls.cache_dir = clean_tofu_env(cls.tc_dir, cls.tmp)
        cls.versions = parse_provider_versions(MAIN_TF.read_text(encoding="utf-8"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_required_version_and_postconditions_intact(self):
        """main.tf requires OpenTofu >= 1.12.0 and keeps all plan-time security postconditions intact."""
        code = kdt.strip_comments(MAIN_TF.read_text(encoding="utf-8"))
        tf_block = kdt.extract_block(code, r"terraform\s*\{")
        self.assertIsNotNone(tf_block)
        ver_m = re.search(r'required_version\s*=\s*">=\s*([0-9]+)\.([0-9]+)\.([0-9]+)"', tf_block)
        self.assertIsNotNone(ver_m, f"expected >= 1.12.0 required_version in main.tf, got:\n{tf_block}")
        self.assertGreaterEqual(tuple(int(ver_m.group(i)) for i in (1, 2, 3)), (1, 12, 0))

        argocd = kdt.extract_block(code, r'data\s+"helm_template"\s+"argocd"\s*\{')
        self.assertIsNotNone(argocd)
        self.assertRegex(argocd, r"\bvalidate\s*=\s*false\b")
        self.assertNotRegex(argocd, r"\bdepends_on\s*=")
        self.assertIn("regexall(local.bild, self.manifest)", argocd)
        self.assertIn("contains(local.argocd_images, m[0])", argocd)
        self.assertIn("regexall(local.art, self.manifest)", argocd)
        self.assertIn("contains(local.argocd_kinds, m[0])", argocd)
        self.assertIn("regexall(local.aussen, self.manifest)", argocd)

        eso = kdt.extract_block(code, r'data\s+"helm_template"\s+"external_secrets"\s*\{')
        self.assertIsNotNone(eso)
        self.assertRegex(eso, r"\bvalidate\s*=\s*false\b")
        self.assertNotRegex(eso, r"\bdepends_on\s*=")
        self.assertIn("regexall(local.bild, self.manifest)", eso)
        self.assertIn("regexall(local.aussen, self.manifest)", eso)
        for kind in ("clustersecretstores", "clusterexternalsecrets", "clusterpushsecrets", "clustergenerators"):
            self.assertIn(kind, eso)

        cilium_code = kdt.strip_comments(CILIUM_TF.read_text(encoding="utf-8"))
        cilium = kdt.extract_block(cilium_code, r'data\s+"helm_template"\s+"cilium"\s*\{')
        self.assertIsNotNone(cilium)
        self.assertRegex(cilium, r"\bvalidate\s*=\s*false\b")
        self.assertNotRegex(cilium, r"\bdepends_on\s*=")

    def test_real_plan_graph_has_no_managed_resource_ancestors(self):
        """Real `tofu graph -type=plan` on infra/cell-addons has zero managed resources upstream of any helm_template."""
        work = pathlib.Path(tempfile.mkdtemp(dir=self.tmp, prefix="graph-"))
        copy_tracked_infra(work)
        cell_addons = work / "infra" / "cell-addons"
        main_tf = cell_addons / "main.tf"
        stripped_text, replaced = re.subn(r'backend\s+"s3"\s*\{[^}]*\}', "", main_tf.read_text(encoding="utf-8"))
        self.assertEqual(replaced, 1, "expected exactly one backend \"s3\" block in infra/cell-addons/main.tf")
        main_tf.write_text(stripped_text, encoding="utf-8")

        all_providers = [
            (f"registry.opentofu.org/hashicorp/{name}", self.versions[name])
            for name in ("aws", "helm", "kubernetes")
        ]
        init = subprocess.run(
            [self.tofu, *init_args(self.cache_dir, all_providers)],
            cwd=cell_addons,
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(init.returncode, 0, init.stdout + init.stderr)

        env_ws = dict(self.env, TF_WORKSPACE="nordwind")
        graph = subprocess.run(
            [self.tofu, "graph", "-type=plan"],
            cwd=cell_addons,
            env=env_ws,
            capture_output=True,
            text=True,
        )
        self.assertEqual(graph.returncode, 0, graph.stdout + graph.stderr)

        adj = {}
        for src, dst in _parse_dot_edges(graph.stdout):
            adj.setdefault(src, []).append(dst)

        allowed_prefixes = ("data.", "ephemeral.", "local.", "var.", "provider[")
        for target in (
            "[root] data.helm_template.argocd (expand)",
            "[root] data.helm_template.external_secrets (expand)",
            "[root] data.helm_template.cilium (expand)",
        ):
            self.assertIn(target, adj, f"{target} missing from plan graph")
            seen, stack = set(), [target]
            while stack:
                node = stack.pop()
                for nxt in adj.get(node, ()):
                    if nxt not in seen:
                        seen.add(nxt)
                        stack.append(nxt)
            self.assertIn("[root] ephemeral.aws_ecr_authorization_token.registry (expand)", seen)
            for anc in sorted(seen):
                stripped = anc.removeprefix("[root] ")
                self.assertTrue(
                    stripped.startswith(allowed_prefixes),
                    f"{target} transitively depends on managed/unexpected node {anc}",
                )

    def test_pinned_tofu_reads_and_enforces_postconditions_at_plan(self):
        """Real pinned OpenTofu 1.12 + locked aws/helm providers read postcondition-bearing helm_template at plan."""
        aws_ver = self.versions["aws"]
        helm_ver = self.versions["helm"]
        used_providers = [
            ("registry.opentofu.org/hashicorp/aws", aws_ver),
            ("registry.opentofu.org/hashicorp/helm", helm_ver),
        ]

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockAWSHandler)
        port = srv.server_address[1]
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            work = pathlib.Path(tempfile.mkdtemp(dir=self.tmp, prefix="plan-"))
            shutil.copytree(OBJECTS_CHART, work / "chart")
            (work / ".terraform.lock.hcl").write_text(
                extract_lockfile_stanzas(
                    LOCKFILE.read_text(encoding="utf-8"),
                    [src for src, _ in used_providers],
                ),
                encoding="utf-8",
            )
            (work / "main.tf").write_text(
                f"""
terraform {{
  required_version = ">= 1.12.0"
  required_providers {{
    aws  = {{ source = "hashicorp/aws", version = "{aws_ver}" }}
    helm = {{ source = "hashicorp/helm", version = "{helm_ver}" }}
  }}
}}

variable "svc_type" {{
  type    = string
  default = "ClusterIP"
}}

variable "eso_crd_name" {{
  type    = string
  default = "secretstores.external-secrets.io"
}}

variable "anchor_input" {{
  type    = string
  default = "v1"
}}

provider "aws" {{
  region                      = "eu-central-1"
  access_key                  = "test"
  secret_key                  = "test"
  skip_credentials_validation = true
  skip_metadata_api_check     = true
  skip_requesting_account_id  = true
  endpoints {{
    ecr = "http://127.0.0.1:{port}"
    eks = "http://127.0.0.1:{port}"
  }}
}}

data "aws_eks_cluster" "cell" {{
  name = "nordwind"
  lifecycle {{
    postcondition {{
      condition     = !self.vpc_config[0].endpoint_public_access
      error_message = "private endpoint required"
    }}
  }}
}}

ephemeral "aws_ecr_authorization_token" "registry" {{}}

provider "helm" {{
  kubernetes = {{
    host                   = "https://127.0.0.1:6443"
    tls_server_name        = trimprefix(data.aws_eks_cluster.cell.endpoint, "https://")
    cluster_ca_certificate = base64decode(data.aws_eks_cluster.cell.certificate_authority[0].data)
    token                  = ephemeral.aws_ecr_authorization_token.registry.password
    insecure               = false
  }}
}}

locals {{
  aussen = "(?m)^[ \\\\t]*type:[ \\\\t]*\\"?(LoadBalancer|NodePort)\\"?[ \\\\t]*$"
  argocd_vals = [yamlencode({{
    objects = [{{
      apiVersion = "v1"
      kind       = "Service"
      metadata   = {{ name = "argocd-metrics", namespace = "argocd" }}
      spec       = {{ type = var.svc_type }}
    }}]
  }})]
  eso_vals = [yamlencode({{
    objects = [{{
      apiVersion = "apiextensions.k8s.io/v1"
      kind       = "CustomResourceDefinition"
      metadata   = {{ name = var.eso_crd_name }}
    }}]
  }})]
}}

data "helm_template" "argocd" {{
  name         = "argocd"
  namespace    = "argocd"
  chart        = "${{path.module}}/chart"
  values       = local.argocd_vals
  validate     = false
  kube_version = data.aws_eks_cluster.cell.version

  lifecycle {{
    postcondition {{
      condition     = length(regexall(local.aussen, self.manifest)) == 0
      error_message = "no LoadBalancer or NodePort Service"
    }}
  }}
}}

data "helm_template" "external_secrets" {{
  count        = 1
  name         = "external-secrets"
  namespace    = "external-secrets"
  chart        = "${{path.module}}/chart"
  values       = local.eso_vals
  validate     = false
  kube_version = data.aws_eks_cluster.cell.version

  lifecycle {{
    postcondition {{
      condition = length(regexall(local.aussen, self.manifest)) == 0 && length(regexall(
        "(?m)^[ \\\\t]*name:[ \\\\t]*(clustersecretstores|clusterexternalsecrets|clusterpushsecrets|clustergenerators\\\\.generators)\\\\.external-secrets\\\\.io[ \\\\t]*$",
        self.manifest,
      )) == 0
      error_message = "no cluster-wide ESO CRD"
    }}
  }}
}}

resource "terraform_data" "anchor" {{
  input = var.anchor_input
}}
""",
                encoding="utf-8",
            )

            def run_tofu(*args):
                return subprocess.run(
                    [self.tofu, *args],
                    cwd=work,
                    env=self.env,
                    capture_output=True,
                    text=True,
                )

            init = run_tofu(*init_args(self.cache_dir, used_providers))
            self.assertEqual(init.returncode, 0, init.stdout + init.stderr)

            ap = run_tofu("apply", "-auto-approve", "-input=false", "-no-color")
            self.assertEqual(ap.returncode, 0, ap.stdout + ap.stderr)

            # 1. Steady-state plan: zero diff (-detailed-exitcode == 0), zero deferred reads.
            steady = run_tofu("plan", "-detailed-exitcode", "-input=false", "-no-color")
            self.assertEqual(steady.returncode, 0, steady.stdout + steady.stderr)
            self.assertIn("No changes. Your infrastructure matches the configuration.", steady.stdout)
            self.assertNotIn("will be read during apply", steady.stdout)
            self.assertNotIn("depends on a resource or a module with changes pending", steady.stdout)

            # 2. Plan with an unrelated managed-resource update: both renders still read at plan time.
            update = run_tofu("plan", "-input=false", "-no-color", "-var=anchor_input=v2")
            self.assertEqual(update.returncode, 0, update.stdout + update.stderr)
            self.assertIn("data.helm_template.argocd: Read complete", update.stdout)
            self.assertIn("data.helm_template.external_secrets[0]: Read complete", update.stdout)
            self.assertNotIn("will be read during apply", update.stdout)

            # 3. Manifest postcondition violations fail closed at plan time (never deferred to apply).
            bad_svc = run_tofu("plan", "-input=false", "-no-color", "-var=svc_type=LoadBalancer")
            self.assertEqual(bad_svc.returncode, 1, bad_svc.stdout + bad_svc.stderr)
            self.assertIn("no LoadBalancer or NodePort Service", bad_svc.stdout + bad_svc.stderr)

            bad_crd = run_tofu("plan", "-input=false", "-no-color", "-var=eso_crd_name=clustersecretstores.external-secrets.io")
            self.assertEqual(bad_crd.returncode, 1, bad_crd.stdout + bad_crd.stderr)
            self.assertIn("no cluster-wide ESO CRD", bad_crd.stdout + bad_crd.stderr)
        finally:
            srv.shutdown()
            srv.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
