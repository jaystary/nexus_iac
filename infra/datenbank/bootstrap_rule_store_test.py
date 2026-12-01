#!/usr/bin/env python3
"""Offline contract and OpenTofu evaluation tests for unified PostgreSQL 18 database rule_store,
PG18 security parameters, and production RDS right-sizing (SPEC 6.7, Issue #137).

Verifies:
- infra/datenbank/bootstrap-rule-store.sql invariants:
  * client-side \\password order matches the exact 15 login roles (rule_store_migrator, rule_store_auditor,
    + 13 runtime logins), with zero \\password for any of the 18 managed NOLOGIN roles and zero plaintext PASSWORD;
  * strict cluster-wide role non-collision with bootstrap-enterprise.sql (siegel_rs_eigner, vertrag_owner,
    vertrag_writer, vertrag_reader; guards enterprise_owner LOGIN);
  * zero-churn drift loop skips exact desired steady-state memberships and repairs real drift via
    REVOKE ... GRANTED BY ... CASCADE;
  * verifies zero databases owned by and zero memberships granted by rule_store_migrator;
  * temporary non-superuser rule_store_owner grant is revoked BEFORE DO $verify$ so ZERO login roles
    hold standing active (SET/INHERIT) membership in any of the 5 owner roles.
- Real pinned OpenTofu console evaluation of exact locals and precondition conditions extracted directly
  from infra/datenbank/main.tf (never re-typed) for class, multiAz, gp3Iops (12000..64000, >= 400 GiB),
  and ruleStore PG >= 18.
"""

import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SQL_FILE = HERE / "bootstrap-rule-store.sql"
ENT_SQL_FILE = HERE / "bootstrap-enterprise.sql"
MAIN_TF = HERE / "main.tf"

EXPECTED_PASSWORD_ORDER = [
    "rule_store_migrator",
    "rule_store_auditor",
    "rs_writer_login",
    "rs_reader_login",
    "rs_idp_sync_login",
    "rs_declass_login",
    "t6_rs_writer_login",
    "t6_rs_reader_login",
    "t6_declass_login",
    "vertrag_writer_login",
    "vertrag_reader_login",
    "receipt_registrar_login",
    "cohort_publisher_login",
    "gate_batch_prover_login",
    "audit_verifikator_login",
]

MANAGED_NOLOGIN_ROLES = [
    "rule_store_owner",
    "siegel_rs_eigner",
    "rule_store_writer",
    "rule_store_reader",
    "idp_membership_sync",
    "declass_registrar",
    "rule_store_t6_owner",
    "siegel_t6_eigner",
    "vertrag_owner",
    "rule_store_t6_writer",
    "rule_store_t6_reader",
    "declass_t6_registrar",
    "vertrag_writer",
    "vertrag_reader",
    "receipt_registrar",
    "cohort_publisher",
    "gate_batch_prover",
    "audit_verifikator",
]


def _extract_precondition(tf_text: str, error_substring: str) -> str:
    """Extract the exact single-line condition expression from the precondition matching error_substring."""
    blocks = re.findall(r"precondition\s*\{([^}]+)\}", tf_text, flags=re.DOTALL)
    matches = []
    for blk in blocks:
        if error_substring in blk:
            m = re.search(r"(?m)^\s*condition\s*=\s*(.+)$", blk)
            if m:
                matches.append(m.group(1).strip())
    if len(matches) != 1:
        raise AssertionError(f"expected 1 precondition matching {error_substring!r}, found {len(matches)}")
    return matches[0]


