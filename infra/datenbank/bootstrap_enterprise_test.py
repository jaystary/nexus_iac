#!/usr/bin/env python3
"""Contract and PostgreSQL 18 bootstrap tests for logical database enterprise (SPEC 4.11, 6.7, Issue #119).

Always runs offline checks:
- infra/datenbank/bootstrap-enterprise.sql syntax/contract invariants (client-side \\password order, zero plaintext
  passwords, NOLOGIN PASSWORD NULL on siegel_eigner, WITH INHERIT FALSE, SET TRUE, ADMIN FALSE, cross-DB REVOKE
  CONNECT, REVOKE CREATE ON SCHEMA public, pre-login DO $verify$ checking ownership/grants/DELETE/TRUNCATE BEFORE
  \\password + LOGIN, and post-login DO $verify_logins$);
- real pinned OpenTofu validate + console evaluation against a manifest declaring MIXED heterogeneous
  spec.core.adapters[] ([{name, port}, {name, port, kind: "schema-pg-rds", rds: {...}}]) across infra/datenbank,
  infra/external-secrets, infra/zentrale/wurzel, and infra/cell-addons (catching heterogeneous tuple coalesce() bugs).

When NIAC1_PG18_URL (a PostgreSQL 18 superuser/rds_superuser connection URL pointing at database postgres) is set
— guarded strictly by NIAC1_PG18_CONTAINER or (NIAC1_PG18_ALLOW_DESTRUCTIVE=1 + loopback host + empty cluster) —
also runs the live local PG18 integration proof:
- executes bootstrap.sql, bootstrap-kern.sql, and bootstrap-enterprise.sql twice (proving strict idempotency);
- verifies btree_gist is installed in database enterprise and enforces a real bitemporal GiST EXCLUDE constraint;
- verifies enterprise_owner owns database enterprise and can SET LOCAL ROLE siegel_eigner without RDS master creds;
- verifies enterprise_api and catalog_writer have rolcanlogin = true, rolbypassrls = false, rolsuper = false,
  rolcreatedb = false, rolcreaterole = false, zero membership in enterprise_owner/siegel_eigner, and zero
  DELETE/TRUNCATE grants;
- proves FORCE ROW LEVEL SECURITY filters rows for both enterprise_api and catalog_writer (NOBYPASSRLS proven live);
- proves drifted privileges (ADMIN TRUE, role-to-role membership, cross-DB CONNECT, public CREATE) are repaired on
  rerun, while drifted DELETE or TRUNCATE grants fail closed BEFORE rotating passwords or mutating LOGIN;
- verifies siegel_eigner has rolcanlogin = false, rolbypassrls = false, rolsuper = false, and cannot log in.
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
from urllib.parse import parse_qs, urlparse, urlunparse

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
    host_fmt = f"[{host}]" if ":" in host else host
    port = f":{parsed.port}" if parsed.port else ""
    auth = f"{u}:{p}@" if p is not None else (f"{u}@" if u else "")
    return urlunparse((parsed.scheme, f"{auth}{host_fmt}{port}", f"/{dbname}", "", parsed.query, ""))


def _run_psql(url, *, sql_file=None, sql_cmd=None, stdin_text=None):
    # M3: strip all PG* libpq environment variables so ambient PGHOST/PGHOSTADDR/PGSERVICE/PGPASSFILE
    # can never silently redirect connections away from the validated loopback target URL.
    clean_env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
    container = os.environ.get("NIAC1_PG18_CONTAINER")
    if container:
        cmd = [
            "docker", "exec", "-i", container,
            "env", "-i", "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-At", url,
        ]
        if sql_file is not None:
            rel = pathlib.Path(sql_file).resolve().relative_to(ROOT).as_posix()
            cmd += ["-f", f"/work/{rel}"]
    else:
        cmd = ["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-At", url]
        if sql_file is not None:
            cmd += ["-f", str(sql_file)]
    if sql_cmd is not None:
        cmd += ["-c", sql_cmd]
    return subprocess.run(cmd, input=stdin_text, text=True, capture_output=True, check=False, env=clean_env)


class EnterpriseBootstrapOfflineTest(unittest.TestCase):
    def test_bootstrap_enterprise_sql_contract(self):
        text = SQL_FILE.read_text(encoding="utf-8")
        # Client-side SCRAM password prompts in exact deterministic order (never in SQL literals or logs).
        pw_lines = re.findall(r"(?m)^\\password\s+(\S+)\s*$", text)
        self.assertEqual(pw_lines, ["enterprise_owner", "enterprise_api", "catalog_writer"])
        self.assertNotIn("\\password outbox_worker", text)
        self.assertNotIn("\\password siegel_eigner", text)
        self.assertNotRegex(text, r"(?i)\bPASSWORD\s+'")

        # Pre-login DO $verify$ must execute strictly BEFORE \password and ALTER ROLE ... LOGIN.
        verify_pos = text.index("\nDO $verify$\n")
        pw_pos = text.index("\n\\password enterprise_owner\n")
        login_pos = text.index("\nALTER ROLE enterprise_owner LOGIN")
        post_verify_pos = text.index("\nDO $verify_logins$\n")
        self.assertLess(verify_pos, pw_pos, "DO $verify$ must run before \\password")
        self.assertLess(pw_pos, login_pos, "\\password must run before ALTER ROLE ... LOGIN")
        self.assertLess(login_pos, post_verify_pos, "DO $verify_logins$ must run after ALTER ROLE ... LOGIN")

        # Hardening order after \connect enterprise: lock search_path and REVOKE CREATE BEFORE CREATE EXTENSION.
        conn_pos = text.index("\\connect enterprise")
        sp_pos = text.index("SET search_path = pg_catalog, public;")
        revoke_pub_pos = text.index(
            "REVOKE CREATE ON SCHEMA public FROM PUBLIC, enterprise_api, catalog_writer, outbox_worker, siegel_eigner;"
        )
        ext_pos = text.index("CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public;")
        self.assertLess(conn_pos, sp_pos)
        self.assertLess(sp_pos, revoke_pub_pos)
        self.assertLess(revoke_pub_pos, ext_pos)
        self.assertLess(ext_pos, verify_pos)

        for required in (
            "\\set ON_ERROR_STOP on",
            "ARRAY['enterprise_owner', 'enterprise_api', 'catalog_writer', 'outbox_worker', 'siegel_eigner']",
            "ALTER ROLE enterprise_owner LOGIN NOCREATEDB NOCREATEROLE;",
            "ALTER ROLE enterprise_api LOGIN NOCREATEDB NOCREATEROLE;",
            "ALTER ROLE catalog_writer LOGIN NOCREATEDB NOCREATEROLE;",
            "ALTER ROLE outbox_worker NOLOGIN PASSWORD NULL NOCREATEDB NOCREATEROLE NOINHERIT;",
            "ALTER ROLE siegel_eigner NOLOGIN PASSWORD NULL NOCREATEDB NOCREATEROLE;",
            "GRANT enterprise_owner TO CURRENT_USER;",
            "GRANT siegel_eigner TO enterprise_owner WITH INHERIT FALSE, SET TRUE, ADMIN FALSE;",
            "REVOKE enterprise_owner FROM enterprise_api, catalog_writer, outbox_worker, siegel_eigner;",
            "REVOKE siegel_eigner FROM enterprise_api, catalog_writer, outbox_worker;",
            "REVOKE enterprise_api FROM catalog_writer, outbox_worker, siegel_eigner;",
            "REVOKE catalog_writer FROM enterprise_api, outbox_worker, siegel_eigner;",
            "REVOKE outbox_worker FROM enterprise_owner, enterprise_api, catalog_writer, siegel_eigner;",
            "SELECT 'CREATE DATABASE enterprise OWNER enterprise_owner'",
            "REVOKE ALL ON DATABASE enterprise FROM PUBLIC;",
            "REVOKE CONNECT ON DATABASE enterprise FROM outbox_worker, siegel_eigner;",
            "GRANT CONNECT ON DATABASE enterprise TO enterprise_api, catalog_writer;",
            "REVOKE CONNECT ON DATABASE %I FROM enterprise_owner, enterprise_api, catalog_writer, outbox_worker, siegel_eigner",
            "\\connect enterprise",
            "SET search_path = pg_catalog, public;",
            "REVOKE CREATE ON SCHEMA public FROM PUBLIC, enterprise_api, catalog_writer, outbox_worker, siegel_eigner;",
            "CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public;",
            "WHERE rolname = 'outbox_worker'",
            "AND NOT rolbypassrls AND NOT rolinherit",
            "AND NOT rolbypassrls",
            "has_database_privilege('public', 'enterprise', 'CONNECT')",
            "has_database_privilege('outbox_worker', 'enterprise', 'CONNECT')",
            "has_database_privilege('siegel_eigner', 'enterprise', 'CONNECT')",
            "has_schema_privilege('outbox_worker', 'public', 'CREATE')",
            "has_schema_privilege('siegel_eigner', 'public', 'CREATE')",
            "WHERE e.extname = 'btree_gist' AND n.nspname = 'public'",
            "FROM pg_default_acl d",
            "g.rolname IN ('enterprise_api', 'catalog_writer', 'outbox_worker')",
            "ARRAY['enterprise_api', 'catalog_writer', 'outbox_worker']",
            "WHERE mem.rolname IN ('enterprise_api', 'catalog_writer', 'outbox_worker', 'siegel_eigner')",
            "WHERE mem.rolname = 'enterprise_owner' AND r.rolname <> 'siegel_eigner'",
            "WHERE r.rolname IN ('enterprise_owner', 'enterprise_api', 'catalog_writer', 'outbox_worker', 'siegel_eigner')",
            "AND mem.rolname <> CURRENT_USER",
            "pg_has_role(u.oid, target.rolname, 'USAGE')",
            "pg_has_role(u.oid, target.rolname, 'SET')",
            "has_table_privilege(r.rolname, c.oid, 'DELETE')",
            "has_table_privilege(r.rolname, c.oid, 'TRUNCATE')",
            "AND m.admin_option",
        ):
            self.assertIn(required, text, f"bootstrap-enterprise.sql missing {required!r}")

        # outbox_worker must be hardened to NOLOGIN PASSWORD NULL both before $verify$ and after \password.
        self.assertEqual(
            text.count("ALTER ROLE outbox_worker NOLOGIN PASSWORD NULL NOCREATEDB NOCREATEROLE NOINHERIT;"),
            2,
        )
        self.assertEqual(text.count("WHERE rolname = 'outbox_worker'"), 2)

    def test_mixed_adapters_evaluate_and_validate_across_all_roots_without_coalesce_crash(self):
        """Evaluate heterogeneous spec.core.adapters[] ([{name, port}, {name, port, kind: schema-pg-rds, rds: ...}])
        via real pinned OpenTofu validate + console across infra/datenbank, infra/external-secrets,
        infra/zentrale/wurzel, and infra/cell-addons (M1 regression guard)."""
        main_tf = (HERE / "main.tf").read_text(encoding="utf-8")
        for required in (
            'enterprise_rds_adapters',
            'output "enterprise_database"',
            'extensions           = ["btree_gist"]',
            'owner_role           = "enterprise_owner"',
            'api_role             = "enterprise_api"',
            'catalog_writer_role  = "catalog_writer"',
            'outbox_worker_role   = "outbox_worker"',
            'seal_owner_role      = "siegel_eigner"',
            'bootstrap-enterprise.sql',
        ):
            self.assertIn(required, main_tf, f"infra/datenbank/main.tf missing {required!r}")

        toolchain = subprocess.run(
            [sys.executable, str(ROOT / "tools/toolchain/fetch.py"), "--dir"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        tofu = str(pathlib.Path(toolchain) / "bin" / "tofu")
        with tempfile.TemporaryDirectory(prefix="niac1-mixed-eval-") as tmp:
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

            # Mix an ordinary {name, port} adapter with a kind: schema-pg-rds adapter (heterogeneous tuple in HCL).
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
                "      commit: e2883d0e8827c2841b00150246c764bb862344d2\n"
                "      version: 0.2.15\n"
                "      digest: sha256:" + "a" * 64 + "\n"
                "    kernelImage:\n"
                "      tag: 0.2.15-e2883d0\n"
                "      digest: sha256:286f6b67b5ba2d6b70d055a777efea3e53e08b07d5dbfbeef7493796ace4c936\n"
                "    signer:\n"
                "      kms: true\n"
                "      key: node-1\n"
                "    adapterChart:\n"
                f"      version: 0.2.0-{json.loads((ROOT / 'infra/installation/schema/PIN.json').read_text(encoding='utf-8'))['commit'][:7]}\n"
                "      digest: sha256:" + "d" * 64 + "\n"
                "    adapters:\n"
                "      - name: legacy-adapter\n"
                "        port: 8444\n"
                "      - name: enterprise-store\n"
                "        port: 8443\n"
                "        kind: schema-pg-rds\n"
                "        rds:\n"
                "          ready: false\n"
                "          image:\n"
                "            tag: 0.1.0-abc1234\n"
                "            digest: sha256:" + "e" * 64 + "\n"
                "          schemaConfigMap: enterprise-schema\n"
                "          catalogConfigMap: enterprise-catalog\n"
                "          catalogFile: catalog.json\n"
            )
            manifest_path.write_text(manifest_path.read_text(encoding="utf-8") + rds_core_block, encoding="utf-8")

            # 1. Validate infra/datenbank with real pinned OpenTofu against the mixed-adapter manifest.
            plugin_cache = pathlib.Path(toolchain).parent / "plugins"
            plugin_cache.mkdir(parents=True, exist_ok=True)
            env = os.environ.copy()
            env["TF_DATA_DIR"] = str(tmp_path / "tf-data")
            env["TF_WORKSPACE"] = "nordwind"
            env["TF_PLUGIN_CACHE_DIR"] = str(plugin_cache)
            subprocess.run(
                [tofu, f"-chdir={repo / 'infra/datenbank'}", "init", "-backend=false", "-input=false", "-lockfile=readonly", "-no-color"],
                check=True, env=env, capture_output=True,
            )
            val = subprocess.run(
                [tofu, f"-chdir={repo / 'infra/datenbank'}", "validate", "-no-color"],
                env=env, capture_output=True, text=True,
            )
            self.assertEqual(val.returncode, 0, val.stdout + val.stderr)

            # 2. Extract the exact committed adapter-extraction expressions from all 5 Terraform files and evaluate
            #    them verbatim in real pinned `tofu console` against BOTH mixed heterogeneous adapters and omitted
            #    adapters (proving zero heterogeneous-tuple coalesce() crash without needing AWS credentials).
            tf_expr_checks = (
                ("infra/datenbank/main.tf", "enterprise_rds_adapters", 1, "enterprise-store"),
                ("infra/external-secrets/main.tf", "enterprise_rds_adapters", 1, "enterprise-store"),
                ("infra/zentrale/wurzel/main.tf", "enterprise_rds_adapters", 1, "enterprise-store"),
                ("infra/cell-addons/host.tf", "enterprise_rds_adapters", 1, "enterprise-store"),
                ("infra/cell-addons/installation.tf", "core_adapters", 2, "legacy-adapter"),
            )
            eval_lines = [
                'locals {',
                f'  spec     = yamldecode(file("{manifest_path.as_posix()}")).spec',
                '  has_core = true',
                '  standalone = true',
            ]
            console_queries = []
            want_results = []
            for idx, (rel_tf, local_name, want_len, want_first_name) in enumerate(tf_expr_checks):
                tf_text = (ROOT / rel_tf).read_text(encoding="utf-8")
                m = re.search(rf"(?m)^\s*{re.escape(local_name)}\s*=\s*(.+)$", tf_text)
                self.assertIsNotNone(m, f"{rel_tf}: missing local {local_name}")
                eval_lines.append(f"  check_{idx} = {m.group(1)}")
                console_queries.append(f"length(local.check_{idx})")
                console_queries.append(f"local.check_{idx}[0].name")
                want_results.extend([str(want_len), f'"{want_first_name}"'])
            eval_lines.append("}")

            eval_dir = tmp_path / "console-eval"
            eval_dir.mkdir()
            (eval_dir / "main.tf").write_text("\n".join(eval_lines) + "\n", encoding="utf-8")
            con = subprocess.run(
                [tofu, f"-chdir={eval_dir}", "console", "-no-color"],
                input="\n".join(console_queries) + "\n",
                capture_output=True, text=True,
            )
            self.assertEqual(con.returncode, 0, f"mixed-adapter tofu console failed:\n{con.stdout}{con.stderr}")
            self.assertEqual(
                [ln.strip() for ln in con.stdout.strip().splitlines() if ln.strip()],
                want_results,
                f"mixed-adapter console output mismatch: {con.stdout!r}",
            )

            # Also verify omitted spec.core.adapters evaluates cleanly to empty lists across all 5 expressions.
            omitted_manifest = tmp_path / "nordwind-no-adapters.yaml"
            omitted_manifest.write_text(
                (ROOT / "infra/installationen/nordwind.yaml").read_text(encoding="utf-8")
                + "  core:\n    kernelReady: false\n",
                encoding="utf-8",
            )
            eval_lines_empty = [
                ln.replace(manifest_path.as_posix(), omitted_manifest.as_posix())
                for ln in eval_lines
            ]
            eval_dir_empty = tmp_path / "console-eval-empty"
            eval_dir_empty.mkdir()
            (eval_dir_empty / "main.tf").write_text("\n".join(eval_lines_empty) + "\n", encoding="utf-8")
            con_empty = subprocess.run(
                [tofu, f"-chdir={eval_dir_empty}", "console", "-no-color"],
                input="\n".join(f"length(local.check_{i})" for i in range(len(tf_expr_checks))) + "\n",
                capture_output=True, text=True,
            )
            self.assertEqual(con_empty.returncode, 0, f"empty-adapter tofu console failed:\n{con_empty.stdout}{con_empty.stderr}")
            self.assertEqual(
                [ln.strip() for ln in con_empty.stdout.strip().splitlines() if ln.strip()],
                ["0"] * len(tf_expr_checks),
            )

            # M6 guard: missing required `port` field in spec.core.adapters[] must fail loudly in
            # infra/cell-addons/installation.tf (never silently collapsed to [] by an overly broad try()).
            bad_manifest = tmp_path / "nordwind-missing-port.yaml"
            bad_manifest.write_text(
                (ROOT / "infra/installationen/nordwind.yaml").read_text(encoding="utf-8")
                + "  core:\n    kernelReady: false\n    adapters:\n      - name: broken-adapter\n",
                encoding="utf-8",
            )
            inst_tf = (ROOT / "infra/cell-addons/installation.tf").read_text(encoding="utf-8")
            m_ca = re.search(r"(?m)^\s*core_adapters\s*=\s*(.+)$", inst_tf)
            self.assertIsNotNone(m_ca)
            bad_dir = tmp_path / "console-eval-bad"
            bad_dir.mkdir()
            (bad_dir / "main.tf").write_text(
                f'locals {{\n  spec = yamldecode(file("{bad_manifest.as_posix()}")).spec\n  core_adapters = {m_ca.group(1)}\n}}\n',
                encoding="utf-8",
            )
            con_bad = subprocess.run(
                [tofu, f"-chdir={bad_dir}", "console", "-no-color"],
                input="length(local.core_adapters)\n",
                capture_output=True, text=True,
            )
            self.assertIn("Unsupported attribute", con_bad.stderr)

            # M2/M5 guard: verify core_adapters_list_valid is identical across all 4 roots and rejects non-list adapters
            # (null, false, string, number, map) while admitting omitted core, null core, omitted adapters, [], and tuples.
            valid_exprs = {}
            for rel_tf in (
                "infra/datenbank/main.tf",
                "infra/external-secrets/main.tf",
                "infra/zentrale/wurzel/main.tf",
                "infra/cell-addons/host.tf",
            ):
                tf_text = (ROOT / rel_tf).read_text(encoding="utf-8")
                m_valid = re.search(r"(?m)^\s*core_adapters_list_valid\s*=\s*(.+)$", tf_text)
                self.assertIsNotNone(m_valid, f"{rel_tf}: missing local.core_adapters_list_valid")
                self.assertIn("local.core_adapters_list_valid", tf_text, f"{rel_tf}: missing precondition")
                valid_exprs[rel_tf] = m_valid.group(1)
            self.assertEqual(len(set(valid_exprs.values())), 1, f"divergent core_adapters_list_valid: {valid_exprs}")
            valid_expr = valid_exprs["infra/datenbank/main.tf"]
            for case_label, spec_yaml, want_bool in (
                ("bool-false", "spec:\n  core:\n    kernelReady: false\n    adapters: false\n", "false"),
                ("string-bad", "spec:\n  core:\n    kernelReady: false\n    adapters: broken\n", "false"),
                ("number-bad", "spec:\n  core:\n    kernelReady: false\n    adapters: 42\n", "false"),
                ("map-bad", "spec:\n  core:\n    kernelReady: false\n    adapters:\n      foo: bar\n", "false"),
                ("null-bad", "spec:\n  core:\n    kernelReady: false\n    adapters: null\n", "false"),
                ("no-core-ok", "spec:\n  typ: dauerhaft\n", "true"),
                ("core-null-ok", "spec:\n  core: null\n", "true"),
                ("omitted-ok", "spec:\n  core:\n    kernelReady: false\n", "true"),
                ("empty-list-ok", "spec:\n  core:\n    kernelReady: false\n    adapters: []\n", "true"),
                ("mixed-ok", "spec:\n  core:\n    kernelReady: false\n    adapters:\n      - name: a\n        port: 8444\n      - name: b\n        port: 8443\n        kind: schema-pg-rds\n", "true"),
            ):
                c_dir = tmp_path / f"adapters-valid-{case_label}"
                c_dir.mkdir()
                m_file = c_dir / "m.yaml"
                m_file.write_text(spec_yaml, encoding="utf-8")
                (c_dir / "main.tf").write_text(
                    f'locals {{\n  spec = yamldecode(file("{m_file.as_posix()}")).spec\n  ok = {valid_expr}\n}}\n',
                    encoding="utf-8",
                )
                c_res = subprocess.run(
                    [tofu, f"-chdir={c_dir}", "console", "-no-color"],
                    input="local.ok\n", capture_output=True, text=True,
                )
                self.assertEqual(c_res.returncode, 0, f"{case_label}: {c_res.stdout}{c_res.stderr}")
                self.assertEqual(c_res.stdout.strip(), want_bool, f"{case_label}: {c_res.stdout!r}")

    def test_live_target_url_safety_guard_rejects_remote_and_libpq_overrides(self):
        """M5 offline guard + SF3 IPv6 brackets: non-loopback hosts and libpq query overrides fail closed."""
        self.assertEqual(
            _replace_db_and_creds("postgresql://u:p@[::1]:5432/postgres", "enterprise", "enterprise_api", "pw"),
            "postgresql://enterprise_api:pw@[::1]:5432/enterprise",
        )
        for bad_url in (
            "postgresql://u:p@prod.rds.example.com:5432/postgres",
            "postgresql://u:p@127.0.0.1:5432/postgres?host=prod.rds.example.com",
            "postgresql://u:p@localhost:5432/postgres?hostaddr=10.0.0.5",
            "postgresql://u:p@127.0.0.1:5432/postgres?service=prod",
            "postgresql://u:p@127.0.0.1:5432/postgres?HOST=10.0.0.5",
        ):
            with self.subTest(url=bad_url):
                with self.assertRaises(AssertionError):
                    _validate_ephemeral_pg_url(bad_url)


def _validate_ephemeral_pg_url(base_url):
    parsed = urlparse(base_url)
    if parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise AssertionError(f"refusing destructive PG18 bootstrap against non-loopback host {parsed.hostname!r}")
    query_keys = {k.lower() for k in parse_qs(parsed.query, keep_blank_values=True)}
    forbidden = query_keys & {"host", "hostaddr", "service", "passfile"}
    if forbidden:
        raise AssertionError(f"refusing libpq connection-target override query parameter(s): {sorted(forbidden)}")


@unittest.skipUnless(os.environ.get("NIAC1_PG18_URL"), "set NIAC1_PG18_URL to run live PostgreSQL 18 bootstrap proof")
class EnterpriseBootstrapLivePg18Test(unittest.TestCase):
    def _assert_safe_ephemeral_target(self, base_url):
        """M5/M8 safety guard: ALWAYS enforce loopback-only URL (no libpq host/hostaddr/service overrides) and an
        empty target cluster (no pre-existing app DBs or enterprise roles), even in NIAC1_PG18_CONTAINER mode."""
        _validate_ephemeral_pg_url(base_url)
        if not os.environ.get("NIAC1_PG18_CONTAINER"):
            self.assertEqual(
                os.environ.get("NIAC1_PG18_ALLOW_DESTRUCTIVE"),
                "1",
                "direct NIAC1_PG18_URL without NIAC1_PG18_CONTAINER requires NIAC1_PG18_ALLOW_DESTRUCTIVE=1",
            )
        existing_dbs = _run_psql(
            base_url,
            sql_cmd="SELECT datname FROM pg_database WHERE NOT datistemplate AND datname <> 'postgres' ORDER BY datname;",
        )
        self.assertEqual(existing_dbs.returncode, 0, existing_dbs.stderr)
        self.assertEqual(
            existing_dbs.stdout.strip(),
            "",
            f"refusing destructive PG18 bootstrap against non-empty target with existing DBs: {existing_dbs.stdout.strip()}",
        )
        existing_roles = _run_psql(
            base_url,
            sql_cmd=(
                r"SELECT rolname FROM pg_roles "
                r"WHERE rolname NOT LIKE 'pg\_%' ESCAPE '\' "
                r"AND rolname <> CURRENT_USER "
                r"AND rolname NOT IN ('postgres', 'rds_superuser', 'rdsadmin') "
                r"ORDER BY rolname;"
            ),
        )
        self.assertEqual(existing_roles.returncode, 0, existing_roles.stderr)
        self.assertEqual(
            existing_roles.stdout.strip(),
            "",
            f"refusing destructive PG18 bootstrap against non-empty target with existing roles: {existing_roles.stdout.strip()}",
        )

    def test_live_pg18_bootstrap_idempotency_btree_gist_rls_drift_and_least_privilege(self):
        base_url = os.environ["NIAC1_PG18_URL"]
        if not os.environ.get("NIAC1_PG18_CONTAINER"):
            self.assertIsNotNone(shutil.which("psql"), "psql must be on PATH for live PG18 bootstrap test")
        self._assert_safe_ephemeral_target(base_url)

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
        pw_ent_alt = (
            "EntOwnerAlt99\nEntOwnerAlt99\n"
            "EntApiAlt99\nEntApiAlt99\n"
            "CatWriterAlt99\nCatWriterAlt99\n"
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
        outbox_url = _replace_db_and_creds(base_url, "enterprise", "outbox_worker", "AnyPass")
        siegel_url = _replace_db_and_creds(base_url, "enterprise", "siegel_eigner", "AnyPass")

        # Always clean up probe schemas even if an assertion fails mid-test (M8).
        def _drop_probe_schemas():
            _run_psql(
                ent_owner_url,
                sql_cmd=(
                    "DROP SCHEMA IF EXISTS niac1_probe CASCADE; "
                    "SET LOCAL ROLE siegel_eigner; "
                    "DROP SCHEMA IF EXISTS niac1_siegel CASCADE; "
                    "RESET ROLE;"
                ),
            )
        self.addCleanup(_drop_probe_schemas)

        # 1. Verify btree_gist is installed in enterprise.
        ext = _run_psql(ent_admin_url, sql_cmd="SELECT extname FROM pg_extension WHERE extname = 'btree_gist';")
        self.assertEqual(ext.returncode, 0, ext.stderr)
        self.assertEqual(ext.stdout.strip(), "btree_gist")

        # 2. Verify exact role flags on all 5 roles (including NOLOGIN + NOINHERIT + NOBYPASSRLS on outbox_worker).
        roles = _run_psql(
            ent_admin_url,
            sql_cmd=(
                "SELECT rolname || ':' || rolcanlogin || ':' || rolbypassrls || ':' || "
                "rolsuper || ':' || rolcreatedb || ':' || rolcreaterole || ':' || rolinherit "
                "FROM pg_roles "
                "WHERE rolname IN ('enterprise_owner', 'enterprise_api', 'catalog_writer', 'outbox_worker', 'siegel_eigner') "
                "ORDER BY rolname;"
            ),
        )
        self.assertEqual(roles.returncode, 0, roles.stderr)
        self.assertEqual(
            roles.stdout.strip().splitlines(),
            [
                "catalog_writer:true:false:false:false:false:true",
                "enterprise_api:true:false:false:false:false:true",
                "enterprise_owner:true:false:false:false:false:true",
                "outbox_worker:false:false:false:false:false:false",
                "siegel_eigner:false:false:false:false:false:true",
            ],
        )

        # Confirm enterprise_owner has non-inherited, non-ADMIN SET membership in siegel_eigner.
        mem = _run_psql(
            ent_admin_url,
            sql_cmd=(
                "SELECT pg_has_role('enterprise_owner', 'siegel_eigner', 'USAGE') || ':' || "
                "pg_has_role('enterprise_owner', 'siegel_eigner', 'SET') || ':' || "
                "EXISTS (SELECT 1 FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid "
                "JOIN pg_roles mem ON mem.oid = m.member WHERE r.rolname = 'siegel_eigner' "
                "AND mem.rolname = 'enterprise_owner' AND m.admin_option);"
            ),
        )
        self.assertEqual(mem.returncode, 0, mem.stderr)
        self.assertEqual(mem.stdout.strip(), "false:true:false")

        # 3. Verify NOLOGIN roles outbox_worker and siegel_eigner cannot log in. Over TCP with
        #    --auth-host=scram-sha-256 and PASSWORD NULL, PostgreSQL fails at SCRAM before checking rolcanlogin;
        #    when NIAC1_PG18_CONTAINER is set (CI), also probe the container's local trust Unix socket (-h /tmp)
        #    so PostgreSQL reaches rolcanlogin and explicitly reports "not permitted to log in".
        outbox_login = _run_psql(outbox_url, sql_cmd="SELECT 1;")
        self.assertNotEqual(outbox_login.returncode, 0, "NOLOGIN role outbox_worker must not be allowed to log in")
        siegel_login = _run_psql(siegel_url, sql_cmd="SELECT 1;")
        self.assertNotEqual(siegel_login.returncode, 0, "NOLOGIN role siegel_eigner must not be allowed to log in")
        container = os.environ.get("NIAC1_PG18_CONTAINER")
        if container:
            for nologin_role in ("outbox_worker", "siegel_eigner"):
                sock_res = subprocess.run(
                    ["docker", "exec", container, "psql", "-X", "-h", "/tmp", "-U", nologin_role, "-d", "enterprise", "-c", "SELECT 1;"],
                    capture_output=True, text=True, check=False,
                )
                self.assertNotEqual(sock_res.returncode, 0, f"local socket login unexpectedly succeeded for {nologin_role}")
                self.assertIn("not permitted to log in", sock_res.stderr.lower(), f"{nologin_role}: {sock_res.stderr}")

        # 4. Verify enterprise_owner owns enterprise, can create a bitemporal btree_gist EXCLUDE table,
        #    a FORCE ROW LEVEL SECURITY table, and schema niac1_siegel owned by siegel_eigner + SECURITY DEFINER fn.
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
        CREATE TABLE niac1_probe.scoped_records (
            id integer PRIMARY KEY,
            unit_id text NOT NULL,
            payload text NOT NULL
        );
        INSERT INTO niac1_probe.scoped_records VALUES (1, 'unit-a', 'alpha'), (2, 'unit-b', 'beta');
        ALTER TABLE niac1_probe.scoped_records ENABLE ROW LEVEL SECURITY;
        ALTER TABLE niac1_probe.scoped_records FORCE ROW LEVEL SECURITY;
        CREATE POLICY unit_isolation ON niac1_probe.scoped_records
            USING (unit_id = current_setting('app.unit_id', true))
            WITH CHECK (unit_id = current_setting('app.unit_id', true));
        CREATE TABLE niac1_probe.outbox_event (
            id bigint PRIMARY KEY,
            payload jsonb NOT NULL
        );
        ALTER TABLE niac1_probe.outbox_event ENABLE ROW LEVEL SECURITY;
        ALTER TABLE niac1_probe.outbox_event FORCE ROW LEVEL SECURITY;
        REVOKE ALL ON TABLE niac1_probe.outbox_event FROM PUBLIC, enterprise_api, catalog_writer, outbox_worker;
        CREATE POLICY outbox_event_select ON niac1_probe.outbox_event FOR SELECT TO outbox_worker USING (true);
        CREATE SCHEMA IF NOT EXISTS niac1_siegel AUTHORIZATION siegel_eigner;
        SET LOCAL ROLE siegel_eigner;
        CREATE FUNCTION niac1_siegel.seal_probe() RETURNS boolean
            LANGUAGE sql SECURITY DEFINER AS $$ SELECT true; $$;
        RESET ROLE;
        GRANT USAGE ON SCHEMA niac1_probe TO enterprise_api, catalog_writer, outbox_worker;
        GRANT SELECT, INSERT, UPDATE ON niac1_probe.catalog_id, niac1_probe.catalog_item TO catalog_writer;
        GRANT SELECT ON niac1_probe.catalog_id, niac1_probe.catalog_item TO enterprise_api;
        GRANT SELECT, INSERT, UPDATE ON niac1_probe.scoped_records TO enterprise_api, catalog_writer;
        GRANT SELECT ON TABLE niac1_probe.outbox_event TO outbox_worker;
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

        # 6. Prove NOBYPASSRLS live under ENABLE + FORCE ROW LEVEL SECURITY for both enterprise_api and catalog_writer (M7).
        for role_name, url, unit_id, want_payload, other_unit in (
            ("enterprise_api", ent_api_url, "unit-a", "alpha", "unit-b"),
            ("catalog_writer", cat_writer_url, "unit-b", "beta", "unit-a"),
        ):
            rls_unset = _run_psql(url, sql_cmd="SELECT count(*) FROM niac1_probe.scoped_records;")
            self.assertEqual(rls_unset.returncode, 0, f"{role_name}: {rls_unset.stderr}")
            self.assertEqual(rls_unset.stdout.strip(), "0", f"{role_name} must see 0 rows without app.unit_id")

            rls_scoped = _run_psql(
                url,
                sql_cmd=f"SET app.unit_id = '{unit_id}'; SELECT payload FROM niac1_probe.scoped_records;",
            )
            self.assertEqual(rls_scoped.returncode, 0, f"{role_name}: {rls_scoped.stderr}")
            self.assertEqual(rls_scoped.stdout.strip().splitlines(), [want_payload], f"{role_name} RLS read leak")

            rls_cross_write = _run_psql(
                url,
                sql_cmd=f"SET app.unit_id = '{unit_id}'; INSERT INTO niac1_probe.scoped_records VALUES (99, '{other_unit}', 'leak');",
            )
            self.assertNotEqual(rls_cross_write.returncode, 0, f"{role_name} must be denied cross-unit INSERT by RLS")
            self.assertIn("row-level security", rls_cross_write.stderr.lower())

        # 7. Verify ZERO DELETE and ZERO TRUNCATE grants for enterprise_api, catalog_writer, and outbox_worker (metadata + live attempts).
        del_grants = _run_psql(
            ent_admin_url,
            sql_cmd=(
                "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "CROSS JOIN unnest(ARRAY['enterprise_api', 'catalog_writer', 'outbox_worker']) AS r(rolname) "
                "WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f') "
                "AND n.nspname NOT IN ('pg_catalog', 'information_schema') "
                "AND (has_table_privilege(r.rolname, c.oid, 'DELETE') OR has_table_privilege(r.rolname, c.oid, 'TRUNCATE'));"
            ),
        )
        self.assertEqual(del_grants.returncode, 0, del_grants.stderr)
        self.assertEqual(del_grants.stdout.strip(), "0")

        for role_name, url in (("enterprise_api", ent_api_url), ("catalog_writer", cat_writer_url)):
            del_try = _run_psql(url, sql_cmd="DELETE FROM niac1_probe.catalog_item;")
            self.assertNotEqual(del_try.returncode, 0, f"{role_name} must be denied DELETE")
            self.assertIn("permission denied", del_try.stderr.lower())
            trunc_try = _run_psql(url, sql_cmd="TRUNCATE TABLE niac1_probe.catalog_item;")
            self.assertNotEqual(trunc_try.returncode, 0, f"{role_name} must be denied TRUNCATE")
            self.assertIn("permission denied", trunc_try.stderr.lower())
            for priv_role in ("enterprise_owner", "outbox_worker", "siegel_eigner"):
                esc = _run_psql(url, sql_cmd=f"SET ROLE {priv_role};")
                self.assertNotEqual(esc.returncode, 0, f"{role_name} must not escalate to {priv_role}")

        # 8. M7 drifted-privilege repair test: inject ADMIN TRUE, role-to-role membership, outbox_worker LOGIN/INHERIT/CONNECT,
        #    cross-DB CONNECT on kern, and public schema CREATE, then confirm bootstrap-enterprise.sql strips every drift cleanly on rerun.
        drift_res = _run_psql(
            base_url,
            sql_cmd=(
                "GRANT siegel_eigner TO enterprise_owner WITH ADMIN TRUE; "
                "GRANT enterprise_api TO catalog_writer; "
                "GRANT outbox_worker TO enterprise_api; "
                "ALTER ROLE outbox_worker LOGIN INHERIT; "
                "GRANT CONNECT ON DATABASE enterprise TO outbox_worker; "
                "GRANT CONNECT ON DATABASE kern TO enterprise_api, outbox_worker; "
            ),
        )
        self.assertEqual(drift_res.returncode, 0, drift_res.stderr)
        pub_drift = _run_psql(ent_admin_url, sql_cmd="GRANT CREATE ON SCHEMA public TO enterprise_api, outbox_worker;")
        self.assertEqual(pub_drift.returncode, 0, pub_drift.stderr)

        repaired = _run_psql(base_url, sql_file=SQL_FILE, stdin_text=pw_ent)
        self.assertEqual(repaired.returncode, 0, f"drift repair failed:\n{repaired.stdout}\n{repaired.stderr}")

        # 9. M7 fail-closed pre-login verification test: drifted DELETE or TRUNCATE grant must raise EXCEPTION in
        #    DO $verify$ BEFORE \password executes (proving original password stays active and alt password is NOT set).
        for grant_priv, target_role in (
            ("DELETE", "enterprise_api"),
            ("TRUNCATE", "catalog_writer"),
            ("DELETE", "outbox_worker"),
            ("TRUNCATE", "outbox_worker"),
        ):
            g_res = _run_psql(
                ent_owner_url,
                sql_cmd=f"GRANT {grant_priv} ON niac1_probe.catalog_item TO {target_role};",
            )
            self.assertEqual(g_res.returncode, 0, g_res.stderr)
            try:
                fail_run = _run_psql(base_url, sql_file=SQL_FILE, stdin_text=pw_ent_alt)
                self.assertNotEqual(fail_run.returncode, 0, f"drifted {grant_priv} grant must fail bootstrap-enterprise.sql")
                self.assertIn("not as declared", fail_run.stderr)
                # Original password must STILL work (alt password was never applied because DO $verify$ aborted first).
                orig_ok = _run_psql(ent_owner_url, sql_cmd="SELECT 1;")
                self.assertEqual(orig_ok.returncode, 0, f"password mutated despite pre-login failure ({grant_priv})")
                alt_url = _replace_db_and_creds(base_url, "enterprise", "enterprise_owner", "EntOwnerAlt99")
                alt_fail = _run_psql(alt_url, sql_cmd="SELECT 1;")
                self.assertNotEqual(alt_fail.returncode, 0, f"alt password applied despite pre-login failure ({grant_priv})")
            finally:
                _run_psql(
                    ent_owner_url,
                    sql_cmd=f"REVOKE {grant_priv} ON niac1_probe.catalog_item FROM {target_role};",
                )

        # 10. M4 fail-closed pre-login verification for drifted ALTER DEFAULT PRIVILEGES (pg_default_acl) and
        #     unexpected external role membership on enterprise_api and outbox_worker.
        for dacl_role in ("enterprise_api", "outbox_worker"):
            dacl_res = _run_psql(
                ent_owner_url,
                sql_cmd=f"ALTER DEFAULT PRIVILEGES FOR ROLE enterprise_owner GRANT DELETE ON TABLES TO {dacl_role};",
            )
            self.assertEqual(dacl_res.returncode, 0, dacl_res.stderr)
            try:
                fail_dacl = _run_psql(base_url, sql_file=SQL_FILE, stdin_text=pw_ent_alt)
                self.assertNotEqual(fail_dacl.returncode, 0, f"drifted pg_default_acl DELETE grant on {dacl_role} must fail bootstrap-enterprise.sql")
                self.assertIn("not as declared", fail_dacl.stderr)
                self.assertEqual(_run_psql(ent_owner_url, sql_cmd="SELECT 1;").returncode, 0)
            finally:
                _run_psql(
                    ent_owner_url,
                    sql_cmd=f"ALTER DEFAULT PRIVILEGES FOR ROLE enterprise_owner REVOKE DELETE ON TABLES FROM {dacl_role};",
                )

        ext_role_res = _run_psql(
            base_url,
            sql_cmd="CREATE ROLE niac1_ext_drift NOLOGIN; GRANT niac1_ext_drift TO enterprise_api;",
        )
        self.assertEqual(ext_role_res.returncode, 0, ext_role_res.stderr)
        try:
            fail_ext = _run_psql(base_url, sql_file=SQL_FILE, stdin_text=pw_ent_alt)
            self.assertNotEqual(fail_ext.returncode, 0, "unexpected external role membership must fail bootstrap-enterprise.sql")
            self.assertIn("not as declared", fail_ext.stderr)
            self.assertEqual(_run_psql(ent_owner_url, sql_cmd="SELECT 1;").returncode, 0)
        finally:
            _run_psql(base_url, sql_cmd="REVOKE niac1_ext_drift FROM enterprise_api; DROP ROLE IF EXISTS niac1_ext_drift;")

        # M2 bidirectional membership audit: an unrelated role granted membership IN siegel_eigner must also fail closed!
        rogue_mem_res = _run_psql(
            base_url,
            sql_cmd="CREATE ROLE niac1_rogue_member NOLOGIN; GRANT siegel_eigner TO niac1_rogue_member;",
        )
        self.assertEqual(rogue_mem_res.returncode, 0, rogue_mem_res.stderr)
        try:
            fail_rogue = _run_psql(base_url, sql_file=SQL_FILE, stdin_text=pw_ent_alt)
            self.assertNotEqual(fail_rogue.returncode, 0, "rogue member granted siegel_eigner must fail bootstrap-enterprise.sql")
            self.assertIn("not as declared", fail_rogue.stderr)
            self.assertEqual(_run_psql(ent_owner_url, sql_cmd="SELECT 1;").returncode, 0)
        finally:
            _run_psql(base_url, sql_cmd="REVOKE siegel_eigner FROM niac1_rogue_member; DROP ROLE IF EXISTS niac1_rogue_member;")

        # M3 transitive membership audit: any non-superuser role inheriting enterprise_owner transitively via CURRENT_USER
        # (even across an intermediate role, never appearing directly in pg_auth_members for enterprise_owner) must fail closed!
        cur_info = _run_psql(base_url, sql_cmd="SELECT current_user || ':' || (SELECT rolsuper FROM pg_roles WHERE rolname = current_user);")
        self.assertEqual(cur_info.returncode, 0, cur_info.stderr)
        cur_user, cur_is_super = cur_info.stdout.strip().split(":", 1)
        su_url = os.environ.get("NIAC1_PG18_SUPERUSER_URL") or (base_url if cur_is_super == "t" else "")
        if os.environ.get("NIAC1_PG18_EXPECT_NON_SUPERUSER") == "1":
            self.assertTrue(su_url, "NIAC1_PG18_SUPERUSER_URL must be set in non-superuser mode to prove M3 transitive membership guard")
        if su_url:
            _validate_ephemeral_pg_url(su_url)
            quoted_cur = '"' + cur_user.replace('"', '""') + '"'
            trans_res = _run_psql(
                su_url,
                sql_cmd=(
                    f"CREATE ROLE niac1_trans_hop NOLOGIN; CREATE ROLE niac1_trans_leaf NOLOGIN; "
                    f"GRANT {quoted_cur} TO niac1_trans_hop; GRANT niac1_trans_hop TO niac1_trans_leaf;"
                ),
            )
            self.assertEqual(trans_res.returncode, 0, trans_res.stderr)
            try:
                fail_trans = _run_psql(base_url, sql_file=SQL_FILE, stdin_text=pw_ent_alt)
                self.assertNotEqual(fail_trans.returncode, 0, "transitive membership via CURRENT_USER must fail bootstrap-enterprise.sql")
                self.assertIn("not as declared", fail_trans.stderr)
                self.assertEqual(_run_psql(ent_owner_url, sql_cmd="SELECT 1;").returncode, 0)
            finally:
                _run_psql(
                    su_url,
                    sql_cmd=(
                        f"REVOKE niac1_trans_hop FROM niac1_trans_leaf; "
                        f"REVOKE {quoted_cur} FROM niac1_trans_hop; "
                        f"DROP ROLE IF EXISTS niac1_trans_leaf, niac1_trans_hop;"
                    ),
                )

        # M4 live proof: _assert_safe_ephemeral_target must refuse a non-empty cluster (with existing DBs/roles).
        with self.assertRaises(AssertionError):
            self._assert_safe_ephemeral_target(base_url)

        # 11. Clean up probe schemas explicitly and confirm final idempotent rerun succeeds cleanly.
        _drop_probe_schemas()
        rerun = _run_psql(base_url, sql_file=SQL_FILE, stdin_text=pw_ent)
        self.assertEqual(rerun.returncode, 0, rerun.stderr)


if __name__ == "__main__":
    unittest.main()
