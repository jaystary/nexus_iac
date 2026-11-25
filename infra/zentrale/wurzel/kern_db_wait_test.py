#!/usr/bin/env python3
"""Offline tests for the spec.core Secrets Manager readiness wait in infra/zentrale/wurzel/main.tf (Issue #13).

Verifies without AWS access:
- HCL wiring: terraform_data.kern_db_secrets has count = local.has_core ? 1 : 0, triggers_replace covers chart_sha256,
  rotation, has_core, and local.zentrale_values, input holds metadata names only, helm_release.zentrale depends_on it,
  and get-secret-value / aws_secretsmanager_secret_version never appear anywhere in infra/zentrale/wurzel/*.tf.
- Exact shell script extracted from main.tf against a stub aws binary:
  1. Both secrets appear with AWSCURRENT on poll 2 -> exits 0, metadata-only describe-secret calls only.
  2. One secret missing -> times out cleanly naming the missing secret and Application/host PushSecrets -> exits non-zero.
  3. Secret with DeletedDate set (ISO string or float epoch) -> refused immediately (fails closed) -> exits non-zero.
  4. Empty container / no AWSCURRENT version -> waits and times out cleanly -> exits non-zero.
  5. Transport / auth / wrong-account ARN / malformed response errors -> fail closed immediately -> exits non-zero.
  6. Transient ThrottlingException / InternalServiceError -> retried within timeout budget, succeeds once active.
  7. Invalid or leading-zero timeout/interval -> fails closed; TIMEOUT=0 checks once without sleeping.
- Real pinned OpenTofu binary (tofu 1.11.7) executing the exact terraform_data.kern_db_secrets block extracted from
  main.tf: proves HCL heredoc unescaping, self.input bindings, zero-diff no-op plan, chart/rotation/values re-triggers,
  upgrade-failure ordering (dependent resource untouched on wait failure and recovers on retry), count = 0 when
  has_core is false, and clean has_core true -> false flip / destroy.
"""

import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]
MAIN_TF = HERE / "main.tf"
ACCOUNT = "999988887777"
REGION = "eu-central-1"
PREFIX = "fabrik/werk/nordwind/core"
SECRETS = ("kern-migration-db", "kern-node-db")


def strip_comments(text):
    """Drop # and // comments outside double-quoted strings and /* */ blocks."""
    out, block = [], False
    for line in text.splitlines():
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
        out.append(line[:cut])
    return "\n".join(out)


def extract_resource_block(text, rtype, rname):
    """Return the exact resource block (including header and closing brace) from HCL text."""
    pattern = re.compile(rf'(?m)^resource\s+"{re.escape(rtype)}"\s+"{re.escape(rname)}"\s*\{{')
    match = pattern.search(text)
    if not match:
        raise AssertionError(f'resource "{rtype}" "{rname}" not found')
    depth = 0
    in_str, escape, in_block_comment = False, False, False
    heredoc = None
    collected = []
    for line in text[match.start():].splitlines(keepends=True):
        collected.append(line)
        if heredoc is not None:
            if line.strip() == heredoc:
                heredoc = None
            continue
        # Scan character by character outside comments/strings so braces/quotes/<< in comments never confuse depth.
        j, n = 0, len(line)
        while j < n:
            if in_block_comment:
                end = line.find("*/", j)
                if end < 0:
                    break
                in_block_comment = False
                j = end + 2
                continue
            if in_str:
                ch = line[j]
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_str = False
                j += 1
                continue
            if line.startswith("/*", j):
                in_block_comment = True
                j += 2
                continue
            if line[j] == "#" or line.startswith("//", j):
                break
            m_hd = re.match(r"<<-?([A-Za-z_][A-Za-z0-9_]*)\s*$", line[j:])
            if m_hd:
                heredoc = m_hd.group(1)
                break
            ch = line[j]
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            j += 1
        if depth == 0 and heredoc is None and not in_block_comment:
            return "".join(collected)
    raise AssertionError(f'unterminated resource "{rtype}" "{rname}"')


