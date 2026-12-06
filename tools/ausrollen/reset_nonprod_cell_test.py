#!/usr/bin/env python3
"""Exhaustive offline unit & CLI tests for tools/ausrollen/reset_nonprod_cell.py (Issue #175)."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from unittest import mock

import yaml

HERE = pathlib.Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))

import reset_nonprod_cell as rnc  # noqa: E402

SAMPLE_CA_PEM = (
    "-----BEGIN CERTIFICATE-----\n"
    "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAtestcertbodyline1234\n"
    "-----END CERTIFICATE-----\n"
)
SAMPLE_RDS_HOST = "harbor-zentrale.c1234567890.eu-central-1.rds.amazonaws.com"
SAMPLE_MASTER_ARN = (
    "arn:aws:secretsmanager:eu-central-1:999988887777:secret:"
    "rds!db-11111111-2222-3333-4444-5555555555ab-AbCdEf"
)
HARBOR_MANIFEST = REPO_ROOT / "infra" / "installationen" / "harbor.yaml"


def make_nonprod_doc(
    *,
    name: str = "harbor",
    typ: str | None = "bau",
    datenklasse: str | None = "synthetisch",
    lebensdauer: str = "dauerhaft",
    nonprod: dict | None = None,
    generation: str | None = None,
    kernel_ready: bool = True,
    with_enterprise: bool = True,
    with_registry: bool = True,
    betrieb: str | None = None,
) -> dict:
    """Build a schema-valid installation manifest based on infra/installationen/harbor.yaml."""
    doc = yaml.safe_load(HARBOR_MANIFEST.read_text(encoding="utf-8"))
    doc["metadata"]["name"] = name
    spec = doc["spec"]
    if typ is None:
        spec.pop("typ", None)
    else:
        spec["typ"] = typ
    if datenklasse is None:
        spec.pop("datenklasse", None)
    else:
        spec["datenklasse"] = datenklasse
    spec["lebensdauer"] = lebensdauer
    if betrieb is not None:
        spec["betrieb"] = betrieb
    else:
        spec.pop("betrieb", None)
    if nonprod is not None:
        spec["nonprod"] = copy.deepcopy(nonprod)
    elif lebensdauer == "dauerhaft":
        spec["nonprod"] = {"allowCellReset": True}
    else:
        spec.pop("nonprod", None)
    if not with_registry:
        spec.pop("registry", None)

    core = spec["core"]
    core["kernelReady"] = kernel_ready
    if generation is not None:
        core["generation"] = generation
    else:
        core.pop("generation", None)

    if with_enterprise:
        spec["workspaces"]["installationReady"] = True
        layer_pin = json.loads((REPO_ROOT / "infra" / "installation" / "schema" / "PIN.json").read_text(encoding="utf-8"))
        k_pin = json.loads(rnc.DEFAULT_PIN_PATH.read_text(encoding="utf-8"))
        k_ver = str(yaml.safe_load((rnc.DEFAULT_PIN_PATH.parent / "Chart.yaml.pinned").read_text(encoding="utf-8"))["version"])
        core["adapterChart"] = {
            "version": f"0.2.0-{layer_pin['commit'][:7]}",
            "digest": "sha256:" + "a" * 64,
        }
        core["adapters"] = [
            {
                "name": "store",
                "port": 8080,
                "kind": "schema-pg-rds",
                "rds": {
                    "ready": True,
                    "image": {"tag": f"{k_ver}-{k_pin['commit'][:7]}", "digest": "sha256:" + "b" * 64},
                    "schemaConfigMap": "store-schema",
                    "catalogConfigMap": "store-catalog",
                    "catalogFile": "catalog.json",
                },
            }
        ]
    else:
        core.pop("adapters", None)
        core.pop("adapterChart", None)
    return doc


def make_attestation_payload(
    *,
    name: str = "harbor",
    typ: str = "bau",
    datenklasse: str = "synthetisch",
    lebensdauer: str = "dauerhaft",
    allow_cell_reset: bool = True,
    factory: str = "harbor",
    trust_domain: str = "harbor.example",
    account: str = "999988887777",
    region: str = "eu-central-1",
    betrieb: str | None = None,
    host_gen: str | None = None,
    kernel_app_gen: str | None = None,
    kernel_input_gen: str | None = None,
    kernel_typ: str | None = None,
    include_kernel_app: bool = True,
    include_input_cm: bool = True,
    host_sync_automated: bool = True,
    kernel_sync_automated: bool = True,
    kernel_replicas: int | None = 2,
) -> dict:
    host_spec: dict = {
        "typ": typ,
        "datenklasse": datenklasse,
        "lebensdauer": lebensdauer,
        "factory": factory,
        "trustDomain": trust_domain,
        "account": account,
        "region": region,
        "nonprod": {"allowCellReset": allow_cell_reset},
        "core": {},
    }
    if betrieb is not None:
        host_spec["betrieb"] = betrieb
    if host_gen is not None:
        host_spec["core"]["generation"] = host_gen
    host_app = {
        "spec": {
            "source": {
                "helm": {
                    "values": yaml.safe_dump({"metadata": {"name": name}, "spec": host_spec}),
                }
            },
            "syncPolicy": {"automated": {"prune": True, "selfHeal": True} if host_sync_automated else None},
        }
    }
    k_typ = kernel_typ if kernel_typ is not None else typ
    kernel_app = None
    if include_kernel_app:
        inst_vals: dict = {
            "typ": k_typ,
            "factory": factory,
            "trustDomain": trust_domain,
        }
        if kernel_app_gen is not None:
            inst_vals["generation"] = kernel_app_gen
        kernel_app = {
            "spec": {
                "sources": [{"helm": {"valuesObject": {"installation": inst_vals}}}],
                "syncPolicy": {"automated": {"prune": False, "selfHeal": True} if kernel_sync_automated else None},
            }
        }
    input_cm = None
    if include_input_cm:
        origin = (
            f"{trust_domain}/{factory}/journal/{kernel_input_gen}"
            if kernel_input_gen is not None
            else f"{trust_domain}/{factory}/journal"
        )
        in_doc: dict = {
            "installation_typ": k_typ,
            "origin": origin,
        }
        input_cm = {"data": {"input.json": json.dumps(in_doc)}}
    return {
        "hostApp": host_app,
        "kernelApp": kernel_app,
        "kernelInputConfigMap": input_cm,
        "kernelReplicas": kernel_replicas,
    }


def make_pin_bundle(
    base_dir: pathlib.Path,
    subdir: str,
    *,
    pin_flag: object = False,
    schema_gen: object = "OMIT",
    corrupt_sha: bool = False,
) -> pathlib.Path:
    target = base_dir / subdir
    target.mkdir(parents=True, exist_ok=True)
    pin = json.loads(rnc.DEFAULT_PIN_PATH.read_text(encoding="utf-8"))
    schema = json.loads((rnc.DEFAULT_PIN_PATH.parent / "values.schema.json").read_text(encoding="utf-8"))
    if schema_gen == "OMIT":
        schema["properties"]["installation"]["properties"].pop("generation", None)
    else:
        schema["properties"]["installation"]["properties"]["generation"] = schema_gen
    raw_schema = json.dumps(schema).encode("utf-8")
    (target / "values.schema.json").write_bytes(raw_schema)
    pin["files"]["values.schema.json"] = ("0" * 64) if corrupt_sha else hashlib.sha256(raw_schema).hexdigest()
    if pin_flag == "OMIT":
        pin.pop("kernelGeneration", None)
    else:
        pin["kernelGeneration"] = pin_flag
    pin_path = target / "PIN.json"
    pin_path.write_text(json.dumps(pin), encoding="utf-8")
    return pin_path


class ResetNonprodCellTests(unittest.TestCase):
    def test_triple_gate_refuses_prod_non_synthetic_dauerhaft_and_invalid_coords(self):
        """Manifest triple-gate + P2-5/P3-5 validation: refuse prod, non-synthetic, unallowed dauerhaft, invalid adapter/scheduler."""
        # Positive bau/exp synthetic + allowCellReset, including optional omitted spec.registry (P3-5).
        s_bau = rnc.verify_manifest_triple_gate(make_nonprod_doc(typ="bau", datenklasse="synthetisch"))
        self.assertEqual(s_bau.typ, "bau")
        self.assertTrue(s_bau.allow_cell_reset)
        self.assertEqual(s_bau.declared_adapters, ("store",))

        s_no_reg = rnc.verify_manifest_triple_gate(
            make_nonprod_doc(typ="exp", datenklasse="synthetisch", lebensdauer="2099-12-31", nonprod=None, with_registry=False)
        )
        self.assertEqual(s_no_reg.registry_base, "999988887777.dkr.ecr.eu-central-1.amazonaws.com")

        # Negative cases (default = prod fail-closed).
        for label, doc, want in (
            ("prod-explicit", make_nonprod_doc(typ="prod"), "spec.typ is 'prod'"),
            ("typ-omitted-defaults-prod", make_nonprod_doc(typ=None), "spec.typ is 'prod'"),
            ("typ-unknown", make_nonprod_doc(typ="staging"), "not in ('bau', 'exp')"),
            ("datenklasse-betrieblich", make_nonprod_doc(datenklasse="betrieblich"), "spec.datenklasse must be 'synthetisch'"),
            ("datenklasse-missing", make_nonprod_doc(datenklasse=None), "spec.datenklasse must be 'synthetisch'"),
            ("dauerhaft-no-nonprod", make_nonprod_doc(lebensdauer="dauerhaft", nonprod={}), "without explicit spec.nonprod.allowCellReset: true"),
            ("dauerhaft-allow-false", make_nonprod_doc(lebensdauer="dauerhaft", nonprod={"allowCellReset": False}), "without explicit spec.nonprod.allowCellReset: true"),
            ("sleeping", make_nonprod_doc(betrieb="schlaf"), "sleeps (spec.betrieb: schlaf)"),
            ("bad-generation-0000", make_nonprod_doc(generation="gen-0000"), "invalid generation"),
        ):
            with self.subTest(case=label):
                with self.assertRaises(rnc.ResetGuardError) as ctx:
                    rnc.verify_manifest_triple_gate(doc)
                self.assertIn(want, str(ctx.exception))

        # P2-5: invalid adapter / scheduler / stream names must be refused (never silently skipped into namespaces/ARNs).
        bad_adp = make_nonprod_doc()
        bad_adp["spec"]["core"]["adapters"] = [{"name": "../bad", "port": 8080}]
        with self.assertRaises(rnc.ResetGuardError) as ctx:
            rnc.verify_manifest_triple_gate(bad_adp)
        self.assertIn("invalid DNS label", str(ctx.exception))

        bad_sched = make_nonprod_doc()
        bad_sched["spec"]["core"]["schedulers"] = [{"name": "BAD_NAME", "lifecycle": "active"}]
        with self.assertRaises(rnc.ResetGuardError) as ctx:
            rnc.verify_manifest_triple_gate(bad_sched)
        self.assertIn("invalid DNS label", str(ctx.exception))

        # P2-2: real schema probeUser object {name, groups} on throw-away manifest parses cleanly and preserves probeUser!
        with tempfile.TemporaryDirectory(prefix="nw-probe-user-") as tmp:
            td = pathlib.Path(tmp)
            probe_doc = make_nonprod_doc(typ="exp", datenklasse="synthetisch", lebensdauer="2099-12-31", nonprod=None, with_enterprise=False)
            stream0 = (probe_doc["spec"]["identity"].get("streams") or ["alpha"])[0]
            probe_doc["spec"]["identity"]["probeUser"] = {"name": "probe-bot", "groups": [f"/harbor/{stream0}/admin"]}
            pf = td / "probe.yaml"
            pf.write_text(yaml.safe_dump(probe_doc), encoding="utf-8")
            s_probe = rnc.load_manifest_file(pf)
            self.assertEqual(s_probe.probe_user, "probe-bot")

        # Invalid non-object probeUser refused fail-closed.
        bad_probe = make_nonprod_doc()
        bad_probe["spec"]["identity"]["probeUser"] = "raw-string-not-object"
        with self.assertRaises(rnc.ResetGuardError) as ctx:
            rnc.verify_manifest_triple_gate(bad_probe)
        self.assertIn("invalid spec.identity.probeUser", str(ctx.exception))

        # P2-5: load_manifest_file runs canonical infra/installationen/check.py schema + semantic validation.
        with tempfile.TemporaryDirectory(prefix="nw-check-del-") as tmp:
            td = pathlib.Path(tmp)
            bad_doc = make_nonprod_doc()
            bad_doc["spec"]["unknownBogusField"] = True
            p = td / "bad.yaml"
            p.write_text(yaml.safe_dump(bad_doc), encoding="utf-8")
            with self.assertRaises(rnc.ResetGuardError) as ctx:
                rnc.load_manifest_file(p)
            self.assertIn("infra/installationen/check.py", str(ctx.exception))

    def test_pin_and_schema_lockstep_consistency(self):
        """P1-4 + P3-1: PIN.json kernelGeneration flag and values.schema.json installation.generation must match in lockstep."""
        gen_schema = {"type": "string", "pattern": "^$|^gen-[0-9]{4}$", "not": {"const": "gen-0000"}}
        with tempfile.TemporaryDirectory(prefix="nw-pin-lockstep-") as tmp:
            td = pathlib.Path(tmp)
            # Both off -> consistent, disabled.
            p_off = make_pin_bundle(td, "off", pin_flag="OMIT", schema_gen="OMIT")
            enabled, meta = rnc.check_kernel_generation_pin(p_off)
            self.assertFalse(enabled)
            self.assertFalse(meta["schemaDefinesGeneration"])

            # Both on -> consistent, enabled.
            p_on = make_pin_bundle(td, "on", pin_flag=True, schema_gen=gen_schema)
            enabled, meta = rnc.check_kernel_generation_pin(p_on)
            self.assertTrue(enabled)
            self.assertTrue(meta["schemaDefinesGeneration"])

            # Flag true WITHOUT schema key -> refused fail-closed!
            p_flag_only = make_pin_bundle(td, "flag-only", pin_flag=True, schema_gen="OMIT")
            with self.assertRaises(rnc.ResetGuardError) as ctx:
                rnc.check_kernel_generation_pin(p_flag_only)
            self.assertIn("disagree", str(ctx.exception))

            # Schema key WITHOUT flag true -> refused fail-closed!
            p_schema_only = make_pin_bundle(td, "schema-only", pin_flag=False, schema_gen=gen_schema)
            with self.assertRaises(rnc.ResetGuardError) as ctx:
                rnc.check_kernel_generation_pin(p_schema_only)
            self.assertIn("disagree", str(ctx.exception))

            # Non-object schema -> refused fail-closed!
            p_bad_obj = make_pin_bundle(td, "bad-obj", pin_flag=True, schema_gen=True)
            with self.assertRaises(rnc.ResetGuardError) as ctx:
                rnc.check_kernel_generation_pin(p_bad_obj)
            self.assertIn("JSON Schema object", str(ctx.exception))

            # Non-boolean flag -> refused fail-closed!
            p_bad_flag = make_pin_bundle(td, "bad-flag", pin_flag="true", schema_gen=gen_schema)
            with self.assertRaises(rnc.ResetGuardError) as ctx:
                rnc.check_kernel_generation_pin(p_bad_flag)
            self.assertIn("must be a boolean", str(ctx.exception))

            # Tampered SHA-256 -> refused fail-closed!
            p_bad_sha = make_pin_bundle(td, "bad-sha", pin_flag=True, schema_gen=gen_schema, corrupt_sha=True)
            with self.assertRaises(rnc.ResetGuardError) as ctx:
                rnc.check_kernel_generation_pin(p_bad_sha)
            self.assertIn("does not match PIN.json", str(ctx.exception))

    def test_cluster_attestation_identity_step_by_one_and_prepare_binding(self):
        """P1-3 + P2-6: strict +1 monotonicity, full cluster identity attestation, mandatory input.json, reconcile bound to prepare."""
        manifest = rnc.verify_manifest_triple_gate(make_nonprod_doc(generation="gen-0001"))

        # Valid prepare gen-0001 -> gen-0002.
        raw_ok = make_attestation_payload(host_gen="gen-0001", kernel_app_gen="gen-0001", kernel_input_gen="gen-0001")
        att_ok = rnc.parse_cluster_attestation_objects(
            raw_ok["hostApp"], raw_ok["kernelApp"], raw_ok["kernelInputConfigMap"], kernel_replicas=raw_ok["kernelReplicas"]
        )
        res = rnc.verify_cluster_attestation(manifest, att_ok, next_generation="gen-0002", phase="prepare")
        self.assertEqual(res["account"], "999988887777")
        self.assertEqual(res["region"], "eu-central-1")

        # P1-3: multi-step jump gen-0001 -> gen-0003 (and gen-9999) refused fail-closed!
        with self.assertRaises(rnc.ResetGuardError) as ctx:
            rnc.verify_cluster_attestation(manifest, att_ok, next_generation="gen-0003", phase="prepare")
        self.assertIn("expected gen-0002", str(ctx.exception))

        # P1-3: equal generation gen-0001 -> gen-0001 refused!
        with self.assertRaises(rnc.ResetGuardError):
            rnc.verify_cluster_attestation(manifest, att_ok, next_generation="gen-0001", phase="prepare")

        # P2-6: account, region, trustDomain, live betrieb=schlaf, missing input.json all refused!
        other_account = "1" * 12
        for label, payload, want in (
            ("prod-host", make_attestation_payload(typ="prod"), "spec.typ='prod'"),
            ("wrong-account", make_attestation_payload(account=other_account, host_gen="gen-0001"), "account"),
            ("wrong-region", make_attestation_payload(region="us-east-1", host_gen="gen-0001"), "region"),
            ("wrong-trust-domain", make_attestation_payload(trust_domain="other.example", host_gen="gen-0001"), "trustDomain"),
            ("live-schlaf", make_attestation_payload(betrieb="schlaf", host_gen="gen-0001"), "spec.betrieb='schlaf'"),
            ("missing-input-cm", make_attestation_payload(include_input_cm=False, host_gen="gen-0001"), "core/*-input ConfigMap"),
        ):
            with self.subTest(att_neg=label):
                att = rnc.parse_cluster_attestation_objects(
                    payload["hostApp"], payload["kernelApp"], payload["kernelInputConfigMap"], kernel_replicas=payload["kernelReplicas"]
                )
                with self.assertRaises(rnc.ResetGuardError) as ctx:
                    rnc.verify_cluster_attestation(manifest, att, next_generation="gen-0002", phase="prepare")
                self.assertIn(want, str(ctx.exception))

        # P2-6: reconcile refused when cluster does NOT show a prepare state (both apps unpaused, replicas=2, kernel still gen-0001).
        manifest_g2 = rnc.verify_manifest_triple_gate(make_nonprod_doc(generation="gen-0002"))
        unprepared = make_attestation_payload(
            host_gen="gen-0002",
            kernel_app_gen="gen-0001",
            kernel_input_gen="gen-0001",
            host_sync_automated=True,
            kernel_sync_automated=True,
            kernel_replicas=2,
        )
        att_unp = rnc.parse_cluster_attestation_objects(
            unprepared["hostApp"], unprepared["kernelApp"], unprepared["kernelInputConfigMap"], kernel_replicas=2
        )
        with self.assertRaises(rnc.ResetGuardError) as ctx:
            rnc.verify_cluster_attestation(manifest_g2, att_unp, next_generation="gen-0002", phase="reconcile")
        self.assertIn("active --phase prepare state", str(ctx.exception))

        # P2-5: reconcile refused even when Application/kernel AND core/*-input already show gen-0002 on a running unpaused cell!
        never_prepared_synced = make_attestation_payload(
            host_gen="gen-0002",
            kernel_app_gen="gen-0002",
            kernel_input_gen="gen-0002",
            host_sync_automated=True,
            kernel_sync_automated=True,
            kernel_replicas=2,
        )
        att_never = rnc.parse_cluster_attestation_objects(
            never_prepared_synced["hostApp"], never_prepared_synced["kernelApp"], never_prepared_synced["kernelInputConfigMap"], kernel_replicas=2
        )
        with self.assertRaises(rnc.ResetGuardError) as ctx:
            rnc.verify_cluster_attestation(manifest_g2, att_never, next_generation="gen-0002", phase="reconcile")
        self.assertIn("active --phase prepare state", str(ctx.exception))

        # Reconcile accepted when prepared (host paused, kernel paused, replicas=0).
        prepared = make_attestation_payload(
            host_gen="gen-0002",
            kernel_app_gen="gen-0001",
            kernel_input_gen="gen-0001",
            host_sync_automated=False,
            kernel_sync_automated=False,
            kernel_replicas=0,
        )
        att_prep = rnc.parse_cluster_attestation_objects(
            prepared["hostApp"], prepared["kernelApp"], prepared["kernelInputConfigMap"], kernel_replicas=0
        )
        rnc.verify_cluster_attestation(manifest_g2, att_prep, next_generation="gen-0002", phase="reconcile")

        # P2-4: N56c chunked kernel input ConfigMap (manifest.json + binaryData part-0000/part-0001 with SHA-256 verification)
        # using exact nexus_v2 0.2.16 origin format `<td_or_host>/<factory>/journal/<generation>` (zero extra top-level generation key).
        import base64
        chunk_input_bytes = json.dumps(
            {"installation_typ": "bau", "origin": "harbor.example/harbor/journal/gen-0001"}
        ).encode("utf-8")
        mid = len(chunk_input_bytes) // 2
        chunk_digest = "sha256:" + hashlib.sha256(chunk_input_bytes).hexdigest()
        chunk_cm = {
            "metadata": {"name": "kernel-input"},
            "data": {"manifest.json": json.dumps({"digest": chunk_digest, "parts": 2})},
        }
        chunk_parts = {
            "kernel-input-0": {"metadata": {"name": "kernel-input-0"}, "binaryData": {"part-0000": base64.b64encode(chunk_input_bytes[:mid]).decode()}},
            "kernel-input-1": {"metadata": {"name": "kernel-input-1"}, "binaryData": {"part-0001": base64.b64encode(chunk_input_bytes[mid:]).decode()}},
        }
        att_chunked = rnc.parse_cluster_attestation_objects(
            raw_ok["hostApp"], raw_ok["kernelApp"], chunk_cm, kernel_replicas=2, kernel_input_parts=chunk_parts
        )
        self.assertEqual(att_chunked.kernel_input_generation, "gen-0001")
        self.assertEqual(att_chunked.kernel_input_typ, "bau")

        # Anchored after `/journal/` so a factory named `gen-0001` with unset generation never false-matches, and gen-0000 refuses!
        self.assertIsNone(rnc._parse_generation_from_origin("harbor.example/gen-0001/journal"))
        with self.assertRaises(rnc.ResetGuardError):
            rnc._parse_generation_from_origin("harbor.example/harbor/journal/gen-0000")

        # Tampered chunked digest refused fail-closed!
        bad_chunk_cm = {
            "metadata": {"name": "kernel-input"},
            "data": {"manifest.json": json.dumps({"digest": "sha256:" + "0" * 64, "parts": 2})},
        }
        with self.assertRaises(rnc.ResetGuardError) as ctx:
            rnc.parse_cluster_attestation_objects(
                raw_ok["hostApp"], raw_ok["kernelApp"], bad_chunk_cm, kernel_replicas=2, kernel_input_parts=chunk_parts
            )
        self.assertIn("SHA-256 mismatch", str(ctx.exception))

    def test_keycloak_classification_preserves_probe_user_and_uses_attribute_only_defaults(self):
        """P1-7 + P3-6: preserve OpenTofu-managed probeUser, /forgejo, admin/gitops/lead, and never prune on prefix alone by default."""
        groups = [
            {"id": "g-fg", "name": "forgejo", "path": "/forgejo", "subGroups": []},
            {
                "id": "g-fac",
                "name": "harbor",
                "path": "/harbor",
                "subGroups": [
                    {
                        "id": "g-s1",
                        "name": "core-stream",
                        "path": "/harbor/core-stream",
                        "subGroups": [
                            {"id": "g-adm", "name": "admin", "path": "/harbor/core-stream/admin", "subGroups": []},
                            {"id": "g-git", "name": "gitops", "path": "/harbor/core-stream/gitops", "subGroups": []},
                            {"id": "g-lead", "name": "lead", "path": "/harbor/core-stream/lead", "subGroups": []},
                            {
                                "id": "g-r1",
                                "name": "role-alpha",
                                "path": "/harbor/core-stream/role-alpha",
                                "subGroups": [
                                    {"id": "g-r1-sub", "name": "unit-1", "path": "/harbor/core-stream/role-alpha/unit-1", "subGroups": []}
                                ],
                            },
                        ],
                    }
                ],
            },
        ]
        g_plan = rnc.classify_keycloak_groups(groups, factory="harbor")
        self.assertEqual([g["path"] for g in g_plan["prune"]], ["/harbor/core-stream/role-alpha/unit-1", "/harbor/core-stream/role-alpha"])
        preserved_paths = {g["path"] for g in g_plan["preserve"]}
        self.assertTrue({"/forgejo", "/harbor", "/harbor/core-stream", "/harbor/core-stream/admin", "/harbor/core-stream/gitops", "/harbor/core-stream/lead"}.issubset(preserved_paths))

        users = [
            {"id": "u-sa", "username": "service-account-ctrl", "serviceAccountClientId": "ctrl"},
            {"id": "u-probe", "username": "probe-bot", "attributes": {"nexus.synthetic": ["true"]}},
            {"id": "u-syn-prefix-only", "username": "syn-human-name"},
            {"id": "u-syn-attr", "username": "demo-01", "attributes": {"nexus.synthetic": ["true"]}},
            {"id": "u-syn-perm", "username": "demo-perm", "attributes": {"nexus.synthetic": ["true"], "nexus.permanent": ["true"]}},
            {"id": "u-syn-forgejo", "username": "demo-fg", "attributes": {"nexus.synthetic": ["true"]}},
            {"id": "u-human", "username": "alice"},
        ]
        u_groups = {"u-syn-forgejo": ["/forgejo"]}

        # Default (attribute-only): ONLY demo-01 is pruned; probe-bot and syn-human-name are BOTH preserved!
        u_plan = rnc.classify_keycloak_users(users, u_groups, factory="harbor", probe_user="probe-bot")
        self.assertEqual([u["username"] for u in u_plan["prune"]], ["demo-01"])
        preserved_names = {u["username"] for u in u_plan["preserve"]}
        self.assertIn("probe-bot", preserved_names)
        self.assertIn("demo-perm", preserved_names)
        self.assertIn("demo-fg", preserved_names)
        self.assertIn("syn-human-name", {u["username"] for u in u_plan["unclassified_preserved"]})

        # Opt-in --synthetic-user-prefix prunes matching unattributed user while STILL preserving probeUser!
        u_plan_opt = rnc.classify_keycloak_users(
            users, u_groups, factory="harbor", probe_user="probe-bot", synthetic_prefixes=("syn-",)
        )
        self.assertEqual([u["username"] for u in u_plan_opt["prune"]], ["demo-01", "syn-human-name"])
        self.assertIn("probe-bot", {u["username"] for u in u_plan_opt["preserve"]})

    def test_keycloak_client_refreshes_on_401_ttl_and_refuses_redirects_and_localhost(self):
        """P1-5 + P1-6 + P3-3: automatic 401/TTL token refresh, no redirects, cluster-FQDN only."""
        ca_file = rnc.DEFAULT_RDS_CA_DIR / "eu-central-1-bundle.pem"
        self.assertTrue(ca_file.is_file())

        # 127.0.0.1 refused (TLS SAN hostname enforcement).
        with self.assertRaises(rnc.ResetGuardError):
            rnc.KeycloakAdminClient(
                base_url="https://127.0.0.1:8443", realm="harbor", ca_file=ca_file, username="admin", password="pw"
            )

        class _Resp(io.BytesIO):
            def __init__(self, body: bytes, status: int = 200):
                super().__init__(body)
                self.status = status
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        now = [100.0]
        auth_calls = [0]
        api_calls = [0]

        class _FakeOpener:
            def open(self, req: urllib.request.Request, timeout: int = 30):
                if req.full_url.endswith("/token"):
                    auth_calls[0] += 1
                    return _Resp(json.dumps({"access_token": f"tok-{auth_calls[0]}", "expires_in": 60}).encode())
                api_calls[0] += 1
                # First API call gets HTTP 401 -> must refresh and retry!
                if api_calls[0] == 1:
                    raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)
                return _Resp(json.dumps({"realm": "harbor"}).encode())

        kc = rnc.KeycloakAdminClient(
            base_url="https://keycloak.zentrale.svc.cluster.local:8443",
            realm="harbor",
            ca_file=ca_file,
            username="admin",
            password="secret",
            opener=_FakeOpener(),  # type: ignore[arg-type]
            clock_fn=lambda: now[0],
        )
        kc.verify_realm_exists()
        self.assertEqual(auth_calls[0], 2)  # initial auth + 401 forced refresh
        self.assertEqual(api_calls[0], 2)

        # Advance clock past TTL margin (60 - 15 = 45s) -> proactive refresh before next call!
        now[0] += 50.0
        kc.verify_realm_exists()
        self.assertEqual(auth_calls[0], 3)

        # _NoRedirectHandler refuses redirects fail-closed.
        handler = rnc._NoRedirectHandler()
        dummy_req = urllib.request.Request("https://keycloak.zentrale.svc.cluster.local:8443/admin/realms/harbor")
        with self.assertRaises(rnc.ResetExecutionError) as ctx:
            handler.redirect_request(dummy_req, None, 302, "Found", {}, "https://evil.example/")
        self.assertIn("refused unexpected HTTP 302 redirect", str(ctx.exception))

        # CLI parser no longer exposes --keycloak-ca (P1-6).
        with self.assertRaises(SystemExit):
            rnc.parse_args(["--manifest", "x.yaml", "--next-generation", "gen-0001", "--keycloak-ca", "/tmp/ca.pem"])

    def test_step4_split_drop_vs_bootstrap_manifests_and_with_force(self):
        """P1-2 + P3-2: drop mode runs WITH (FORCE) only (leaving DBs absent); bootstrap mode runs verbatim bootstrap-*.sql."""
        manifest = rnc.verify_manifest_triple_gate(make_nonprod_doc(with_enterprise=True))
        drop_objs = rnc.build_zentrale_db_reset_manifests(
            manifest,
            next_generation="gen-0002",
            rds_host=SAMPLE_RDS_HOST,
            master_secret_arn=SAMPLE_MASTER_ARN,
            mode="drop",
            ca_pem=SAMPLE_CA_PEM,
        )
        drop_cm = next(o for o in drop_objs if o["kind"] == "ConfigMap")
        drop_job = next(o for o in drop_objs if o["kind"] == "Job")
        drop_es = [o["metadata"]["name"] for o in drop_objs if o["kind"] == "ExternalSecret"]
        self.assertEqual(drop_es, ["nonprod-drop-gen-0002-master"])  # drop mode does not even mount role secrets
        self.assertIn("reset-dbs.sql", drop_cm["data"])
        self.assertNotIn("bootstrap-kern.sql", drop_cm["data"])
        self.assertNotIn("bootstrap-enterprise.sql", drop_cm["data"])
        self.assertIn("DROP DATABASE IF EXISTS kern WITH (FORCE);", drop_cm["data"]["reset-dbs.sql"])
        self.assertIn("DROP DATABASE IF EXISTS enterprise WITH (FORCE);", drop_cm["data"]["reset-dbs.sql"])
        self.assertNotIn("DROP DATABASE IF EXISTS keycloak", drop_cm["data"]["reset-dbs.sql"])
        self.assertNotIn("DROP DATABASE IF EXISTS forgejo", drop_cm["data"]["reset-dbs.sql"])
        self.assertEqual(drop_job["spec"]["ttlSecondsAfterFinished"], 300)
        for obj in drop_objs:
            self.assertEqual(obj["metadata"]["namespace"], "zentrale")

        boot_objs = rnc.build_zentrale_db_reset_manifests(
            manifest,
            next_generation="gen-0002",
            rds_host=SAMPLE_RDS_HOST,
            master_secret_arn=SAMPLE_MASTER_ARN,
            mode="bootstrap",
            ca_pem=SAMPLE_CA_PEM,
        )
        boot_cm = next(o for o in boot_objs if o["kind"] == "ConfigMap")
        self.assertNotIn("reset-dbs.sql", boot_cm["data"])
        self.assertEqual(boot_cm["data"]["bootstrap-kern.sql"], rnc.DEFAULT_BOOTSTRAP_KERN_SQL.read_text(encoding="utf-8"))
        self.assertEqual(boot_cm["data"]["bootstrap-enterprise.sql"], rnc.DEFAULT_BOOTSTRAP_ENTERPRISE_SQL.read_text(encoding="utf-8"))

    def test_step4_fail_fast_on_job_failure_and_verified_cleanup_failure(self):
        """P2-1: Job Failed fails fast with logs collected before delete; leftover Secret fails cleanup verification."""
        manifest = rnc.verify_manifest_triple_gate(make_nonprod_doc(with_enterprise=False))
        events: list[str] = []
        applied = [False]
        post_deleted = [False]

        def fake_exec_failed(cmd, **kwargs):
            joined = " ".join(cmd)
            if "apply -f -" in joined:
                applied[0] = True
                events.append("apply")
                return subprocess.CompletedProcess(cmd, 0, stdout="applied", stderr="")
            if "get job.batch nonprod-drop-gen-0002" in joined:
                if not applied[0] or post_deleted[0]:
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Error from server (NotFound)")
                events.append("poll-job-failed")
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=json.dumps({"status": {"conditions": [{"type": "Failed", "status": "True", "reason": "BackoffLimitExceeded"}]}}), stderr=""
                )
            if "logs job/nonprod-drop-gen-0002" in joined:
                events.append("collect-logs")
                return subprocess.CompletedProcess(cmd, 0, stdout="psql: mock failure detail", stderr="")
            if "delete Job nonprod-drop-gen-0002" in joined and applied[0]:
                post_deleted[0] = True
                events.append("delete-done")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if " get " in joined:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Error from server (NotFound)")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        kubectl_fail = rnc.KubectlRunner(context="harbor", exec_fn=fake_exec_failed)
        with self.assertRaises(rnc.ResetExecutionError) as ctx:
            rnc.execute_zentrale_db_recreate(
                kubectl_fail,
                manifest,
                next_generation="gen-0002",
                rds_host=SAMPLE_RDS_HOST,
                master_secret_arn=SAMPLE_MASTER_ARN,
                mode="drop",
                poll_interval_s=0.0,
                sleep_fn=lambda _: None,
            )
        self.assertIn("psql: mock failure detail", str(ctx.exception))
        # Logs MUST be collected BEFORE deleting the failed Job!
        self.assertLess(events.index("collect-logs"), events.index("delete-done"))

        # Now prove leftover Secret after successful Job raises ResetExecutionError (never claims cleanedUp=True).
        job_applied = [False]
        job_post_deleted = [False]

        def fake_exec_leftover(cmd, **kwargs):
            joined = " ".join(cmd)
            if "apply -f -" in joined:
                job_applied[0] = True
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if "delete Job nonprod-drop-gen-0002" in joined and job_applied[0]:
                job_post_deleted[0] = True
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if "get job.batch nonprod-drop-gen-0002" in joined:
                if not job_applied[0] or job_post_deleted[0]:
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Error from server (NotFound)")
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=json.dumps({"status": {"conditions": [{"type": "Complete", "status": "True"}]}}), stderr=""
                )
            if "get secret nonprod-drop-gen-0002-master" in joined and job_applied[0]:
                # Simulate leftover Secret in zentrale!
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"metadata": {"name": "nonprod-drop-gen-0002-master"}}), stderr="")
            if " get " in joined:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Error from server (NotFound)")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        kubectl_leftover = rnc.KubectlRunner(context="harbor", exec_fn=fake_exec_leftover)
        with self.assertRaises(rnc.ResetExecutionError) as ctx:
            rnc.execute_zentrale_db_recreate(
                kubectl_leftover,
                manifest,
                next_generation="gen-0002",
                rds_host=SAMPLE_RDS_HOST,
                master_secret_arn=SAMPLE_MASTER_ARN,
                mode="drop",
                poll_interval_s=0.0,
                sleep_fn=lambda _: None,
            )
        self.assertIn("leftover Secret/zentrale/nonprod-drop-gen-0002-master", str(ctx.exception))

    def test_reconcile_ordering_never_patches_kernel_and_verifies_real_readiness(self):
        """P1-A + P1-B + P1-1 + P1-2 + P2-2 + P2-4: reconcile resumes ONLY host, gates bootstrap on Application/kernel
        gen-0002 + 0 running kernel pods (WITHOUT deadlocking on PreSync-gated core/*-input), verifies core/*-input AFTER
        bootstrap, never patches kernel/adapter/scheduler syncPolicy, never scales replicas=1, and checks real sha256
        migration-revision + fabrik.example.org/cell-generation."""
        manifest = rnc.verify_manifest_triple_gate(make_nonprod_doc(generation="gen-0002", with_enterprise=True))
        rev_g1 = "sha256:" + "1" * 64
        rev_g2 = "sha256:" + "2" * 64
        trace: list[str] = []
        state = {
            "host_resumed": False,
            "kernel_poll": 0,
            "bootstrapped": False,
            "installation_resumed": False,
            "dep_poll": 0,
            "mig_poll": 0,
        }

        def fake_exec(cmd, **kwargs):
            joined = " ".join(cmd)
            if "patch application.argoproj.io " in joined:
                app = cmd[cmd.index("application.argoproj.io") + 1]
                trace.append(f"patch:{app}")
                if app == "host":
                    state["host_resumed"] = True
                elif app == "installation":
                    state["installation_resumed"] = True
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if " scale " in joined:
                trace.append(f"scale:{joined}")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if "apply -f -" in joined:
                trace.append("bootstrap-apply")
                state["bootstrapped"] = True
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if "get application.argoproj.io kernel" in joined:
                state["kernel_poll"] += 1
                gen = "gen-0002" if (state["host_resumed"] and state["kernel_poll"] >= 2) else "gen-0001"
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=json.dumps({"spec": {"sources": [{"helm": {"valuesObject": {"installation": {"generation": gen}}}}]}}),
                    stderr="",
                )
            if "-n core get pods -l app.kubernetes.io/name=nexus-kernel,app.kubernetes.io/component=node" in joined:
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"items": []}), stderr="")
            if "-n core get configmap -l app.kubernetes.io/name=nexus-kernel" in joined:
                # P1-A proof: core/*-input stays gen-0001 until AFTER bootstrap runs (PreSync migrate needs kern first!).
                gen = "gen-0002" if state["bootstrapped"] else "gen-0001"
                trace.append(f"input-read:{gen}")
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=json.dumps(
                        {
                            "items": [
                                {
                                    "metadata": {"name": "kernel-input"},
                                    "data": {"input.json": json.dumps({"installation_typ": "bau", "origin": f"harbor.example/harbor/journal/{gen}"})},
                                }
                            ]
                        }
                    ),
                    stderr="",
                )
            if "get job.batch nonprod-bootstrap-gen-0002" in joined:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=json.dumps({"status": {"conditions": [{"type": "Complete", "status": "True"}]}}), stderr=""
                )
            if "get deployments.apps -l " in joined:
                state["dep_poll"] += 1
                replicas = 0 if state["dep_poll"] == 1 else 2
                ready = 0 if state["dep_poll"] == 1 else 2
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=json.dumps(
                        {
                            "items": [
                                {
                                    "metadata": {"name": "workload", "generation": 3},
                                    "spec": {"replicas": replicas},
                                    "status": {
                                        "observedGeneration": 3,
                                        "updatedReplicas": ready,
                                        "availableReplicas": ready,
                                        "readyReplicas": ready,
                                    },
                                }
                            ]
                        }
                    ),
                    stderr="",
                )
            if "get configmap enterprise-rds-ca" in joined:
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=json.dumps(
                        {
                            "metadata": {
                                "annotations": {
                                    "fabrik.example.org/migration-revision": rev_g2,
                                    "fabrik.example.org/cell-generation": "gen-0002",
                                }
                            }
                        }
                    ),
                    stderr="",
                )
            if "get job.batch store-schema-migrate" in joined:
                state["mig_poll"] += 1
                # Poll 1-2 return stale gen-0001 completed Job -> must wait for gen-0002 + sha256 rev_g2!
                ann = (
                    {"fabrik.example.org/migration-revision": rev_g1, "fabrik.example.org/cell-generation": "gen-0001"}
                    if state["mig_poll"] <= 2
                    else {"fabrik.example.org/migration-revision": rev_g2, "fabrik.example.org/cell-generation": "gen-0002"}
                )
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=json.dumps({"metadata": {"annotations": ann}, "status": {"conditions": [{"type": "Complete", "status": "True"}]}}),
                    stderr="",
                )
            if "get job.batch store-catalog-sync" in joined:
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=json.dumps(
                        {
                            "metadata": {
                                "annotations": {
                                    "fabrik.example.org/migration-revision": rev_g2,
                                    "fabrik.example.org/cell-generation": "gen-0002",
                                }
                            },
                            "status": {"conditions": [{"type": "Complete", "status": "True"}]},
                        }
                    ),
                    stderr="",
                )
            if " get " in joined:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Error from server (NotFound)")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        kubectl = rnc.KubectlRunner(context="harbor", exec_fn=fake_exec)
        res = rnc.execute_reconcile_step(
            kubectl,
            manifest,
            next_generation="gen-0002",
            rds_host=SAMPLE_RDS_HOST,
            master_secret_arn=SAMPLE_MASTER_ARN,
            poll_interval_s=0.0,
            sleep_fn=lambda _: None,
        )
        # Exact race-free & deadlock-free sequence: patch host -> bootstrap DB -> read post-bootstrap input -> patch installation!
        self.assertEqual(trace, ["patch:host", "bootstrap-apply", "input-read:gen-0002", "patch:installation"])
        self.assertEqual(res["kernelAppAttestedBeforeBootstrap"], {"kernelAppGeneration": "gen-0002", "activeKernelPodsBeforeBootstrap": 0})
        self.assertEqual(res["kernelInputAttestedAfterBootstrap"], "gen-0002")
        self.assertGreaterEqual(state["dep_poll"], 2)
        self.assertGreaterEqual(state["mig_poll"], 3)
        self.assertEqual(res["enterpriseAdapter"]["migrationRevision"], rev_g2)
        self.assertEqual(res["enterpriseAdapter"]["cellGeneration"], "gen-0002")

        # P1-A safety proof: active running kernel node pod before bootstrap refuses fail-closed!
        def fake_exec_active_pod(cmd, **kwargs):
            joined = " ".join(cmd)
            if "get application.argoproj.io kernel" in joined:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=json.dumps({"spec": {"sources": [{"helm": {"valuesObject": {"installation": {"generation": "gen-0002"}}}}]}}), stderr=""
                )
            if "get pods -l app.kubernetes.io/name=nexus-kernel,app.kubernetes.io/component=node" in joined:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=json.dumps({"items": [{"metadata": {"name": "nexus-kernel-node-0"}, "status": {"phase": "Running"}}]}), stderr=""
                )
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with self.assertRaises(rnc.ResetExecutionError) as ctx:
            rnc._wait_for_kernel_app_next_generation(
                rnc.KubectlRunner(context="harbor", exec_fn=fake_exec_active_pod),
                next_generation="gen-0002",
                poll_interval_s=0.0,
                sleep_fn=lambda _: None,
            )
        self.assertIn("nexus-kernel node pods are still active", str(ctx.exception))

    def test_quiesce_pauses_parents_before_children_tracks_appsets_and_skips_missing(self):
        """P2-3 + P2-7: prepare pauses parents before children, skips NotFound apps, tracks ApplicationSet-owned apps, scales streams."""
        doc = make_nonprod_doc()
        doc["spec"]["identity"]["streams"] = ["alpha"]
        manifest = rnc.verify_manifest_triple_gate(doc)
        patched_order: list[str] = []
        scaled_targets: list[str] = []

        def fake_exec(cmd, **kwargs):
            joined = " ".join(cmd)
            if "get application.argoproj.io " in joined:
                app = cmd[cmd.index("application.argoproj.io") + 1]
                # Simulate stream-alpha missing (NotFound) and adapter-store owned by ApplicationSet.
                if app == "stream-alpha":
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Error from server (NotFound)")
                owners = [{"kind": "ApplicationSet", "name": "adapters"}] if app == "adapter-store" else []
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"metadata": {"name": app, "ownerReferences": owners}}), stderr="")
            if "patch application.argoproj.io " in joined:
                patched_order.append(cmd[cmd.index("application.argoproj.io") + 1])
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if "get deployments.apps" in joined:
                ns = cmd[cmd.index("-n") + 1]
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=json.dumps({"items": [{"metadata": {"name": f"{ns}-dep"}, "spec": {"selector": {"matchLabels": {"app": ns}}}}]}), stderr=""
                )
            if "scale deployment.apps" in joined:
                ns = cmd[cmd.index("-n") + 1]
                dname = cmd[cmd.index("deployment.apps") + 1]
                scaled_targets.append(f"{ns}/{dname}")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        kubectl = rnc.KubectlRunner(context="harbor", exec_fn=fake_exec)
        res = rnc.execute_quiesce_step(kubectl, manifest)
        self.assertEqual(patched_order[:2], ["host", "installation"])
        self.assertNotIn("stream-alpha", res["pausedApplications"])  # NotFound is never falsely reported!
        self.assertEqual(res["applicationSetManagedApps"], ["adapter-store"])
        self.assertIn("stream-alpha/stream-alpha-dep", scaled_targets)
        self.assertIn("core/core-dep", res["scaledToZero"])

        # Localhost kernel API URL refused fail-closed (hostname SAN verification requires cluster FQDN).
        ca_file = rnc.DEFAULT_RDS_CA_DIR / "eu-central-1-bundle.pem"
        with self.assertRaises(rnc.ResetGuardError):
            rnc.quiesce_kernel_scopes_via_api(kernel_api_url="https://127.0.0.1:8443", factory="harbor", ca_file=ca_file)

    def test_live_aws_reset_edge_cases_appset_pause_component_labels_completed_pods_and_proxy(self):
        """Regression tests for first live AWS execution findings:
        1. ApplicationSets owning child Applications are paused before their children so selfHeal cannot undo scale-down.
        2. Deployments labelled with app.kubernetes.io/component= (not app.kubernetes.io/name=) are scaled in prepare and awaited in reconcile.
        3. Pod termination waits exclude historical Succeeded/Failed (Completed) pods via --field-selector.
        4. _resolve_rds_metadata strips loopback keycloak_proxy.py HTTPS_PROXY while keeping non-loopback proxies intact.
        """
        doc = make_nonprod_doc(generation="gen-0002", with_enterprise=True)
        doc["spec"]["identity"]["streams"] = ["alpha", "beta"]
        manifest = rnc.verify_manifest_triple_gate(doc)

        patch_events: list[str] = []
        wait_cmds: list[list[str]] = []
        scaled_targets: list[str] = []

        def fake_quiesce_exec(cmd, **kwargs):
            joined = " ".join(cmd)
            if "get application.argoproj.io " in joined:
                app = cmd[cmd.index("application.argoproj.io") + 1]
                owners = []
                if app == "adapter-store":
                    owners = [{"kind": "ApplicationSet", "name": "workspace-adapters"}]
                elif app in ("stream-alpha", "stream-beta"):
                    owners = [{"kind": "ApplicationSet", "name": "workspace-streams"}]
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=json.dumps({"metadata": {"name": app, "ownerReferences": owners}}), stderr=""
                )
            if "patch applicationset.argoproj.io " in joined:
                as_name = cmd[cmd.index("applicationset.argoproj.io") + 1]
                patch_events.append(f"appset:{as_name}")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if "patch application.argoproj.io " in joined:
                app = cmd[cmd.index("application.argoproj.io") + 1]
                patch_events.append(f"app:{app}")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if "get deployments.apps" in joined:
                ns = cmd[cmd.index("-n") + 1]
                # Simulate live workspace-controller using app.kubernetes.io/component= rather than app.kubernetes.io/name=.
                if ns == manifest.controller_namespace:
                    if "app.kubernetes.io/name=workspace-controller" in joined:
                        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"items": []}), stderr="")
                    if "app.kubernetes.io/component=workspace-controller" in joined:
                        return subprocess.CompletedProcess(
                            cmd,
                            0,
                            stdout=json.dumps(
                                {
                                    "items": [
                                        {
                                            "metadata": {"name": "workspace-controller"},
                                            "spec": {"selector": {"matchLabels": {"app.kubernetes.io/component": "workspace-controller"}}},
                                        }
                                    ]
                                }
                            ),
                            stderr="",
                        )
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=json.dumps(
                        {"items": [{"metadata": {"name": f"{ns}-dep"}, "spec": {"selector": {"matchLabels": {"app": ns}}}}]}
                    ),
                    stderr="",
                )
            if "scale deployment.apps" in joined:
                ns = cmd[cmd.index("-n") + 1]
                dname = cmd[cmd.index("deployment.apps") + 1]
                scaled_targets.append(f"{ns}/{dname}")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if " wait --for=delete pod " in joined:
                wait_cmds.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        res = rnc.execute_quiesce_step(rnc.KubectlRunner(context="harbor", exec_fn=fake_quiesce_exec), manifest)
        # ApplicationSet paused once and strictly BEFORE any child Application owned by it.
        self.assertEqual(res["pausedApplicationSets"], ["workspace-adapters", "workspace-streams"])
        self.assertLess(patch_events.index("appset:workspace-adapters"), patch_events.index("app:adapter-store"))
        self.assertLess(patch_events.index("appset:workspace-streams"), patch_events.index("app:stream-alpha"))
        self.assertEqual(patch_events.count("appset:workspace-streams"), 1)
        # Controller discovered via app.kubernetes.io/component= fallback and scaled to 0.
        self.assertIn(f"{manifest.controller_namespace}/workspace-controller", scaled_targets)
        # Every pod termination wait skips historical Completed/Failed pods.
        self.assertTrue(wait_cmds)
        for wc in wait_cmds:
            self.assertIn("--field-selector=status.phase!=Succeeded,status.phase!=Failed", wc)

        # _wait_for_deployment_ready supports fallback tuple of selectors (e.g. app.kubernetes.io/component=).
        seen_selectors: list[str] = []

        def fake_dep_exec(cmd, **kwargs):
            sel = cmd[cmd.index("-l") + 1]
            seen_selectors.append(sel)
            if sel == "app.kubernetes.io/name=binding-adapter":
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"items": []}), stderr="")
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=json.dumps(
                    {
                        "items": [
                            {
                                "metadata": {"name": "binding-adapter", "generation": 2},
                                "spec": {"replicas": 2},
                                "status": {
                                    "observedGeneration": 2,
                                    "updatedReplicas": 2,
                                    "availableReplicas": 2,
                                    "readyReplicas": 2,
                                },
                            }
                        ]
                    }
                ),
                stderr="",
            )

        ready = rnc._wait_for_deployment_ready(
            rnc.KubectlRunner(context="harbor", exec_fn=fake_dep_exec),
            "adapter-store",
            ("app.kubernetes.io/name=binding-adapter", "app.kubernetes.io/component=binding-adapter"),
            poll_interval_s=0.0,
            sleep_fn=lambda _: None,
        )
        self.assertEqual(ready, ["adapter-store/binding-adapter"])
        self.assertEqual(
            seen_selectors,
            ["app.kubernetes.io/name=binding-adapter", "app.kubernetes.io/component=binding-adapter"],
        )

        # _resolve_rds_metadata strips loopback keycloak_proxy.py proxy vars but preserves external proxies.
        captured_envs: list[dict[str, str]] = []

        def fake_aws_exec(cmd, **kwargs):
            captured_envs.append(dict(kwargs.get("env") or {}))
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=json.dumps(
                    {
                        "DBInstances": [
                            {
                                "Endpoint": {"Address": SAMPLE_RDS_HOST},
                                "MasterUserSecret": {"SecretArn": SAMPLE_MASTER_ARN},
                            }
                        ]
                    }
                ),
                stderr="",
            )

        with mock.patch.dict(
            os.environ,
            {
                "HTTPS_PROXY": "http://127.0.0.1:49161",
                "http_proxy": "http://localhost:49161",
                "ALL_PROXY": "http://proxy.corp.example:8080",
            },
            clear=False,
        ):
            host, arn = rnc._resolve_rds_metadata(manifest, rds_host=None, master_secret_arn=None, exec_fn=fake_aws_exec)
        self.assertEqual((host, arn), (SAMPLE_RDS_HOST, SAMPLE_MASTER_ARN))
        self.assertNotIn("HTTPS_PROXY", captured_envs[0])
        self.assertNotIn("http_proxy", captured_envs[0])
        self.assertEqual(captured_envs[0].get("ALL_PROXY"), "http://proxy.corp.example:8080")

    def test_cli_dry_run_default_prod_refusal_and_clean_error_exit(self):
        """End-to-end CLI tests: dry-run default, prod refused (exit 2), execute requires confirm/context/pin/two-phase, clean errors."""
        gen_schema = {"type": "string", "pattern": "^$|^gen-[0-9]{4}$", "not": {"const": "gen-0000"}}
        with tempfile.TemporaryDirectory(prefix="nw-cli-") as tmp:
            td = pathlib.Path(tmp)
            bau_file = td / "bau.yaml"
            bau_file.write_text(yaml.safe_dump(make_nonprod_doc(typ="bau", datenklasse="synthetisch")), encoding="utf-8")
            prod_file = td / "prod.yaml"
            prod_doc = make_nonprod_doc(typ="prod", datenklasse="synthetisch", nonprod=None)
            prod_doc["spec"]["datenbank"]["multiAz"] = True
            prod_file.write_text(yaml.safe_dump(prod_doc), encoding="utf-8")
            att_file = td / "att.json"
            att_file.write_text(json.dumps(make_attestation_payload()), encoding="utf-8")
            pin_on = make_pin_bundle(td, "pin-on", pin_flag=True, schema_gen=gen_schema)

            # Prod manifest ALWAYS refused fail-closed (exit 2).
            proc_prod = subprocess.run(
                [sys.executable, str(HERE / "reset_nonprod_cell.py"), "--manifest", str(prod_file), "--next-generation", "gen-0001"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc_prod.returncode, 2)
            self.assertIn("spec.typ is 'prod'", proc_prod.stderr)

            # Dry-run default succeeds with JSON plan.
            proc_dry = subprocess.run(
                [
                    sys.executable, str(HERE / "reset_nonprod_cell.py"),
                    "--manifest", str(bau_file),
                    "--next-generation", "gen-0001",
                    "--attestation-json", str(att_file),
                    "--pin-file", str(pin_on),
                    "--json",
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc_dry.returncode, 0, proc_dry.stderr)
            plan = json.loads(proc_dry.stdout)
            self.assertEqual(plan["mode"], "dry-run")
            self.assertTrue(plan["pinGateReady"])

            # P2-1: --pin-file override is strictly forbidden with --execute (exit 2)!
            proc_exec_custom_pin = subprocess.run(
                [
                    sys.executable, str(HERE / "reset_nonprod_cell.py"),
                    "--manifest", str(bau_file),
                    "--next-generation", "gen-0001",
                    "--execute",
                    "--phase", "prepare",
                    "--confirm-installation", "harbor",
                    "--kube-context", "harbor",
                    "--pin-file", str(pin_on),
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc_exec_custom_pin.returncode, 2)
            self.assertIn("--pin-file override is forbidden with --execute", proc_exec_custom_pin.stderr)

            # Live default PIN.json is consistent and generation-enabled (0.2.17-f029db9).
            default_enabled, default_meta = rnc.check_kernel_generation_pin()
            self.assertTrue(default_enabled)
            self.assertTrue(default_meta["schemaDefinesGeneration"])

            # --execute on an unpinned default PIN.json (without kernelGeneration: true) is refused fail-closed (exit 2).
            pin_off = make_pin_bundle(td, "cli-pin-off", pin_flag="OMIT", schema_gen="OMIT")
            with mock.patch.object(rnc, "DEFAULT_PIN_PATH", pin_off):
                unpinned_err = io.StringIO()
                with mock.patch.object(sys, "stderr", unpinned_err):
                    rc_unpinned = rnc.main(
                        [
                            "--manifest", str(bau_file),
                            "--next-generation", "gen-0001",
                            "--execute",
                            "--phase", "prepare",
                            "--confirm-installation", "harbor",
                            "--kube-context", "harbor",
                        ]
                    )
                self.assertEqual(rc_unpinned, 2)
                self.assertIn("kernelGeneration: true", unpinned_err.getvalue())

            # --execute without --confirm-installation is refused fail-closed even when pinned (exit 2).
            proc_exec_no_confirm = subprocess.run(
                [
                    sys.executable, str(HERE / "reset_nonprod_cell.py"),
                    "--manifest", str(bau_file),
                    "--next-generation", "gen-0001",
                    "--execute",
                    "--phase", "prepare",
                    "--kube-context", "harbor",
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc_exec_no_confirm.returncode, 2)
            self.assertIn("--confirm-installation", proc_exec_no_confirm.stderr)

            # P3-8: _format_human_execution differs from JSON output and formats cleanly.
            human_prep = rnc._format_human_execution(
                {
                    "phase": "prepare",
                    "installation": "harbor",
                    "typ": "bau",
                    "datenklasse": "synthetisch",
                    "currentGeneration": "gen-0001",
                    "nextGeneration": "gen-0002",
                    "step2_quiesce": {"pausedApplications": ["host"], "scaledToZero": ["core/k"]},
                    "step3_keycloak": {"deletedUsers": [], "deletedGroups": []},
                    "step4a_drop_databases": {"targetDatabases": ["kern"], "cleanedUp": True},
                    "nextActions": ["step-next"],
                }
            )
            self.assertIn("Non-Prod Full-Cell Reset EXECUTED (phase=prepare)", human_prep)

            # P3-4: TimeoutError / OSError caught cleanly in main() (exit 1, no Python traceback).
            with mock.patch.object(rnc, "check_kernel_generation_pin", side_effect=TimeoutError("timed out")):
                buf = io.StringIO()
                with mock.patch.object(sys, "stderr", buf):
                    rc = rnc.main(["--manifest", str(bau_file), "--next-generation", "gen-0001"])
                self.assertEqual(rc, 1)
                self.assertIn("error (execution failed)", buf.getvalue())
                self.assertNotIn("Traceback", buf.getvalue())

            # P1-6: _read_keycloak_bootstrap_creds ignores ambient KEYCLOAK_ADMIN_USER/PASSWORD env vars.
            with mock.patch.dict(os.environ, {"KEYCLOAK_ADMIN_USER": "evil", "KEYCLOAK_ADMIN_PASSWORD": "evil"}):
                bad_kubectl = rnc.KubectlRunner(
                    context="harbor",
                    exec_fn=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="NotFound"),
                )
                with self.assertRaises(rnc.ResetExecutionError):
                    rnc._read_keycloak_bootstrap_creds(bad_kubectl)


if __name__ == "__main__":
    unittest.main()
