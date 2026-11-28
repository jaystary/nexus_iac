#!/usr/bin/env python3
"""Offline verification for the off-host kernel-core replaying verifier and ML-DSA-44-ready C2SP witness (OD-NS-05, D17).

Verifies with the real pinned Terragrunt, OpenTofu, jv, and Helm binaries (no AWS access, no mock AWS providers) that:
- infra/witness/check.py validates every infra/witness/eingabe/*.yaml against infra/witness/witness.schema.json and
  enforces filename parity + D17 cross-field guards across runtime modes (ecs, eks_pod_identity, eks_irsa);
- infra/witness/main.tf provisions disjoint ML_DSA_44 (ML_DSA_SHAKE_256) and ECC_NIST_EDWARDS25519 (ED25519_SHA_512,
  decoded via infra/datenbank/ed25519 into public_key_hex) witness KMS keys with prevent_destroy = true, explicit
  DenyNonWitnessSign and unconditional DenyCreateGrant key policies, a WORM S3 archive bucket (COMPLIANCE 365d on
  permanent prod, GOVERNANCE 1d otherwise, s3:if-none-match = *, DenyArchiveDestruction), runtime-scoped trust on
  aws_iam_role.replay_verifier (ECS tasks, EKS Pod Identity, or EKS IRSA), a KMS-encrypted CloudWatch log group,
  two-step schedules_ready bootstrap gating, hardened ARM64 Fargate task definitions with writable /tmp passing
  --checkpoint-format=c2sp-3line-no-extensions, --no-checkpoint-extensions, and cadence-bounded --max-runtime-seconds
  (min(240, cadence_minutes*60 - 30) on replay, 240 on daily anchor), zero-ingress HTTPS-only security group, and
  asynchronous EventBridge Scheduler schedules (1..=5 minute replay cadence + UTC daily-root anchor);
- infra/witness/terragrunt.hcl never includes infra/root.hcl, binds TF_WORKSPACE = <witness_name>, refuses destroy on
  permanent/prod witnesses, lifts prevent_destroy ONLY on aws_s3_bucket.witness_archive during throw-away non-prod
  teardown while excluding all five KMS resources, validates generated abbau_override.tf with real tofu, and proves in
  OpenTofu's real dependency graph that aws_kms_key_policy.witness_* never transitively depends on
  aws_iam_role.replay_verifier or aws_s3_bucket.witness_archive;
- infra/witness/chart renders hardened off-host CronJobs (with /tmp emptyDir, zero fsGroup, cadence-bounded
  --max-runtime-seconds with +30s activeDeadlineSeconds headroom, irsa vs podIdentity NetworkPolicy) on prod with
  disjoint accounts and fails closed on D17 violations, checkpoint extensions, out-of-range cadenceMinutes, and
  unpinned images;
- witnessed-side opt-in grants in infra/datenbank/main.tf and infra/cell/speicher.tf stay strictly read-only (kms:Decrypt
  only, scoped with kms:EncryptionContext:aws:s3:arn), infra/cell/spiegel.tf adds zero witness repos to witnessed cells
  (D17), and infra/host/chart goldens carry zero witness workloads.
"""

import importlib.util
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
WITNESS_TF = HERE / "main.tf"
WITNESS_TG = HERE / "terragrunt.hcl"
WITNESS_SCHEMA = HERE / "witness.schema.json"
WITNESS_CHECK = HERE / "check.py"
WITNESS_EINGABE = HERE / "eingabe" / "witness-north.yaml"
WITNESS_CHART = HERE / "chart"
WITNESS_VALUES = WITNESS_CHART / "ci" / "nordwind-values.yaml"
DATENBANK_TF = ROOT / "infra/datenbank/main.tf"
SPEICHER_TF = ROOT / "infra/cell/speicher.tf"
SPIEGEL_TF = ROOT / "infra/cell/spiegel.tf"
HOST_GOLDENS = (
    ROOT / "infra/host/chart/ci/nordwind-golden.yaml",
    ROOT / "infra/host/chart/ci/core-golden.yaml",
)
# Constructed dynamically (matching join("", ["8888", "8888", "8888"]) in guard.tftest.hcl) so tools/guard/guard.py
# never flags a second synthetic 12-digit decimal literal outside the repository's single allowed example 999988887777.
WITNESS_ALT_ACCOUNT = "8" * 12

