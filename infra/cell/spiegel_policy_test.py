#!/usr/bin/env python3
"""Offline IAM policy, permissions-boundary, CodeBuild isolation, and ERWARTET hash-parity guard for infra/cell/spiegel.tf (Refs #90).

Verifies with the real pinned OpenTofu binary (no AWS access, no mock AWS provider) that:
- aws_iam_role_policy.spiegel grants ECR push actions exclusively on the exact per-repository ARNs
  derived from infra/spiegel/images.txt (never *, never paket/*, never spiegel/nexus-{workspaces,v2,iac}/*);
- aws_iam_policy.spiegel_boundary shares local.spiegel_statements (including DenyOutsideCellRegion and
  narrowed ec2:CreateNetworkInterfacePermission) and explicitly denies spiegel/nexus-{workspaces,v2,iac}/*;
- aws_iam_role.spiegel scopes sts:AssumeRole to codebuild.amazonaws.com with aws:SourceAccount and
  aws:SourceArn pinned to project/<installation>-spiegel, and attaches spiegel_boundary;
- aws_codebuild_project.spiegel enforces concurrent_build_limit = 1 in aws_subnet.private[*] with an
  egress-only TCP 443 security group (zero ingress);
- the ERWARTET SHA-256 computed by infra/cell/spiegel.tf, Makefile (spiegel), and infra/spiegel/buildspec.yml
  are byte-identical, and buildspec.yml's pre-flight guards fail closed on hash drift or duplicate targets/digests.
"""

import hashlib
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
SPIEGEL_TF = HERE / "spiegel.tf"
EKS_TF = HERE / "eks.tf"
BUILDSPEC_YML = ROOT / "infra/spiegel/buildspec.yml"
IMAGES_TXT = ROOT / "infra/spiegel/images.txt"
VERSIONS_JSON = ROOT / "tools/toolchain/versions.json"
MAKEFILE = ROOT / "Makefile"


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
        raise AssertionError("unbalanced braces in HCL")
    return text[m.end():i - 1]


def extract_all_locals(text):
    out = []
    pos = 0
    while True:
        m = re.search(r"\blocals\s*\{", text[pos:])
        if not m:
            break
        start = pos + m.start()
        body = extract_block(text[start:], r"\blocals\s*\{")
        out.append(body)
        pos = start + m.end() + len(body) + 1
    return "\n".join(out)