class RuleStoreBootstrapOfflineTest(unittest.TestCase):
    def test_bootstrap_rule_store_sql_contract_and_non_collision(self):
        text = SQL_FILE.read_text(encoding="utf-8")

        pw_lines = re.findall(r"(?m)^\\password\s+(\S+)\s*$", text)
        self.assertEqual(pw_lines, EXPECTED_PASSWORD_ORDER)
        for nologin in MANAGED_NOLOGIN_ROLES:
            self.assertNotIn(nologin, pw_lines)
        self.assertNotRegex(text, r"(?i)\bPASSWORD\s+'")

        conn_pos = text.index("\\connect rule_store")
        sp_pos = text.index("SET search_path = pg_catalog, public;")
        revoke_pub_pos = text.index("REVOKE CREATE ON SCHEMA public FROM PUBLIC,")
        ext_pos = text.index("CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public;")
        owner_revoke_pos = text.index("DO $db_owner_revoke$")
        verify_pos = text.index("\nDO $verify$\n")
        pw_pos = text.index("\n\\password rule_store_migrator\n")
        login_pos = text.index("\nALTER ROLE rule_store_migrator LOGIN")
        post_verify_pos = text.index("\nDO $verify_logins$\n")
        self.assertLess(conn_pos, sp_pos)
        self.assertLess(sp_pos, revoke_pub_pos)
        self.assertLess(revoke_pub_pos, ext_pos)
        self.assertLess(ext_pos, owner_revoke_pos)
        self.assertLess(owner_revoke_pos, verify_pos)
        self.assertLess(verify_pos, pw_pos)
        self.assertLess(pw_pos, login_pos)
        self.assertLess(login_pos, post_verify_pos)

        self.assertNotRegex(text, r"(?i)\b(CREATE|ALTER)\s+ROLE\s+(enterprise_owner|outbox_worker|siegel_eigner)\b")
        self.assertIn("WHERE rolname = 'enterprise_owner' AND NOT rolcanlogin", text)
        self.assertIn("'enterprise_owner', 'enterprise_api', 'catalog_writer', 'outbox_worker', 'siegel_eigner'", text)

        ent_text = ENT_SQL_FILE.read_text(encoding="utf-8")
        self.assertIn("WHERE datname IN ('kern', 'keycloak', 'forgejo') \\gexec", ent_text)
        self.assertIn("WHERE d.datname IN ('kern', 'keycloak', 'forgejo', 'rule_store')", ent_text)

        for required in (
            "\\set ON_ERROR_STOP on",
            "SELECT 'CREATE DATABASE rule_store OWNER rule_store_owner'",
            "REVOKE %I FROM %I GRANTED BY %I CASCADE",
            "WITH INHERIT FALSE, SET FALSE, ADMIN TRUE",
            "GRANT rule_store_writer    TO rs_writer_login         WITH INHERIT FALSE, SET TRUE, ADMIN FALSE;",
            "GRANT audit_verifikator    TO audit_verifikator_login WITH INHERIT FALSE, SET TRUE, ADMIN FALSE;",
            "REVOKE ALL ON DATABASE rule_store FROM PUBLIC;",
            "GRANT CONNECT, CREATE ON DATABASE rule_store TO rule_store_migrator;",
            "WHERE d.datname IN ('kern', 'keycloak', 'forgejo', 'enterprise')",
            "AND has_database_privilege(r.rolname, 'rule_store', 'CONNECT')",
            "AND NOT (d.datname = 'rule_store' AND r.rolname = 'rule_store_owner')",
            "WHERE g.rolname = 'rule_store_migrator'",
            "REVOKE INHERIT OPTION FOR %I FROM %I",
            "REVOKE SET OPTION FOR %I FROM %I",
            "AND NOT rolbypassrls AND NOT rolreplication",
            "WHERE r.rolname <> 'rule_store_owner'",
        ):
            self.assertIn(required, text, f"bootstrap-rule-store.sql missing {required!r}")

    def test_datenbank_tofu_sizing_pg18_params_and_rule_store_output(self):
        main_tf = MAIN_TF.read_text(encoding="utf-8")
        for required in (
            '"log_parameter_max_length"',
            '"log_parameter_max_length_on_error"',
            '"track_functions"',
            'output "rule_store_database"',
            'has_rule_store_db',
            'multi_az',
            'iops',
            r'm7g\\.(large|xlarge|2xlarge|4xlarge)',
        ):
            self.assertIn(required, main_tf, f"infra/datenbank/main.tf missing {required!r}")

        toolchain = subprocess.run(
            [sys.executable, str(ROOT / "tools/toolchain/fetch.py"), "--dir"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        tofu = str(pathlib.Path(toolchain) / "bin" / "tofu")

        with tempfile.TemporaryDirectory(prefix="nc2-db-eval-") as tmp:
            tmp_path = pathlib.Path(tmp)
            local_names = ("db", "major", "multi_az", "gp3_iops", "has_rule_store_db")
            extracted = []
            for ln in local_names:
                m = re.search(rf"(?m)^\s*{re.escape(ln)}\s*=\s*(.+)$", main_tf)
                self.assertIsNotNone(m, f"infra/datenbank/main.tf missing single-line local {ln}")
                extracted.append(f"  {ln} = {m.group(1)}")
            # Extract the EXACT precondition condition expressions from infra/datenbank/main.tf (never re-typed).
            extracted.append(f"  class_ok = {_extract_precondition(main_tf, 'spec.datenbank.klasse must be')}")
            extracted.append(f"  multi_az_ok = {_extract_precondition(main_tf, 'spec.datenbank.multiAz: false is forbidden')}")
            extracted.append(f"  gp3_iops_ok = {_extract_precondition(main_tf, 'spec.datenbank.gp3Iops must be')}")
            extracted.append(f"  rule_store_pg_ok = {_extract_precondition(main_tf, 'spec.core.ruleStore requires PostgreSQL 18')}")

            cases = [
                (
                    "prod-m7g-pg18-rule-store",
                    "spec:\n"
                    "  typ: prod\n"
                    "  datenbank:\n"
                    "    version: '18.6'\n"
                    "    klasse: db.m7g.2xlarge\n"
                    "    speicherGb: 500\n"
                    "    multiAz: true\n"
                    "    gp3Iops: 16000\n"
                    "  core:\n"
                    "    ruleStore:\n"
                    "      ready: false\n"
                    "      image:\n"
                    "        tag: 0.1.0-abc1234\n"
                    "        digest: sha256:" + "a" * 64 + "\n",
                    {
                        "local.has_rule_store_db": "true",
                        "local.major": '"18"',
                        "local.multi_az": "true",
                        "local.gp3_iops": "16000",
                        "local.class_ok": "true",
                        "local.multi_az_ok": "true",
                        "local.gp3_iops_ok": "true",
                        "local.rule_store_pg_ok": "true",
                    },
                ),
                (
                    "prod-default-multi-az-true",
                    "spec:\n  typ: prod\n  datenbank:\n    version: '18.6'\n    klasse: db.m7g.large\n    speicherGb: 100\n",
                    {
                        "local.has_rule_store_db": "false",
                        "local.multi_az": "true",
                        "local.multi_az_ok": "true",
                        "local.gp3_iops_ok": "true",
                    },
                ),
                (
                    "prod-multi-az-false-refused",
                    "spec:\n  typ: prod\n  datenbank:\n    version: '18.6'\n    klasse: db.m7g.large\n    speicherGb: 100\n    multiAz: false\n",
                    {
                        "local.multi_az": "false",
                        "local.multi_az_ok": "false",
                    },
                ),
                (
                    "gp3-iops-below-12000-refused",
                    "spec:\n  typ: bau\n  datenbank:\n    version: '18.6'\n    klasse: db.m7g.large\n    speicherGb: 500\n    gp3Iops: 11999\n",
                    {
                        "local.gp3_iops_ok": "false",
                    },
                ),
                (
                    "gp3-iops-under-400gb-refused",
                    "spec:\n  typ: bau\n  datenbank:\n    version: '18.6'\n    klasse: db.t4g.small\n    speicherGb: 100\n    gp3Iops: 16000\n",
                    {
                        "local.multi_az": "false",
                        "local.gp3_iops_ok": "false",
                    },
                ),
                (
                    "rule-store-pg17-refused",
                    "spec:\n  typ: bau\n  datenbank:\n    version: '17.11'\n    klasse: db.t4g.small\n    speicherGb: 40\n  core:\n    ruleStore:\n      ready: false\n      image:\n        tag: 0.1.0-abc1234\n        digest: sha256:" + "a" * 64 + "\n",
                    {
                        "local.has_rule_store_db": "true",
                        "local.rule_store_pg_ok": "false",
                    },
                ),
            ]
            for label, spec_yaml, expected in cases:
                cdir = tmp_path / label
                cdir.mkdir()
                mf = cdir / "m.yaml"
                mf.write_text(spec_yaml, encoding="utf-8")
                (cdir / "main.tf").write_text(
                    "locals {\n"
                    f'  spec = yamldecode(file("{mf.as_posix()}")).spec\n'
                    "  has_core = try(local.spec.core, null) != null\n"
                    + "\n".join(extracted)
                    + "\n}\n",
                    encoding="utf-8",
                )
                queries = list(expected.keys())
                res = subprocess.run(
                    [tofu, f"-chdir={cdir}", "console", "-no-color"],
                    input="\n".join(queries) + "\n",
                    capture_output=True, text=True,
                )
                self.assertEqual(res.returncode, 0, f"{label}: {res.stdout}{res.stderr}")
                got = [ln.strip() for ln in res.stdout.strip().splitlines() if ln.strip()]
                self.assertEqual(got, list(expected.values()), f"{label}: queries={queries} got={got}")


if __name__ == "__main__":
    unittest.main()
