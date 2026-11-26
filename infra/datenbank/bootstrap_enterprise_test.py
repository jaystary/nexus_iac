#!/usr/bin/env python3
"""Contract and PostgreSQL 18 bootstrap tests for logical database enterprise (SPEC 4.11, 6.7, Issue #119).

Always runs offline checks:
- infra/datenbank/bootstrap-enterprise.sql syntax/contract invariants (client-side \\password order, zero plaintext
  passwords, NOLOGIN PASSWORD NULL on siegel_eigner, NOBYPASSRLS on all four roles, \\connect enterprise,
  CREATE EXTENSION IF NOT EXISTS btree_gist, and DO $verify$ assertions);
- infra/datenbank/main.tf validates cleanly with the real pinned OpenTofu binary against a manifest declaring a
  kind: schema-pg-rds adapter and exposes output "enterprise_database" without holding credentials.

When NIAC1_PG18_URL (a PostgreSQL 18 superuser/rds_superuser connection URL pointing at database postgres) is set,
also runs the live local PG18 integration proof:
- executes bootstrap.sql, bootstrap-kern.sql, and bootstrap-enterprise.sql twice (proving strict idempotency);
- verifies btree_gist is installed in database enterprise and enforces a real bitemporal GiST EXCLUDE constraint;
- verifies enterprise_owner owns database enterprise and can SET ROLE siegel_eigner to transfer SECURITY DEFINER
  function ownership without RDS master credentials;
- verifies enterprise_api and catalog_writer have rolcanlogin = true, rolbypassrls = false, rolsuper = false,
  rolcreatedb = false, rolcreaterole = false, zero membership in enterprise_owner/siegel_eigner, and zero DELETE
  grants (confirming DELETE fails with permission denied even on tables where SELECT/INSERT/UPDATE are granted);
- verifies siegel_eigner has rolcanlogin = false, rolbypassrls = false, rolsuper = false, and cannot log in.
"""

import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import urlparse, urlunparse

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SQL_FILE = HERE / "bootstrap-enterprise.sql"
KERN_SQL_FILE = HERE / "bootstrap-kern.sql"
BASE_SQL_FILE = HERE / "bootstrap.sql"


def _replace_db_and_creds(base_url, dbname, user=None, password=None):
    parsed = urlparse(base_url)
    u = user if user is not None else parsed.username
    p = password if password is not None else parsed.password
    host = parsed.hostname or "127.0.0.1"
    port = f":{parsed.port}" if parsed.port else ""
    auth = f"{u}:{p}@" if p is not None else (f"{u}@" if u else "")
    return urlunparse((parsed.scheme, f"{auth}{host}{port}", f"/{dbname}", "", parsed.query, ""))


def _run_psql(url, *, sql_file=None, sql_cmd=None, stdin_text=None):
    container = os.environ.get("NIAC1_PG18_CONTAINER")
    if container:
        cmd = ["docker", "exec", "-i", container, "psql", "-X", "-v", "ON_ERROR_STOP=1", "-At", url]
        if sql_file is not None:
            rel = pathlib.Path(sql_file).resolve().relative_to(ROOT).as_posix()
            cmd += ["-f", f"/work/{rel}"]
    else:
        cmd = ["psql", "-X", "-v", "ON_ERROR_STOP=1", "-At", url]
        if sql_file is not None:
            cmd += ["-f", str(sql_file)]
    if sql_cmd is not None:
        cmd += ["-c", sql_cmd]
    return subprocess.run(cmd, input=stdin_text, text=True, capture_output=True, check=False)


