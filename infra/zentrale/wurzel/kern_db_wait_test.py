#!/usr/bin/env python3
"""Offline guard tests for the spec.core Secrets Manager readiness wait in infra/zentrale/wurzel/main.tf (Issue #13).

Runtime polling, retry, and timeout behaviour against AWS Secrets Manager is proven live on the probe
(tools/ausrollen/ausserhalb-iac.md B6.2 bullet 1 and B3.6). Offline tests cover only guards:
- Access rule (no secret held): zero get-secret-value or aws_secretsmanager_secret_version anywhere in
  infra/zentrale/wurzel/*.tf; describe-secret stays metadata-only with endpoint overrides disabled and checks both the
  ARN prefix and exact Name == id.
- Wiring and ordering guard: terraform_data.kern_db_secrets has count = local.has_core ? 1 : 0, triggers_replace covers
  chart_sha256, rotation, local.zentrale_values, and helm_release.zentrale's own settings (timeout, max_history,
  replace, wait_for_jobs — shared via local.zentrale_release) without redundant local.has_core, input holds metadata
  names only, and helm_release.zentrale depends_on terraform_data.kern_db_secrets.
- Template lint: the <<-EOT wait command has no unescaped HCL interpolations/directives, passes POSIX /bin/sh -n, and
  its inline Python metadata validator compiles cleanly.
"""

import pathlib
import re
import subprocess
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
    if re.search(r"(?<!\$)\$\{", raw):
        raise AssertionError("unexpected unescaped HCL interpolation inside local-exec command heredoc")
    if re.search(r"(?<!%)%\{", raw):
        raise AssertionError("unexpected unescaped HCL directive inside local-exec command heredoc")
    return raw.replace("$${", "${").replace("%%{", "%{")


class KernDbWaitGuardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main_text = MAIN_TF.read_text(encoding="utf-8")
        cls.wait_block = extract_resource_block(cls.main_text, "terraform_data", "kern_db_secrets")
        cls.ent_wait_block = extract_resource_block(cls.main_text, "terraform_data", "enterprise_db_secrets")
        cls.helm_block = extract_resource_block(cls.main_text, "helm_release", "zentrale")
        cls.script = extract_wait_script(cls.wait_block)
        cls.ent_script = extract_wait_script(cls.ent_wait_block)

    def test_no_secret_value_read_anywhere_in_root(self):
        # Access rule (no secret held): zero get-secret-value or secret_version reads anywhere in infra/zentrale/wurzel/*.tf.
        for tf_path in sorted(HERE.glob("*.tf")):
            tf_text = tf_path.read_text(encoding="utf-8")
            self.assertNotIn("get-secret-value", tf_text, tf_path.name)
            self.assertNotIn("aws_secretsmanager_secret_version", tf_text, tf_path.name)

        code = strip_comments(self.wait_block)
        self.assertIn("aws secretsmanager describe-secret", self.script)
        self.assertIn('AWS_PAGER                           = ""', code)
        self.assertIn('AWS_CLI_AUTO_PROMPT                 = "off"', code)
        self.assertIn('AWS_IGNORE_CONFIGURED_ENDPOINT_URLS = "true"', code)
        # Identity check: verify both ARN prefix (region/account/secret_id) and exact Name == secret_id.
        self.assertIn('arn.startswith(want_prefix)', self.script)
        self.assertIn('doc.get("Name")', self.script)
        self.assertIn('name != secret_id', self.script)
        self.assertIn('doc.get("DeletedDate")', self.script)

    def test_has_core_gating_triggers_and_release_ordering(self):
        code = strip_comments(self.wait_block)
        self.assertRegex(code, r"(?m)^\s*count\s*=\s*local\.has_core\s*\?\s*1\s*:\s*0\s*$")

        tr_match = re.search(r"triggers_replace\s*=\s*\[(.*?)\]", code, re.S)
        self.assertIsNotNone(tr_match, "triggers_replace list not found")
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
            self.assertIn(token, triggers_body, f"triggers_replace missing {token}")
        self.assertNotIn("local.has_core", triggers_body, "local.has_core is redundant under count = local.has_core ? 1 : 0")

        self.assertIn("account = local.spec.account", code)
        self.assertIn('prefix  = "fabrik/${local.spec.factory}/${local.name}/core"', code)
        self.assertIn('secrets = ["kern-migration-db", "kern-node-db"]', code)
        self.assertIn('interpreter = ["/bin/sh", "-c"]', code)

        # Drift guard: helm_release.zentrale binds its settings to the same local.zentrale_release fields and depends_on the wait.
        helm_code = strip_comments(self.helm_block)
        for field in ("wait_for_jobs", "replace", "max_history", "timeout"):
            self.assertRegex(helm_code, rf"(?m)^\s*{field}\s*=\s*local\.zentrale_release\.{field}\s*$")
        self.assertRegex(helm_code, r"depends_on\s*=\s*\[[^\]]*terraform_data\.kern_db_secrets[^\]]*\]")

    def test_wait_script_heredoc_and_posix_syntax(self):
        for label, script in (("kern_db_secrets", self.script), ("enterprise_db_secrets", self.ent_script)):
            syntax = subprocess.run(["/bin/sh", "-n"], input=script, text=True, capture_output=True)
            self.assertEqual(syntax.returncode, 0, f"{label}: {syntax.stderr}")
            py_match = re.search(r"python3 -c '\n(.*?)\n'\s+\"\$REGION\"", script, re.S)
            self.assertIsNotNone(py_match, f"{label}: inline python3 metadata parser not found")
            compile(py_match.group(1), f"<{label}>", "exec")

    def test_enterprise_db_secrets_wait_gating_and_release_ordering(self):
        code = strip_comments(self.ent_wait_block)
        self.assertRegex(code, r"(?m)^\s*count\s*=\s*local\.has_enterprise_db\s*\?\s*1\s*:\s*0\s*$")
        self.assertIn('aws secretsmanager describe-secret', self.ent_script)
        self.assertIn('AWS_IGNORE_CONFIGURED_ENDPOINT_URLS = "true"', code)
        self.assertIn('prefix  = "fabrik/${local.spec.factory}/${local.name}/adapter-${local.enterprise_rds_adapter.name}"', code)
        self.assertIn('secrets = ["enterprise-owner-db", "enterprise-api-db", "catalog-writer-db"]', code)
        self.assertNotIn("siegel_eigner", code)
        helm_code = strip_comments(self.helm_block)
        self.assertRegex(helm_code, r"depends_on\s*=\s*\[[^\]]*terraform_data\.enterprise_db_secrets[^\]]*\]")


if __name__ == "__main__":
    unittest.main()
