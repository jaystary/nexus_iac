#!/usr/bin/env python3
"""Offline unit and OpenTofu cross-parity tests for tools/ausrollen/stage_enterprise_bundles.py (Issue #174).

Covers:
- Domain-neutral staging of BOTH `catalogs[]` and `entities[declarativeSync == true]` (including a
  self-referential parent FK on a declarativeSync entity plus a child declarativeSync entity):
  preserves exact YAML round-trip fidelity, stays 2-pass byte-identical, omits divergent sync-order
  annotations (runtime FK ordering/cycle checks belong solely to `schema-pg-adapter sync-bundles`),
  and skips non-declarativeSync entities;
- Real pinned OpenTofu (`tofu console`) cross-parity proving `stage_enterprise_bundles._compute_bundle_digest`
  matches `infra/cell-addons/host.tf` `local.enterprise_bundle_digest` byte-for-byte across multi-dataset
  `sync-bundles`, legacy single-file `catalogFile`, and 0-dataset fixtures, using verbatim extracted
  `enterprise_catalog_data`, `enterprise_catalog_keys`, `enterprise_schema_present`,
  `enterprise_catalogs_present`, and `enterprise_bundle_digest` expressions;
- Server-Side Apply regression guard: ConfigMaps > 256 KiB (<= 900 KiB) render cleanly and
  `tools/ausrollen/ausserhalb-iac.md` uses context-bound `k apply --server-side --field-manager=stage-enterprise-bundles -f -`
  on every staging command with exact per-ConfigMap digest verification;
- 0-dataset minimal fixture: skips `catalogConfigMap` cleanly, emits only `schemaConfigMap`, and
  `verify_manifest_alignment` rejects stale `catalogConfigMap` or `catalogFile` entries as well as
  `catalogConfigMap` mismatches on non-empty bundles;
- Fail-closed negative guards: missing/orphan/duplicate dataset files, digest/version mismatch,
  non-normal/person/writable `declarativeSync` entities, symlink escape, > 900 KiB payload, default
  ConfigMap name collision, malformed YAML, and incomplete manifests.
"""

from __future__ import annotations

import hashlib
import io
import json
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

import yaml

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import stage_enterprise_bundles as seb  # noqa: E402


