#!/usr/bin/env python3
"""Offline IAM policy, permissions-boundary, CodeBuild isolation, and ERWARTET hash-parity guard for infra/cell/spiegel.tf (Refs #90).

Verifies with the real pinned OpenTofu binary (no AWS access, no mock AWS provider) that:
- aws_iam_role_policy.spiegel and aws_iam_policy.spiegel_boundary contain the exact expected exhaustive
  statement sets (ECR push actions strictly on exact per-repository ARNs derived from images.txt,
  never *, never paket/*, never spiegel/nexus-{workspaces,v2,iac}*, narrowed CreateNetworkInterfacePermission,
  and exact DenyOutsideCellRegion with Action = ["*"] and Resource = "*");
- aws_iam_role.spiegel scopes sts:AssumeRole to codebuild.amazonaws.com with aws:SourceAccount and
  aws:SourceArn pinned to project/<installation>-spiegel, and attaches spiegel_boundary;
- aws_codebuild_project.spiegel binds service_role, source.buildspec, concurrent_build_limit = 1,
  private subnets, the sole TCP-443 egress security group (0 ingress, 1 egress), and exact environment
  variables (REGISTRY, LISTE, CRANE_URL, CRANE_SHA256, PARALLEL);
- the ERWARTET SHA-256 evaluated from aws_codebuild_project.spiegel's actual environment bindings matches
  Makefile (spiegel) and buildspec.yml (env.shell == bash), pre-flight guards fail closed on drift,
  empty/whitespace/malformed LISTE, or duplicate targets/digests, and buildspec.yml's bash -euo pipefail
  kopie worker fails closed on crane digest errors, immutable digest conflicts, and crane copy failures.
"""

import fnmatch
import hashlib
import json
import os
import pathlib
import re
import shutil
import stat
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

EXPECTED_ECR_ACTIONS = [
    "ecr:BatchCheckLayerAvailability",
    "ecr:BatchGetImage",
    "ecr:GetDownloadUrlForLayer",
    "ecr:InitiateLayerUpload",
    "ecr:UploadLayerPart",
    "ecr:CompleteLayerUpload",
    "ecr:PutImage",
]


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


def extract_all_blocks(text, header_regex):
    out = []
    pos = 0
    while True:
        m = re.search(header_regex, text[pos:], re.S)
        if not m:
            break
        start = pos + m.start()
        body = extract_block(text[start:], header_regex)
        out.append(body)
        pos = pos + m.end() + len(body) + 1
    return out


def extract_all_locals(text):
    return "\n".join(extract_all_blocks(text, r"\blocals\s*\{"))


def parse_codebuild_env_vars(project_block):
    env_block = extract_block(project_block, r"\benvironment\s*\{")
    if env_block is None:
        raise AssertionError("environment block missing in aws_codebuild_project.spiegel")
    env_vars = {}
    for var_block in extract_all_blocks(env_block, r"\benvironment_variable\s*\{"):
        name_m = re.search(r'^\s*name\s*=\s*"([^"]+)"\s*$', var_block, re.M)
        val_m = re.search(r"^\s*value\s*=\s*([^\n#]+)", var_block, re.M)
        if not name_m or not val_m:
            raise AssertionError(f"malformed environment_variable block: {var_block!r}")
        name = name_m.group(1)
        if name in env_vars:
            raise AssertionError(f"duplicate environment_variable {name}")
        env_vars[name] = val_m.group(1).strip()
    return env_vars