class EnterpriseBootstrapOfflineTest(unittest.TestCase):
    def test_bootstrap_enterprise_sql_contract(self):
        text = SQL_FILE.read_text(encoding="utf-8")
        # Client-side SCRAM password prompts in exact deterministic order (never in SQL literals or logs).
        pw_lines = re.findall(r"(?m)^\\password\s+(\S+)\s*$", text)
        self.assertEqual(pw_lines, ["enterprise_owner", "enterprise_api", "catalog_writer"])
        self.assertNotIn("\\password siegel_eigner", text)
        self.assertNotRegex(text, r"(?i)\bPASSWORD\s+'")

        for required in (
            "\\set ON_ERROR_STOP on",
            "ARRAY['enterprise_owner', 'enterprise_api', 'catalog_writer', 'siegel_eigner']",
            "ALTER ROLE enterprise_owner LOGIN NOCREATEDB NOCREATEROLE;",
            "ALTER ROLE enterprise_api LOGIN NOCREATEDB NOCREATEROLE;",
            "ALTER ROLE catalog_writer LOGIN NOCREATEDB NOCREATEROLE;",
            "ALTER ROLE siegel_eigner NOLOGIN PASSWORD NULL NOCREATEDB NOCREATEROLE;",
            "GRANT enterprise_owner TO CURRENT_USER;",
            "GRANT siegel_eigner TO enterprise_owner WITH INHERIT FALSE, SET TRUE;",
            "SELECT 'CREATE DATABASE enterprise OWNER enterprise_owner'",
            "REVOKE ALL ON DATABASE enterprise FROM PUBLIC;",
            "GRANT CONNECT ON DATABASE enterprise TO enterprise_api, catalog_writer;",
            "\\connect enterprise",
            "CREATE EXTENSION IF NOT EXISTS btree_gist;",
            "REVOKE CREATE ON SCHEMA public FROM PUBLIC;",
            "AND NOT rolbypassrls",
            "has_table_privilege(r.rolname, c.oid, 'DELETE')",
        ):
            self.assertIn(required, text, f"bootstrap-enterprise.sql missing {required!r}")

    def test_datenbank_main_tf_validates_with_schema_pg_rds_manifest(self):
        main_tf = (HERE / "main.tf").read_text(encoding="utf-8")
        for required in (
            'enterprise_rds_adapters',
            'output "enterprise_database"',
            'extensions           = ["btree_gist"]',
            'owner_role           = "enterprise_owner"',
            'api_role             = "enterprise_api"',
            'catalog_writer_role  = "catalog_writer"',
            'seal_owner_role      = "siegel_eigner"',
            'bootstrap-enterprise.sql',
        ):
            self.assertIn(required, main_tf, f"infra/datenbank/main.tf missing {required!r}")

        toolchain = subprocess.run(
            [sys.executable, str(ROOT / "tools/toolchain/fetch.py"), "--dir"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        tofu = str(pathlib.Path(toolchain) / "bin" / "tofu")
        with tempfile.TemporaryDirectory(prefix="niac1-db-validate-") as tmp:
            tmp_path = pathlib.Path(tmp)
            repo = tmp_path / "repo"
            files = subprocess.run(
                ["git", "-C", str(ROOT), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                check=True, capture_output=True,
            ).stdout.decode("utf-8").split("\0")
            for rel in filter(None, files):
                if (ROOT / rel).is_file():
                    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(ROOT / rel, repo / rel)

            manifest_path = repo / "infra/installationen/nordwind.yaml"
            rds_core_block = (
                "  core:\n"
                "    kernelReady: false\n"
                "    kernelAudience: nexus-kernel\n"
                "    kernelPath: core/kernel\n"
                "    controllerPath: core/workspace-controller\n"
                "    tokenProxyPath: /oidc/token\n"
                "    usageKinds:\n"
                "      cpu:\n"
                "        name: workspace-cpu\n"
                "        unit: mcpu-s\n"
                "      memory:\n"
                "        name: workspace-memory\n"
                "        unit: mib-s\n"
                "      storage:\n"
                "        name: workspace-storage\n"
                "        unit: gib-h\n"
                "      ownNode:\n"
                "        name: workspace-own-node\n"
                "        unit: node-s\n"
                "    kernelChart:\n"
                "      commit: e91d8e064203493dc288b13484c86234a773a49c\n"
                "      version: 0.2.3\n"
                "      digest: sha256:" + "a" * 64 + "\n"
                "    kernelImage:\n"
                "      tag: 0.2.3-e91d8e0\n"
                "      digest: sha256:bfd7a6f571f98d269fbcedb8b280efa472ef8551c411661de1ae58d5386c1236\n"
                "    signer:\n"
                "      kms: true\n"
                "      key: node-1\n"
                "    adapterChart:\n"
                "      version: 0.1.0\n"
                "      digest: sha256:" + "d" * 64 + "\n"
                "    adapters:\n"
                "      - name: enterprise-store\n"
                "        port: 8443\n"
                "        kind: schema-pg-rds\n"
                "        rds:\n"
                "          image:\n"
                "            tag: 0.1.0-abc1234\n"
                "            digest: sha256:" + "e" * 64 + "\n"
                "          schemaConfigMap: enterprise-schema\n"
                "          catalogConfigMap: enterprise-catalog\n"
            )
            manifest_path.write_text(manifest_path.read_text(encoding="utf-8") + rds_core_block, encoding="utf-8")
            env = os.environ.copy()
            env["TF_DATA_DIR"] = str(tmp_path / "tf-data")
            env["TF_WORKSPACE"] = "nordwind"
            env["TF_PLUGIN_CACHE_DIR"] = str(pathlib.Path(toolchain).parent / "plugins")
            subprocess.run(
                [tofu, "-chdir=" + str(repo / "infra/datenbank"), "init", "-backend=false", "-input=false", "-lockfile=readonly", "-no-color"],
                check=True, env=env, capture_output=True,
            )
            val = subprocess.run(
                [tofu, "-chdir=" + str(repo / "infra/datenbank"), "validate", "-no-color"],
                env=env, capture_output=True, text=True,
            )
            self.assertEqual(val.returncode, 0, val.stdout + val.stderr)


@unittest.skipUnless(os.environ.get("NIAC1_PG18_URL"), "set NIAC1_PG18_URL to run live PostgreSQL 18 bootstrap proof")
class EnterpriseBootstrapLivePg18Test(unittest.TestCase):
    def test_live_pg18_bootstrap_idempotency_btree_gist_and_least_privilege(self):
        base_url = os.environ["NIAC1_PG18_URL"]
        if not os.environ.get("NIAC1_PG18_CONTAINER"):
            self.assertIsNotNone(shutil.which("psql"), "psql must be on PATH for live PG18 bootstrap test")

        # Verify server major version is PostgreSQL 18+.
        ver = _run_psql(base_url, sql_cmd="SHOW server_version_num;")
        self.assertEqual(ver.returncode, 0, ver.stderr)
        self.assertGreaterEqual(int(ver.stdout.strip()), 180000, f"expected PG18+, got {ver.stdout.strip()}")

        if os.environ.get("NIAC1_PG18_EXPECT_NON_SUPERUSER") == "1":
            is_super = _run_psql(base_url, sql_cmd="SELECT rolsuper FROM pg_roles WHERE rolname = CURRENT_USER;")
            self.assertEqual(is_super.returncode, 0, is_super.stderr)
            self.assertEqual(is_super.stdout.strip(), "f", "expected non-superuser RDS master simulation role")

        pw_base = "KeycloakPass01\nKeycloakPass01\nForgejoPass02\nForgejoPass02\n"
        pw_kern = "KernOwnerPass03\nKernOwnerPass03\nKernNodePass04\nKernNodePass04\n"
        pw_ent = (
            "EntOwnerPass05\nEntOwnerPass05\n"
            "EntApiPass06\nEntApiPass06\n"
            "CatWriterPass07\nCatWriterPass07\n"
        )

        # Run all three bootstrap scripts twice (proving full idempotency across all four logical databases).
        for run_idx in (1, 2):
            for label, sql_file, stdin_pw in (
                ("bootstrap.sql", BASE_SQL_FILE, pw_base),
                ("bootstrap-kern.sql", KERN_SQL_FILE, pw_kern),
                ("bootstrap-enterprise.sql", SQL_FILE, pw_ent),
            ):
                res = _run_psql(base_url, sql_file=sql_file, stdin_text=stdin_pw)
                self.assertEqual(res.returncode, 0, f"run {run_idx} {label} failed:\n{res.stdout}\n{res.stderr}")

        ent_admin_url = _replace_db_and_creds(base_url, "enterprise")
        ent_owner_url = _replace_db_and_creds(base_url, "enterprise", "enterprise_owner", "EntOwnerPass05")
        ent_api_url = _replace_db_and_creds(base_url, "enterprise", "enterprise_api", "EntApiPass06")
        cat_writer_url = _replace_db_and_creds(base_url, "enterprise", "catalog_writer", "CatWriterPass07")
        siegel_url = _replace_db_and_creds(base_url, "enterprise", "siegel_eigner", "AnyPass")

        # 1. Verify btree_gist is installed in enterprise.
        ext = _run_psql(ent_admin_url, sql_cmd="SELECT extname FROM pg_extension WHERE extname = 'btree_gist';")
        self.assertEqual(ext.returncode, 0, ext.stderr)
        self.assertEqual(ext.stdout.strip(), "btree_gist")

        # 2. Verify exact role flags on all 4 roles.
        roles = _run_psql(
            ent_admin_url,
            sql_cmd=(
                "SELECT rolname || ':' || rolcanlogin || ':' || rolbypassrls || ':' || "
                "rolsuper || ':' || rolcreatedb || ':' || rolcreaterole "
                "FROM pg_roles "
                "WHERE rolname IN ('enterprise_owner', 'enterprise_api', 'catalog_writer', 'siegel_eigner') "
                "ORDER BY rolname;"
            ),
        )
        self.assertEqual(roles.returncode, 0, roles.stderr)
        self.assertEqual(
            roles.stdout.strip().splitlines(),
            [
                "catalog_writer:true:false:false:false:false",
                "enterprise_api:true:false:false:false:false",
                "enterprise_owner:true:false:false:false:false",
                "siegel_eigner:false:false:false:false:false",
            ],
        )

        # Confirm enterprise_owner has non-inherited SET membership in siegel_eigner (INHERIT FALSE, SET TRUE).
        mem = _run_psql(
            ent_admin_url,
            sql_cmd=(
                "SELECT pg_has_role('enterprise_owner', 'siegel_eigner', 'USAGE') || ':' || "
                "pg_has_role('enterprise_owner', 'siegel_eigner', 'SET');"
            ),
        )
        self.assertEqual(mem.returncode, 0, mem.stderr)
        self.assertEqual(mem.stdout.strip(), "false:true")

        # 3. Verify siegel_eigner cannot log in.
        siegel_login = _run_psql(siegel_url, sql_cmd="SELECT 1;")
        self.assertNotEqual(siegel_login.returncode, 0, "NOLOGIN role siegel_eigner must not be allowed to log in")

        # 4. Verify enterprise_owner owns enterprise, can create a bitemporal btree_gist EXCLUDE table,
        #    and can create schema siegel owned by siegel_eigner + SECURITY DEFINER seal function via SET ROLE without superuser.
        ddl_probe = """
        CREATE SCHEMA IF NOT EXISTS niac1_probe;
        CREATE TABLE niac1_probe.catalog_id (
            name text PRIMARY KEY,
            first_recorded_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE TABLE niac1_probe.catalog_item (
            name text NOT NULL REFERENCES niac1_probe.catalog_id(name),
            revision bigint NOT NULL CHECK (revision > 0),
            gueltig_von date NOT NULL,
            gueltig_bis date,
            erfasst_ab timestamptz NOT NULL,
            erfasst_bis timestamptz,
            PRIMARY KEY (name, revision),
            EXCLUDE USING gist (
                name WITH =,
                daterange(gueltig_von, COALESCE(gueltig_bis + 1, 'infinity'::date), '[)') WITH &&,
                tstzrange(erfasst_ab, COALESCE(erfasst_bis, 'infinity'::timestamptz), '[)') WITH &&
            )
        );
        CREATE SCHEMA IF NOT EXISTS niac1_siegel AUTHORIZATION siegel_eigner;
        SET LOCAL ROLE siegel_eigner;
        CREATE FUNCTION niac1_siegel.seal_probe() RETURNS boolean
            LANGUAGE sql SECURITY DEFINER AS $$ SELECT true; $$;
        RESET ROLE;
        GRANT USAGE ON SCHEMA niac1_probe TO enterprise_api, catalog_writer;
        GRANT SELECT, INSERT, UPDATE ON niac1_probe.catalog_id, niac1_probe.catalog_item TO catalog_writer;
        GRANT SELECT ON niac1_probe.catalog_id, niac1_probe.catalog_item TO enterprise_api;
        """
        ddl_res = _run_psql(ent_owner_url, sql_cmd=ddl_probe)
        self.assertEqual(ddl_res.returncode, 0, ddl_res.stderr)

        # Confirm seal_probe owner is siegel_eigner.
        fn_owner = _run_psql(
            ent_owner_url,
            sql_cmd=(
                "SELECT r.rolname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "JOIN pg_roles r ON r.oid = p.proowner "
                "WHERE n.nspname = 'niac1_siegel' AND p.proname = 'seal_probe';"
            ),
        )
        self.assertEqual(fn_owner.returncode, 0, fn_owner.stderr)
        self.assertEqual(fn_owner.stdout.strip(), "siegel_eigner")

        # 5. Confirm bitemporal btree_gist EXCLUDE admits non-overlapping intervals and rejects overlapping ones.
        ins_ok = _run_psql(
            cat_writer_url,
            sql_cmd=(
                "INSERT INTO niac1_probe.catalog_id(name) VALUES ('item-1'); "
                "INSERT INTO niac1_probe.catalog_item VALUES "
                "('item-1', 1, '2026-01-01', '2026-12-31', '2026-01-01T00:00:00Z', NULL), "
                "('item-1', 2, '2027-01-01', NULL, '2026-01-01T00:00:00Z', NULL);"
            ),
        )
        self.assertEqual(ins_ok.returncode, 0, ins_ok.stderr)

        ins_overlap = _run_psql(
            cat_writer_url,
            sql_cmd=(
                "INSERT INTO niac1_probe.catalog_item VALUES "
                "('item-1', 3, '2026-06-01', '2027-06-01', '2026-01-01T00:00:00Z', NULL);"
            ),
        )
        self.assertNotEqual(ins_overlap.returncode, 0, "overlapping bitemporal interval must fail EXCLUDE USING gist")
        self.assertIn("exclusion constraint", ins_overlap.stderr.lower())

        # 6. Verify ZERO DELETE grants for enterprise_api and catalog_writer (both metadata query AND live DELETE attempt).
        del_grants = _run_psql(
            ent_admin_url,
            sql_cmd=(
                "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "CROSS JOIN unnest(ARRAY['enterprise_api', 'catalog_writer']) AS r(rolname) "
                "WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f') "
                "AND n.nspname NOT IN ('pg_catalog', 'information_schema') "
                "AND has_table_privilege(r.rolname, c.oid, 'DELETE');"
            ),
        )
        self.assertEqual(del_grants.returncode, 0, del_grants.stderr)
        self.assertEqual(del_grants.stdout.strip(), "0")

        for role_name, url in (("enterprise_api", ent_api_url), ("catalog_writer", cat_writer_url)):
            del_try = _run_psql(url, sql_cmd="DELETE FROM niac1_probe.catalog_item;")
            self.assertNotEqual(del_try.returncode, 0, f"{role_name} must be denied DELETE")
            self.assertIn("permission denied", del_try.stderr.lower())
            # Also confirm neither role can SET ROLE enterprise_owner or siegel_eigner.
            for priv_role in ("enterprise_owner", "siegel_eigner"):
                esc = _run_psql(url, sql_cmd=f"SET ROLE {priv_role};")
                self.assertNotEqual(esc.returncode, 0, f"{role_name} must not escalate to {priv_role}")

        # 7. Clean up probe schemas (requires explicit SET LOCAL ROLE siegel_eigner because INHERIT FALSE!)
        #    and re-run bootstrap-enterprise.sql one final time to confirm clean verify block.
        cleanup = _run_psql(
            ent_owner_url,
            sql_cmd="DROP SCHEMA niac1_probe CASCADE; SET LOCAL ROLE siegel_eigner; DROP SCHEMA niac1_siegel CASCADE; RESET ROLE;",
        )
        self.assertEqual(cleanup.returncode, 0, cleanup.stderr)
        rerun = _run_psql(base_url, sql_file=SQL_FILE, stdin_text=pw_ent)
        self.assertEqual(rerun.returncode, 0, rerun.stderr)


if __name__ == "__main__":
    unittest.main()