def extract_wait_script(block_text):
    """Extract and HCL-unescape the <<-EOT command heredoc from terraform_data.kern_db_secrets."""
    match = re.search(r"(?m)^\s*command\s*=\s*<<-([A-Za-z_][A-Za-z0-9_]*)\n(.*?)\n\s*\1\s*$", block_text, re.S)
    if not match:
        raise AssertionError("command <<-MARKER heredoc not found in terraform_data.kern_db_secrets")
    raw = textwrap.dedent(match.group(2))
    # HCL indented heredoc template unescaping: reject unescaped ${ or %{ directives.
    if re.search(r"(?<!\$)\$\{", raw):
        raise AssertionError("unexpected unescaped HCL interpolation inside local-exec command heredoc")
    if re.search(r"(?<!%)%\{", raw):
        raise AssertionError("unexpected unescaped HCL directive inside local-exec command heredoc")
    return raw.replace("$${", "${").replace("%%{", "%{")


def tofu_bin():
    """Return the repository's pinned toolchain tofu binary, or tofu on PATH."""
    toolchain = subprocess.run(
        [sys.executable, str(ROOT / "tools/toolchain/fetch.py"), "--dir"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    pinned = pathlib.Path(toolchain) / "bin" / "tofu"
    if pinned.is_file():
        return str(pinned)
    found = shutil.which("tofu")
    if found:
        return found
    raise RuntimeError(f"tofu not found at {pinned} or on PATH")


STUB_AWS_PY = """#!/usr/bin/env python3
import json
import os
import pathlib
import sys

state_dir = pathlib.Path(os.environ["STUB_STATE_DIR"])
log_file = state_dir / "calls.jsonl"
args = sys.argv[1:]
with log_file.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(args) + "\\n")

if args[:2] != ["secretsmanager", "describe-secret"]:
    sys.stderr.write(f"stub-aws: unexpected operation: {args!r}\\n")
    sys.exit(99)

opts = {}
i = 2
while i < len(args):
    if args[i].startswith("--") and i + 1 < len(args):
        opts[args[i]] = args[i + 1]
        i += 2
    else:
        sys.stderr.write(f"stub-aws: unexpected flag: {args[i]!r}\\n")
        sys.exit(99)

if opts.get("--output") != "json":
    sys.stderr.write(f"stub-aws: expected --output json, got {opts.get('--output')!r}\\n")
    sys.exit(99)

secret_id = opts.get("--secret-id", "")
region = opts.get("--region", "")
cfg = json.loads((state_dir / "scenario.json").read_text(encoding="utf-8"))
if cfg.get("expected_region") and region != cfg["expected_region"]:
    sys.stderr.write(f"stub-aws: wrong region {region!r}\\n")
    sys.exit(99)

counter_file = state_dir / "counts.json"
counts = json.loads(counter_file.read_text(encoding="utf-8")) if counter_file.exists() else {}
n = counts.get(secret_id, 0) + 1
counts[secret_id] = n
counter_file.write_text(json.dumps(counts), encoding="utf-8")

seq = cfg["secrets"].get(secret_id)
if not seq:
    sys.stderr.write(
        "An error occurred (ResourceNotFoundException) when calling the DescribeSecret operation: "
        "Secrets Manager can't find the specified secret.\\n"
    )
    sys.exit(254)

entry = seq[min(n - 1, len(seq) - 1)]
if entry.get("stderr"):
    sys.stderr.write(entry["stderr"])
if entry.get("stdout") is not None:
    sys.stdout.write(entry["stdout"])
elif entry.get("json") is not None:
    sys.stdout.write(json.dumps(entry["json"]))
sys.exit(entry.get("rc", 0))
"""


def active_secret(secret_id, deleted_date=None, stages=None, account=ACCOUNT, region=REGION):
    arn = f"arn:aws:secretsmanager:{region}:{account}:secret:{secret_id}-AbCdEf"
    doc = {"ARN": arn, "Name": secret_id}
    if deleted_date is not None:
        doc["DeletedDate"] = deleted_date
    if stages is not None:
        doc["VersionIdsToStages"] = stages
    return {"rc": 0, "json": doc}


def not_found():
    return {
        "rc": 254,
        "stderr": (
            "An error occurred (ResourceNotFoundException) when calling the DescribeSecret operation: "
            "Secrets Manager can't find the specified secret.\n"
        ),
    }


class KernDbWaitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main_text = MAIN_TF.read_text(encoding="utf-8")
        cls.wait_block = extract_resource_block(cls.main_text, "terraform_data", "kern_db_secrets")
        cls.helm_block = extract_resource_block(cls.main_text, "helm_release", "zentrale")
        cls.script = extract_wait_script(cls.wait_block)

    def _run_script(self, scenario, timeout="2", interval="1", extra_env=None):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            aws_stub = bin_dir / "aws"
            aws_stub.write_text(STUB_AWS_PY, encoding="utf-8")
            aws_stub.chmod(aws_stub.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

            state_dir = tmp_path / "state"
            state_dir.mkdir()
            (state_dir / "scenario.json").write_text(
                json.dumps({"expected_region": REGION, "secrets": scenario}),
                encoding="utf-8",
            )

            env = {
                "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                "STUB_STATE_DIR": str(state_dir),
                "AWS_PAGER": "",
                "AWS_CLI_AUTO_PROMPT": "off",
                "AWS_IGNORE_CONFIGURED_ENDPOINT_URLS": "true",
                "ACCOUNT": ACCOUNT,
                "REGION": REGION,
                "PREFIX": PREFIX,
                "SECRETS": " ".join(SECRETS),
                "KERN_DB_WAIT_TIMEOUT": str(timeout),
                "KERN_DB_WAIT_INTERVAL": str(interval),
            }
            if extra_env:
                env.update(extra_env)

            started = time.monotonic()
            proc = subprocess.run(
                ["/bin/sh", "-c", self.script],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            elapsed = time.monotonic() - started
            calls_path = state_dir / "calls.jsonl"
            calls = (
                [json.loads(line) for line in calls_path.read_text(encoding="utf-8").splitlines() if line]
                if calls_path.exists()
                else []
            )
            return proc, calls, elapsed

    def test_hcl_structure_and_no_secret_value_read(self):
        # Zero get-secret-value or secret_version data sources anywhere in infra/zentrale/wurzel/*.tf.
        for tf_path in sorted(HERE.glob("*.tf")):
            tf_text = tf_path.read_text(encoding="utf-8")
            self.assertNotIn("get-secret-value", tf_text, tf_path.name)
            self.assertNotIn("aws_secretsmanager_secret_version", tf_text, tf_path.name)

        code = strip_comments(self.wait_block)
        self.assertRegex(code, r"(?m)^\s*count\s*=\s*local\.has_core\s*\?\s*1\s*:\s*0\s*$")
        # Scope triggers_replace assertions strictly to the triggers_replace list itself.
        tr_match = re.search(r"triggers_replace\s*=\s*\[(.*?)\]", code, re.S)
        self.assertIsNotNone(tr_match, "triggers_replace list not found")
        triggers_body = tr_match.group(1)
        for token in (
            "local.chart_sha256",
            "try(local.eingabe.rotation, 0)",
            "local.has_core",
            "sha256(jsonencode(local.zentrale_values))",
        ):
            self.assertIn(token, triggers_body, f"triggers_replace missing {token}")
        self.assertIn('account = local.spec.account', code)
        self.assertIn('prefix  = "fabrik/${local.spec.factory}/${local.name}/core"', code)
        self.assertIn('secrets = ["kern-migration-db", "kern-node-db"]', code)
        self.assertIn('AWS_IGNORE_CONFIGURED_ENDPOINT_URLS = "true"', code)
        self.assertIn('AWS_CLI_AUTO_PROMPT                 = "off"', code)
        self.assertIn('interpreter = ["/bin/sh", "-c"]', code)

        helm_code = strip_comments(self.helm_block)
        self.assertRegex(helm_code, r"depends_on\s*=\s*\[[^\]]*terraform_data\.kern_db_secrets[^\]]*\]")

        # Syntax check with POSIX /bin/sh -n.
        syntax = subprocess.run(["/bin/sh", "-n"], input=self.script, text=True, capture_output=True)
        self.assertEqual(syntax.returncode, 0, syntax.stderr)

    def test_both_secrets_appear_on_poll_2(self):
        id_mig = f"{PREFIX}/kern-migration-db"
        id_node = f"{PREFIX}/kern-node-db"
        scenario = {
            id_mig: [not_found(), active_secret(id_mig, stages={"v1": ["AWSCURRENT"]})],
            id_node: [not_found(), active_secret(id_node, stages={"v2": ["AWSPREVIOUS"], "v3": ["AWSCURRENT"]})],
        }
        proc, calls, _ = self._run_script(scenario, timeout="10", interval="1")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(id_mig, proc.stdout)
        self.assertIn(id_node, proc.stdout)
        self.assertEqual(len(calls), 4)
        for call in calls:
            self.assertEqual(call[:2], ["secretsmanager", "describe-secret"])
            self.assertNotIn("get-secret-value", call)

    def test_transient_throttling_and_internal_error_retry_then_succeed(self):
        id_mig = f"{PREFIX}/kern-migration-db"
        id_node = f"{PREFIX}/kern-node-db"
        scenario = {
            id_mig: [
                {
                    "rc": 254,
                    "stderr": "An error occurred (ThrottlingException) when calling the DescribeSecret operation: Rate exceeded\n",
                },
                active_secret(id_mig, stages={"v1": ["AWSCURRENT"]}),
            ],
            id_node: [
                {
                    "rc": 254,
                    "stderr": "An error occurred (InternalServiceError) when calling the DescribeSecret operation: transient\n",
                },
                active_secret(id_node, stages={"v1": ["AWSCURRENT"]}),
            ],
        }
        proc, calls, _ = self._run_script(scenario, timeout="10", interval="1")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(calls), 4)

    def test_one_secret_missing_times_out_naming_missing_secret(self):
        id_mig = f"{PREFIX}/kern-migration-db"
        id_node = f"{PREFIX}/kern-node-db"
        scenario = {
            id_mig: [active_secret(id_mig, stages={"v1": ["AWSCURRENT"]})],
            id_node: [not_found()],
        }
        proc, calls, _ = self._run_script(scenario, timeout="1", interval="1")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn(id_node, proc.stderr)
        self.assertNotIn(id_mig, proc.stderr)
        self.assertIn("Application/host", proc.stderr)
        self.assertIn("PushSecret/kern-migration-db", proc.stderr)
        self.assertIn("PushSecret/kern-node-db", proc.stderr)
        self.assertIn("namespace core", proc.stderr)
        self.assertGreaterEqual(len(calls), 2)

    def test_timeout_zero_checks_once_without_sleeping(self):
        id_mig = f"{PREFIX}/kern-migration-db"
        id_node = f"{PREFIX}/kern-node-db"
        ready_scenario = {
            id_mig: [active_secret(id_mig, stages={"v1": ["AWSCURRENT"]})],
            id_node: [active_secret(id_node, stages={"v1": ["AWSCURRENT"]})],
        }
        proc, calls, _ = self._run_script(ready_scenario, timeout="0", interval="30")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(calls), 2)

        missing_scenario = {
            id_mig: [active_secret(id_mig, stages={"v1": ["AWSCURRENT"]})],
            id_node: [not_found()],
        }
        proc2, calls2, elapsed = self._run_script(missing_scenario, timeout="0", interval="30")
        self.assertNotEqual(proc2.returncode, 0)
        self.assertEqual(len(calls2), 2)
        self.assertLess(elapsed, 15.0)
        self.assertIn(id_node, proc2.stderr)

    def test_secret_pending_deletion_refused_immediately(self):
        id_mig = f"{PREFIX}/kern-migration-db"
        id_node = f"{PREFIX}/kern-node-db"
        for label, deleted_val in (
            ("iso-string", "2026-11-25T06:00:00+00:00"),
            ("float-epoch", 1795500000.5),
        ):
            with self.subTest(deleted_date=label):
                scenario = {
                    id_mig: [active_secret(id_mig, stages={"v1": ["AWSCURRENT"]})],
                    id_node: [
                        active_secret(
                            id_node,
                            deleted_date=deleted_val,
                            stages={"v1": ["AWSCURRENT"]},
                        )
                    ],
                }
                # Large interval proves refusal happens immediately on poll 1 without sleeping.
                proc, calls, elapsed = self._run_script(scenario, timeout="60", interval="30")
                self.assertNotEqual(proc.returncode, 0)
                self.assertLess(elapsed, 15.0, "pending deletion should fail immediately without sleeping")
                self.assertEqual(len(calls), 2)
                self.assertIn(id_node, proc.stderr)
                self.assertIn("scheduled for deletion", proc.stderr)
                self.assertIn(str(deleted_val), proc.stderr)

    def test_empty_container_without_awscurrent_times_out(self):
        id_mig = f"{PREFIX}/kern-migration-db"
        id_node = f"{PREFIX}/kern-node-db"
        for label, stages in (
            ("omitted", None),
            ("empty-dict", {}),
            ("awspending-only", {"v1": ["AWSPENDING"]}),
            ("awsprevious-only", {"v1": ["AWSPREVIOUS"]}),
        ):
            with self.subTest(stages=label):
                scenario = {
                    id_mig: [active_secret(id_mig, stages={"v1": ["AWSCURRENT"]})],
                    id_node: [active_secret(id_node, stages=stages)],
                }
                proc, calls, _ = self._run_script(scenario, timeout="1", interval="1")
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn(id_node, proc.stderr)
                self.assertIn("no AWSCURRENT", proc.stderr)
                self.assertGreaterEqual(len(calls), 2)

    def test_transport_auth_and_malformed_errors_fail_closed_immediately(self):
        id_mig = f"{PREFIX}/kern-migration-db"
        id_node = f"{PREFIX}/kern-node-db"
        cases = [
            (
                "access-denied",
                {
                    "rc": 254,
                    "stderr": (
                        "An error occurred (AccessDeniedException) when calling the DescribeSecret operation: "
                        "not authorized\n"
                    ),
                },
                "AccessDeniedException",
            ),
            (
                "endpoint-connection-error",
                {
                    "rc": 255,
                    "stderr": "Could not connect to the endpoint URL: https://secretsmanager.eu-central-1.amazonaws.com/\n",
                },
                "Could not connect",
            ),
            (
                "malformed-json",
                {"rc": 0, "stdout": "<html>502 Bad Gateway</html>"},
                "invalid_json",
            ),
            (
                "missing-arn",
                {"rc": 0, "json": {"Name": id_mig, "VersionIdsToStages": {"v1": ["AWSCURRENT"]}}},
                "unexpected ARN",
            ),
            (
                "wrong-region-arn",
                active_secret(id_mig, stages={"v1": ["AWSCURRENT"]}, region="us-east-1"),
                "unexpected ARN",
            ),
        ]
        for label, response, expected in cases:
            with self.subTest(case=label):
                scenario = {
                    id_mig: [response],
                    id_node: [active_secret(id_node, stages={"v1": ["AWSCURRENT"]})],
                }
                proc, calls, elapsed = self._run_script(scenario, timeout="60", interval="30")
                self.assertNotEqual(proc.returncode, 0)
                self.assertLess(elapsed, 15.0, f"{label} should fail immediately without polling")
                self.assertEqual(len(calls), 1)
                self.assertIn(expected, proc.stderr)

    def test_invalid_or_leading_zero_timeout_and_interval_fail_closed(self):
        id_mig = f"{PREFIX}/kern-migration-db"
        id_node = f"{PREFIX}/kern-node-db"
        scenario = {
            id_mig: [active_secret(id_mig, stages={"v1": ["AWSCURRENT"]})],
            id_node: [active_secret(id_node, stages={"v1": ["AWSCURRENT"]})],
        }
        for timeout, interval in (
            ("-1", "1"),
            ("abc", "1"),
            ("00", "1"),
            ("08", "1"),
            ("010", "1"),
            ("5", "0"),
            ("5", "00"),
            ("5", "01"),
            ("5", "08"),
            ("5", "abc"),
        ):
            with self.subTest(timeout=timeout, interval=interval):
                proc, calls, _ = self._run_script(scenario, timeout=timeout, interval=interval)
                self.assertNotEqual(proc.returncode, 0)
                self.assertEqual(calls, [])

    def test_real_tofu_executes_exact_block_noop_upgrade_and_failure_ordering(self):
        # Execute the exact terraform_data.kern_db_secrets block extracted from main.tf with the pinned OpenTofu
        # binary (built-in resource: zero providers, zero network/AWS access).
        tofu = tofu_bin()
        id_mig = f"{PREFIX}/kern-migration-db"
        id_node = f"{PREFIX}/kern-node-db"

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            aws_stub = bin_dir / "aws"
            aws_stub.write_text(STUB_AWS_PY, encoding="utf-8")
            aws_stub.chmod(aws_stub.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

            state_dir = tmp_path / "state"
            state_dir.mkdir()

            def write_scenario(secrets_map):
                (state_dir / "counts.json").unlink(missing_ok=True)
                (state_dir / "scenario.json").write_text(
                    json.dumps({"expected_region": REGION, "secrets": secrets_map}),
                    encoding="utf-8",
                )

            write_scenario(
                {
                    id_mig: [not_found(), active_secret(id_mig, stages={"v1": ["AWSCURRENT"]})],
                    id_node: [active_secret(id_node, stages={"v1": ["AWSCURRENT"]})],
                }
            )

            root_dir = tmp_path / "tf"
            root_dir.mkdir()
            (root_dir / "harness.tf").write_text(
                textwrap.dedent(
                    """\
                    variable "has_core" { type = bool }
                    variable "chart_sha256" { type = string }
                    variable "rotation" { type = number }
                    variable "values_doc" { type = string }

                    locals {
                      has_core        = var.has_core
                      chart_sha256    = var.chart_sha256
                      eingabe         = { rotation = var.rotation }
                      zentrale_values = [var.values_doc]
                      name            = "nordwind"
                      spec            = { account = "999988887777", region = "eu-central-1", factory = "werk" }
                    }

                    # Stand-in for helm_release.zentrale to verify depends_on ordering on failure and recovery.
                    resource "terraform_data" "downstream" {
                      input      = "${var.chart_sha256}:${var.rotation}:${var.values_doc}"
                      depends_on = [terraform_data.kern_db_secrets]
                    }
                    """
                )
                + "\n"
                + self.wait_block
                + "\n",
                encoding="utf-8",
            )

            env = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith(("TF_", "AWS_", "TG_", "TERRAGRUNT_"))
            }
            env.update(
                {
                    "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                    "STUB_STATE_DIR": str(state_dir),
                    "KERN_DB_WAIT_TIMEOUT": "10",
                    "KERN_DB_WAIT_INTERVAL": "1",
                    "TF_IN_AUTOMATION": "1",
                }
            )

            def run_tofu(*args, extra_env=None):
                run_env = dict(env, **(extra_env or {}))
                return subprocess.run(
                    [tofu, f"-chdir={root_dir}", *args],
                    env=run_env,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )

            def downstream_input():
                shown = run_tofu("show", "-json")
                self.assertEqual(shown.returncode, 0, shown.stderr)
                resources = json.loads(shown.stdout)["values"]["root_module"]["resources"]
                return next(r["values"]["input"] for r in resources if r["address"] == "terraform_data.downstream")

            init = run_tofu("init", "-no-color")
            self.assertEqual(init.returncode, 0, init.stderr)

            # 1. Standalone (has_core = false): creates zero wait resources, calls aws zero times.
            base_vars = ["-var=chart_sha256=aaa", "-var=rotation=0", "-var=values_doc=v1"]
            standalone = run_tofu("apply", "-auto-approve", "-no-color", "-var=has_core=false", *base_vars)
            self.assertEqual(standalone.returncode, 0, standalone.stdout + standalone.stderr)
            self.assertFalse((state_dir / "calls.jsonl").exists())

            # 2. Core-enabled first install (has_core = true): polls and succeeds on poll 2.
            core_apply = run_tofu("apply", "-auto-approve", "-no-color", "-var=has_core=true", *base_vars)
            self.assertEqual(core_apply.returncode, 0, core_apply.stdout + core_apply.stderr)
            calls_after_first = len((state_dir / "calls.jsonl").read_text(encoding="utf-8").splitlines())
            self.assertEqual(calls_after_first, 4)
            self.assertEqual(downstream_input(), "aaa:0:v1")

            # 3. No-op plan: exit code 0 means ZERO diff!
            noop_plan = run_tofu("plan", "-detailed-exitcode", "-no-color", "-var=has_core=true", *base_vars)
            self.assertEqual(noop_plan.returncode, 0, noop_plan.stdout + noop_plan.stderr)

            # 4. Rotation bump: triggers replacement and re-runs wait.
            rot_vars = ["-var=has_core=true", "-var=chart_sha256=aaa", "-var=rotation=1", "-var=values_doc=v1"]
            rot_plan = run_tofu("plan", "-detailed-exitcode", "-no-color", *rot_vars)
            self.assertEqual(rot_plan.returncode, 2, rot_plan.stdout + rot_plan.stderr)
            self.assertIn("must be replaced", rot_plan.stdout)

            rot_apply = run_tofu("apply", "-auto-approve", "-no-color", *rot_vars)
            self.assertEqual(rot_apply.returncode, 0, rot_apply.stdout + rot_apply.stderr)
            calls_after_rot = len((state_dir / "calls.jsonl").read_text(encoding="utf-8").splitlines())
            self.assertEqual(calls_after_rot, calls_after_first + 2)
            self.assertEqual(downstream_input(), "aaa:1:v1")

            # 5. Chart upgrade when a secret is missing: wait fails BEFORE downstream updates, then recovers on retry!
            write_scenario(
                {
                    id_mig: [active_secret(id_mig, stages={"v1": ["AWSCURRENT"]})],
                    id_node: [not_found()],
                }
            )
            chart_vars = ["-var=has_core=true", "-var=chart_sha256=bbb", "-var=rotation=1", "-var=values_doc=v1"]
            failed_upgrade = run_tofu(
                "apply", "-auto-approve", "-no-color", *chart_vars,
                extra_env={"KERN_DB_WAIT_TIMEOUT": "0", "KERN_DB_WAIT_INTERVAL": "1"},
            )
            self.assertNotEqual(failed_upgrade.returncode, 0)
            self.assertEqual(downstream_input(), "aaa:1:v1", "downstream must remain untouched when wait fails")

            write_scenario(
                {
                    id_mig: [active_secret(id_mig, stages={"v1": ["AWSCURRENT"]})],
                    id_node: [active_secret(id_node, stages={"v1": ["AWSCURRENT"]})],
                }
            )
            recovered = run_tofu("apply", "-auto-approve", "-no-color", *chart_vars)
            self.assertEqual(recovered.returncode, 0, recovered.stdout + recovered.stderr)
            self.assertEqual(downstream_input(), "bbb:1:v1")

            # 6. Values change (e.g. bootstrap-kern.sql or endpunkt): also re-triggers replacement.
            val_plan = run_tofu(
                "plan", "-detailed-exitcode", "-no-color",
                "-var=has_core=true", "-var=chart_sha256=bbb", "-var=rotation=1", "-var=values_doc=v2",
            )
            self.assertEqual(val_plan.returncode, 2, val_plan.stdout + val_plan.stderr)
            self.assertIn("must be replaced", val_plan.stdout)

            # 7. Flipping has_core true -> false destroys kern_db_secrets cleanly without calling aws.
            calls_before_flip = len((state_dir / "calls.jsonl").read_text(encoding="utf-8").splitlines())
            flip_off = run_tofu(
                "apply", "-auto-approve", "-no-color",
                "-var=has_core=false", "-var=chart_sha256=bbb", "-var=rotation=1", "-var=values_doc=v1",
            )
            self.assertEqual(flip_off.returncode, 0, flip_off.stdout + flip_off.stderr)
            calls_after_flip = len((state_dir / "calls.jsonl").read_text(encoding="utf-8").splitlines())
            self.assertEqual(calls_after_flip, calls_before_flip)

            # 8. Destroy is a clean no-op without calling aws.
            destroy = run_tofu(
                "destroy", "-auto-approve", "-no-color",
                "-var=has_core=false", "-var=chart_sha256=bbb", "-var=rotation=1", "-var=values_doc=v1",
            )
            self.assertEqual(destroy.returncode, 0, destroy.stdout + destroy.stderr)
            calls_after_destroy = len((state_dir / "calls.jsonl").read_text(encoding="utf-8").splitlines())
            self.assertEqual(calls_after_destroy, calls_after_flip)


if __name__ == "__main__":
    unittest.main()
