#!/usr/bin/env python3
"""Offline guard & behavioral tests for the shared DB Secrets Manager readiness wait in infra/zentrale/wurzel/main.tf
(Issues #13, #119).

Covers:
- Access rule (no secret held): zero get-secret-value or aws_secretsmanager_secret_version anywhere in
  infra/zentrale/wurzel/*.tf; describe-secret stays metadata-only with endpoint overrides disabled and checks both the
  ARN prefix and exact Name == id.
- Wiring and ordering guard: shared local.db_secrets_wait_script is used by both terraform_data.kern_db_secrets
  (count = local.has_core ? 1 : 0) and terraform_data.enterprise_db_secrets (count = local.has_enterprise_db ? 1 : 0),
  triggers_replace covers chart_sha256, rotation, local.zentrale_values, and helm_release.zentrale's own settings,
  data.aws_db_instance.zentrale enforces PG18+ when has_enterprise_db, and helm_release.zentrale depends_on both waits.
- Template lint + shared behavioral tests against a local stub aws binary for both kern and enterprise wait configs
  (ready, ResourceNotFound retry -> ready, DeletedDate fail-closed, ARN mismatch fail-closed, timeout).
"""

import os
import pathlib
import re
import stat
import subprocess
import tempfile
import textwrap
import unittest

HERE = pathlib.Path(__file__).resolve().parent
MAIN_TF = HERE / "main.tf"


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


def extract_block(text, header_re, label):
    match = re.search(header_re, text, re.M)
    if not match:
        raise AssertionError(f"{label} not found")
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
    raise AssertionError(f"unterminated {label}")


def extract_shared_wait_script(main_text):
    match = re.search(
        r"(?m)^\s*db_secrets_wait_script\s*=\s*<<-([A-Za-z_][A-Za-z0-9_]*)\n(.*?)\n\s*\1\s*$",
        main_text,
        re.S,
    )
    if not match:
        raise AssertionError("local.db_secrets_wait_script <<-MARKER heredoc not found")
    raw = textwrap.dedent(match.group(2))
    if re.search(r"(?<!\$)\$\{", raw):
        raise AssertionError("unexpected unescaped HCL interpolation inside db_secrets_wait_script heredoc")
    if re.search(r"(?<!%)%\{", raw):
        raise AssertionError("unexpected unescaped HCL directive inside db_secrets_wait_script heredoc")
    return raw.replace("$${", "${").replace("%%{", "%{")


class KernDbWaitGuardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main_text = MAIN_TF.read_text(encoding="utf-8")
        cls.wait_block = extract_block(cls.main_text, r'^resource\s+"terraform_data"\s+"kern_db_secrets"\s*\{', "terraform_data.kern_db_secrets")
        cls.ent_wait_block = extract_block(cls.main_text, r'^resource\s+"terraform_data"\s+"enterprise_db_secrets"\s*\{', "terraform_data.enterprise_db_secrets")
        cls.rs_wait_block = extract_block(cls.main_text, r'^resource\s+"terraform_data"\s+"rule_store_db_secrets"\s*\{', "terraform_data.rule_store_db_secrets")
        cls.db_data_block = extract_block(cls.main_text, r'^data\s+"aws_db_instance"\s+"zentrale"\s*\{', "data.aws_db_instance.zentrale")
        cls.helm_block = extract_block(cls.main_text, r'^resource\s+"helm_release"\s+"zentrale"\s*\{', "helm_release.zentrale")
        cls.script = extract_shared_wait_script(cls.main_text)

    def test_no_secret_value_read_anywhere_in_root(self):
        for tf_path in sorted(HERE.glob("*.tf")):
            tf_text = tf_path.read_text(encoding="utf-8")
            self.assertNotIn("get-secret-value", tf_text, tf_path.name)
            self.assertNotIn("aws_secretsmanager_secret_version", tf_text, tf_path.name)

        self.assertIn("aws secretsmanager describe-secret", self.script)
        self.assertIn('arn.startswith(want_prefix)', self.script)
        self.assertIn('doc.get("Name")', self.script)
        self.assertIn('name != secret_id', self.script)
        self.assertIn('doc.get("DeletedDate")', self.script)
        for label, block in (
            ("kern_db_secrets", self.wait_block),
            ("enterprise_db_secrets", self.ent_wait_block),
            ("rule_store_db_secrets", self.rs_wait_block),
        ):
            code = strip_comments(block)
            self.assertIn('AWS_PAGER                           = ""', code, label)
            self.assertIn('AWS_CLI_AUTO_PROMPT                 = "off"', code, label)
            self.assertIn('AWS_IGNORE_CONFIGURED_ENDPOINT_URLS = "true"', code, label)
            self.assertIn("command = local.db_secrets_wait_script", code, label)

    def test_gating_triggers_pg18_postcondition_and_release_ordering(self):
        for label, block, count_expr, prefix_str, secrets_str in (
            (
                "kern_db_secrets",
                self.wait_block,
                r"local\.has_core\s*\?\s*1\s*:\s*0",
                'prefix  = "fabrik/${local.spec.factory}/${local.name}/core"',
                'secrets = ["kern-migration-db", "kern-node-db"]',
            ),
            (
                "enterprise_db_secrets",
                self.ent_wait_block,
                r"local\.has_enterprise_db\s*\?\s*1\s*:\s*0",
                'prefix  = "fabrik/${local.spec.factory}/${local.name}/adapter-${local.enterprise_rds_adapter.name}"',
                'secrets = ["enterprise-owner-db", "enterprise-api-db", "catalog-writer-db"]',
            ),
            (
                "rule_store_db_secrets",
                self.rs_wait_block,
                r"local\.has_rule_store_db\s*\?\s*1\s*:\s*0",
                'prefix  = "fabrik/${local.spec.factory}/${local.name}/rule-store"',
                '"rule-store-migrator-db"',
            ),
        ):
            code = strip_comments(block)
            self.assertRegex(code, rf"(?m)^\s*count\s*=\s*{count_expr}\s*$", label)
            tr_match = re.search(r"triggers_replace\s*=\s*\[(.*?)\]", code, re.S)
            self.assertIsNotNone(tr_match, f"{label}: triggers_replace not found")
            triggers_body = tr_match.group(1)
            for token in (
                "local.chart_sha256",
                "try(local.eingabe.rotation, 0)",
                "sha256(jsonencode(local.zentrale_values))",
                "local.zentrale_release.timeout",
                "local.zentrale_release.max_history",
                "local.zentrale_release.replace",
                "local.zentrale_release.wait_for_jobs",
            ):
                self.assertIn(token, triggers_body, f"{label}: triggers_replace missing {token}")
            self.assertIn("account = local.spec.account", code, label)
            self.assertIn(prefix_str, code, label)
            self.assertIn(secrets_str, code, label)
            self.assertIn('interpreter = ["/bin/sh", "-c"]', code, label)

        self.assertNotIn("siegel_eigner", strip_comments(self.ent_wait_block))
        self.assertNotIn("outbox_worker", strip_comments(self.ent_wait_block))
        self.assertNotIn("outbox-worker", strip_comments(self.ent_wait_block))
        rs_code = strip_comments(self.rs_wait_block)
        for rs_secret in (
            "rule-store-migrator-db",
            "rule-store-auditor-db",
            "rs-writer-db",
            "rs-reader-db",
            "rs-idp-sync-db",
            "rs-declass-db",
            "t6-rs-writer-db",
            "t6-rs-reader-db",
            "t6-declass-db",
            "vertrag-writer-db",
            "vertrag-reader-db",
            "receipt-registrar-db",
            "cohort-publisher-db",
            "gate-batch-prover-db",
            "audit-verifikator-db",
        ):
            self.assertIn(f'"{rs_secret}"', rs_code, f"rule_store_db_secrets missing {rs_secret}")
        db_code = strip_comments(self.db_data_block)
        self.assertIn("!local.has_enterprise_db || try(tonumber(split(\".\", self.engine_version)[0]) >= 18, false)", db_code)
        self.assertIn("!local.has_rule_store_db || try(tonumber(split(\".\", self.engine_version)[0]) >= 18, false)", db_code)

        helm_code = strip_comments(self.helm_block)
        for field in ("wait_for_jobs", "replace", "max_history", "timeout"):
            self.assertRegex(helm_code, rf"(?m)^\s*{field}\s*=\s*local\.zentrale_release\.{field}\s*$")
        self.assertRegex(helm_code, r"depends_on\s*=\s*\[[^\]]*terraform_data\.kern_db_secrets[^\]]*\]")
        self.assertRegex(helm_code, r"depends_on\s*=\s*\[[^\]]*terraform_data\.enterprise_db_secrets[^\]]*\]")
        self.assertRegex(helm_code, r"depends_on\s*=\s*\[[^\]]*terraform_data\.rule_store_db_secrets[^\]]*\]")

    def test_wait_script_posix_syntax_and_shared_behavior(self):
        syntax = subprocess.run(["/bin/sh", "-n"], input=self.script, text=True, capture_output=True)
        self.assertEqual(syntax.returncode, 0, syntax.stderr)
        py_match = re.search(r"python3 -c '\n(.*?)\n'\s+\"\$REGION\"", self.script, re.S)
        self.assertIsNotNone(py_match, "inline python3 metadata parser not found")
        compile(py_match.group(1), "<db_secrets_wait_script>", "exec")

        with tempfile.TemporaryDirectory(prefix="db-wait-beh-") as tmp:
            bin_dir = pathlib.Path(tmp) / "bin"
            bin_dir.mkdir()
            state_file = pathlib.Path(tmp) / "calls"
            stub_aws = bin_dir / "aws"
            stub_aws.write_text(
                "#!/usr/bin/env python3\n"
                "import json, os, sys\n"
                "args = sys.argv[1:]\n"
                "sid = args[args.index('--secret-id') + 1]\n"
                "mode = os.environ['STUB_MODE']\n"
                "if mode == 'retry_once':\n"
                "    sf = os.environ['STUB_STATE']\n"
                "    n = int(open(sf).read()) if os.path.exists(sf) else 0\n"
                "    open(sf, 'w').write(str(n + 1))\n"
                "    if n == 0:\n"
                "        sys.stderr.write('An error occurred (ResourceNotFoundException)\\n')\n"
                "        sys.exit(254)\n"
                "elif mode == 'not_found':\n"
                "    sys.stderr.write('An error occurred (ResourceNotFoundException)\\n')\n"
                "    sys.exit(254)\n"
                "acct = ('1' * 12) if mode == 'bad_arn' else '999988887777'\n"
                "doc = {'ARN': f'arn:aws:secretsmanager:eu-central-1:{acct}:secret:{sid}-AbCdEf', 'Name': sid, 'VersionIdsToStages': {'v1': ['AWSCURRENT']}}\n"
                "if mode == 'deleted':\n"
                "    doc['DeletedDate'] = '2026-11-26T00:00:00Z'\n"
                "print(json.dumps(doc))\n",
                encoding="utf-8",
            )
            stub_aws.chmod(stub_aws.stat().st_mode | stat.S_IXUSR)

            for label, ns, prefix, secrets in (
                ("kern-db-secrets", "core", "fabrik/werk/nordwind/core", "kern-migration-db kern-node-db"),
                ("enterprise-db-secrets", "adapter-enterprise-store", "fabrik/werk/nordwind/adapter-enterprise-store", "enterprise-owner-db enterprise-api-db catalog-writer-db"),
            ):
                base_env = {
                    **os.environ,
                    "PATH": f"{bin_dir}:{os.environ['PATH']}",
                    "STUB_STATE": str(state_file),
                    "WAIT_LABEL": label,
                    "WAIT_NAMESPACE": ns,
                    "WAIT_TIMEOUT": "3",
                    "WAIT_INTERVAL": "1",
                    "ACCOUNT": "999988887777",
                    "REGION": "eu-central-1",
                    "PREFIX": prefix,
                    "SECRETS": secrets,
                }
                for mode, want_rc, want_out in (
                    ("ready", 0, f"{label} ready:"),
                    ("retry_once", 0, f"{label} ready:"),
                    ("deleted", 1, "scheduled for deletion"),
                    ("bad_arn", 1, "unexpected ARN"),
                    ("not_found", 1, "timed out"),
                ):
                    state_file.unlink(missing_ok=True)
                    env = {**base_env, "STUB_MODE": mode}
                    if mode == "not_found":
                        env["WAIT_TIMEOUT"] = "0"
                    res = subprocess.run(["/bin/sh", "-c", self.script], env=env, text=True, capture_output=True)
                    self.assertEqual(res.returncode, want_rc, f"{label}/{mode}: {res.stdout}{res.stderr}")
                    self.assertIn(want_out, res.stdout + res.stderr, f"{label}/{mode}")


if __name__ == "__main__":
    unittest.main()