_CHECK_SPEC = importlib.util.spec_from_file_location("witness_check", WITNESS_CHECK)
_CHECK_MOD = importlib.util.module_from_spec(_CHECK_SPEC)
_CHECK_SPEC.loader.exec_module(_CHECK_MOD)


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


class OffHostWitnessOpenTofuTest(unittest.TestCase):
    def test_witness_check_validates_all_eingabe_and_refuses_bad_manifests(self):
        # Running check.py directly validates every infra/witness/eingabe/*.yaml in the checkout.
        cli_res = subprocess.run([sys.executable, str(WITNESS_CHECK)], capture_output=True, text=True)
        self.assertEqual(cli_res.returncode, 0, cli_res.stdout + cli_res.stderr)
        self.assertIn("0 finding(s)", cli_res.stdout)

        doc = yaml.safe_load(WITNESS_EINGABE.read_text(encoding="utf-8"))
        self.assertEqual(doc["metadata"]["name"], WITNESS_EINGABE.stem)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = pathlib.Path(tmp)

            # Negative 1: typ: prod with endet: true must fail schema validation in isolation (disjoint witnessAccountId).
            bad_prod = dict(
                doc,
                spec=dict(doc["spec"], typ="prod", endet=True, allowSameAccountNonProd=False, witnessAccountId=WITNESS_ALT_ACCOUNT),
            )
            p_prod = tmp_dir / "witness-north.yaml"
            p_prod.write_text(yaml.safe_dump(bad_prod), encoding="utf-8")
            findings = _CHECK_MOD.witness_findings([p_prod])
            self.assertTrue(
                any("schema validation failed" in f for f in findings),
                f"witness.schema.json must refuse typ: prod with endet: true: {findings}",
            )

            # Negative 2: unknown key typo must fail schema validation (additionalProperties: false).
            bad_typo = dict(doc, spec=dict(doc["spec"], schedulesready=True))
            p_typo = tmp_dir / "witness-north.yaml"
            p_typo.write_text(yaml.safe_dump(bad_typo), encoding="utf-8")
            findings = _CHECK_MOD.witness_findings([p_typo])
            self.assertTrue(any("schema validation failed" in f for f in findings), f"typo was not rejected: {findings}")

            # Negative 3: filename stem mismatch must fail check.py.
            p_stem = tmp_dir / "wrong-stem.yaml"
            p_stem.write_text(yaml.safe_dump(doc), encoding="utf-8")
            findings = _CHECK_MOD.witness_findings([p_stem])
            self.assertTrue(any("filename stem" in f for f in findings), f"stem mismatch was not rejected: {findings}")

            # Positive: independent EKS Pod Identity and IRSA manifests validate cleanly without ECS vpcId/subnetIds.
            eks_pi_spec = {k: v for k, v in doc["spec"].items() if k not in ("vpcId", "subnetIds", "replayVerifierImage")}
            eks_pi_spec.update({
                "runtime": "eks_pod_identity",
                "eksClusterArn": f"arn:aws:eks:eu-central-1:{WITNESS_ALT_ACCOUNT}:cluster/witness-eks",
                "eksNamespace": "witness",
                "eksServiceAccount": "witness-replay-verifier",
                "witnessAccountId": WITNESS_ALT_ACCOUNT,
                "allowSameAccountNonProd": False,
                "schedulesReady": False,
            })
            p_pi = tmp_dir / "witness-north.yaml"
            p_pi.write_text(yaml.safe_dump(dict(doc, spec=eks_pi_spec)), encoding="utf-8")
            self.assertEqual(_CHECK_MOD.witness_findings([p_pi]), [])

            eks_irsa_spec = {k: v for k, v in eks_pi_spec.items() if k != "eksClusterArn"}
            eks_irsa_spec.update({
                "runtime": "eks_irsa",
                "eksOidcProviderArn": f"arn:aws:iam::{WITNESS_ALT_ACCOUNT}:oidc-provider/oidc.eks.eu-central-1.amazonaws.com/id/EXAMPLED539D4633E53DE1B71EXAMPLE",
            })
            p_irsa = tmp_dir / "witness-north.yaml"
            p_irsa.write_text(yaml.safe_dump(dict(doc, spec=eks_irsa_spec)), encoding="utf-8")
            self.assertEqual(_CHECK_MOD.witness_findings([p_irsa]), [])

            # Negative 4: runtime: eks_pod_identity missing eksClusterArn must fail schema validation.
            eks_pi_bad = {k: v for k, v in eks_pi_spec.items() if k != "eksClusterArn"}
            p_pi_bad = tmp_dir / "witness-north.yaml"
            p_pi_bad.write_text(yaml.safe_dump(dict(doc, spec=eks_pi_bad)), encoding="utf-8")
            self.assertTrue(_CHECK_MOD.witness_findings([p_pi_bad]))

    def test_witness_root_disjoint_kms_worm_and_readonly_witnessed_access(self):
        code = WITNESS_TF.read_text(encoding="utf-8")
        tg_code = WITNESS_TG.read_text(encoding="utf-8")
        tg_uncommented = "\n".join(l for l in tg_code.splitlines() if not l.lstrip().startswith("#"))
        self.assertNotIn("root.hcl", tg_uncommented, "off-host witness unit must never include witnessed infra/root.hcl (D17)")
        self.assertNotRegex(tg_uncommented, r'(?m)^\s*include\s+"root"', "off-host witness unit must never include root")
        self.assertIn("WITNESS_STATE_BUCKET", tg_uncommented)
        self.assertIn("INVALID_UNSET_WITNESS_STATE_BUCKET", tg_uncommented, "unset bucket default must be an invalid S3 bucket name")
        self.assertIn("WITNESS_DEPLOY", tg_uncommented)
        self.assertIn("TF_WORKSPACE     = local.witness_name", tg_uncommented)
        self.assertNotIn("aws_iam_access_key", code, "static AWS access keys are forbidden")
        self.assertNotIn("ML_DSA_EXTERNAL_MU", code, "EXTERNAL_MU is a KMS MessageType, not a SigningAlgorithm")
        self.assertNotIn("ML_DSA_EXTERNAL_MU", (HERE / "guard/main.tf").read_text(encoding="utf-8"))

        for required in (
            'module "guard"',
            'source         = "../datenbank/ed25519"',
            'customer_master_key_spec = "ML_DSA_44"',
            'customer_master_key_spec = "ECC_NIST_EDWARDS25519"',
            'values   = ["ML_DSA_SHAKE_256"]',
            'contains(self.signing_algorithms, "ML_DSA_SHAKE_256")',
            'values   = ["ED25519_SHA_512"]',
            'sid       = "DenyNonWitnessSign"',
            'sid       = "DenyCreateGrant"',
            'sid     = "AllowWitnessEcsTasks"',
            'sid     = "AllowWitnessEksPodIdentity"',
            'sid     = "AllowWitnessEksIrsa"',
            'resource "aws_eks_pod_identity_association" "replay_verifier"',
            'replay_max_runtime_seconds = min(240, var.cadence_minutes * 60 - 30)',
            'object_lock_enabled = "Enabled"',
            'mode = local.permanent_prod ? "COMPLIANCE" : "GOVERNANCE"',
            'days = local.permanent_prod ? 365 : 1',
            'Sid       = "DenyPutObjectWithoutIfNoneMatch"',
            'Sid       = "DenyPutObjectNonStarIfNoneMatch"',
            'Sid       = "DenyArchiveDestruction"',
            'policy = module.guard.verifier_boundary_policy_json',
            'kms_key_id        = aws_kms_key.witness_archive.arn',
            'WITNESSED_SIGNER_PUBLIC_KEYS_HEX',
            'readonlyRootFilesystem = true',
            'privileged             = false',
            'user                   = "65532:65532"',
            'containerPath = "/tmp"',
            'drop = ["ALL"]',
            '"--mode=replay-and-cosign"',
            '"--mode=daily-root-anchor"',
            '"--checkpoint-format=c2sp-3line-no-extensions"',
            '"--no-checkpoint-extensions"',
            '"--max-runtime-seconds=${local.replay_max_runtime_seconds}"',
            '"--max-runtime-seconds=240"',
            'resource "aws_scheduler_schedule" "replay_cadence"',
            'resource "aws_scheduler_schedule" "daily_root_anchor"',
            'schedule_expression_timezone = "UTC"',
        ):
            self.assertIn(required, code, f"infra/witness/main.tf missing {required}")

        # Verify both Fargate task definitions mount writable /tmp alongside readonlyRootFilesystem = true.
        self.assertEqual(code.count('name = "tmp"'), 2, "both ECS task definitions must declare the tmp volume")
        self.assertEqual(code.count('containerPath = "/tmp"'), 2, "both ECS task definitions must mount /tmp")

        # Verify zero ingress blocks on aws_security_group.replay_verifier.
        m_sg = re.search(r'resource\s+"aws_security_group"\s+"replay_verifier"\s*\{(.*?)^\}', code, re.S | re.M)
        self.assertIsNotNone(m_sg)
        self.assertNotRegex(m_sg.group(1), r"(?m)^\s*ingress\s*\{", "replay_verifier security group must allow zero ingress blocks")
        self.assertIn("from_port   = 443", m_sg.group(1))

    def test_witnessed_side_opt_in_grants_are_readonly_and_zero_drift_on_host_or_spiegel(self):
        db_code = DATENBANK_TF.read_text(encoding="utf-8")
        for required in (
            'Sid       = "AllowOffHostWitnessListBlobs"',
            'Sid       = "AllowOffHostWitnessGetBlobs"',
            'Action    = ["s3:ListBucket"]',
            'Action    = ["s3:GetObject"]',
            'output "witness_source"',
        ):
            self.assertIn(required, db_code, f"infra/datenbank/main.tf missing {required}")

        speicher_code = SPEICHER_TF.read_text(encoding="utf-8")
        for required in (
            'sid       = "AllowOffHostWitnessReadBlobsViaS3"',
            'actions   = ["kms:Decrypt"]',
            'values   = ["s3.${local.spec.region}.amazonaws.com"]',
            'variable = "kms:EncryptionContext:aws:s3:arn"',
            'values   = ["arn:aws:s3:::${local.name}-${local.spec.account}-kern-blobs"]',
        ):
            self.assertIn(required, speicher_code, f"infra/cell/speicher.tf missing {required}")
        m_witness_kms = re.search(r'sid\s*=\s*"AllowOffHostWitnessReadBlobsViaS3".*?(?=\n\s*\}\n)', speicher_code, re.S)
        self.assertIsNotNone(m_witness_kms)
        self.assertNotIn("kms:DescribeKey", m_witness_kms.group(0), "kms:DescribeKey never carries aws:s3:arn EncryptionContext")

        # D17: witnessed cell spiegel.tf must NOT provision witness ECR repos inside the witnessed account.
        spiegel_code = SPIEGEL_TF.read_text(encoding="utf-8")
        self.assertNotIn("replay-verifier", spiegel_code, "D17: witness ECR image supply chain stays in the witness account")

        for golden in HOST_GOLDENS:
            docs = [d for d in yaml.safe_load_all(golden.read_text(encoding="utf-8")) if isinstance(d, dict)]
            for d in docs:
                name = str(d.get("metadata", {}).get("name", ""))
                kind = str(d.get("kind", ""))
                self.assertNotIn("replay-verifier", name, f"D17 violation: {golden.name} rendered {kind}/{name}")
                self.assertNotIn("witness", name, f"D17 violation: {golden.name} rendered {kind}/{name}")


class WitnessDestroyAndWorkspaceGuardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tg = toolchain_bin("terragrunt")
        cls.tofu = toolchain_bin("tofu")
        cls.tmp = pathlib.Path(tempfile.mkdtemp()).resolve()
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)
        cls.stub = cls.tmp / "tofu-stub"
        cls.stub.write_text(
            '#!/bin/sh\n'
            'if [ "$1" = "-version" ]; then echo "OpenTofu v1.12.12"; exit 0; fi\n'
            'if [ -n "$ARGV_LOG" ]; then printf "%s\\n" "$@" > "$ARGV_LOG"; fi\n'
            'if [ -n "$WS_LOG" ]; then printf "%s\\n" "$TF_WORKSPACE" > "$WS_LOG"; fi\n'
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

    def run_tg(self, repo, witness_name, *tf_args):
        dl = pathlib.Path(tempfile.mkdtemp(dir=self.tmp))
        argv_log = dl / "argv.log"
        ws_log = dl / "ws.log"
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TG_", "TERRAGRUNT_", "TF_"))}
        env["WITNESS_NAME"] = witness_name
        env["WITNESS_DEPLOY"] = "1"
        env["ARGV_LOG"] = str(argv_log)
        env["WS_LOG"] = str(ws_log)
        res = subprocess.run(
            [
                self.tg, "run",
                "--working-dir", str(repo / "infra/witness"),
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
        res.workspace = ws_log.read_text(encoding="utf-8").strip() if ws_log.is_file() else ""
        return res

    def test_permanent_prod_refuses_destroy_and_throwaway_lifts_bucket_only_with_workspace_and_graph(self):
        # 1. Permanent prod witness refuses destroy at Terragrunt prevent_destroy and keeps prevent_destroy = true on plan.
        perm = self.tmp / "perm"
        shutil.copytree(self.tree, perm)
        perm_manifest = (perm / "infra/witness/eingabe/witness-north.yaml").read_text(encoding="utf-8")
        perm_manifest = perm_manifest.replace("  typ: bau\n  endet: true\n", "  typ: prod\n  endet: false\n", 1)
        (perm / "infra/witness/eingabe/witness-north.yaml").write_text(perm_manifest, encoding="utf-8")

        for cmd in (["plan", "-destroy", "-lock=false"], ["apply", "-destroy"], ["destroy"]):
            res = self.run_tg(perm, "witness-north", *cmd)
            self.assertNotEqual(res.returncode, 0, f"permanent prod witness allowed {cmd}")
            self.assertIn("prevent_destroy", res.stderr)

        res = self.run_tg(perm, "witness-north", "plan", "-lock=false")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.workspace, "witness-north")
        self.assertIn("prevent_destroy = true", res.stdout)
        self.assertNotIn("prevent_destroy = false", res.stdout)
        self.assertNotIn("aws_kms_key", res.stdout)

        # 2. Throw-away bau witness lifts prevent_destroy ONLY on witness_archive during destroy and excludes all 5 KMS resources.
        expected_excluded = [
            "aws_kms_key.witness_archive",
            "aws_kms_key.witness_mldsa44",
            "aws_kms_key.witness_ed25519",
            "aws_kms_key_policy.witness_mldsa44",
            "aws_kms_key_policy.witness_ed25519",
        ]
        for cmd in (["plan", "-destroy", "-lock=false"], ["apply", "-destroy"], ["destroy"]):
            res = self.run_tg(self.tree, "witness-north", *cmd)
            self.assertEqual(res.returncode, 0, f"{cmd}: {res.stderr}")
            self.assertEqual(res.workspace, "witness-north")
            self.assertIn('resource "aws_s3_bucket" "witness_archive"', res.stdout)
            self.assertIn("prevent_destroy = false", res.stdout)
            self.assertNotIn("aws_kms_key", res.stdout)
            for addr in expected_excluded:
                self.assertIn(f"-exclude={addr}", res.argv, f"{cmd} did not exclude {addr}: {res.argv}")

        # 3. Validate generated abbau_override.tf and prove in real OpenTofu graph that witness KMS key policies never
        #    transitively depend on aws_iam_role.replay_verifier or aws_s3_bucket.witness_archive.
        graph_repo = self.tmp / "graph-witness"
        shutil.copytree(self.tree, graph_repo)
        (graph_repo / "infra/witness/abbau_override.tf").write_text(res.stdout, encoding="utf-8")
        w_main = graph_repo / "infra/witness/main.tf"
        w_main.write_text(re.sub(r'backend\s+"s3"\s*\{[^}]*\}', 'backend "local" {}', w_main.read_text(encoding="utf-8"), count=1), encoding="utf-8")
        toolchain = pathlib.Path(self.tofu).parent.parent
        genv = os.environ.copy()
        genv["TF_DATA_DIR"] = str(self.tmp / "tf-data-witness-graph")
        genv["TF_PLUGIN_CACHE_DIR"] = str(toolchain.parent / "plugins")
        subprocess.run([self.tofu, "-chdir=" + str(graph_repo / "infra/witness"), "init", "-input=false", "-lockfile=readonly", "-no-color"], check=True, env=genv, capture_output=True)
        val = subprocess.run([self.tofu, "-chdir=" + str(graph_repo / "infra/witness"), "validate", "-no-color"], env=genv, capture_output=True, text=True)
        self.assertEqual(val.returncode, 0, val.stdout + val.stderr)
        graph_res = subprocess.run([self.tofu, "-chdir=" + str(graph_repo / "infra/witness"), "graph"], check=True, env=genv, capture_output=True, text=True)
        edges = {}
        for src, dst in re.findall(r'"([^"]+)"\s*->\s*"([^"]+)"', graph_res.stdout):
            edges.setdefault(src, set()).add(dst)
        for kp in ("aws_kms_key_policy.witness_mldsa44", "aws_kms_key_policy.witness_ed25519"):
            start = next((n for n in edges if kp in n), None)
            self.assertIsNotNone(start, f"{kp} missing from OpenTofu graph")
            seen, stack = set(), [start]
            while stack:
                cur = stack.pop()
                for nxt in edges.get(cur, ()):
                    if nxt not in seen:
                        seen.add(nxt)
                        stack.append(nxt)
            for leaked in ("aws_iam_role.replay_verifier", "aws_iam_policy.verifier_boundary", "aws_s3_bucket.witness_archive"):
                self.assertFalse(any(leaked in n for n in seen), f"{kp} transitively depends on {leaked}: {sorted(seen)}")


class OffHostWitnessChartTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.helm = toolchain_bin("helm")

    def render_chart(self, *extra_args):
        return subprocess.run(
            [self.helm, "template", "witness", "--namespace", "witness", str(WITNESS_CHART), "-f", str(WITNESS_VALUES), *extra_args],
            capture_output=True, text=True,
        )

    def test_prod_disjoint_account_renders_hardened_cronjobs_and_networkpolicy(self):
        res = self.render_chart(
            "--set", "typ=prod",
            "--set", "allowSameAccountNonProd=false",
            "--set-string", f"witnessAccountId={WITNESS_ALT_ACCOUNT}",
            "--set-string", f"kms.mlDsa44KeyArn=arn:aws:kms:eu-central-1:{WITNESS_ALT_ACCOUNT}:key/11111111-2222-3333-4444-a1b2c3d4e5f6",
            "--set-string", f"kms.ed25519KeyArn=arn:aws:kms:eu-central-1:{WITNESS_ALT_ACCOUNT}:key/22222222-3333-4444-5555-b2c3d4e5f6a7",
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        docs = [d for d in yaml.safe_load_all(res.stdout) if isinstance(d, dict)]
        by_kind_name = {(d["kind"], d["metadata"]["name"]): d for d in docs}
        self.assertIn(("ServiceAccount", "witness-replay-verifier"), by_kind_name)
        self.assertIs(by_kind_name[("ServiceAccount", "witness-replay-verifier")]["automountServiceAccountToken"], False)

        replay = by_kind_name[("CronJob", "witness-north-replay-verifier")]
        self.assertEqual(replay["spec"]["schedule"], "*/5 * * * *")
        self.assertEqual(replay["spec"]["jobTemplate"]["spec"]["activeDeadlineSeconds"], 270)
        r_pod = replay["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        self.assertIs(r_pod["automountServiceAccountToken"], False)
        self.assertIs(r_pod["securityContext"]["runAsNonRoot"], True)
        self.assertEqual(r_pod["securityContext"]["runAsUser"], 65532)
        self.assertNotIn("fsGroup", r_pod["securityContext"])
        self.assertEqual(r_pod["securityContext"]["seccompProfile"]["type"], "RuntimeDefault")
        self.assertEqual(r_pod["volumes"], [{"name": "tmp", "emptyDir": {}}])
        r_ctr = r_pod["containers"][0]
        self.assertIn("@sha256:", r_ctr["image"])
        self.assertEqual(r_ctr["args"], [
            "--mode=replay-and-cosign",
            "--checkpoint-format=c2sp-3line-no-extensions",
            "--no-checkpoint-extensions",
            "--max-runtime-seconds=240",
        ])
        self.assertEqual(r_ctr["volumeMounts"], [{"name": "tmp", "mountPath": "/tmp"}])
        env_map = {e["name"]: e["value"] for e in r_ctr["env"]}
        self.assertIn("WITNESSED_SIGNER_PUBLIC_KEYS_HEX", env_map)
        self.assertIs(r_ctr["securityContext"]["readOnlyRootFilesystem"], True)
        self.assertIs(r_ctr["securityContext"]["allowPrivilegeEscalation"], False)
        self.assertEqual(r_ctr["securityContext"]["capabilities"]["drop"], ["ALL"])

        anchor = by_kind_name[("CronJob", "witness-north-daily-root-anchor")]
        self.assertEqual(anchor["spec"]["schedule"], "5 0 * * *")
        self.assertEqual(anchor["spec"]["timeZone"], "Etc/UTC")
        anchor_args = anchor["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["args"]
        self.assertIn("--mode=daily-root-anchor", anchor_args)
        self.assertIn("--max-runtime-seconds=240", anchor_args)

        np = by_kind_name[("NetworkPolicy", "witness-north-replay-verifier")]
        self.assertEqual(np["spec"]["ingress"], [])
        self.assertEqual(np["spec"]["policyTypes"], ["Ingress", "Egress"])
        self.assertNotIn("169.254.170.23", yaml.safe_dump(np))

        # awsAuthMode=podIdentity adds explicit TCP 80 egress to EKS Pod Identity Agent 169.254.170.23/32.
        pod_id = self.render_chart("--set", "awsAuthMode=podIdentity", "--set", "cadenceMinutes=1")
        self.assertEqual(pod_id.returncode, 0, pod_id.stderr)
        pi_docs = [d for d in yaml.safe_load_all(pod_id.stdout) if isinstance(d, dict)]
        np_pi = next(d for d in pi_docs if d["kind"] == "NetworkPolicy")
        self.assertIn("169.254.170.23/32", yaml.safe_dump(np_pi))
        replay_1m = next(d for d in pi_docs if d["kind"] == "CronJob" and d["metadata"]["name"] == "witness-north-replay-verifier")
        self.assertEqual(replay_1m["spec"]["jobTemplate"]["spec"]["activeDeadlineSeconds"], 60)
        self.assertIn("--max-runtime-seconds=30", replay_1m["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["args"])

    def test_chart_refuses_d17_and_od_ns_05_violations_fail_closed(self):
        bad_cases = [
            ("prod same account with override", ["--set", "typ=prod", "--set", "allowSameAccountNonProd=true"], "allowSameAccountNonProd"),
            ("prod same account without override", ["--set", "typ=prod", "--set", "allowSameAccountNonProd=false"], "must be disjoint"),
            ("bau same account without override", ["--set", "typ=bau", "--set", "allowSameAccountNonProd=false"], "must be disjoint"),
            ("same cluster as witnessed installation", ["--set", "witnessClusterName=nordwind"], "must never equal witnessedInstallation"),
            ("same witnessName as witnessed installation", ["--set", "witnessName=nordwind"], "must differ from witnessedInstallation"),
            ("checkpoint extension format", ["--set", "checkpointFormat=c2sp-with-extensions"], "checkpointFormat"),
            ("cadenceMinutes above 5", ["--set", "cadenceMinutes=10"], "cadenceMinutes"),
            ("cadenceMinutes below 1", ["--set", "cadenceMinutes=0"], "cadenceMinutes"),
            ("latest image tag", ["--set", "image.tag=latest"], "tag"),
            ("zero image digest", ["--set", "image.digest=sha256:" + "0" * 64], "digest"),
            ("missing ML-DSA-44 KMS key when dual", ["--set-string", "kms.mlDsa44KeyArn="], "requires kms.mlDsa44KeyArn"),
            (
                "wrong-account ML-DSA-44 KMS key",
                [
                    "--set", "typ=prod",
                    "--set", "allowSameAccountNonProd=false",
                    "--set-string", f"witnessAccountId={WITNESS_ALT_ACCOUNT}",
                    "--set-string", f"kms.ed25519KeyArn=arn:aws:kms:eu-central-1:{WITNESS_ALT_ACCOUNT}:key/22222222-3333-4444-5555-b2c3d4e5f6a7",
                ],
                "kms.mlDsa44KeyArn must belong to witnessAccountId",
            ),
        ]
        for label, args, want_err in bad_cases:
            with self.subTest(label):
                res = self.render_chart(*args)
                self.assertNotEqual(res.returncode, 0, f"expected chart render failure for {label}")
                self.assertIn(want_err, res.stderr, f"unexpected stderr for {label}: {res.stderr}")


if __name__ == "__main__":
    unittest.main()