def _digest(obj) -> str:
    raw = json.dumps(obj, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return f"sha256:{hashlib.sha256(raw).hexdigest()}"


def _write_synthetic_bundle(
    root: pathlib.Path,
    catalogs: list[dict],
    *,
    entities: list[dict] | None = None,
    shuffle_reverse: bool = False,
) -> pathlib.Path:
    """Write synthetic schema-bundle.json and dataset JSONs under root."""
    root.mkdir(parents=True, exist_ok=True)
    schema_catalogs = []
    for cat in catalogs:
        cid = cat["catalog"]
        ver = cat.get("version", "1.0.0")
        s_name, t_name = cid.split(".", 1)
        refs = [{"field": f"ref_{i}", "targetCatalog": tgt} for i, tgt in enumerate(cat.get("deps", []))]
        body = {
            "schema": "nexus-catalog/v1",
            "catalog": cid,
            "objectType": f"ex:{cid.replace('.', '_')}",
            "version": ver,
            "gueltigAb": "2026-01-01",
            "keyField": "id",
            "items": [{"id": f"{cid}-1", "status": "aktiv", "daten": {"titel": cid}}],
        }
        if refs:
            body["references"] = refs
        cat_digest = _digest(body)
        body["catalogDigest"] = cat_digest

        cpath = root / "catalogs" / cid / f"{ver}.json"
        cpath.parent.mkdir(parents=True, exist_ok=True)
        cpath.write_text(json.dumps(body, sort_keys=True) + "\n", encoding="utf-8")

        schema_catalogs.append({
            "catalog": cid,
            "schema": s_name,
            "table": t_name,
            "identityTable": f"{t_name}_id",
            "version": ver,
            "catalogDigest": cat_digest,
            "foreignKeys": [
                {
                    "column": r["field"],
                    "targetSchema": r["targetCatalog"].split(".", 1)[0],
                    "targetTable": f"{r['targetCatalog'].split('.', 1)[1]}_id",
                    "targetColumn": "name",
                }
                for r in refs
            ],
        })

    schema_entities = []
    for ent in entities or []:
        s_name = ent["schema"]
        t_name = ent["table"]
        ds_id = ent.get("syncId") or f"{s_name}.{t_name}"
        spec = {
            "objectType": f"ex:{s_name}_{t_name}",
            "schema": s_name,
            "table": t_name,
            "identityTable": f"{t_name}_id",
            "classification": ent.get("classification", "normal"),
            "person": ent.get("person", False),
            "rowRules": ent.get("rowRules", {"read": ["S"], "write": []}),
            "foreignKeys": ent.get("foreignKeys", []),
        }
        if ent.get("declarativeSync"):
            spec["declarativeSync"] = True
            if "syncId" in ent:
                spec["syncId"] = ent["syncId"]
            ver = ent.get("version", "1.0.0")
            body = {
                "schema": "nexus-catalog/v1",
                "catalog": ds_id,
                "objectType": spec["objectType"],
                "version": ver,
                "gueltigAb": "2026-01-01",
                "keyField": "id",
                "items": [{"id": f"{ds_id}-1", "status": "aktiv", "daten": {"code": ds_id}}],
            }
            ds_digest = _digest(body)
            body["catalogDigest"] = ds_digest
            spec["version"] = ver
            spec["catalogDigest"] = ds_digest
            epath = root / ent.get("subdir", "entities") / ds_id / f"{ver}.json"
            epath.parent.mkdir(parents=True, exist_ok=True)
            epath.write_text(json.dumps(body, sort_keys=True) + "\n", encoding="utf-8")
        schema_entities.append(spec)

    if shuffle_reverse:
        schema_catalogs = list(reversed(schema_catalogs))

    bundle = {
        "schema": "nexus-schema-bundle/v1",
        "prerequisites": ["btree_gist"],
        "roles": {
            "owner": "enterprise_owner",
            "api": "enterprise_api",
            "catalogWriter": "catalog_writer",
            "outbox": "outbox_worker",
            "sealOwner": "siegel_eigner",
        },
        "catalogs": schema_catalogs,
        "entities": schema_entities,
        "migrationSql": "BEGIN; COMMIT;\n",
    }
    bundle["schemaDigest"] = _digest(bundle)
    (root / "schema-bundle.json").write_text(json.dumps(bundle, sort_keys=True) + "\n", encoding="utf-8")
    return root


SAMPLE_CATALOGS = [
    {"catalog": "alpha.child", "version": "1.0.0", "deps": ["beta.parent"]},
    {"catalog": "beta.parent", "version": "1.0.0", "deps": []},
    {"catalog": "gamma.leaf", "version": "1.0.0", "deps": []},
]

SAMPLE_ENTITIES = [
    # Self-referential declarativeSync entity (must NOT trigger DATASET-CYCLE).
    {
        "schema": "org",
        "table": "unit",
        "declarativeSync": True,
        "foreignKeys": [
            {"column": "parent_unit", "targetSchema": "org", "targetTable": "unit_id", "targetColumn": "name"},
        ],
    },
    # Child declarativeSync entity referencing org.unit_id (must order strictly after org.unit).
    {
        "schema": "org",
        "table": "cost_center",
        "declarativeSync": True,
        "foreignKeys": [
            {"column": "unit", "targetSchema": "org", "targetTable": "unit_id", "targetColumn": "name"},
        ],
    },
    # Ordinary runtime-writable entity (declarativeSync absent -> ignored cleanly by staging).
    {
        "schema": "ops",
        "table": "ticket",
        "declarativeSync": False,
        "rowRules": {"read": ["S"], "write": ["W"]},
    },
]


class StageEnterpriseBundlesTest(unittest.TestCase):
    def test_catalogs_and_declarative_sync_entities_idempotency_and_manifest_verify(self):
        with tempfile.TemporaryDirectory(prefix="stage-mixed-") as tmp:
            bdir = _write_synthetic_bundle(
                pathlib.Path(tmp) / "bundle",
                SAMPLE_CATALOGS,
                entities=SAMPLE_ENTITIES,
                shuffle_reverse=True,
            )
            first = seb.stage_bundles(
                bdir,
                adapter_name="enterprise-store",
                schema_configmap="enterprise-schema-bundle",
                catalog_configmap="enterprise-catalog-bundle",
            )
            second = seb.stage_bundles(
                bdir,
                adapter_name="enterprise-store",
                schema_configmap="enterprise-schema-bundle",
                catalog_configmap="enterprise-catalog-bundle",
            )
            # 2-pass byte-identical YAML output.
            yaml1 = seb.render_yaml(first["manifests"])
            yaml2 = seb.render_yaml(second["manifests"])
            self.assertEqual(yaml1, yaml2)

            expected_sorted = sorted([
                "alpha.child.json",
                "beta.parent.json",
                "gamma.leaf.json",
                "org.unit.json",
                "org.cost_center.json",
            ])
            self.assertEqual(first["datasets"], expected_sorted)
            self.assertNotIn("syncOrder", first)
            self.assertNotIn("ops.ticket.json", first["datasets"])
            self.assertRegex(first["bundleDigest"], r"^sha256:[0-9a-f]{64}$")

            docs = list(yaml.safe_load_all(yaml1))
            self.assertEqual(len(docs), 2)
            schema_cm, cat_cm = docs
            self.assertEqual(schema_cm["metadata"]["namespace"], "adapter-enterprise-store")
            self.assertEqual(cat_cm["metadata"]["namespace"], "adapter-enterprise-store")
            self.assertEqual(list(cat_cm["data"].keys()), expected_sorted)
            self.assertNotIn("fabrik.example.org/sync-order", cat_cm["metadata"]["annotations"])
            self.assertEqual(
                schema_cm["metadata"]["annotations"]["fabrik.example.org/bundle-digest"],
                first["bundleDigest"],
            )
            self.assertEqual(
                cat_cm["metadata"]["annotations"]["fabrik.example.org/bundle-digest"],
                first["bundleDigest"],
            )
            # Exact YAML round-trip fidelity for schema and every staged dataset JSON.
            self.assertEqual(
                schema_cm["data"]["schema-bundle.json"],
                (bdir / "schema-bundle.json").read_text(encoding="utf-8"),
            )
            for cat in SAMPLE_CATALOGS:
                cid, ver = cat["catalog"], cat["version"]
                self.assertEqual(
                    cat_cm["data"][f"{cid}.json"],
                    (bdir / "catalogs" / cid / f"{ver}.json").read_text(encoding="utf-8"),
                )
            for ds_id in ("org.unit", "org.cost_center"):
                self.assertEqual(
                    cat_cm["data"][f"{ds_id}.json"],
                    (bdir / "entities" / ds_id / "1.0.0.json").read_text(encoding="utf-8"),
                )

            # Domain-neutral manifest (catalogConfigMap set, catalogFile omitted -> sync-bundles) passes --verify-manifest.
            manifest_path = pathlib.Path(tmp) / "inst.yaml"
            manifest_doc = {
                "metadata": {"name": "beispiel"},
                "spec": {
                    "core": {
                        "adapters": [
                            {
                                "name": "enterprise-store",
                                "port": 8443,
                                "kind": "schema-pg-rds",
                                "rds": {
                                    "schemaConfigMap": "enterprise-schema-bundle",
                                    "catalogConfigMap": "enterprise-catalog-bundle",
                                },
                            }
                        ]
                    }
                },
            }
            manifest_path.write_text(yaml.safe_dump(manifest_doc), encoding="utf-8")
            out_buf, err_buf = io.StringIO(), io.StringIO()
            with redirect_stdout(out_buf), redirect_stderr(err_buf):
                rc = seb.main(["--bundle-dir", str(bdir), "--manifest", str(manifest_path), "--verify-manifest", "--json-summary"])
            self.assertEqual(rc, 0, err_buf.getvalue())
            summary = json.loads(out_buf.getvalue())
            self.assertEqual(summary["datasets"], expected_sorted)
            self.assertNotIn("syncOrder", summary)

            # Passing a mismatched --catalog-configmap against --manifest fails closed under --verify-manifest.
            err_buf = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err_buf):
                rc_cm = seb.main([
                    "--bundle-dir", str(bdir),
                    "--manifest", str(manifest_path),
                    "--catalog-configmap", "other-catalog-bundle",
                    "--verify-manifest",
                ])
            self.assertEqual(rc_cm, 1)
            self.assertIn("catalogConfigMap mismatch", err_buf.getvalue())

            # Setting legacy single-file rds.catalogFile against a multi-dataset bundle fails closed under --verify-manifest.
            manifest_doc["spec"]["core"]["adapters"][0]["rds"]["catalogFile"] = "beta.parent.json"
            manifest_path.write_text(yaml.safe_dump(manifest_doc), encoding="utf-8")
            err_buf = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err_buf):
                rc_bad = seb.main(["--bundle-dir", str(bdir), "--manifest", str(manifest_path), "--verify-manifest"])
            self.assertEqual(rc_bad, 1)
            self.assertIn("omit rds.catalogFile to run domain-neutral wave-2 sync-bundles", err_buf.getvalue())

            # Omitting rds.catalogConfigMap against a non-empty bundle fails closed under --verify-manifest.
            manifest_doc["spec"]["core"]["adapters"][0]["rds"].pop("catalogFile")
            manifest_doc["spec"]["core"]["adapters"][0]["rds"].pop("catalogConfigMap")
            manifest_path.write_text(yaml.safe_dump(manifest_doc), encoding="utf-8")
            err_buf = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err_buf):
                rc_miss = seb.main(["--bundle-dir", str(bdir), "--manifest", str(manifest_path), "--verify-manifest"])
            self.assertEqual(rc_miss, 1)
            self.assertIn("manifest omits rds.catalogConfigMap", err_buf.getvalue())

    def test_zero_dataset_minimal_fixture_skips_catalog_configmap(self):
        with tempfile.TemporaryDirectory(prefix="stage-0ds-") as tmp:
            bdir = _write_synthetic_bundle(pathlib.Path(tmp) / "bundle", [])
            staged = seb.stage_bundles(
                bdir,
                adapter_name="enterprise-store",
                schema_configmap="enterprise-schema-bundle",
                catalog_configmap=None,
            )
            self.assertEqual(staged["datasets"], [])
            self.assertNotIn("syncOrder", staged)
            self.assertIsNone(staged["catalogConfigMap"])
            self.assertEqual(len(staged["manifests"]), 1)
            self.assertEqual(staged["manifests"][0]["metadata"]["name"], "enterprise-schema-bundle")

            m_ok = {
                "adapter": "enterprise-store",
                "schemaConfigMap": "enterprise-schema-bundle",
                "schemaFile": "schema-bundle.json",
                "catalogConfigMap": None,
                "catalogFile": None,
            }
            self.assertEqual(seb.verify_manifest_alignment(staged, m_ok), [])

            # 0-dataset bundle rejects manifest with stale catalogConfigMap alone, legacy catalogFile alone, or both.
            errs_cm = seb.verify_manifest_alignment(staged, dict(m_ok, catalogConfigMap="enterprise-catalog-bundle"))
            self.assertEqual(len(errs_cm), 1)
            self.assertIn("omit rds.catalogConfigMap", errs_cm[0])

            errs_cf = seb.verify_manifest_alignment(staged, dict(m_ok, catalogFile="catalog.json"))
            self.assertEqual(len(errs_cf), 1)
            self.assertIn("0 datasets", errs_cf[0])

            errs_both = seb.verify_manifest_alignment(
                staged, dict(m_ok, catalogConfigMap="enterprise-catalog-bundle", catalogFile="catalog.json")
            )
            self.assertEqual(len(errs_both), 2)

    def test_fail_closed_negative_guards(self):
        with tempfile.TemporaryDirectory(prefix="stage-neg-") as tmp:
            tmp_path = pathlib.Path(tmp)

            # 1. Missing declared dataset JSON file refused.
            miss_dir = _write_synthetic_bundle(tmp_path / "missing", [{"catalog": "beta.parent", "deps": []}])
            (miss_dir / "catalogs" / "beta.parent" / "1.0.0.json").unlink()
            with self.assertRaisesRegex(seb.StageError, "missing dataset JSON"):
                seb.stage_bundles(miss_dir, adapter_name="enterprise-store", schema_configmap="s-cm")

            # 2. Digest and version mismatch between schema-bundle.json and dataset JSON refused.
            tamper_dir = _write_synthetic_bundle(tmp_path / "tamper", [{"catalog": "beta.parent", "deps": []}])
            cpath = tamper_dir / "catalogs" / "beta.parent" / "1.0.0.json"
            cdoc = json.loads(cpath.read_text(encoding="utf-8"))
            cdoc["catalogDigest"] = "sha256:" + "0" * 64
            cpath.write_text(json.dumps(cdoc), encoding="utf-8")
            with self.assertRaisesRegex(seb.StageError, "catalogDigest"):
                seb.stage_bundles(tamper_dir, adapter_name="enterprise-store", schema_configmap="s-cm")

            ver_dir = _write_synthetic_bundle(tmp_path / "ver-mismatch", [{"catalog": "beta.parent", "deps": []}])
            vpath = ver_dir / "catalogs" / "beta.parent" / "1.0.0.json"
            vdoc = json.loads(vpath.read_text(encoding="utf-8"))
            vdoc["version"] = "9.9.9"
            vpath.write_text(json.dumps(vdoc), encoding="utf-8")
            with self.assertRaisesRegex(seb.StageError, "version"):
                seb.stage_bundles(ver_dir, adapter_name="enterprise-store", schema_configmap="s-cm")

            # 3. Orphan undeclared dataset JSON refused.
            orphan_dir = _write_synthetic_bundle(tmp_path / "orphan", [{"catalog": "beta.parent", "deps": []}])
            extra = orphan_dir / "catalogs" / "extra.rogue" / "1.0.0.json"
            extra.parent.mkdir(parents=True)
            extra.write_text(json.dumps({"catalog": "extra.rogue"}), encoding="utf-8")
            with self.assertRaisesRegex(seb.StageError, "undeclared orphan dataset JSON"):
                seb.stage_bundles(orphan_dir, adapter_name="enterprise-store", schema_configmap="s-cm")

            # 4. Symlink escape refused.
            sym_dir = _write_synthetic_bundle(tmp_path / "sym", [{"catalog": "beta.parent", "deps": []}])
            outside = tmp_path / "secret.json"
            outside.write_text("{}", encoding="utf-8")
            target = sym_dir / "catalogs" / "beta.parent" / "1.0.0.json"
            target.unlink()
            target.symlink_to(outside)
            with self.assertRaisesRegex(seb.StageError, "symbolic link refused"):
                seb.stage_bundles(sym_dir, adapter_name="enterprise-store", schema_configmap="s-cm")

            # 5. Oversized dataset payload (>900 KiB) refused before hitting K8s 1 MiB etcd limit.
            big_dir = _write_synthetic_bundle(tmp_path / "big", [{"catalog": "beta.parent", "deps": []}])
            bc = big_dir / "catalogs" / "beta.parent" / "1.0.0.json"
            bdoc = json.loads(bc.read_text(encoding="utf-8"))
            bdoc["items"][0]["daten"]["blob"] = "x" * (seb.MAX_CONFIGMAP_BYTES + 1024)
            bc.write_text(json.dumps(bdoc), encoding="utf-8")
            with self.assertRaisesRegex(seb.StageError, "exceeds safe limit"):
                seb.stage_bundles(big_dir, adapter_name="enterprise-store", schema_configmap="s-cm")

            # 6. Identical schemaConfigMap and catalogConfigMap refused (including default enterprise-catalog-bundle collision).
            ok_dir = _write_synthetic_bundle(tmp_path / "ok", [])
            with self.assertRaisesRegex(seb.StageError, "must be distinct"):
                seb.stage_bundles(
                    ok_dir,
                    adapter_name="enterprise-store",
                    schema_configmap="same-cm",
                    catalog_configmap="same-cm",
                )
            default_col_dir = _write_synthetic_bundle(tmp_path / "defcol", [{"catalog": "beta.parent", "deps": []}])
            with self.assertRaisesRegex(seb.StageError, "must be distinct"):
                seb.stage_bundles(
                    default_col_dir,
                    adapter_name="enterprise-store",
                    schema_configmap="enterprise-catalog-bundle",
                    catalog_configmap=None,
                )

            # 7. Fail-closed declarativeSync entity guards (non-normal, person, writable).
            for bad_label, ent_spec, want_err in (
                ("art9-entity", {"schema": "hr", "table": "sick", "declarativeSync": True, "classification": "besonders"}, "classification == 'normal'"),
                ("person-entity", {"schema": "hr", "table": "staff", "declarativeSync": True, "person": True}, "refuses person entities"),
                ("writable-entity", {"schema": "hr", "table": "unit", "declarativeSync": True, "rowRules": {"read": ["S"], "write": ["W"]}}, "must be read-only"),
            ):
                ed = _write_synthetic_bundle(tmp_path / bad_label, [], entities=[ent_spec])
                with self.assertRaisesRegex(seb.StageError, want_err):
                    seb.stage_bundles(ed, adapter_name="enterprise-store", schema_configmap="s-cm")

            # 8. Malformed YAML and incomplete manifests raise StageError (never raw traceback).
            bad_yaml = tmp_path / "bad.yaml"
            bad_yaml.write_text("spec: [unclosed\n", encoding="utf-8")
            with self.assertRaisesRegex(seb.StageError, "invalid YAML"):
                seb.load_adapter_from_manifest(bad_yaml)

            missing_scm = tmp_path / "missing-scm.yaml"
            missing_scm.write_text(
                yaml.safe_dump({"spec": {"core": {"adapters": [{"name": "ent", "kind": "schema-pg-rds", "rds": {}}]}}}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(seb.StageError, "schemaConfigMap"):
                seb.load_adapter_from_manifest(missing_scm)

            missing_name = tmp_path / "missing-name.yaml"
            missing_name.write_text(
                yaml.safe_dump({"spec": {"core": {"adapters": [{"kind": "schema-pg-rds", "rds": {"schemaConfigMap": "s"}}]}}}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(seb.StageError, "missing non-empty string 'name'"):
                seb.load_adapter_from_manifest(missing_name)

    def test_large_bundle_above_256kib_and_runbook_uses_server_side_apply(self):
        """ConfigMaps > 256 KiB (<= 900 KiB) render cleanly and tools/ausrollen/ausserhalb-iac.md must apply them
        via context-bound `k apply --server-side --field-manager=stage-enterprise-bundles -f -` (never bare `kubectl apply`)."""
        with tempfile.TemporaryDirectory(prefix="stage-300k-") as tmp:
            bdir = _write_synthetic_bundle(pathlib.Path(tmp) / "bundle", SAMPLE_CATALOGS, entities=SAMPLE_ENTITIES)
            schema_path = bdir / "schema-bundle.json"
            sdoc = json.loads(schema_path.read_text(encoding="utf-8"))
            sdoc["migrationSql"] = "-- " + ("a" * (300 * 1024)) + "\nBEGIN; COMMIT;\n"
            schema_raw = json.dumps(sdoc, sort_keys=True) + "\n"
            self.assertGreater(len(schema_raw.encode("utf-8")), 262_144)
            schema_path.write_text(schema_raw, encoding="utf-8")

            staged = seb.stage_bundles(
                bdir,
                adapter_name="enterprise-store",
                schema_configmap="enterprise-schema-bundle",
                catalog_configmap="enterprise-catalog-bundle",
            )
            rendered = seb.render_yaml(staged["manifests"])
            docs = list(yaml.safe_load_all(rendered))
            self.assertEqual(docs[0]["data"]["schema-bundle.json"], schema_raw)

        runbook = (ROOT / "tools/ausrollen/ausserhalb-iac.md").read_text(encoding="utf-8")
        # Context-bound `k apply` (not bare `kubectl apply`) with Server-Side Apply and exact digest verification.
        self.assertEqual(
            re.findall(r"stage_enterprise_bundles\.py[^`\n]*\|\s*kubectl\s+apply", runbook),
            [],
            "runbook staging pipes must use context-bound `k apply`, never bare `kubectl apply`",
        )
        pipes = re.findall(r"stage_enterprise_bundles\.py[^`\n]*\\?\|\s*k\s+apply[^`\n]*", runbook)
        self.assertGreaterEqual(len(pipes), 2, "expected both B3.10 and 0.1.52 upgrade staging commands in runbook")
        for pipe in pipes:
            self.assertIn("--server-side", pipe)
            self.assertIn("--field-manager=stage-enterprise-bundles", pipe)
            self.assertIn("got_bd", pipe)
            self.assertIn('"$got_bd" = "$want_bd"', pipe)
            self.assertNotRegex(pipe, r"\bk\s+apply\s+-f\s+-")

    def test_bundle_digest_and_presence_parity_with_host_tf_via_tofu_console(self):
        """Evaluate exact enterprise_catalog_data, enterprise_catalog_keys, enterprise_schema_present,
        enterprise_catalogs_present, and enterprise_bundle_digest expressions extracted verbatim from
        infra/cell-addons/host.tf in real pinned OpenTofu across sync-bundles, legacy single-file, and 0-dataset modes."""
        host_tf = (ROOT / "infra/cell-addons/host.tf").read_text(encoding="utf-8")

        m_cat_data = re.search(r"(?m)^  enterprise_catalog_data\s*=\s*(.+)$", host_tf)
        m_keys = re.search(r"(?ms)^  enterprise_catalog_keys\s*=\s*(.+?^  \))\s*$", host_tf)
        m_schema_pres = re.search(r"(?m)^  enterprise_schema_present\s*=\s*(.+)$", host_tf)
        m_cat_pres = re.search(r"(?ms)^  enterprise_catalogs_present\s*=\s*(.+?^  \))\s*$", host_tf)
        m_digest = re.search(r"(?ms)^  enterprise_bundle_digest\s*=\s*(.+?^  \)\s*:\s*null)\s*$", host_tf)
        for label, match in (
            ("enterprise_catalog_data", m_cat_data),
            ("enterprise_catalog_keys", m_keys),
            ("enterprise_schema_present", m_schema_pres),
            ("enterprise_catalogs_present", m_cat_pres),
            ("enterprise_bundle_digest", m_digest),
        ):
            self.assertIsNotNone(match, f"{label} local not found in infra/cell-addons/host.tf")

        toolchain = subprocess.run(
            [sys.executable, str(ROOT / "tools/toolchain/fetch.py"), "--dir"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        tofu = str(pathlib.Path(toolchain) / "bin" / "tofu")

        with tempfile.TemporaryDirectory(prefix="stage-tofu-parity-") as tmp:
            tmp_path = pathlib.Path(tmp)
            # 1. Cross-parity of enterprise_bundle_digest across sync-bundles (including NFD decomposed Unicode),
            #    legacy single-file, and 0-dataset modes.
            parity_cases = (
                ("mixed-sync-bundles", SAMPLE_CATALOGS, SAMPLE_ENTITIES, None, {}, False),
                ("nfd-unicode-sync-bundles", [{"catalog": "beta.parent", "version": "1.0.0", "deps": []}], [], None, {}, True),
                ("legacy-single-file", [{"catalog": "beta.parent", "version": "1.0.0", "deps": []}], [], "beta.parent.json", {"unrelated.txt": "ignored-by-legacy-mode"}, False),
                ("zero-datasets", [], [], None, {}, False),
            )
            for label, catalogs, entities, legacy_cat_file, extra_cm_keys, inject_nfd in parity_cases:
                bdir = _write_synthetic_bundle(tmp_path / f"bundle-{label}", catalogs, entities=entities, shuffle_reverse=True)
                if inject_nfd:
                    # Write a literal NFD decomposed umlaut ("u\u0308") so Python NFC normalization matches OpenTofu sha256().
                    cpath = bdir / "catalogs" / "beta.parent" / "1.0.0.json"
                    cdoc = json.loads(cpath.read_text(encoding="utf-8"))
                    cdoc["items"][0]["daten"]["titel"] = "Pru\u0308fung"
                    cpath.write_text(json.dumps(cdoc, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
                staged = seb.stage_bundles(
                    bdir,
                    adapter_name="enterprise-store",
                    schema_configmap="enterprise-schema-bundle",
                    catalog_configmap="enterprise-catalog-bundle" if (catalogs or entities) else None,
                )
                schema_data = staged["manifests"][0]["data"]
                has_cat_cm = len(staged["manifests"]) > 1
                cat_data_obj = dict(staged["manifests"][1]["data"], **extra_cm_keys) if has_cat_cm else {}
                cat_objs = [{"data": cat_data_obj}] if has_cat_cm else []
                cdir = tmp_path / f"eval-{label}"
                cdir.mkdir()
                (cdir / "data.json").write_text(
                    json.dumps(
                        {
                            "schemaFile": staged["schemaFile"],
                            "schemaData": schema_data,
                            "catalogCm": staged["catalogConfigMap"],
                            "catalogFile": legacy_cat_file,
                            "catalogObjs": cat_objs,
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                (cdir / "main.tf").write_text(
                    'locals {\n'
                    f'  input                       = jsondecode(file("{ (cdir / "data.json").as_posix() }"))\n'
                    '  enterprise_rds_ready        = true\n'
                    '  enterprise_schema_file      = local.input.schemaFile\n'
                    '  enterprise_schema_data      = local.input.schemaData\n'
                    '  enterprise_catalog_cm       = local.input.catalogCm\n'
                    '  enterprise_catalog_file     = local.input.catalogFile\n'
                    '  enterprise_catalog_objs     = local.input.catalogObjs\n'
                    f'  enterprise_catalog_data     = {m_cat_data.group(1)}\n'
                    f'  enterprise_catalog_keys     = {m_keys.group(1)}\n'
                    f'  enterprise_schema_present   = {m_schema_pres.group(1)}\n'
                    f'  enterprise_catalogs_present = {m_cat_pres.group(1)}\n'
                    f'  enterprise_bundle_digest    = {m_digest.group(1)}\n'
                    '}\n',
                    encoding="utf-8",
                )
                res = subprocess.run(
                    [tofu, f"-chdir={cdir}", "console", "-no-color"],
                    input="local.enterprise_schema_present\nlocal.enterprise_catalogs_present\nlocal.enterprise_bundle_digest\n",
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(res.returncode, 0, f"{label}: {res.stdout}{res.stderr}")
                lines = [ln.strip() for ln in res.stdout.strip().splitlines() if ln.strip()]
                self.assertEqual(lines, ["true", "true", f'"{staged["bundleDigest"]}"'], f"{label}: {lines}")

            # 2. Verify host.tf enterprise_schema_present and enterprise_catalogs_present edge cases verbatim.
            edge_cases = (
                ("schema-missing-key", {"schemaFile": "schema-bundle.json", "schemaData": {}, "catalogCm": None, "catalogFile": None, "catalogObjs": []}, "false", "true"),
                ("schema-whitespace", {"schemaFile": "schema-bundle.json", "schemaData": {"schema-bundle.json": " \n "}, "catalogCm": None, "catalogFile": None, "catalogObjs": []}, "false", "true"),
                ("sync-bundles-missing-cm", {"schemaFile": "schema-bundle.json", "schemaData": {"schema-bundle.json": "{}"}, "catalogCm": "c", "catalogFile": None, "catalogObjs": []}, "true", "false"),
                ("sync-bundles-empty-value", {"schemaFile": "schema-bundle.json", "schemaData": {"schema-bundle.json": "{}"}, "catalogCm": "c", "catalogFile": None, "catalogObjs": [{"data": {"a.json": "   "}}]}, "true", "false"),
                ("sync-bundles-empty-cm", {"schemaFile": "schema-bundle.json", "schemaData": {"schema-bundle.json": "{}"}, "catalogCm": "c", "catalogFile": None, "catalogObjs": [{"data": {}}]}, "true", "false"),
                ("legacy-file-present", {"schemaFile": "schema-bundle.json", "schemaData": {"schema-bundle.json": "{}"}, "catalogCm": "c", "catalogFile": "cat.json", "catalogObjs": [{"data": {"cat.json": "{}"}}]}, "true", "true"),
                ("legacy-file-missing", {"schemaFile": "schema-bundle.json", "schemaData": {"schema-bundle.json": "{}"}, "catalogCm": "c", "catalogFile": "cat.json", "catalogObjs": [{"data": {"other.json": "{}"}}]}, "true", "false"),
                ("no-cm-minimal", {"schemaFile": "schema-bundle.json", "schemaData": {"schema-bundle.json": "{}"}, "catalogCm": None, "catalogFile": None, "catalogObjs": []}, "true", "true"),
            )
            for case_label, cfg, want_schema, want_cat in edge_cases:
                vdir = tmp_path / f"pres-{case_label}"
                vdir.mkdir()
                (vdir / "data.json").write_text(json.dumps(cfg), encoding="utf-8")
                (vdir / "main.tf").write_text(
                    'locals {\n'
                    f'  input                       = jsondecode(file("{ (vdir / "data.json").as_posix() }"))\n'
                    '  enterprise_rds_ready        = true\n'
                    '  enterprise_schema_file      = local.input.schemaFile\n'
                    '  enterprise_schema_data      = local.input.schemaData\n'
                    '  enterprise_catalog_cm       = local.input.catalogCm\n'
                    '  enterprise_catalog_file     = local.input.catalogFile\n'
                    '  enterprise_catalog_objs     = local.input.catalogObjs\n'
                    f'  enterprise_catalog_data     = {m_cat_data.group(1)}\n'
                    f'  enterprise_catalog_keys     = {m_keys.group(1)}\n'
                    f'  enterprise_schema_present   = {m_schema_pres.group(1)}\n'
                    f'  enterprise_catalogs_present = {m_cat_pres.group(1)}\n'
                    '}\n',
                    encoding="utf-8",
                )
                vres = subprocess.run(
                    [tofu, f"-chdir={vdir}", "console", "-no-color"],
                    input="local.enterprise_schema_present\nlocal.enterprise_catalogs_present\n",
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(vres.returncode, 0, f"{case_label}: {vres.stdout}{vres.stderr}")
                vlines = [ln.strip() for ln in vres.stdout.strip().splitlines() if ln.strip()]
                self.assertEqual(vlines, [want_schema, want_cat], f"{case_label}: got {vlines!r}")


if __name__ == "__main__":
    unittest.main()