def evaluate_spiegel_tf(name, region, pfad):
    """Evaluate spiegel.tf's locals and IAM JSON policies using the real pinned OpenTofu binary."""
    raw = SPIEGEL_TF.read_text(encoding="utf-8")
    eks_raw = EKS_TF.read_text(encoding="utf-8")
    deny_block = extract_block(eks_raw, r"\beks_regional_deny\s*=\s*\{")
    if deny_block is None:
        raise AssertionError("eks_regional_deny missing in infra/cell/eks.tf")

    locals_body = extract_all_locals(raw)
    role_pol_block = extract_block(raw, r'resource\s+"aws_iam_role_policy"\s+"spiegel"\s*\{')
    boundary_block = extract_block(raw, r'resource\s+"aws_iam_policy"\s+"spiegel_boundary"\s*\{')
    role_block = extract_block(raw, r'resource\s+"aws_iam_role"\s+"spiegel"\s*\{')
    if not all((role_pol_block, boundary_block, role_block)):
        raise AssertionError("expected IAM blocks missing in infra/cell/spiegel.tf")

    def expr(block, attr):
        m = re.search(rf"^\s*{attr}\s*=\s*(.+)$", block, re.M)
        if not m:
            raise AssertionError(f"{attr} missing")
        val = m.group(1)
        # Capture multi-line jsonencode({...}) blocks verbatim.
        if val.startswith("jsonencode(") and not val.rstrip().endswith(")"):
            sub = extract_block(block[m.start():], rf"{attr}\s*=\s*jsonencode\(\{{")
            return f"jsonencode({{{sub}}})"
        return val

    subs = {
        "${path.module}/../spiegel/images.txt": str(IMAGES_TXT),
        "${path.module}/../../tools/toolchain/versions.json": str(VERSIONS_JSON),
        "aws_subnet.private": "local.stub_private_subnets",
        "aws_cloudwatch_log_group.spiegel[*].arn": "local.stub_log_group_arns",
    }
    patched_locals = locals_body
    for old, new in subs.items():
        patched_locals = patched_locals.replace(old, new)

    role_policy_expr = expr(role_pol_block, "policy")
    boundary_policy_expr = expr(boundary_block, "policy")
    assume_policy_expr = expr(role_block, "assume_role_policy")

    tf_src = (
        "locals {\n"
        f'  name = "{name}"\n'
        '  spec = {\n'
        '    account = "999988887777"\n'
        f'    region  = "{region}"\n'
        '    core    = {}\n'
        '  }\n'
        f'  ecr_praefix = "{pfad}"\n'
        '  kosten      = true\n'
        f'  stub_private_subnets = [{{ arn = "arn:aws:ec2:{region}:999988887777:subnet/subnet-a" }}, {{ arn = "arn:aws:ec2:{region}:999988887777:subnet/subnet-b" }}]\n'
        f'  stub_log_group_arns  = ["arn:aws:logs:{region}:999988887777:log-group:/aws/codebuild/{name}-spiegel"]\n'
        f'  eks_regional_deny    = {{{deny_block}}}\n'
        f"{patched_locals}\n"
        "}\n"
        'output "role_policy" {\n  value = jsondecode(' + role_policy_expr + ')\n}\n'
        'output "boundary_policy" {\n  value = jsondecode(' + boundary_policy_expr + ')\n}\n'
        'output "assume_policy" {\n  value = jsondecode(' + assume_policy_expr + ')\n}\n'
        'output "env_inputs" {\n'
        '  value = {\n'
        '    liste        = join(" ", local.spiegel)\n'
        '    crane_url    = local.crane.url\n'
        '    crane_sha256 = local.crane.sha256\n'
        '    spiegel_push = local.spiegel_push\n'
        '    registry     = local.registry\n'
        '  }\n'
        '}\n'
    )

    tofu = toolchain_bin("tofu")
    with tempfile.TemporaryDirectory() as td:
        work = pathlib.Path(td)
        (work / "main.tf").write_text(tf_src, encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TF_", "TG_", "TERRAGRUNT_"))}
        env["TF_IN_AUTOMATION"] = "1"
        subprocess.run([tofu, "init", "-input=false", "-no-color"], cwd=work, env=env, check=True, capture_output=True)
        subprocess.run([tofu, "apply", "-auto-approve", "-input=false", "-no-color"], cwd=work, env=env, check=True, capture_output=True)
        out = subprocess.run([tofu, "output", "-json"], cwd=work, env=env, check=True, capture_output=True, text=True)
        raw_out = json.loads(out.stdout)
        return {k: v["value"] for k, v in raw_out.items()}


class SpiegelPolicyAndIsolationGuard(unittest.TestCase):
    def test_iam_role_boundary_trust_and_codebuild_isolation(self):
        raw = SPIEGEL_TF.read_text(encoding="utf-8")
        # Structural checks on CodeBuild project, role boundary attachment, and security group.
        project = extract_block(raw, r'resource\s+"aws_codebuild_project"\s+"spiegel"\s*\{')
        sg = extract_block(raw, r'resource\s+"aws_security_group"\s+"spiegel"\s*\{')
        role = extract_block(raw, r'resource\s+"aws_iam_role"\s+"spiegel"\s*\{')
        self.assertIsNotNone(project)
        self.assertIsNotNone(sg)
        self.assertIsNotNone(role)
        self.assertRegex(project, r"concurrent_build_limit\s*=\s*1\b")
        self.assertRegex(project, r"subnets\s*=\s*aws_subnet\.private\[\*\]\.id")
        self.assertRegex(project, r"security_group_ids\s*=\s*\[aws_security_group\.spiegel\[0\]\.id\]")
        self.assertRegex(role, r"permissions_boundary\s*=\s*aws_iam_policy\.spiegel_boundary\[0\]\.arn")
        self.assertIsNone(re.search(r"\bingress\s*\{", sg), "mirror security group must define zero ingress rules")
        egress = extract_block(sg, r"\begress\s*\{")
        self.assertIsNotNone(egress)
        self.assertRegex(egress, r"from_port\s*=\s*443\b")
        self.assertRegex(egress, r"to_port\s*=\s*443\b")
        self.assertRegex(egress, r'protocol\s*=\s*"tcp"')

        expected_repos = sorted({
            "spiegel/" + re.fullmatch(r"^([^@]+):[^:/@]+@sha256:[0-9a-f]{64}$", l.strip()).group(1)
            for l in IMAGES_TXT.read_text(encoding="utf-8").splitlines()
            if l.strip() and not l.strip().startswith("#")
        })

        for inst, region, pfad in (
            ("nordwind", "eu-central-1", "nordwind/"),
            ("suedwind", "eu-west-1", "suedwind/"),
        ):
            with self.subTest(inst=inst, region=region, pfad=pfad):
                data = evaluate_spiegel_tf(inst, region, pfad)
                ecr_prefix = f"arn:aws:ecr:{region}:999988887777:repository/{pfad}"
                want_push = [f"{ecr_prefix}{r}" for r in expected_repos]

                # Inline role policy: ECR push exclusively to exact images.txt repository ARNs.
                role_stmts = data["role_policy"]["Statement"]
                push_stmts = [s for s in role_stmts if s["Effect"] == "Allow" and "ecr:PutImage" in s["Action"]]
                self.assertEqual(len(push_stmts), 1)
                self.assertEqual(push_stmts[0]["Resource"], want_push)
                for r in push_stmts[0]["Resource"]:
                    self.assertNotIn("paket/", r)
                    for own in ("nexus-workspaces", "nexus-v2", "nexus-iac"):
                        self.assertNotIn(f"spiegel/{own}", r)
                    self.assertFalse(r.endswith("*"))

                # Narrowed CreateNetworkInterfacePermission and DenyOutsideCellRegion in both policies.
                for pol_name in ("role_policy", "boundary_policy"):
                    stmts = data[pol_name]["Statement"]
                    eni_perm = [s for s in stmts if s.get("Action") == ["ec2:CreateNetworkInterfacePermission"]]
                    self.assertEqual(len(eni_perm), 1, pol_name)
                    self.assertEqual(eni_perm[0]["Condition"]["StringEquals"], {"ec2:AuthorizedService": "codebuild.amazonaws.com"})
                    self.assertEqual(
                        eni_perm[0]["Condition"]["ArnEquals"],
                        {"ec2:Subnet": [
                            f"arn:aws:ec2:{region}:999988887777:subnet/subnet-a",
                            f"arn:aws:ec2:{region}:999988887777:subnet/subnet-b",
                        ]},
                    )
                    reg_deny = [s for s in stmts if s.get("Sid") == "DenyOutsideCellRegion"]
                    self.assertEqual(len(reg_deny), 1, pol_name)
                    self.assertEqual(reg_deny[0]["Effect"], "Deny")
                    self.assertEqual(reg_deny[0]["Condition"], {"StringNotEquals": {"aws:RequestedRegion": region}})

                # Permissions boundary must explicitly deny the installation's own artifact prefixes.
                b_stmts = data["boundary_policy"]["Statement"]
                deny_own = [s for s in b_stmts if s["Effect"] == "Deny" and "ecr:PutImage" in s["Action"]]
                self.assertEqual(len(deny_own), 1)
                self.assertEqual(
                    deny_own[0]["Resource"],
                    [f"{ecr_prefix}spiegel/{own}/*" for own in ("nexus-workspaces", "nexus-v2", "nexus-iac")],
                )

                # Trust policy must pin SourceAccount and SourceArn to this installation's project only.
                assume = data["assume_policy"]["Statement"]
                self.assertEqual(len(assume), 1)
                self.assertEqual(assume[0]["Principal"], {"Service": "codebuild.amazonaws.com"})
                self.assertEqual(
                    assume[0]["Condition"],
                    {
                        "StringEquals": {"aws:SourceAccount": "999988887777"},
                        "ArnLike": {"aws:SourceArn": f"arn:aws:codebuild:{region}:999988887777:project/{inst}-spiegel"},
                    },
                )

    def test_erwartet_hash_parity_and_buildspec_preflight_guards(self):
        # Verify byte-identical ERWARTET SHA-256 across spiegel.tf, Makefile, and buildspec.yml.
        data = evaluate_spiegel_tf("nordwind", "eu-central-1", "nordwind/")
        env_inputs = data["env_inputs"]

        tf_payload = "\n".join([env_inputs["liste"], env_inputs["crane_url"], env_inputs["crane_sha256"]]) + "\n"
        tf_hash = hashlib.sha256(tf_payload.encode("utf-8")).hexdigest()

        # Execute the exact Python one-liner embedded in Makefile's spiegel target.
        mk = MAKEFILE.read_text(encoding="utf-8")
        m = re.search(
            r"liste=\$\$\(\$\(PYTHON\) -c '([^']+)' infra/spiegel/images\.txt tools/toolchain/versions\.json\)",
            mk,
            re.S,
        )
        self.assertIsNotNone(m, "ERWARTET hash snippet missing in Makefile spiegel target")
        py_snippet = re.sub(r"\\\n\s*", "", m.group(1))
        mk_hash = subprocess.run(
            [sys.executable, "-c", py_snippet, str(IMAGES_TXT), str(VERSIONS_JSON)],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        self.assertEqual(mk_hash, tf_hash)

        # Parse buildspec.yml and verify structural invariants + pre-flight shell guards (before any curl/aws).
        spec = yaml.safe_load(BUILDSPEC_YML.read_text(encoding="utf-8"))
        cmds = spec["phases"]["build"]["commands"]
        self.assertEqual(len(cmds), 1)
        script = cmds[0]
        self.assertIn('DOCKER_CONFIG=$(mktemp -d /tmp/spiegel-docker.XXXXXX)', script)
        self.assertIn("trap 'rm -rf -- \"$DOCKER_CONFIG\"' EXIT", script)
        self.assertIn('xargs -P "$PARALLEL" -n 1 bash -c \'kopie "$0"\'', script)

        preflight = script.split("curl ", 1)[0]
        self.assertIn("ERWARTET", preflight)
        self.assertIn("duplicate mirror target", preflight)
        self.assertIn("duplicate mirror digest", preflight)

        shim = "" if shutil.which("sha256sum") else "sha256sum() { shasum -a 256 \"$@\"; }\n"

        def run_preflight(liste, expected):
            env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "LISTE": liste,
                "CRANE_URL": env_inputs["crane_url"],
                "CRANE_SHA256": env_inputs["crane_sha256"],
                "ERWARTET": expected,
            }
            return subprocess.run(
                ["bash", "-c", shim + preflight],
                env=env, capture_output=True, text=True, check=False,
            )

        # 1. Exact tracked LISTE + matching ERWARTET passes all pre-flight checks.
        ok = run_preflight(env_inputs["liste"], tf_hash)
        self.assertEqual(ok.returncode, 0, ok.stderr)

        # 2. Hash mismatch fails closed.
        bad_hash = run_preflight(env_inputs["liste"], "0" * 64)
        self.assertNotEqual(bad_hash.returncode, 0)
        self.assertIn("holds another list or crane", bad_hash.stderr)

        # 3. Planted duplicate <repo>:<tag> fails closed even when ERWARTET matches.
        first = env_inputs["liste"].split()[0]
        dup_target_liste = env_inputs["liste"] + " " + first
        dup_target_hash = hashlib.sha256(
            ("\n".join([dup_target_liste, env_inputs["crane_url"], env_inputs["crane_sha256"]]) + "\n").encode()
        ).hexdigest()
        dup_t = run_preflight(dup_target_liste, dup_target_hash)
        self.assertNotEqual(dup_t.returncode, 0)
        self.assertIn("duplicate mirror target", dup_t.stderr)

        # 4. Planted duplicate <repo>@<digest> under a second tag fails closed even when ERWARTET matches.
        repo, rest = first.split(":", 1)
        digest = rest.split("@", 1)[1]
        dup_digest_liste = env_inputs["liste"] + f" {repo}:second-tag@{digest}"
        dup_digest_hash = hashlib.sha256(
            ("\n".join([dup_digest_liste, env_inputs["crane_url"], env_inputs["crane_sha256"]]) + "\n").encode()
        ).hexdigest()
        dup_d = run_preflight(dup_digest_liste, dup_digest_hash)
        self.assertNotEqual(dup_d.returncode, 0)
        self.assertIn("duplicate mirror digest", dup_d.stderr)


if __name__ == "__main__":
    unittest.main()