def evaluate_spiegel_tf(name, region, pfad, core=True):
    """Evaluate spiegel.tf's locals, IAM JSON policies, and actual CodeBuild env bindings using real pinned OpenTofu."""
    raw = SPIEGEL_TF.read_text(encoding="utf-8")
    eks_raw = EKS_TF.read_text(encoding="utf-8")
    deny_block = extract_block(eks_raw, r"\beks_regional_deny\s*=\s*\{")
    if deny_block is None:
        raise AssertionError("eks_regional_deny missing in infra/cell/eks.tf")

    locals_body = extract_all_locals(raw)
    role_pol_block = extract_block(raw, r'resource\s+"aws_iam_role_policy"\s+"spiegel"\s*\{')
    boundary_block = extract_block(raw, r'resource\s+"aws_iam_policy"\s+"spiegel_boundary"\s*\{')
    role_block = extract_block(raw, r'resource\s+"aws_iam_role"\s+"spiegel"\s*\{')
    project_block = extract_block(raw, r'resource\s+"aws_codebuild_project"\s+"spiegel"\s*\{')
    if not all((role_pol_block, boundary_block, role_block, project_block)):
        raise AssertionError("expected IAM/CodeBuild blocks missing in infra/cell/spiegel.tf")

    project_env_vars = parse_codebuild_env_vars(project_block)
    required_vars = ("REGISTRY", "LISTE", "CRANE_URL", "CRANE_SHA256", "PARALLEL")
    if set(project_env_vars) != set(required_vars):
        raise AssertionError(f"unexpected CodeBuild environment_variable keys: {sorted(project_env_vars)}")

    def expr(block, attr):
        m = re.search(rf"^\s*{attr}\s*=\s*(.+)$", block, re.M)
        if not m:
            raise AssertionError(f"{attr} missing")
        val = m.group(1)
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

    core_expr = "{}" if core else "null"
    env_entries = "\n".join(f'    {k} = {project_env_vars[k]}' for k in required_vars)
    tf_src = (
        "locals {\n"
        f'  name = "{name}"\n'
        '  spec = {\n'
        '    account = "999988887777"\n'
        f'    region  = "{region}"\n'
        f'    core    = {core_expr}\n'
        '  }\n'
        f'  ecr_praefix = "{pfad}"\n'
        '  kosten      = true\n'
        f'  stub_private_subnets = [{{ arn = "arn:aws:ec2:{region}:999988887777:subnet/subnet-a" }}, {{ arn = "arn:aws:ec2:{region}:999988887777:subnet/subnet-b" }}]\n'
        f'  stub_log_group_arns  = ["arn:aws:logs:{region}:999988887777:log-group:/aws/codebuild/{name}-spiegel"]\n'
        f'  eks_regional_deny    = {{{deny_block}}}\n'
        f"{patched_locals}\n"
        "}\n"
        'output "ecr_repos" {\n  value = sort(tolist(local.ecr_repos))\n}\n'
        'output "role_policy" {\n  value = jsondecode(' + role_policy_expr + ')\n}\n'
        'output "boundary_policy" {\n  value = jsondecode(' + boundary_policy_expr + ')\n}\n'
        'output "assume_policy" {\n  value = jsondecode(' + assume_policy_expr + ')\n}\n'
        'output "project_env" {\n'
        '  value = {\n'
        f'{env_entries}\n'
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
        project = extract_block(raw, r'resource\s+"aws_codebuild_project"\s+"spiegel"\s*\{')
        sg = extract_block(raw, r'resource\s+"aws_security_group"\s+"spiegel"\s*\{')
        role = extract_block(raw, r'resource\s+"aws_iam_role"\s+"spiegel"\s*\{')
        self.assertIsNotNone(project)
        self.assertIsNotNone(sg)
        self.assertIsNotNone(role)

        # CodeBuild project bindings: service_role, source.buildspec, concurrency, VPC, env vars.
        self.assertRegex(project, r"service_role\s*=\s*aws_iam_role\.spiegel\[0\]\.arn\b")
        self.assertRegex(project, r"concurrent_build_limit\s*=\s*1\b")
        source_block = extract_block(project, r"\bsource\s*\{")
        self.assertIsNotNone(source_block)
        self.assertRegex(source_block, r'type\s*=\s*"NO_SOURCE"')
        self.assertRegex(source_block, r'buildspec\s*=\s*file\("\$\{path\.module\}/\.\./spiegel/buildspec\.yml"\)')
        vpc_block = extract_block(project, r"\bvpc_config\s*\{")
        self.assertIsNotNone(vpc_block)
        self.assertRegex(vpc_block, r"subnets\s*=\s*aws_subnet\.private\[\*\]\.id")
        self.assertRegex(vpc_block, r"security_group_ids\s*=\s*\[aws_security_group\.spiegel\[0\]\.id\]")
        env_vars = parse_codebuild_env_vars(project)
        self.assertEqual(
            env_vars,
            {
                "REGISTRY": "local.registry",
                "LISTE": 'join(" ", local.spiegel)',
                "CRANE_URL": "local.crane.url",
                "CRANE_SHA256": "local.crane.sha256",
                "PARALLEL": '"4"',
            },
        )
        self.assertRegex(role, r"permissions_boundary\s*=\s*aws_iam_policy\.spiegel_boundary\[0\]\.arn")

        # Security group: strictly 0 ingress blocks and exactly 1 egress block (TCP 443 only).
        self.assertEqual(extract_all_blocks(sg, r"\bingress\s*\{"), [])
        egress_blocks = extract_all_blocks(sg, r"\begress\s*\{")
        self.assertEqual(len(egress_blocks), 1, "mirror security group must define exactly one egress rule")
        egress = egress_blocks[0]
        self.assertRegex(egress, r"from_port\s*=\s*443\b")
        self.assertRegex(egress, r"to_port\s*=\s*443\b")
        self.assertRegex(egress, r'protocol\s*=\s*"tcp"')
        self.assertRegex(egress, r'cidr_blocks\s*=\s*\["0\.0\.0\.0/0"\]')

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
                for r in want_push:
                    self.assertNotIn("paket/", r)
                    for own in (
                        "nexus-workspaces",
                        "nexus-v2",
                        "nexus-iac",
                        "nexus-normen",
                        "nexus-enterprise",
                        "nexus-decision-intelligence",
                    ):
                        self.assertNotIn(f"spiegel/{own}", r)
                    self.assertFalse(r.endswith("*"))

                shared_statements = [
                    {
                        "Effect": "Allow",
                        "Action": ["ecr:GetAuthorizationToken"],
                        "Resource": "*",
                    },
                    {
                        "Effect": "Allow",
                        "Action": ["logs:CreateLogStream", "logs:PutLogEvents"],
                        "Resource": [f"arn:aws:logs:{region}:999988887777:log-group:/aws/codebuild/{inst}-spiegel:*"],
                    },
                    {
                        "Effect": "Allow",
                        "Action": [
                            "ec2:CreateNetworkInterface",
                            "ec2:DeleteNetworkInterface",
                            "ec2:DescribeDhcpOptions",
                            "ec2:DescribeNetworkInterfaces",
                            "ec2:DescribeSecurityGroups",
                            "ec2:DescribeSubnets",
                            "ec2:DescribeVpcs",
                        ],
                        "Resource": "*",
                    },
                    {
                        "Effect": "Allow",
                        "Action": ["ec2:CreateNetworkInterfacePermission"],
                        "Resource": f"arn:aws:ec2:{region}:999988887777:network-interface/*",
                        "Condition": {
                            "StringEquals": {"ec2:AuthorizedService": "codebuild.amazonaws.com"},
                            "ArnEquals": {
                                "ec2:Subnet": [
                                    f"arn:aws:ec2:{region}:999988887777:subnet/subnet-a",
                                    f"arn:aws:ec2:{region}:999988887777:subnet/subnet-b",
                                ]
                            },
                        },
                    },
                    {
                        "Sid": "DenyOutsideCellRegion",
                        "Effect": "Deny",
                        "Action": ["*"],
                        "Resource": "*",
                        "Condition": {"StringNotEquals": {"aws:RequestedRegion": region}},
                    },
                ]

                # Exact exhaustive inline role policy (zero unverified statements permitted).
                self.assertEqual(data["role_policy"]["Version"], "2012-10-17")
                self.assertEqual(
                    data["role_policy"]["Statement"],
                    shared_statements + [
                        {
                            "Effect": "Allow",
                            "Action": EXPECTED_ECR_ACTIONS,
                            "Resource": want_push,
                        }
                    ],
                )

                # Exact exhaustive permissions boundary (explicitly denies installation's own artifacts).
                self.assertEqual(data["boundary_policy"]["Version"], "2012-10-17")
                self.assertEqual(
                    data["boundary_policy"]["Statement"],
                    shared_statements + [
                        {
                            "Effect": "Allow",
                            "Action": EXPECTED_ECR_ACTIONS,
                            "Resource": f"{ecr_prefix}spiegel/*",
                        },
                        {
                            "Effect": "Deny",
                            "Action": EXPECTED_ECR_ACTIONS,
                            "Resource": [
                                f"{ecr_prefix}spiegel/{own}/*"
                                for own in (
                                    "nexus-workspaces",
                                    "nexus-v2",
                                    "nexus-iac",
                                    "nexus-normen",
                                    "nexus-enterprise",
                                    "nexus-decision-intelligence",
                                )
                            ],
                        },
                    ],
                )

                # Trust policy pins SourceAccount and SourceArn to this installation's project only.
                self.assertEqual(data["assume_policy"]["Version"], "2012-10-17")
                self.assertEqual(
                    data["assume_policy"]["Statement"],
                    [
                        {
                            "Effect": "Allow",
                            "Action": "sts:AssumeRole",
                            "Principal": {"Service": "codebuild.amazonaws.com"},
                            "Condition": {
                                "StringEquals": {"aws:SourceAccount": "999988887777"},
                                "ArnLike": {
                                    "aws:SourceArn": f"arn:aws:codebuild:{region}:999988887777:project/{inst}-spiegel"
                                },
                            },
                        }
                    ],
                )

    def test_erwartet_hash_parity_and_buildspec_preflight_guards(self):
        data = evaluate_spiegel_tf("nordwind", "eu-central-1", "nordwind/")
        project_env = data["project_env"]

        tf_payload = "\n".join([project_env["LISTE"], project_env["CRANE_URL"], project_env["CRANE_SHA256"]]) + "\n"
        tf_hash = hashlib.sha256(tf_payload.encode("utf-8")).hexdigest()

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

        spec = yaml.safe_load(BUILDSPEC_YML.read_text(encoding="utf-8"))
        self.assertEqual(spec.get("env", {}).get("shell"), "bash")
        cmds = spec["phases"]["build"]["commands"]
        self.assertEqual(len(cmds), 1)
        script = cmds[0]
        self.assertIn("set -f", script)
        self.assertIn("DOCKER_CONFIG=$(mktemp -d /tmp/spiegel-docker.XXXXXX)", script)
        self.assertIn("trap 'rm -rf -- \"$DOCKER_CONFIG\"' EXIT", script)
        self.assertIn("xargs -0 -P \"$PARALLEL\" -n 1 bash -euo pipefail -c 'kopie \"$0\"'", script)

        preflight = script.split("curl ", 1)[0]
        shim = "" if shutil.which("sha256sum") else 'sha256sum() { shasum -a 256 "$@"; }\n'

        def hash_for(liste):
            return hashlib.sha256(
                ("\n".join([liste, project_env["CRANE_URL"], project_env["CRANE_SHA256"]]) + "\n").encode("utf-8")
            ).hexdigest()

        def run_preflight(liste, expected=None):
            env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "LISTE": liste,
                "CRANE_URL": project_env["CRANE_URL"],
                "CRANE_SHA256": project_env["CRANE_SHA256"],
                "ERWARTET": hash_for(liste) if expected is None else expected,
            }
            return subprocess.run(
                ["bash", "-c", shim + preflight],
                env=env, capture_output=True, text=True, check=False,
            )

        # 1. Tracked LISTE + matching ERWARTET passes all pre-flight checks.
        ok = run_preflight(project_env["LISTE"], tf_hash)
        self.assertEqual(ok.returncode, 0, ok.stderr)

        # 2. Hash mismatch fails closed.
        bad_hash = run_preflight(project_env["LISTE"], "0" * 64)
        self.assertNotEqual(bad_hash.returncode, 0)
        self.assertIn("holds another list or crane", bad_hash.stderr)

        # 3. Empty and whitespace-only LISTE fail closed even with matching ERWARTET.
        for empty in ("", "   \t  "):
            with self.subTest(empty=repr(empty)):
                res = run_preflight(empty)
                self.assertNotEqual(res.returncode, 0)
                self.assertIn("LISTE is empty", res.stderr)

        # 4. Invalid / shell-glob entry fails closed with globbing disabled.
        first = project_env["LISTE"].split()[0]
        repo, rest = first.split(":", 1)
        digest = rest.split("@", 1)[1]
        for bad_entry in (f"{repo}:*@{digest}", f"{repo}:invalid!@{digest}", f"host:5000/app:1.0@{digest}"):
            with self.subTest(bad_entry=bad_entry):
                res = run_preflight(bad_entry)
                self.assertNotEqual(res.returncode, 0)
                self.assertIn("invalid mirror entry", res.stderr)

        # 5. Planted duplicate <repo>:<tag> fails closed even with matching ERWARTET.
        dup_t = run_preflight(project_env["LISTE"] + " " + first)
        self.assertNotEqual(dup_t.returncode, 0)
        self.assertIn("duplicate mirror target", dup_t.stderr)

        # 6. Planted duplicate <repo>@<digest> under a second tag fails closed even with matching ERWARTET.
        dup_d = run_preflight(project_env["LISTE"] + f" {repo}:second-tag@{digest}")
        self.assertNotEqual(dup_d.returncode, 0)
        self.assertIn("duplicate mirror digest", dup_d.stderr)

    def test_buildspec_kopie_worker_fails_closed_on_errors_and_conflicts(self):
        spec = yaml.safe_load(BUILDSPEC_YML.read_text(encoding="utf-8"))
        script = spec["phases"]["build"]["commands"][0]
        worker_part = script.split("kopie() {", 1)[1]
        worker_script = (
            "set -euo pipefail\n"
            "set -f\n"
            "IFS=$' \\t\\n' read -r -d '' -a items < <(printf '%s\\0' \"$LISTE\")\n"
            "kopie() {" + worker_part
        )

        digest = "sha256:" + "1" * 64
        other_digest = "sha256:" + "2" * 64
        entry = f"docker.io/library/redis:8.2.10-alpine@{digest}"

        def run_worker(stub_body):
            with tempfile.TemporaryDirectory() as td:
                bin_dir = pathlib.Path(td) / "bin"
                bin_dir.mkdir()
                log_file = pathlib.Path(td) / "crane.log"
                stub = bin_dir / "crane"
                stub.write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + stub_body, encoding="utf-8")
                stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
                env = {
                    "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                    "REGISTRY": "999988887777.dkr.ecr.eu-central-1.amazonaws.com/nordwind",
                    "LISTE": entry,
                    "PARALLEL": "2",
                    "CRANE_LOG": str(log_file),
                    "STATE_FILE": str(pathlib.Path(td) / "copied"),
                }
                proc = subprocess.run(
                    ["bash", "-euo", "pipefail", "-c", worker_script],
                    env=env, capture_output=True, text=True, check=False,
                )
                calls = log_file.read_text(encoding="utf-8").splitlines() if log_file.exists() else []
                return proc, calls

        # 1. Confirmed absent (MANIFEST_UNKNOWN) -> copies and verifies digest.
        proc, calls = run_worker(
            f'echo "$*" >> "$CRANE_LOG"\n'
            'if [ "$1" = "digest" ]; then\n'
            '  if [ -f "$STATE_FILE" ]; then echo "' + digest + '"; exit 0; fi\n'
            '  echo "Error: GET .../manifests/8.2.10-alpine: MANIFEST_UNKNOWN: Requested image not found" >&2\n'
            '  exit 1\n'
            'fi\n'
            'if [ "$1" = "copy" ]; then touch "$STATE_FILE"; exit 0; fi\n'
            'exit 2\n'
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("copied  999988887777.dkr.ecr.eu-central-1.amazonaws.com/nordwind/spiegel/docker.io/library/redis:8.2.10-alpine", proc.stdout)
        self.assertEqual([c.split()[0] for c in calls], ["digest", "copy", "digest"])

        # 2. Present with matching digest -> skips copy cleanly.
        proc, calls = run_worker(
            f'echo "$*" >> "$CRANE_LOG"\n'
            f'if [ "$1" = "digest" ]; then echo "{digest}"; exit 0; fi\n'
            'exit 99\n'
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("present 999988887777.dkr.ecr.eu-central-1.amazonaws.com/nordwind/spiegel/docker.io/library/redis:8.2.10-alpine", proc.stdout)
        self.assertEqual([c.split()[0] for c in calls], ["digest"])

        # 3. Present with DIFFERENT digest -> fails closed immediately without calling crane copy.
        proc, calls = run_worker(
            f'echo "$*" >> "$CRANE_LOG"\n'
            f'if [ "$1" = "digest" ]; then echo "{other_digest}"; exit 0; fi\n'
            'exit 99\n'
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("immutable target", proc.stderr)
        self.assertEqual([c.split()[0] for c in calls], ["digest"])

        # 4. Transient/auth error on initial crane digest -> fails closed preserving stderr, never copies.
        proc, calls = run_worker(
            'echo "$*" >> "$CRANE_LOG"\n'
            'if [ "$1" = "digest" ]; then echo "Error: UNAUTHORIZED: token expired" >&2; exit 1; fi\n'
            'exit 99\n'
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("UNAUTHORIZED: token expired", proc.stderr)
        self.assertEqual([c.split()[0] for c in calls], ["digest"])

        # 5. crane copy failure is NOT masked even if a later crane digest would return the expected digest.
        proc, calls = run_worker(
            'echo "$*" >> "$CRANE_LOG"\n'
            'if [ "$1" = "digest" ]; then\n'
            '  if [ -f "$STATE_FILE" ]; then echo "' + digest + '"; exit 0; fi\n'
            '  echo "Error: MANIFEST_UNKNOWN" >&2; exit 1\n'
            'fi\n'
            'if [ "$1" = "copy" ]; then touch "$STATE_FILE"; echo "Error: upstream 503" >&2; exit 1; fi\n'
            'exit 2\n'
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn("copied ", proc.stdout)
        self.assertEqual([c.split()[0] for c in calls], ["digest", "copy"])

    def test_terminal_workbench_ecr_repositories_and_isolation(self):
        """All workspace-layer workbench ECR repositories are immutable, scan-on-push, lifecycle-managed, and denied to CodeBuild."""
        raw = SPIEGEL_TF.read_text(encoding="utf-8")
        ecr_block = extract_block(raw, r'resource\s+"aws_ecr_repository"\s+"spiegel"\s*\{')
        lc_block = extract_block(raw, r'resource\s+"aws_ecr_lifecycle_policy"\s+"history"\s*\{')
        self.assertIsNotNone(ecr_block)
        self.assertIsNotNone(lc_block)
        self.assertRegex(ecr_block, r"for_each\s*=\s*local\.registry_eigen\s*\?\s*local\.ecr_repos\s*:\s*toset\(\[\]\)")
        self.assertRegex(ecr_block, r'image_tag_mutability\s*=\s*"IMMUTABLE"')
        scan_block = extract_block(ecr_block, r"\bimage_scanning_configuration\s*\{")
        self.assertIsNotNone(scan_block)
        self.assertRegex(scan_block, r"scan_on_push\s*=\s*true\b")
        self.assertRegex(lc_block, r"for_each\s*=\s*aws_ecr_repository\.spiegel\b")

        workbench_repos = (
            "spiegel/nexus-workspaces/charts/terminal-workbench",
            "spiegel/nexus-workspaces/terminal-workbench",
            "spiegel/nexus-workspaces/desktop-workbench",
            "spiegel/nexus-workspaces/terminal-session-codex",
        )
        for core in (False, True):
            for inst, region, pfad in (
                ("nordwind", "eu-central-1", "nordwind/"),
                ("suedwind", "eu-west-1", "suedwind/"),
            ):
                with self.subTest(core=core, inst=inst, region=region, pfad=pfad):
                    data = evaluate_spiegel_tf(inst, region, pfad, core=core)
                    ecr_prefix = f"arn:aws:ecr:{region}:999988887777:repository/{pfad}"
                    role_allow_resources = [
                        res
                        for stmt in data["role_policy"]["Statement"]
                        if stmt.get("Effect") == "Allow" and stmt.get("Action") == EXPECTED_ECR_ACTIONS
                        for res in (stmt["Resource"] if isinstance(stmt["Resource"], list) else [stmt["Resource"]])
                    ]
                    boundary_deny_patterns = [
                        res
                        for stmt in data["boundary_policy"]["Statement"]
                        if stmt.get("Effect") == "Deny" and stmt.get("Action") == EXPECTED_ECR_ACTIONS
                        for res in (stmt["Resource"] if isinstance(stmt["Resource"], list) else [stmt["Resource"]])
                    ]
                    for repo in workbench_repos:
                        self.assertIn(repo, data["ecr_repos"])
                        arn = f"{ecr_prefix}{repo}"
                        self.assertNotIn(arn, role_allow_resources)
                        self.assertFalse(any(fnmatch.fnmatchcase(arn, pat) for pat in role_allow_resources), arn)
                        self.assertTrue(any(fnmatch.fnmatchcase(arn, pat) for pat in boundary_deny_patterns), arn)

    def test_core_enterprise_and_di_ecr_repositories_and_isolation(self):
        """Enterprise and decision-intelligence ECR repos are gated strictly on spec.core and denied to CodeBuild."""
        enterprise_repos = (
            "spiegel/nexus-enterprise/charts/werkbank",
            "spiegel/nexus-enterprise/charts/intake-broker",
            "spiegel/nexus-enterprise/werkbank-bff",
            "spiegel/nexus-enterprise/werkbank-spa",
            "spiegel/nexus-enterprise/mcp",
            "spiegel/nexus-enterprise/schedule-ticker",
            "spiegel/nexus-enterprise/intake-broker",
            "spiegel/nexus-enterprise/dokument-leser",
        )
        di_repos = (
            "spiegel/nexus-decision-intelligence/charts/nexus-di",
            "spiegel/nexus-decision-intelligence/nexus-di-gateway",
            "spiegel/nexus-decision-intelligence/nexus-di-verifier",
            "spiegel/nexus-decision-intelligence/nexus-di-distiller",
            "spiegel/nexus-decision-intelligence/nexus-di-lab",
            "spiegel/nexus-decision-intelligence/nexus-di-renderer",
            "spiegel/nexus-decision-intelligence/nexus-di-ui",
        )
        all_core_own_repos = enterprise_repos + di_repos

        for core in (False, True):
            for inst, region, pfad in (
                ("nordwind", "eu-central-1", "nordwind/"),
                ("suedwind", "eu-west-1", "suedwind/"),
            ):
                with self.subTest(core=core, inst=inst, region=region, pfad=pfad):
                    data = evaluate_spiegel_tf(inst, region, pfad, core=core)
                    ecr_prefix = f"arn:aws:ecr:{region}:999988887777:repository/{pfad}"
                    role_allow_resources = [
                        res
                        for stmt in data["role_policy"]["Statement"]
                        if stmt.get("Effect") == "Allow" and stmt.get("Action") == EXPECTED_ECR_ACTIONS
                        for res in (stmt["Resource"] if isinstance(stmt["Resource"], list) else [stmt["Resource"]])
                    ]
                    boundary_deny_patterns = [
                        res
                        for stmt in data["boundary_policy"]["Statement"]
                        if stmt.get("Effect") == "Deny" and stmt.get("Action") == EXPECTED_ECR_ACTIONS
                        for res in (stmt["Resource"] if isinstance(stmt["Resource"], list) else [stmt["Resource"]])
                    ]
                    # AWS IAM managed policy size limit (6144 chars excluding whitespace).
                    compact_boundary = json.dumps(data["boundary_policy"], separators=(",", ":"))
                    self.assertLess(len(compact_boundary), 6144)
                    for repo in all_core_own_repos:
                        if core:
                            self.assertIn(repo, data["ecr_repos"])
                        else:
                            self.assertNotIn(repo, data["ecr_repos"])
                        arn = f"{ecr_prefix}{repo}"
                        self.assertNotIn(arn, role_allow_resources)
                        self.assertFalse(any(fnmatch.fnmatchcase(arn, pat) for pat in role_allow_resources), arn)
                        self.assertTrue(any(fnmatch.fnmatchcase(arn, pat) for pat in boundary_deny_patterns), arn)


if __name__ == "__main__":
    unittest.main()
