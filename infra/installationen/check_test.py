"""Input lint of the keys the host roots, Zentrale, and infra/installation read (docs/SPEC.md 4.12): each refusal names its key."""

import copy
import hashlib
import json
import pathlib
import re
import tempfile
import unittest
from unittest import mock

import check

HERE = pathlib.Path(__file__).resolve().parent
SCHEMA = json.loads(check.SCHEMA.read_text(encoding="utf-8"))
ADMIN = "arn:aws:iam::999988887777:user/fabrik-admin"


def findings(change, konto=None):
    doc = check.parse_yaml((HERE / "nordwind.yaml").read_text(encoding="utf-8"))
    change(doc["spec"])
    return check.validate_schema(copy.deepcopy(doc)) + check.manifest_findings_of(doc, "nordwind.yaml", konto)


def one(testcase, change, text):
    found = findings(change)
    testcase.assertEqual(len(found), 1, found)
    testcase.assertIn(text, found[0])


class HostKeys(unittest.TestCase):
    def test_the_example_passes(self):
        self.assertEqual(findings(lambda spec: None), [])

    def test_one_system_node_is_refused(self):
        # The base runs on the system nodes and does not fit on one (docs/SPEC.md 4.1).
        one(self, lambda spec: spec.update(systemKnoten=1), "$.spec.systemKnoten: minimum: got 1, want 2")

    def test_a_minor_outside_the_supported_hosts(self):
        one(self, lambda spec: spec["kubernetes"].update(minor="1.37", nodeRelease="1.37.0-20261012"), "$.spec.kubernetes.minor")

    def test_every_version_is_pinned(self):
        one(self, lambda spec: spec["kubernetes"].pop("nodeRelease"), "missing property 'nodeRelease'")
        one(self, lambda spec: spec["kubernetes"]["addons"].pop("ebsCsi"), "missing property 'ebsCsi'")

    def test_a_pid_limit_above_the_layers_bound(self):
        one(self, lambda spec: spec["knoten"].update(podPidsLimit=5000), "$.spec.knoten.podPidsLimit")

    def test_a_factory_name_of_31_characters(self):
        self.assertEqual(findings(lambda spec: spec.update(factory="a" * 30)), [])
        one(self, lambda spec: spec.update(factory="a" * 31), "$.spec.factory")

    def test_a_trust_domain_that_is_no_dns_name(self):
        one(self, lambda spec: spec.update(trustDomain="nordwind"), "$.spec.trustDomain")

    def test_an_add_on_version_that_is_no_eks_build(self):
        one(self, lambda spec: spec["kubernetes"]["addons"].update(coredns="1.14.7"), "$.spec.kubernetes.addons.coredns")

    def test_a_node_release_of_another_minor(self):
        self.assertEqual(findings(lambda spec: spec["kubernetes"].update(nodeRelease="1.36.2-20261112")), [])
        one(self, lambda spec: spec["kubernetes"].update(nodeRelease="1.37.0-20261012"), "spec.kubernetes.nodeRelease")

    def test_the_control_plane_pool(self):
        one(self, lambda spec: spec["knoten"]["steuerung"].update(typ="m7i.xlarge"), "$.spec.knoten.steuerung.typ")
        one(self, lambda spec: spec["knoten"]["steuerung"].update(min=2, max=1), "spec.knoten.steuerung.max")

    def test_the_break_glass_role(self):
        role = "arn:aws:iam::999988887777:role/break-glass"
        self.assertEqual(findings(lambda spec: spec["zugang"].update(breakGlassRole=role)), [])
        one(self, lambda spec: spec["zugang"].update(breakGlassRole=role.replace(":role/", ":user/")), "$.spec.zugang.breakGlassRole")
        one(self, lambda spec: spec["zugang"].update(breakGlassRole=role, admins=[ADMIN, role]), "spec.zugang.breakGlassRole")
        one(self, lambda spec: spec["zugang"].update(breakGlassRole=role.replace("999988887777", "9" * 12)), "spec.zugang.breakGlassRole")

    def test_an_own_registry_without_a_path_in_a_shared_account(self):
        shared = {"spec": {"kontoObjekte": "vorhanden"}}
        self.assertEqual(findings(lambda spec: None, shared), [])
        self.assertEqual(findings(lambda spec: spec["registry"].update(pfad=""), {"spec": {"kontoObjekte": "eigen"}}), [])
        self.assertEqual(len(findings(lambda spec: spec["registry"].update(pfad=""))), 1)
        self.assertEqual(findings(lambda spec: spec["registry"].update(pfad="", art="vorhanden"), shared), [])
        found = findings(lambda spec: spec["registry"].update(pfad=""), shared)
        self.assertEqual(len(found), 1, found)
        self.assertIn("spec.registry.pfad", found[0])

    def test_the_sandboxed_node_class_input(self):
        import re
        for family in check.NESTED_VIRTUALIZATION_FAMILIES | check.X86_METAL_FAMILIES:
            self.assertRegex(family, r"^[a-z][a-z0-9]{1,15}$")
        self.assertEqual(findings(lambda spec: spec["knoten"].pop("sandboxed", None)), [])
        self.assertEqual(findings(lambda spec: spec["knoten"].update(sandboxed={})), [])
        self.assertEqual(findings(lambda spec: spec["knoten"].update(sandboxed={"nestedVirtualization": False, "instanceFamilies": ["m7i", "c7i"]})), [])
        self.assertEqual(findings(lambda spec: spec["knoten"].update(sandboxed={"nestedVirtualization": True, "instanceFamilies": ["m7i", "m8i", "c7i"]})), [])
        one(self, lambda spec: spec["knoten"].update(sandboxed={"nestedVirtualization": True, "instanceFamilies": ["m7g"]}), "does not support AWS EC2 nested virtualization")
        one(self, lambda spec: spec["knoten"].update(sandboxed={"nestedVirtualization": True, "instanceFamilies": ["m6i"]}), "does not support AWS EC2 nested virtualization")
        one(self, lambda spec: spec["knoten"].update(sandboxed={"nestedVirtualization": False, "instanceFamilies": ["m7g"]}), "does not support x86_64 bare-metal")
        one(self, lambda spec: spec["knoten"].update(sandboxed={"nestedVirtualization": False, "instanceFamilies": ["t3"]}), "does not support x86_64 bare-metal")
        one(self, lambda spec: spec["knoten"].update(sandboxed={"nestedVirtualization": True, "instanceFamilies": ["m7i-flex"]}), "$.spec.knoten.sandboxed.instanceFamilies[0]")
        one(self, lambda spec: spec["knoten"].update(sandboxed={"nestedVirtualization": True, "instanceFamilies": ["c7i-flex"]}), "$.spec.knoten.sandboxed.instanceFamilies[0]")
        one(self, lambda spec: spec["knoten"].update(sandboxed={"nestedVirtualization": False, "instanceFamilies": ["m7i-flex"]}), "$.spec.knoten.sandboxed.instanceFamilies[0]")
        one(self, lambda spec: spec["knoten"].update(sandboxed={"nestedVirtualization": False, "instanceFamilies": sorted(check.X86_METAL_FAMILIES)[:17]}), "$.spec.knoten.sandboxed.instanceFamilies")
        one(self, lambda spec: spec["knoten"].update(sandboxed={"nestedVirtualization": True, "instanceFamilies": ["m"]}), "$.spec.knoten.sandboxed.instanceFamilies[0]")
        one(self, lambda spec: spec["knoten"].update(sandboxed={"nestedVirtualization": True, "instanceFamilies": ["m" + "7" * 16]}), "$.spec.knoten.sandboxed.instanceFamilies[0]")
        one(self, lambda spec: spec["knoten"].update(sandboxed={"nestedVirtualization": "enabled"}), "$.spec.knoten.sandboxed.nestedVirtualization")
        one(self, lambda spec: spec["knoten"].update(sandboxed={"instanceFamilies": []}), "$.spec.knoten.sandboxed.instanceFamilies")
        one(self, lambda spec: spec["knoten"].update(sandboxed={"instanceFamilies": ["m7i", "m7i"]}), "$.spec.knoten.sandboxed.instanceFamilies")
        one(self, lambda spec: spec["knoten"].update(sandboxed={"instanceFamilies": ["M7I"]}), "$.spec.knoten.sandboxed.instanceFamilies[0]")
        one(self, lambda spec: spec["knoten"].update(sandboxed={"unknown": True}), "additional properties 'unknown' not allowed")

    def test_keys_of_the_factory_model_are_gone(self):
        one(self, lambda spec: spec.update(factoryKnoten=1), "additional properties 'factoryKnoten' not allowed")
        one(self, lambda spec: spec["registry"].update(bauRepositories=["werkbank"]), "additional properties 'bauRepositories' not allowed")

    def test_observability_alert_receiver_target_port(self):
        self.assertEqual(findings(lambda spec: spec.update(observability={"alertReceiver": "https://am.example.org/alerts"})), [])
        self.assertEqual(findings(lambda spec: spec.update(observability={"alertReceiver": "http://alertmanager.monitoring.svc", "alertReceiverTargetPort": 9093})), [])
        self.assertEqual(findings(lambda spec: spec.update(observability={"alertReceiver": "https://alertmanager.observability.svc.cluster.local:9093", "alertReceiverTargetPort": 9093})), [])
        one(self, lambda spec: spec.update(observability={"alertReceiver": "http://alertmanager.monitoring.svc"}), "spec.observability.alertReceiverTargetPort")
        one(self, lambda spec: spec.update(observability={"alertReceiver": "https://am.example.org/alerts", "alertReceiverTargetPort": 443}), "spec.observability.alertReceiverTargetPort")
        one(self, lambda spec: spec.update(observability={"alertReceiverTargetPort": 9093}), "spec.observability.alertReceiverTargetPort")
        one(self, lambda spec: spec.update(observability={"alertReceiver": "https://bad.svc", "alertReceiverTargetPort": 9093}), "spec.observability.alertReceiver")

    def test_spire_key_mode_accepts_disk_only(self):
        self.assertEqual(SCHEMA["properties"]["spec"]["properties"]["spireSchluessel"]["enum"], ["disk"])
        self.assertEqual(findings(lambda spec: spec.update(spireSchluessel="disk")), [])
        one(self, lambda spec: spec.update(spireSchluessel="other"), "$.spec.spireSchluessel")


class IdentityHost(unittest.TestCase):
    def test_the_example_uses_the_service_name(self):
        doc = check.parse_yaml((HERE / "nordwind.yaml").read_text(encoding="utf-8"))
        self.assertEqual(doc["spec"]["eintritt"]["identityHost"], check.IDENTITY_HOST)

    def test_another_identity_host_is_refused(self):
        found = findings(lambda spec: spec["eintritt"].update(identityHost="id.nordwind.example.org"))
        self.assertEqual(len(found), 1, found)
        self.assertIn("spec.eintritt.identityHost", found[0])
        self.assertIn("not built", found[0])


class Zentrale(unittest.TestCase):
    def test_a_block_the_schema_leaves_optional_is_required_with_a_zentrale_input(self):
        example = check.parse_yaml((HERE / "nordwind.yaml").read_text(encoding="utf-8"))
        self.assertEqual(check.manifest_findings_of(example, "nordwind.yaml", zentrale=True), [])
        for keys in [("datenbank",), ("eintritt",), ("identity",), ("git",), ("workspaces", "controller")]:
            doc = copy.deepcopy(example)
            del check.dig(doc["spec"], *keys[:-1])[keys[-1]]
            self.assertEqual(check.validate_schema(copy.deepcopy(doc)), [], keys)  # optional for the schema
            found = check.manifest_findings_of(doc, "nordwind.yaml", zentrale=True)
            self.assertTrue(found, keys)
            self.assertTrue(all(f.startswith(f"nordwind.yaml: spec.{'.'.join(keys)}") and "required with a Zentrale" in f
                                for f in found), found)
            bare = copy.deepcopy(doc)  # no Zentrale at all: neither its input nor spec.identity, spec.git or spec.workspaces.connect
            for key in ("identity", "git"):
                bare["spec"].pop(key, None)
            bare["spec"].get("workspaces", {}).pop("connect", None)
            self.assertEqual(check.manifest_findings_of(bare, "nordwind.yaml"), [], keys)

    def test_identity_or_git_without_a_database_is_refused(self):
        # infra/datenbank and infra/zentrale/wurzel read spec.datenbank; the plan failed on a probe that lacked it.
        doc = check.parse_yaml((HERE / "nordwind.yaml").read_text(encoding="utf-8"))
        del doc["spec"]["datenbank"]
        found = check.manifest_findings_of(doc, "nordwind.yaml")
        self.assertEqual(len(found), 1, found)
        self.assertTrue(found[0].startswith("nordwind.yaml: spec.datenbank is required with a Zentrale"), found)
        for drop in ("identity", "git"):  # either section alone is a Zentrale too
            one_left = copy.deepcopy(doc)
            del one_left["spec"][drop]
            self.assertIn(found[0], check.manifest_findings_of(one_left, "nordwind.yaml"), drop)

    def test_backups_cannot_be_turned_off(self):
        self.assertEqual(findings(lambda spec: spec["datenbank"].pop("sicherungTage")), [])  # default 7
        one(self, lambda spec: spec["datenbank"].update(sicherungTage=0), "$.spec.datenbank.sicherungTage")

    def test_a_restored_instance_carries_the_installations_name_and_a_minute(self):
        # The minute is the account placeholder: the guard reads any other run of twelve digits as an account number.
        self.assertEqual(findings(lambda spec: spec["datenbank"].update(endpunkt="nordwind-zentrale-999988887777")), [])
        one(self, lambda spec: spec["datenbank"].update(endpunkt="other-zentrale-999988887777"), "spec.datenbank.endpunkt")
        one(self, lambda spec: spec["datenbank"].update(endpunkt="nordwind-zentrale-r1"), "spec.datenbank.endpunkt")
        found = findings(lambda spec: spec["datenbank"].update(endpunkt="nordwind-zentrale-999988887777-"))
        self.assertIn("$.spec.datenbank.endpunkt", found[0])

    def test_no_name_another_installations_database_role_could_match(self):
        doc = check.parse_yaml((HERE / "nordwind.yaml").read_text(encoding="utf-8"))
        doc["metadata"]["name"] = "nordwind-zentrale-abc"  # its instance nordwind-zentrale-abc-zentrale matches nordwind's role
        found = check.manifest_findings_of(doc, "nordwind.yaml")
        self.assertEqual(len(found), 1, found)
        self.assertIn("metadata.name holds -zentrale-", found[0])

    def test_every_required_field_names_a_key_of_the_example(self):
        example = check.parse_yaml((HERE / "nordwind.yaml").read_text(encoding="utf-8"))
        for keys in check.ZENTRALE_PFLICHT + check.WORKSPACES_PFLICHT:
            self.assertIsNotNone(check.dig(example["spec"], *keys), keys)


class WorkspacesKeys(unittest.TestCase):
    def test_controller_namespace_cannot_start_with_stream_prefix(self):
        one(self, lambda spec: spec["workspaces"]["controller"].update(namespace="stream-ctrl"), "$.spec.workspaces.controller.namespace")

    def test_git_token_secret_name_is_reserved(self):
        one(self, lambda spec: spec["workspaces"]["controller"].update(webhookSecretName="git-token"), "git-token")

    def test_hosted_model_clearance_must_be_in_data_classes(self):
        one(self, lambda spec: spec["workspaces"].update(hostedModelClearance="restricted"), "hostedModelClearance")

    def test_runtimes_allowed_must_include_sandboxed_runtime(self):
        self.assertEqual(findings(lambda spec: spec["workspaces"].update(runtimesAllowed=["runc", "kata-clh-runtime-rs"])), [])
        found = findings(lambda spec: spec["workspaces"].update(runtimesAllowed=["runc"]))
        self.assertEqual(len(found), 1, found)
        self.assertIn("spec.workspaces.runtimesAllowed", found[0])
        self.assertIn("kata-clh-runtime-rs", found[0])

    def test_installation_chart_commit_must_match_layer_pin(self):
        one(
            self,
            lambda spec: spec["workspaces"]["installationChart"].update(commit="0" * 40),
            "spec.workspaces.installationChart.commit",
        )
        one(
            self,
            lambda spec: spec["workspaces"]["installationChart"].pop("commit"),
            "missing property 'commit'",
        )

    def test_layer_tags_carry_the_pinned_commit(self):
        # A chart pushed again at an unchanged Chart.yaml version gets a new tag from the new commit (immutable ECR tags).
        pin7 = check.layer_pin_commit()[:7]
        def other_commit(spec):
            spec["workspaces"]["installationChart"]["version"] = "0.1.6-abcdef0"
            spec["workspaces"]["controller"]["image"]["tag"] = "0.1.6-abcdef0"
        one(self, other_commit, f"must end with -{pin7}")
        self.assertIn("does not match pattern", findings(lambda spec: spec["workspaces"]["installationChart"].update(version="0.1.6"))[0])
        one(self, lambda spec: spec["workspaces"]["controller"]["image"].update(tag="0.1.6-0000000"),
            "spec.workspaces.controller.image.tag")
        # Helm refuses a pre-release of digits only with a leading zero ("version segment starts with 0", helm 4.0.4).
        self.assertIsNone(re.fullmatch(r"0[0-9]{6}", pin7))

    def test_app_domain_needs_the_entry_domain_and_stays_apart_from_it(self):
        self.assertEqual(findings(lambda spec: spec["eintritt"].update(appDomain="apps.nordwind.example")), [])
        for overlapping in ("streams.nordwind.internal", "a.streams.nordwind.internal", "nordwind.internal"):
            with self.subTest(appDomain=overlapping):
                one(self, lambda spec, d=overlapping: spec["eintritt"].update(appDomain=d), "spec.eintritt.appDomain")

        def without_domain(spec):
            spec["eintritt"].pop("domain")
            spec["eintritt"]["appDomain"] = "apps.nordwind.example"
        self.assertIn("spec.eintritt.appDomain requires spec.eintritt.domain", " ".join(findings(without_domain)))

    def test_eintritt_mcp_validation_guards(self):
        valid_mcp = {
            "entryPort": 8443,
            "jwksCacheDuration": "5m",
            "streams": [{"name": "alpha", "namespace": "mcp", "service": "app-mcp", "port": 8081}],
            "intakeBroker": {
                "namespace": "intake-broker",
                "service": "intake-broker",
                "port": 8082,
                "podSelector": {"app.kubernetes.io/name": "intake-broker"},
                "maxRequestBytes": 10485760,
            },
        }
        # Live pinned b7dbe6fd layer-contract renders both receiving-side MCP objects (allow-app-mcp-ingress + allow-entry-mcp-backend).
        self.assertTrue(check.layer_contract_supports_mcp_ingress())
        self.assertEqual(findings(lambda spec: spec["eintritt"].update(appDomain="apps.nordwind.example", mcp=copy.deepcopy(valid_mcp))), [])
        with mock.patch.object(check, "layer_contract_supports_mcp_ingress", return_value=False):
            one(
                self,
                lambda spec: spec["eintritt"].update(appDomain="apps.nordwind.example", mcp=copy.deepcopy(valid_mcp)),
                "allow-app-mcp-ingress and allow-entry-mcp-backend",
            )

        # Fail-closed layer-contract pin gate: verify pre-MCP, partial-marker, and tampered-SHA fixtures are all refused.
        with tempfile.TemporaryDirectory() as tmp:
            p_none = pathlib.Path(tmp) / "pre-mcp.yaml"
            p_none.write_text("name: allow-apps-login-ingress\n", encoding="utf-8")
            p_none_pin = pathlib.Path(tmp) / "pre-mcp-pin.json"
            p_none_pin.write_text(
                json.dumps({"commit": "93587201e81283877634161a446d8c87e0a3e7e7",
                            "files": {"templates/applications.yaml": hashlib.sha256(p_none.read_bytes()).hexdigest()}}),
                encoding="utf-8",
            )
            with mock.patch.object(check, "LAYER_CONTRACT_APPS", p_none), mock.patch.object(check, "LAYER_CONTRACT_PIN", p_none_pin):
                self.assertFalse(check.layer_contract_supports_mcp_ingress())
                one(
                    self,
                    lambda spec: spec["eintritt"].update(appDomain="apps.nordwind.example", mcp=copy.deepcopy(valid_mcp)),
                    "allow-app-mcp-ingress and allow-entry-mcp-backend",
                )
            p_partial = pathlib.Path(tmp) / "partial.yaml"
            p_partial.write_text("name: allow-app-mcp-ingress\n", encoding="utf-8")
            self.assertFalse(check.layer_contract_supports_mcp_ingress(p_partial))
            p_full = pathlib.Path(tmp) / "full.yaml"
            p_full.write_text("name: allow-app-mcp-ingress\nname: allow-entry-mcp-backend\n", encoding="utf-8")
            self.assertTrue(check.layer_contract_supports_mcp_ingress(p_full))
            tampered_pin = pathlib.Path(tmp) / "tampered-pin.json"
            tampered_pin.write_text(
                json.dumps({"commit": check.layer_contract_pin_commit(), "files": {"templates/applications.yaml": "0" * 64}}),
                encoding="utf-8",
            )
            with mock.patch.object(check, "LAYER_CONTRACT_APPS", p_full), mock.patch.object(check, "LAYER_CONTRACT_PIN", tampered_pin):
                self.assertFalse(check.layer_contract_supports_mcp_ingress())
                one(
                    self,
                    lambda spec: spec["eintritt"].update(appDomain="apps.nordwind.example", mcp=copy.deepcopy(valid_mcp)),
                    "allow-app-mcp-ingress and allow-entry-mcp-backend",
                )

        with mock.patch.object(check, "layer_contract_supports_mcp_ingress", return_value=True):
            self.assertEqual(findings(lambda spec: spec["eintritt"].update(appDomain="apps.nordwind.example", mcp=copy.deepcopy(valid_mcp))), [])

            # Missing appDomain fails closed.
            one(self, lambda spec: spec["eintritt"].update(mcp=copy.deepcopy(valid_mcp)), "spec.eintritt.mcp requires spec.eintritt.appDomain")

            # Missing stream.namespace fails closed (no undocumented default).
            no_ns = copy.deepcopy(valid_mcp)
            no_ns["streams"] = [{"name": "alpha"}]
            self.assertTrue(findings(lambda spec: spec["eintritt"].update(appDomain="apps.nordwind.example", mcp=no_ns)))

            # Short (< 5m), non-canonical repeating, and leading-zero (octal divergence) jwksCacheDuration fail closed.
            short_cache = copy.deepcopy(valid_mcp)
            short_cache["jwksCacheDuration"] = "60s"
            one(self, lambda spec: spec["eintritt"].update(appDomain="apps.nordwind.example", mcp=short_cache), "at least 5m")
            for bad_dur in ("4m1m", "5m5m", "1s5m", "08m", "0300s", "1h05m"):
                with self.subTest(bad_jwks_dur=bad_dur):
                    bad_d = copy.deepcopy(valid_mcp)
                    bad_d["jwksCacheDuration"] = bad_dur
                    self.assertTrue(findings(lambda spec, d=bad_d: spec["eintritt"].update(appDomain="apps.nordwind.example", mcp=d)))

            # Undeclared stream name, <stream>-mcp collision against identity.streams, AND collision when identity.streams is empty fail closed.
            undeclared = copy.deepcopy(valid_mcp)
            undeclared["streams"] = [{"name": "beta", "namespace": "mcp"}]
            one(self, lambda spec: spec["eintritt"].update(appDomain="apps.nordwind.example", mcp=undeclared), "not declared in spec.identity.streams")

            def mcp_collision(spec):
                spec["identity"]["streams"] = ["alpha", "alpha-mcp"]
                spec["eintritt"].update(appDomain="apps.nordwind.example", mcp=copy.deepcopy(valid_mcp))
            one(self, mcp_collision, "collides with Stream")

            def mcp_self_collision_empty_id_streams(spec):
                spec["identity"]["streams"] = []
                both = copy.deepcopy(valid_mcp)
                both["streams"] = [{"name": "alpha", "namespace": "mcp"}, {"name": "alpha-mcp", "namespace": "mcp"}]
                spec["eintritt"].update(appDomain="apps.nordwind.example", mcp=both)
            one(self, mcp_self_collision_empty_id_streams, "collides with Stream")

            # Reserved or stream-* intakeBroker namespace and >253-char label prefix fail closed.
            bad_ns = copy.deepcopy(valid_mcp)
            bad_ns["intakeBroker"]["namespace"] = "core"
            one(self, lambda spec: spec["eintritt"].update(appDomain="apps.nordwind.example", mcp=bad_ns), "reserved host")

            bad_prefix = copy.deepcopy(valid_mcp)
            long_prefix = ".".join(["a" * 50, "b" * 50, "c" * 50, "d" * 50, "e" * 51])
            self.assertEqual(len(long_prefix), 255)
            bad_prefix["intakeBroker"]["podSelector"] = {f"{long_prefix}/x": "y"}
            one(self, lambda spec: spec["eintritt"].update(appDomain="apps.nordwind.example", mcp=bad_prefix), "prefix (<=253)")

            # Optional intakeBroker.spiffePath (C9 non-Stream SPIFFE TLS origination): valid path passes;
            # reserved prefixes/platform paths, dot segments, and > 256-char full SPIFFE URIs fail closed.
            with_spiffe = copy.deepcopy(valid_mcp)
            with_spiffe["intakeBroker"]["spiffePath"] = "ns/intake-broker/sa/intake-broker"
            self.assertEqual(findings(lambda spec: spec["eintritt"].update(appDomain="apps.nordwind.example", mcp=with_spiffe)), [])
            for bad_sp, want_msg in (
                ("stream/unternehmen", "must not target reserved stream/ SPIFFE path"),
                ("STREAM/unternehmen", "must not target reserved stream/ SPIFFE path"),
                ("adapter/bestand", "must not target reserved adapter/ SPIFFE path"),
                ("scheduler/ticker", "must not target reserved scheduler/ SPIFFE path"),
                ("entry/gateway", "must not target reserved platform SPIFFE path"),
                ("ENTRY/gateway", "must not target reserved platform SPIFFE path"),
                ("core/gateway", "must not target reserved platform SPIFFE path"),
                ("core/gateway-internal", "must not target reserved platform SPIFFE path"),
                ("core/kernel", "must not target reserved platform SPIFFE path"),
                ("core/workspace-controller", "must not target reserved platform SPIFFE path"),
                ("ns/../intake-broker", "must not contain empty or dot segments"),
                (".", "must not contain empty or dot segments"),
            ):
                with self.subTest(bad_spiffe_path=bad_sp):
                    bad_s = copy.deepcopy(valid_mcp)
                    bad_s["intakeBroker"]["spiffePath"] = bad_sp
                    one(self, lambda spec, m=bad_s: spec["eintritt"].update(appDomain="apps.nordwind.example", mcp=m), want_msg)

            # Full SPIFFE URI length > 256 chars (verifySubjectAltNames CRD maxLength) fails closed.
            long_td = "a" * 60 + "." + "b" * 20
            overlong_sp = copy.deepcopy(valid_mcp)
            overlong_sp["intakeBroker"]["spiffePath"] = "ns/" + "p" * 180
            one(
                self,
                lambda spec: (spec.update(trustDomain=long_td), spec["eintritt"].update(appDomain="apps.nordwind.example", mcp=overlong_sp)),
                "verifySubjectAltNames maxLength 256",
            )

            # Gateway API 64-listener budget on Gateway/entry: 30 streams ok with connect+intakeBroker (63 <= 64),
            # 31 refused (65 > 64); 31 streams ok without connect+intakeBroker (64 <= 64), 32 refused (66 > 64).
            def set_n_mcp_streams(spec, n, with_connect):
                names = [f"s{i}" for i in range(n)]
                spec["identity"]["streams"] = names
                if with_connect:
                    spec["workspaces"]["connect"] = {"clientId": "workspace-connect"}
                else:
                    spec["workspaces"].pop("connect", None)
                m = copy.deepcopy(valid_mcp)
                m["streams"] = [{"name": nm, "namespace": "mcp"} for nm in names]
                spec["eintritt"].update(appDomain="apps.nordwind.example", mcp=m)

            self.assertEqual(findings(lambda spec: set_n_mcp_streams(spec, 30, True)), [])
            one(self, lambda spec: set_n_mcp_streams(spec, 31, True), "exceeds Gateway API maxItems 64")
            self.assertEqual(findings(lambda spec: set_n_mcp_streams(spec, 31, False)), [])
            one(self, lambda spec: set_n_mcp_streams(spec, 32, False), "exceeds Gateway API maxItems 64")

    def test_workspaces_keys_are_required_when_spec_git_is_set(self):
        for keys in check.WORKSPACES_PFLICHT:
            def drop(spec, k=keys):
                del check.dig(spec, *k[:-1])[k[-1]]
            one(self, drop, f"spec.{'.'.join(keys)} is required with spec.git")

    def test_installation_ready_requires_chart_image_and_repo(self):
        def enable_without_chart(spec):
            spec["workspaces"]["installationReady"] = True
            spec["workspaces"].pop("installationChart")
        one(self, enable_without_chart, "spec.workspaces.installationChart")

        def enable_without_image(spec):
            spec["workspaces"]["installationReady"] = True
            spec["workspaces"]["controller"].pop("image")
        one(self, enable_without_image, "spec.workspaces.controller.image")

        def enable_without_git(spec):
            spec["workspaces"]["installationReady"] = True
            spec["workspaces"].pop("connect", None)
            spec.pop("git")
            spec.pop("identity")
        one(self, enable_without_git, "spec.git.declarationRepo")

    def test_webhook_secret_name_must_be_dns_label(self):
        one(self, lambda spec: spec["workspaces"]["controller"].update(webhookSecretName="git.webhook.hmac"), "$.spec.workspaces.controller.webhookSecretName")

    def test_ring_key_must_be_non_negative_integer(self):
        def bad_ring(spec):
            spec["workspaces"]["rings"] = {"canary": spec["workspaces"]["rings"]["0"]}
        one(self, bad_ring, "invalid propertyName 'canary'")

    def test_empty_rings_or_sizes_refused_by_jv(self):
        one(self, lambda spec: spec["workspaces"].update(rings={}), "minProperties")
        one(self, lambda spec: spec["workspaces"].update(sizes={}), "minProperties")

    def test_connect_keys_and_collisions(self):
        self.assertEqual(findings(lambda spec: spec["workspaces"].pop("connect", None)), [])
        self.assertEqual(
            findings(lambda spec: spec["workspaces"].update(connect={
                "clientId": "portal-oidc",
                "hostname": "portal.streams.nordwind.internal",
                "entryPort": 8443,
                "rightsFile": "enterprise/werk.yaml",
                "identityGroupUrlTemplate": "https://idp.example.org/groups/{factory}/{stream}/{role}",
                "credentialsSecretName": "portal-oauth2",
                "secretVersion": 2,
            })),
            [],
        )
        one(self, lambda spec: spec["workspaces"]["connect"].update(clientId="stream-alpha"), "$.spec.workspaces.connect.clientId")
        one(self, lambda spec: spec["workspaces"]["connect"].update(clientId="forgejo"), "reserved 'forgejo'")
        one(self, lambda spec: spec["workspaces"]["connect"].update(clientId="workspace-controller"), "distinct from spec.identity.controllerClientId")
        one(self, lambda spec: spec["workspaces"]["connect"].update(hostname="connect.other.internal"), "must equal <dnsLabel>.streams.nordwind.internal")
        one(self, lambda spec: spec["workspaces"]["connect"].update(hostname="alpha.streams.nordwind.internal"), "collides with spec.identity.streams")
        one(self, lambda spec: spec["identity"].update(streams=["connect"]), "default connect hostname label 'connect' collides")
        one(self, lambda spec: spec["workspaces"]["connect"].update(credentialsSecretName="git-token"), "reserved 'git-token'")
        one(self, lambda spec: spec["workspaces"]["connect"].update(credentialsSecretName="git-webhook-hmac"), "distinct from spec.workspaces.controller.webhookSecretName")
        one(self, lambda spec: spec["workspaces"]["connect"].update(secretVersion=0), "$.spec.workspaces.connect.secretVersion")

        def connect_matches_kernel_aud(spec):
            spec["core"] = sample_core()
            spec["workspaces"]["connect"]["clientId"] = "nexus-kernel"
        one(self, connect_matches_kernel_aud, "distinct from spec.core.kernelAudience")

        def kernel_aud_stream_prefix(spec):
            spec["core"] = sample_core()
            spec["core"]["kernelAudience"] = "stream-kernel"
        one(self, kernel_aud_stream_prefix, "$.spec.core.kernelAudience")

        def kernel_aud_matches_ctrl(spec):
            spec["core"] = sample_core()
            spec["core"]["kernelAudience"] = "workspace-controller"
        one(self, kernel_aud_matches_ctrl, "distinct from spec.identity.controllerClientId")


def sample_core():
    return {
        "kernelReady": False,
        "kernelAudience": "nexus-kernel",
        "kernelPath": "core/kernel",
        "controllerPath": "core/workspace-controller",
        "tokenProxyPath": "/oidc/token",
        "usageKinds": {
            "cpu": {"name": "workspace-cpu", "unit": "mcpu-s"},
            "memory": {"name": "workspace-memory", "unit": "mib-s"},
            "storage": {"name": "workspace-storage", "unit": "gib-h"},
            "ownNode": {"name": "workspace-own-node", "unit": "node-s"},
        },
        "kernelChart": {"commit": check.kernel_pin_commit(), "version": check.kernel_pin_version(), "digest": "sha256:" + "a" * 64},
        "kernelImage": {"tag": f"{check.kernel_pin_version()}-{check.kernel_pin_commit()[:7]}", "digest": check.kernel_pin_image_digest()},
        "keyList": {
            "digest": "sha256:145e329db0d47e16b6903afbb9cc4b872f26f4f80a79e35885f9bdc56a1ad1a4",
            "list": {
                "keys": [{
                    "id": "node-1",
                    "scheme": "ed25519",
                    "public": "22d10810db610559ff9bb65c36c44244832d024d996ed2fc1a11e34a68618add",
                    "kinds": ["gate", "checkpoint", "report"],
                    "from": "1970-01-01T00:00:00Z",
                }]
            },
        },
    }


class CoreKeys(unittest.TestCase):
    def test_valid_spec_core_passes(self):
        doc = check.parse_yaml((HERE / "nordwind.yaml").read_text(encoding="utf-8"))
        doc["spec"]["core"] = sample_core()
        self.assertEqual(check.validate_schema(doc), [])
        self.assertEqual(check.manifest_findings_of(doc, "nordwind.yaml", None, True), [])

    def test_kernel_chart_commit_must_match_pin(self):
        def wrong_commit(spec):
            spec["core"] = sample_core()
            spec["core"]["kernelChart"]["commit"] = "9b72702" + "0" * 33
        one(self, wrong_commit, "spec.core.kernelChart.commit")

        def missing_commit(spec):
            spec["core"] = sample_core()
            spec["core"]["kernelChart"].pop("commit")
        one(self, missing_commit, "missing property 'commit'")

        def short_commit(spec):
            spec["core"] = sample_core()
            spec["core"]["kernelChart"]["commit"] = "60f28c5"
        one(self, short_commit, "$.spec.core.kernelChart.commit")

        def wrong_version(spec):
            spec["core"] = sample_core()
            spec["core"]["kernelChart"]["version"] = "0.2.2"
        one(self, wrong_version, "spec.core.kernelChart.version")

        def wrong_image_tag(spec):
            spec["core"] = sample_core()
            spec["core"]["kernelImage"]["tag"] = "0.2.3-e91d8e0"
        one(self, wrong_image_tag, "spec.core.kernelImage.tag")

        def wrong_image_digest(spec):
            spec["core"] = sample_core()
            spec["core"]["kernelImage"]["digest"] = "sha256:bfd7a6f5920e0939100994f47041551b1e1b6c55a07a0c164628d8d01733b0a2"
        one(self, wrong_image_digest, "spec.core.kernelImage.digest")

    def test_kernel_modules_configmaps_validated(self):
        def empty_modules(spec):
            spec["core"] = sample_core()
            spec["core"]["modules"] = {"configMaps": []}
        self.assertEqual(findings(empty_modules), [])

        def valid_modules(spec):
            spec["core"] = sample_core()
            spec["core"]["modules"] = {"configMaps": ["enterprise-modules-00", "enterprise-modules.v1"]}
        self.assertEqual(findings(valid_modules), [])

        def dup_modules(spec):
            spec["core"] = sample_core()
            spec["core"]["modules"] = {"configMaps": ["enterprise-modules-00", "enterprise-modules-00"]}
        one(self, dup_modules, "$.spec.core.modules.configMaps")

        def bad_module_name(spec):
            spec["core"] = sample_core()
            spec["core"]["modules"] = {"configMaps": ["Bad_Module"]}
        one(self, bad_module_name, "$.spec.core.modules.configMaps[0]")

        def extra_modules_field(spec):
            spec["core"] = sample_core()
            spec["core"]["modules"] = {"configMaps": [], "extra": True}
        one(self, extra_modules_field, "additional properties 'extra' not allowed")

        def missing_configmaps_field(spec):
            spec["core"] = sample_core()
            spec["core"]["modules"] = {}
        one(self, missing_configmaps_field, "missing property 'configMaps'")

    def test_spiffe_paths_forbid_stream_prefix_and_collision(self):
        def set_stream(spec):
            spec["core"] = sample_core()
            spec["core"]["kernelPath"] = "stream/alpha"
        one(self, set_stream, "reserved stream/ SPIFFE path")

        def set_ctrl_stream(spec):
            spec["core"] = sample_core()
            spec["core"]["controllerPath"] = "stream/ctrl"
        one(self, set_ctrl_stream, "reserved stream/ SPIFFE path")

        def set_same(spec):
            spec["core"] = sample_core()
            spec["core"]["controllerPath"] = spec["core"]["kernelPath"]
        one(self, set_same, "must be distinct")

    def test_usage_kinds_require_canonical_units_distinct_and_non_reserved_names(self):
        def bad_unit(spec):
            spec["core"] = sample_core()
            spec["core"]["usageKinds"]["cpu"]["unit"] = "cpu-s"
        one(self, bad_unit, "mcpu-s")

        def reserved_wasm(spec):
            spec["core"] = sample_core()
            spec["core"]["usageKinds"]["cpu"]["name"] = "wasm-fuel"
        one(self, reserved_wasm, "wasm-fuel")

        def reserved_tokens(spec):
            spec["core"] = sample_core()
            spec["core"]["usageKinds"]["cpu"]["name"] = "tokens"
        one(self, reserved_tokens, "tokens")

        def duplicate_name(spec):
            spec["core"] = sample_core()
            spec["core"]["usageKinds"]["memory"]["name"] = spec["core"]["usageKinds"]["cpu"]["name"]
        one(self, duplicate_name, "must be distinct")

    def test_key_list_digest_and_wire_shape_enforced(self):
        import hashlib
        import json

        def redigest(core):
            canon = json.dumps(core["keyList"]["list"], sort_keys=True, separators=(",", ":")).encode("utf-8")
            core["keyList"]["digest"] = "sha256:" + hashlib.sha256(canon).hexdigest()

        def bad_digest(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["digest"] = "sha256:" + "0" * 64
        one(self, bad_digest, "does not match canonical JSON sha256")

        def bad_public_key(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"][0]["public"] = "not-64-lower-hex"
            redigest(spec["core"])
        one(self, bad_public_key, "$.spec.core.keyList.list.keys[0].public")

        def zero_public_key(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"][0]["public"] = "0" * 64
            redigest(spec["core"])
        one(self, zero_public_key, "$.spec.core.keyList.list.keys[0].public")

        def bad_kind(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"][0]["kinds"] = ["unknown"]
            redigest(spec["core"])
        one(self, bad_kind, "$.spec.core.keyList.list.keys[0].kinds[0]")

        def valid_rule_release_key(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"].append({
                "id": "rule-release-2026",
                "scheme": "ed25519",
                "public": "2" * 64,
                "kinds": ["rule-release"],
                "from": "2026-01-01T00:00:00Z",
            })
            redigest(spec["core"])
        self.assertEqual(findings(valid_rule_release_key), [])

        # Scoped rule-release key IDs (e.g. key:<scope>/<name>, Issue #131) carry ':' and '/'.
        def valid_scoped_rule_release_key(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"].append({
                "id": "key:release-author/team-a-1",
                "scheme": "ed25519",
                "public": "3" * 64,
                "kinds": ["rule-release"],
                "from": "2026-01-01T00:00:00Z",
            })
            redigest(spec["core"])
        self.assertEqual(findings(valid_scoped_rule_release_key), [])

        for bad_id in (":leading-colon", "/leading-slash", "trailing-slash/", "trailing-colon:", "has space", "key:a/../b", "key:a//b", "key:a/./b", "key::double"):
            def invalid_key_id(spec, kid=bad_id):
                spec["core"] = sample_core()
                spec["core"]["keyList"]["list"]["keys"][0]["id"] = kid
                redigest(spec["core"])
            with self.subTest(bad_id=bad_id):
                one(self, invalid_key_id, "$.spec.core.keyList.list.keys[0].id")

        def signer_cannot_hold_rule_release(spec):
            spec["core"] = sample_core()
            spec["core"].pop("keyList", None)
            spec["core"]["signer"] = {
                "kms": True,
                "key": "kms-2026",
                "kinds": ["gate", "checkpoint", "report", "rule-release"],
            }
        found = findings(signer_cannot_hold_rule_release)
        self.assertTrue(any("$.spec.core.signer.kinds[3]" in f for f in found), found)
        self.assertTrue(any("must not include 'rule-release'" in f for f in found), found)

        def dup_id(spec):
            spec["core"] = sample_core()
            k0 = copy.deepcopy(spec["core"]["keyList"]["list"]["keys"][0])
            spec["core"]["keyList"]["list"]["keys"].append(k0)
            redigest(spec["core"])
        one(self, dup_id, "is duplicated")

        def bad_until(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"][0]["until"] = "1970-01-01T00:00:00Z"
            redigest(spec["core"])
        one(self, bad_until, "must be after from")

        # nexus_v2@aa6c67a (N59a): chart refuses any key id starting with example- in keyList or signer.
        def example_key_id(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"][0]["id"] = "example-gate"
            redigest(spec["core"])
        one(self, example_key_id, "$.spec.core.keyList.list.keys[0].id")

        def example_signer_and_key_id(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"][0]["id"] = "example-gate"
            redigest(spec["core"])
            spec["core"]["signer"] = {"endpoint": "signer-unconfigured.core.invalid:8080", "key": "example-gate"}
        found = findings(example_signer_and_key_id)
        self.assertEqual(len(found), 2, found)
        self.assertTrue(any("$.spec.core.keyList.list.keys[0].id" in f for f in found), found)
        self.assertTrue(any("$.spec.core.signer.key" in f for f in found), found)

        # Invalid calendar date in `from` without `until` must be rejected (matches kernel-keys instant parser).
        def bad_from_without_until(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"][0]["from"] = "2026-02-30T00:00:00Z"
            redigest(spec["core"])
        one(self, bad_from_without_until, "spec.core.keyList.list.keys[0].from")

        def bad_until_calendar_date(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"][0]["until"] = "2026-02-29T00:00:00Z"
            redigest(spec["core"])
        one(self, bad_until_calendar_date, "spec.core.keyList.list.keys[0].until")

        # Sub-millisecond delta truncates to equal milliseconds in kernel-core::functions::instant.
        def sub_ms_until_not_after_from(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"][0]["from"] = "2026-01-01T00:00:00.0001Z"
            spec["core"]["keyList"]["list"]["keys"][0]["until"] = "2026-01-01T00:00:00.0002Z"
            redigest(spec["core"])
        one(self, sub_ms_until_not_after_from, "must be after from")

        # Issue #136: ban synthetic/test key IDs, synthetic: true, denylisted RFC 8032 / fixture
        # public keys, duplicate public keys, bad revokedAfter, mixed rule-release kinds, and non-disjoint ownerTeam.
        for bad_syn_id in (
            "key:regelautor/kanzlei-nordlicht-test-1",
            "key:regelautor/team-TEST-1",
            "key:regelautor/team-dev-1",
            "key:regelautor/team-demo-1",
            "key:regelautor/team-mock-1",
            "key:regelautor/team-fake-1",
            "key:regelautor/synthetic-key-1",
            "dev_key-1",
            "local-dev-1",
            "key:regelautor/team-test1",
            "key:regelautor/team-tests",
            "key:regelautor/team-fixtures",
            "key:regelautor/team-demo01",
            "examplekey",
            "example_1",
        ):
            def synthetic_key_id(spec, kid=bad_syn_id):
                spec["core"] = sample_core()
                spec["core"]["keyList"]["list"]["keys"][0]["id"] = kid
                redigest(spec["core"])
            with self.subTest(bad_syn_id=bad_syn_id):
                found = findings(synthetic_key_id)
                self.assertTrue(any("$.spec.core" in f and "'not' failed" in f for f in found), found)
                if not bad_syn_id.lower().startswith("example"):
                    self.assertTrue(any("synthetic/test key identifier" in f for f in found), found)

        def synthetic_signer_id(spec):
            spec["core"] = sample_core()
            spec["core"].pop("keyList", None)
            spec["core"]["signer"] = {"kms": True, "key": "kms-test-1"}
        found = findings(synthetic_signer_id)
        self.assertTrue(any("$.spec.core.signer.key" in f for f in found), found)
        self.assertTrue(any("synthetic/test key identifier" in f for f in found), found)

        def synthetic_flag_rejected(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"][0]["synthetic"] = True
            redigest(spec["core"])
        found = findings(synthetic_flag_rejected)
        self.assertTrue(any("additional properties 'synthetic'" in f for f in found), found)
        self.assertTrue(any("must not set synthetic=True" in f for f in found), found)

        for banned_pub in (
            "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",  # RFC 8032 TEST 1
            "3b6a27bcceb6a42d62a3a8d02a6f0d73653215771de243a63ac048a18b59da29",  # 0x00*32 trivial seed
            "2e87aa80b909a247f2603207bf543b622694ba75e91ecb6028e3fd78807ee85b",  # committed synthetic fixture
        ):
            def banned_public_key(spec, pub=banned_pub):
                spec["core"] = sample_core()
                spec["core"]["keyList"]["list"]["keys"][0]["public"] = pub
                redigest(spec["core"])
            with self.subTest(banned_pub=banned_pub):
                one(self, banned_public_key, "denylisted synthetic/RFC 8032 test key")

        def duplicate_public_key(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"].append({
                "id": "node-2",
                "scheme": "ed25519",
                "public": spec["core"]["keyList"]["list"]["keys"][0]["public"],
                "kinds": ["gate"],
                "from": "2026-01-01T00:00:00Z",
            })
            redigest(spec["core"])
        one(self, duplicate_public_key, "duplicates public key of 'node-1'")

        def valid_disjoint_rule_release_and_sequential_rotation(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"].extend([
                {
                    "id": "key:release-author/legal-1",
                    "scheme": "ed25519",
                    "public": "2" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-01-01T00:00:00Z",
                    "until": "2026-06-01T00:00:00Z",
                    "ownerTeam": "legal-board",
                },
                {
                    "id": "key:release-author/legal-2",
                    "scheme": "ed25519",
                    "public": "3" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-06-01T00:00:00Z",
                    "until": "9999-12-31T23:59:59Z",
                    "ownerTeam": "legal-board",
                },
                {
                    "id": "key:release-author/ops-1",
                    "scheme": "ed25519",
                    "public": "4" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-01-01T00:00:00Z",
                    "ownerTeam": "ops-council",
                },
            ])
            redigest(spec["core"])
        self.assertEqual(findings(valid_disjoint_rule_release_and_sequential_rotation), [])

        # Issue #136 / NC-0b: revokedAfter KRL and dedicated witness kind are admitted on pinned 0.2.16 + b7dbe6fd,
        # while invalid revokedAfter (< from, null, bad calendar) and mixed witness kinds fail closed.
        def valid_revoked_after_witness_and_revoked_rotation(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"][0]["from"] = "2026-01-01T00:00:00Z"
            spec["core"]["keyList"]["list"]["keys"][0]["revokedAfter"] = "2026-06-01T00:00:00Z"
            spec["core"]["keyList"]["list"]["keys"].extend([
                {
                    "id": "key:witness/epoch-tsa-1",
                    "scheme": "ed25519",
                    "public": "6" * 64,
                    "kinds": ["witness"],
                    "from": "2026-01-01T00:00:00Z",
                    "revokedAfter": "2026-01-01T00:00:00Z",
                },
                {
                    "id": "key:release-author/legal-revoked-1",
                    "scheme": "ed25519",
                    "public": "7" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-01-01T00:00:00Z",
                    "revokedAfter": "2026-03-01T00:00:00Z",
                    "ownerTeam": "legal-board",
                },
                {
                    "id": "key:release-author/legal-rotated-2",
                    "scheme": "ed25519",
                    "public": "8" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-03-01T00:00:00Z",
                    "ownerTeam": "legal-board",
                },
                {
                    "id": "key:release-author/ops-1",
                    "scheme": "ed25519",
                    "public": "9" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-01-01T00:00:00Z",
                    "ownerTeam": "ops-council",
                },
                # Sub-millisecond truncation parity (matches kernel-core instant & _kern_keys.tpl UnixMilli).
                {
                    "id": "key:witness/subms-parity",
                    "scheme": "ed25519",
                    "public": "a" * 64,
                    "kinds": ["witness"],
                    "from": "2026-06-01T00:00:00.0015Z",
                    "revokedAfter": "2026-06-01T00:00:00.0012Z",
                },
                # Effective end is min(until, revokedAfter): until < revokedAfter ends the window at until.
                {
                    "id": "key:release-author/until-before-rev-1",
                    "scheme": "ed25519",
                    "public": "b" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-01-01T00:00:00Z",
                    "until": "2026-04-01T00:00:00Z",
                    "revokedAfter": "2026-05-01T00:00:00Z",
                    "ownerTeam": "audit-panel",
                },
                {
                    "id": "key:release-author/until-before-rev-2",
                    "scheme": "ed25519",
                    "public": "c" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-04-01T00:00:00Z",
                    "ownerTeam": "audit-panel",
                },
            ])
            redigest(spec["core"])
        self.assertEqual(findings(valid_revoked_after_witness_and_revoked_rotation), [])

        def overlap_before_revoked_after(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"].extend([
                {
                    "id": "key:release-author/legal-rev-1",
                    "scheme": "ed25519",
                    "public": "7" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-01-01T00:00:00Z",
                    "revokedAfter": "2026-03-01T00:00:00Z",
                    "ownerTeam": "legal-board",
                },
                {
                    "id": "key:release-author/legal-early-2",
                    "scheme": "ed25519",
                    "public": "8" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-02-15T00:00:00Z",
                    "ownerTeam": "legal-board",
                },
                {
                    "id": "key:release-author/ops-1",
                    "scheme": "ed25519",
                    "public": "9" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-01-01T00:00:00Z",
                    "ownerTeam": "ops-council",
                },
            ])
            redigest(spec["core"])
        one(self, overlap_before_revoked_after, "shares ownerTeam")

        def subsecond_overlap_800ms(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"].extend([
                {
                    "id": "key:release-author/legal-ms-1",
                    "scheme": "ed25519",
                    "public": "7" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-01-01T00:00:00Z",
                    "until": "2026-06-01T00:00:00.900Z",
                    "ownerTeam": "legal-board",
                },
                {
                    "id": "key:release-author/legal-ms-2",
                    "scheme": "ed25519",
                    "public": "8" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-06-01T00:00:00.100Z",
                    "ownerTeam": "legal-board",
                },
                {
                    "id": "key:release-author/ops-1",
                    "scheme": "ed25519",
                    "public": "9" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-01-01T00:00:00Z",
                    "ownerTeam": "ops-council",
                },
            ])
            redigest(spec["core"])
        one(self, subsecond_overlap_800ms, "shares ownerTeam")

        def overlap_before_until_when_until_lt_revoked(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"].extend([
                {
                    "id": "key:release-author/audit-1",
                    "scheme": "ed25519",
                    "public": "7" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-01-01T00:00:00Z",
                    "until": "2026-04-01T00:00:00Z",
                    "revokedAfter": "2026-05-01T00:00:00Z",
                    "ownerTeam": "audit-panel",
                },
                {
                    "id": "key:release-author/audit-2",
                    "scheme": "ed25519",
                    "public": "8" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-03-15T00:00:00Z",
                    "ownerTeam": "audit-panel",
                },
                {
                    "id": "key:release-author/ops-1",
                    "scheme": "ed25519",
                    "public": "9" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-01-01T00:00:00Z",
                    "ownerTeam": "ops-council",
                },
            ])
            redigest(spec["core"])
        one(self, overlap_before_until_when_until_lt_revoked, "shares ownerTeam")

        def revoked_after_before_from(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"][0]["from"] = "2026-06-01T00:00:00Z"
            spec["core"]["keyList"]["list"]["keys"][0]["revokedAfter"] = "2026-05-31T23:59:59Z"
            redigest(spec["core"])
        one(self, revoked_after_before_from, "must be at or after from")

        def revoked_after_null(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"][0]["revokedAfter"] = None
            redigest(spec["core"])
        found = findings(revoked_after_null)
        self.assertTrue(any("revokedAfter" in f for f in found), found)

        def revoked_after_bad_calendar(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"][0]["revokedAfter"] = "2026-02-30T00:00:00Z"
            redigest(spec["core"])
        one(self, revoked_after_bad_calendar, "not a valid calendar RFC 3339 timestamp")

        def mixed_witness_kind(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"].append({
                "id": "key:witness/mixed-1",
                "scheme": "ed25519",
                "public": "6" * 64,
                "kinds": ["witness", "checkpoint"],
                "from": "2026-01-01T00:00:00Z",
            })
            redigest(spec["core"])
        one(self, mixed_witness_kind, "mixes 'witness' with other kinds")

        def mixed_rule_release_kind(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"].append({
                "id": "key:release-author/mixed-1",
                "scheme": "ed25519",
                "public": "5" * 64,
                "kinds": ["rule-release", "gate"],
                "from": "2026-01-01T00:00:00Z",
            })
            redigest(spec["core"])
        one(self, mixed_rule_release_kind, "mixes 'rule-release' with other kinds")

        def missing_owner_team_on_quorum(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"].extend([
                {
                    "id": "key:release-author/legal-1",
                    "scheme": "ed25519",
                    "public": "2" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-01-01T00:00:00Z",
                    "ownerTeam": "legal-board",
                },
                {
                    "id": "key:release-author/ops-1",
                    "scheme": "ed25519",
                    "public": "3" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-01-01T00:00:00Z",
                },
            ])
            redigest(spec["core"])
        found = findings(missing_owner_team_on_quorum)
        self.assertTrue(any("ownerTeam is required on rule-release key" in f for f in found), found)

        def shared_owner_team_overlapping_quorum(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"].extend([
                {
                    "id": "key:release-author/legal-1",
                    "scheme": "ed25519",
                    "public": "2" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-01-01T00:00:00Z",
                    "ownerTeam": "Legal-Board",
                },
                {
                    "id": "key:release-author/legal-2",
                    "scheme": "ed25519",
                    "public": "3" * 64,
                    "kinds": ["rule-release"],
                    "from": "2026-01-01T00:00:00Z",
                    "ownerTeam": "legal-board",
                },
            ])
            redigest(spec["core"])
        found = findings(shared_owner_team_overlapping_quorum)
        self.assertTrue(any("shares ownerTeam" in f for f in found), found)
        self.assertTrue(any("requires at least 2 distinct ownerTeam values" in f for f in found), found)

        # blobRetention: false is forbidden on spec.typ: prod, admitted on non-prod (pre-NC-0b transition only).
        def prod_blob_retention_off(spec):
            spec["typ"] = "prod"
            spec["core"] = sample_core()
            spec["core"]["blobRetention"] = False
        found = findings(prod_blob_retention_off)
        self.assertTrue(any("blobRetention" in f for f in found), found)
        self.assertTrue(any("forbidden when spec.typ is 'prod'" in f for f in found), found)

        def bau_blob_retention_off(spec):
            spec["typ"] = "bau"
            spec["core"] = sample_core()
            spec["core"]["blobRetention"] = False
        self.assertEqual(findings(bau_blob_retention_off), [])

        # Option A (Issue #136): allowStagingSyntheticKeys: true is strictly forbidden on prod,
        # exempts ONLY kinds: ["rule-release"] staging keys on bau/exp, and NEVER weakens non-rule-release
        # keys, signer.key, example-*, synthetic: true, or RFC 8032 / trivial-seed public keys.
        def bau_staging_rule_release_ok(spec):
            spec["typ"] = "bau"
            spec["core"] = sample_core()
            spec["core"]["allowStagingSyntheticKeys"] = True
            spec["core"]["keyList"]["list"]["keys"].extend([
                {
                    "id": "key:regelautor/kanzlei-nordlicht-test-1",
                    "scheme": "ed25519",
                    "public": "2e87aa80b909a247f2603207bf543b622694ba75e91ecb6028e3fd78807ee85b",
                    "kinds": ["rule-release"],
                    "from": "2026-01-01T00:00:00Z",
                    "until": "2028-01-01T00:00:00Z",
                },
                {
                    "id": "key:regelautor/kanzlei-nordlicht-test-2",
                    "scheme": "ed25519",
                    "public": "3e7d5a46937aebc08e274c6b30b27c801adca647fcc3fb77ee909c7533cff351",
                    "kinds": ["rule-release"],
                    "from": "2026-01-01T00:00:00Z",
                    "until": "2028-01-01T00:00:00Z",
                },
            ])
            redigest(spec["core"])
        self.assertEqual(findings(bau_staging_rule_release_ok), [])

        def prod_staging_exemption_refused(spec):
            bau_staging_rule_release_ok(spec)
            spec["typ"] = "prod"
        found = findings(prod_staging_exemption_refused)
        self.assertTrue(any("allowStagingSyntheticKeys" in f for f in found), found)
        self.assertTrue(any("forbidden when spec.typ is 'prod'" in f for f in found), found)

        def staging_exemption_does_not_allow_synthetic_gate_key(spec):
            spec["typ"] = "bau"
            spec["core"] = sample_core()
            spec["core"]["allowStagingSyntheticKeys"] = True
            spec["core"]["keyList"]["list"]["keys"].append({
                "id": "gate-test-1",
                "scheme": "ed25519",
                "public": "4" * 64,
                "kinds": ["gate"],
                "from": "2026-01-01T00:00:00Z",
            })
            redigest(spec["core"])
        found = findings(staging_exemption_does_not_allow_synthetic_gate_key)
        self.assertTrue(any("synthetic/test key identifier" in f for f in found), found)

        def staging_exemption_still_refuses_rfc8032_and_stage3_pubkeys(spec):
            spec["typ"] = "bau"
            spec["core"] = sample_core()
            spec["core"]["allowStagingSyntheticKeys"] = True
            spec["core"]["keyList"]["list"]["keys"].append({
                "id": "key:regelautor/kanzlei-nordlicht-test-1",
                "scheme": "ed25519",
                "public": "f372a6b2eb59ed0aa67b247394c25fbf9fd54ea5f3710ae09e1d4d444755a46c",
                "kinds": ["rule-release"],
                "from": "2026-01-01T00:00:00Z",
            })
            redigest(spec["core"])
        one(self, staging_exemption_still_refuses_rfc8032_and_stage3_pubkeys, "denylisted synthetic/RFC 8032")

        # Issue #136 / NC-0b: typ: prod with kernelReady: true is admitted on pinned 0.2.13+ (sending x-amz-checksum-sha256),
        # and refused fail-closed if kernel_schema_supports_trust_keys() is False.
        def prod_kernel_ready(spec):
            spec["typ"] = "prod"
            spec["core"] = sample_core()
            spec["core"]["kernelReady"] = True
            spec["core"]["signer"] = {"kms": True, "key": "node-kms-1"}
            spec["core"].pop("keyList", None)
        self.assertTrue(check.kernel_schema_supports_trust_keys())
        self.assertEqual(findings(prod_kernel_ready), [])
        with mock.patch.object(check, "kernel_schema_supports_trust_keys", return_value=False):
            one(self, prod_kernel_ready, "x-amz-checksum-sha256")

        # KMS signer.kinds refuses rule-release and witness in check.py even without schema validation.
        for bad_kms_kind in ("rule-release", "witness"):
            def kms_forbidden_kind(spec, fk=bad_kms_kind):
                spec["core"] = sample_core()
                spec["core"].pop("keyList", None)
                spec["core"]["signer"] = {"kms": True, "key": "node-kms-1", "kinds": ["gate", "checkpoint", "report", fk]}
            found = findings(kms_forbidden_kind)
            self.assertTrue(any(f"must not include {bad_kms_kind!r}" in f for f in found), found)

        # nexus-kernel 0.2.15 parity: spec.typ: prod refuses the plain-HTTP stand-in signer (endpoint) in both
        # installation.schema.json and check.py, while bau/exp signing-off probes stay admitted.
        def prod_standin_signer(spec):
            spec["typ"] = "prod"
            spec["core"] = sample_core()
            spec["core"]["signer"] = {"endpoint": "signer-unconfigured.core.invalid:8080", "key": "node-1"}
        found = findings(prod_standin_signer)
        self.assertTrue(any("missing property 'kms'" in f for f in found), found)
        self.assertTrue(any("refuses plain-HTTP stand-in endpoint when spec.typ is 'prod'" in f for f in found), found)

        for non_prod_typ in ("bau", "exp"):
            def non_prod_standin_signer(spec, t=non_prod_typ):
                spec["typ"] = t
                spec["core"] = sample_core()
                spec["core"]["signer"] = {"endpoint": "signer-unconfigured.core.invalid:8080", "key": "node-1"}
            self.assertEqual(findings(non_prod_standin_signer), [], f"expected {non_prod_typ} stand-in signer to pass")

    def test_signer_key_port_and_kernel_ready_enforced(self):
        import hashlib
        import json

        def redigest(core):
            canon = json.dumps(core["keyList"]["list"], sort_keys=True, separators=(",", ":")).encode("utf-8")
            core["keyList"]["digest"] = "sha256:" + hashlib.sha256(canon).hexdigest()

        def bad_signer(spec):
            spec["core"] = sample_core()
            spec["core"]["signer"] = {"endpoint": "signer-unconfigured.core.invalid:8080", "key": "unknown-key"}
        one(self, bad_signer, "spec.core.signer.key")

        def signer_without_gate_kind(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"][0]["kinds"] = ["checkpoint", "report"]
            redigest(spec["core"])
            spec["core"]["signer"] = {"endpoint": "signer-unconfigured.core.invalid:8080", "key": "node-1"}
        one(self, signer_without_gate_kind, "must include kinds 'gate', 'checkpoint', and 'report'")

        def signer_without_checkpoint_kind(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"][0]["kinds"] = ["gate", "report"]
            redigest(spec["core"])
            spec["core"]["signer"] = {"endpoint": "signer-unconfigured.core.invalid:8080", "key": "node-1"}
        one(self, signer_without_checkpoint_kind, "missing: checkpoint")

        def signer_without_report_kind(spec):
            spec["core"] = sample_core()
            spec["core"]["keyList"]["list"]["keys"][0]["kinds"] = ["gate", "checkpoint"]
            redigest(spec["core"])
            spec["core"]["signer"] = {"endpoint": "signer-unconfigured.core.invalid:8080", "key": "node-1"}
        one(self, signer_without_report_kind, "missing: report")

        def endpoint_without_key_list(spec):
            spec["core"] = sample_core()
            spec["core"].pop("keyList")
            spec["core"]["signer"] = {"endpoint": "signer-unconfigured.core.invalid:8080", "key": "node-1"}
        one(self, endpoint_without_key_list, "spec.core.keyList is required when spec.core.signer.endpoint is set")

        def bad_port(spec):
            spec["core"] = sample_core()
            spec["core"]["signer"] = {"endpoint": "signer-unconfigured.core.invalid:70000", "key": "node-1"}
        one(self, bad_port, "$.spec.core.signer.endpoint")

        def single_label_host(spec):
            spec["core"] = sample_core()
            spec["core"]["signer"] = {"endpoint": "signer-unconfigured:8080", "key": "node-1"}
        one(self, single_label_host, "$.spec.core.signer.endpoint")

        def ready_without_signer(spec):
            spec["core"] = sample_core()
            spec["core"]["kernelReady"] = True
        one(self, ready_without_signer, "spec.core.signer is required when spec.core.kernelReady is true")

        def bad_svc_host(spec):
            spec["core"] = sample_core()
            spec["core"]["signer"] = {"endpoint": "bad.svc:8080", "key": "node-1"}
        one(self, bad_svc_host, "must target <service>.<namespace>.svc[.cluster.local]")

    def test_kms_signer_mode_defaults_rotation_and_refusals(self):
        # KMS mode works cleanly with spec.core.keyList omitted (zero manual key copying).
        def valid_kms(spec):
            spec["core"] = sample_core()
            spec["core"].pop("keyList")
            spec["core"]["kernelReady"] = True
            spec["core"]["signer"] = {"kms": True, "key": "node-kms-1"}
        self.assertEqual(findings(valid_kms), [])

        # KMS mode with explicit kinds, window, and an additional historical verification key passes.
        def valid_kms_with_extra_key(spec):
            spec["core"] = sample_core()
            spec["core"]["kernelReady"] = True
            spec["core"]["signer"] = {
                "kms": True,
                "key": "node-kms-2",
                "kinds": ["gate", "checkpoint", "report"],
                "from": "2026-11-25T00:00:00Z",
                "until": "2027-11-25T00:00:00Z",
            }
        self.assertEqual(findings(valid_kms_with_extra_key), [])

        # Mixing kms and endpoint is refused by oneOf.
        def mix_kms_and_endpoint(spec):
            valid_kms(spec)
            spec["core"]["signer"]["endpoint"] = "signer.core.invalid:8080"
        one(self, mix_kms_and_endpoint, "$.spec.core.signer")

        # Neither kms nor endpoint is refused by oneOf.
        def neither_kms_nor_endpoint(spec):
            valid_kms(spec)
            spec["core"]["signer"] = {"key": "node-kms-1"}
        one(self, neither_kms_nor_endpoint, "$.spec.core.signer")

        # kms: false is refused.
        def kms_false(spec):
            valid_kms(spec)
            spec["core"]["signer"] = {"kms": False, "key": "node-kms-1"}
        self.assertTrue(any("$.spec.core.signer" in f for f in findings(kms_false)))

        # KMS mode requires gate, checkpoint, and report kinds.
        def kms_missing_checkpoint(spec):
            valid_kms(spec)
            spec["core"]["signer"]["kinds"] = ["gate", "report", "statement"]
        one(self, kms_missing_checkpoint, "missing: checkpoint")

        def kms_missing_gate(spec):
            valid_kms(spec)
            spec["core"]["signer"]["kinds"] = ["checkpoint", "report", "statement"]
        one(self, kms_missing_gate, "missing: gate")

        def kms_missing_report(spec):
            valid_kms(spec)
            spec["core"]["signer"]["kinds"] = ["gate", "checkpoint", "statement"]
        one(self, kms_missing_report, "missing: report")

        def kms_only_two_kinds_refused_by_schema(spec):
            valid_kms(spec)
            spec["core"]["signer"]["kinds"] = ["gate", "checkpoint"]
        self.assertTrue(any("$.spec.core.signer.kinds" in f for f in findings(kms_only_two_kinds_refused_by_schema)))

        # KMS mode refuses example-* key IDs.
        def kms_example_key(spec):
            valid_kms(spec)
            spec["core"]["signer"]["key"] = "example-gate"
        one(self, kms_example_key, "$.spec.core.signer.key")

        # KMS mode refuses invalid calendar dates and until <= from.
        def kms_bad_from(spec):
            valid_kms(spec)
            spec["core"]["signer"]["from"] = "2026-02-30T00:00:00Z"
        one(self, kms_bad_from, "spec.core.signer.from")

        def kms_until_before_from(spec):
            valid_kms(spec)
            spec["core"]["signer"]["from"] = "2026-11-25T00:00:00Z"
            spec["core"]["signer"]["until"] = "2026-11-25T00:00:00Z"
        one(self, kms_until_before_from, "must be after from")

        # KMS mode refuses duplicating signer.key inside extra spec.core.keyList.
        def kms_dup_in_extra_keylist(spec):
            spec["core"] = sample_core()
            spec["core"]["signer"] = {"kms": True, "key": "node-1"}
        one(self, kms_dup_in_extra_keylist, "duplicates KMS signer key")

        # KMS mode permits 63 extra keys (merged = 64) and refuses 64 extra keys (merged = 65 > 64) fail-closed.
        import hashlib
        def build_extra_keylist(count):
            keys = [{
                "id": f"old-{i:02d}",
                "scheme": "ed25519",
                "public": f"a{i + 1:063x}",
                "kinds": ["gate", "checkpoint"],
                "from": "2025-01-01T00:00:00Z",
                "until": "2026-01-01T00:00:00Z",
            } for i in range(count)]
            doc = {"keys": keys}
            canon = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8")
            return {"digest": "sha256:" + hashlib.sha256(canon).hexdigest(), "list": doc}

        def kms_with_63_extra_keys(spec):
            valid_kms(spec)
            spec["core"]["keyList"] = build_extra_keylist(63)
        self.assertEqual(findings(kms_with_63_extra_keys), [])

        def kms_with_64_extra_keys_exceeds_64(spec):
            valid_kms(spec)
            spec["core"]["keyList"] = build_extra_keylist(64)
        one(self, kms_with_64_extra_keys_exceeds_64, "merged spec.core.keyList plus KMS signer key exceeds 64 keys")

        # endpoint mode refuses KMS-only fields (kinds/from/until).
        def endpoint_with_kinds(spec):
            spec["core"] = sample_core()
            spec["core"]["signer"] = {"endpoint": "signer.core.invalid:8080", "key": "node-1", "kinds": ["gate", "checkpoint", "report"]}
        one(self, endpoint_with_kinds, "$.spec.core.signer")

        # installationReady: true with spec.core requires ConfigMap/nexus-cell-key-list to have a key source.
        def install_ready_kms_without_kernel_ready(spec):
            valid_kms(spec)
            spec["core"]["kernelReady"] = False
            spec["workspaces"]["installationReady"] = True
        one(self, install_ready_kms_without_kernel_ready, "spec.core.kernelReady must be true when spec.workspaces.installationReady is true")

        def install_ready_core_without_key_source(spec):
            spec["core"] = sample_core()
            spec["core"].pop("keyList")
            spec["workspaces"]["installationReady"] = True
        one(self, install_ready_core_without_key_source, "spec.core.keyList (or spec.core.signer.kms: true with spec.core.kernelReady: true) is required")

        def install_ready_kms_with_kernel_ready(spec):
            valid_kms(spec)
            spec["workspaces"]["installationReady"] = True
        self.assertEqual(findings(install_ready_kms_with_kernel_ready), [])

        def install_ready_static_keylist(spec):
            spec["core"] = sample_core()
            spec["workspaces"]["installationReady"] = True
        self.assertEqual(findings(install_ready_static_keylist), [])

    def test_rotation_key_removed_and_publish_validated(self):
        def with_rotation(spec):
            spec["core"] = sample_core()
            spec["core"]["rotation"] = 1
        one(self, with_rotation, "additional properties 'rotation' not allowed")

        def valid_publish(spec):
            spec["core"] = sample_core()
            spec["core"]["publish"] = {
                "chain": "publish/blobs",
                "task": "betrieb/publish",
                "max": 65536,
                "subjects": ["spiffe://nordwind.example.org/core/b6-publish-probe"],
            }
        self.assertEqual(findings(valid_publish), [])

        # subjects is optional (controller's built-in publish right comes from nexus_v2@60f28c5).
        def valid_publish_no_subjects(spec):
            valid_publish(spec)
            spec["core"]["publish"].pop("subjects")
        self.assertEqual(findings(valid_publish_no_subjects), [])

        def reserved_chain(spec):
            valid_publish(spec)
            spec["core"]["publish"]["chain"] = "installation"
        one(self, reserved_chain, "spec.core.publish.chain")

        def controller_subject(spec):
            valid_publish(spec)
            spec["core"]["publish"]["subjects"] = ["spiffe://nordwind.example.org/core/workspace-controller"]
        one(self, controller_subject, "controller SPIFFE ID")

        def stream_subject(spec):
            valid_publish(spec)
            spec["core"]["publish"]["subjects"] = ["spiffe://nordwind.example.org/stream/probe"]
        one(self, stream_subject, "must not bind a Stream")

        def stream_pattern_subject(spec):
            valid_publish(spec)
            spec["core"]["publish"]["subjects"] = ["spiffe://nordwind.example.org/stream/{stream}"]
        one(self, stream_pattern_subject, "must not bind a Stream")

        def brace_placeholder_subject(spec):
            valid_publish(spec)
            spec["core"]["publish"]["subjects"] = ["spiffe://nordwind.example.org/core/{foo}"]
        one(self, brace_placeholder_subject, "must not contain '{' or '}' placeholders")

        def wildcard_subject(spec):
            valid_publish(spec)
            spec["core"]["publish"]["subjects"] = ["spiffe://nordwind.example.org/core/*"]
        one(self, wildcard_subject, "must not contain '*' wildcards")

        def max_too_large(spec):
            valid_publish(spec)
            spec["core"]["publish"]["max"] = 786424
        one(self, max_too_large, "$.spec.core.publish.max")

    def test_operator_calls_and_installation_gate_bundle_validated(self):
        import hashlib

        def valid_ops(spec):
            spec["core"] = sample_core()
            spec["core"]["operatorCalls"] = [
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "checkpoint"},
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "checkpoint-proof"},
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "archive"},
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "set-mode", "objectType": "werk"},
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "mode", "objectType": "werk"},
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "budget", "objectType": "werk", "tasks": ["betrieb/{stream}"]},
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "budgets", "objectType": "werk", "tasks": ["betrieb/{stream}"]},
                {"subject": "spiffe://nordwind.example.org/core/ci", "call": "link", "capability": "vertragsfrist"},
                {"subject": "spiffe://nordwind.example.org/core/ci", "call": "fold", "capability": "vertragsfrist"},
                {"subject": "spiffe://nordwind.example.org/core/ci", "call": "project", "capability": "vertragsfrist"},
                {"subject": "spiffe://nordwind.example.org/core/ci", "call": "records", "capability": "vertragsfrist"},
                {"subject": "spiffe://nordwind.example.org/stream/{stream}", "call": "fold", "capability": "vertragsfrist"},
                {"subject": "spiffe://nordwind.example.org/stream/{stream}", "call": "project", "capability": "vertragsfrist"},
                {"subject": "spiffe://nordwind.example.org/stream/{stream}", "call": "records", "capability": "vertragsfrist"},
                {"subject": "spiffe://nordwind.example.org/core/ci", "call": "lift", "capability": "vertragsfrist"},
                {"subject": "spiffe://nordwind.example.org/core/ci", "call": "stop", "objectType": "werk"},
                {"subject": "spiffe://nordwind.example.org/core/ci", "call": "withdraw", "capability": "vertragsfrist"},
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "replay-export", "capability": "vertragsfrist", "objectType": "werk"},
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "decision-cut", "capability": "vertragsfrist", "tasks": ["t1"]},
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "decision-ask", "objectType": "q1", "tasks": ["t1"]},
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "decision-calibrate", "objectType": "q1", "tasks": ["t1"]},
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "decision-label", "objectType": "q1", "tasks": ["t1"]},
                {"subject": "spiffe://nordwind.example.org/core/ci", "call": "gate", "objectType": "pointer"},
                {"subject": "spiffe://nordwind.example.org/core/ci", "call": "gate", "objectType": "pin"},
                {"subject": "spiffe://nordwind.example.org/stream/{stream}", "call": "flows", "objectType": "werk"},
                {"subject": "group:/werk/unternehmen/mitglied", "call": "staging", "objectType": "werk"},
                {"subject": "group:/werk/unternehmen/mitglied", "call": "staging-read", "objectType": "werk"},
            ]
        self.assertEqual(findings(valid_ops), [])

        def valid_prod_staging_ops(spec):
            spec["typ"] = "prod"
            spec["core"] = sample_core()
            spec["core"]["blobRetention"] = True
            spec["core"]["operatorCalls"] = [
                {"subject": "group:/werk/unternehmen/mitglied", "call": "staging", "objectType": "werk"},
                {"subject": "group:/werk/unternehmen/mitglied", "call": "staging-read", "objectType": "werk"},
            ]
        self.assertEqual(findings(valid_prod_staging_ops), [])

        for label, entry, expected in (
            ("subject-placeholder", {"subject": "spiffe://nordwind.example.org/core/{foo}", "call": "checkpoint"}, "must not contain '{', '}' or '*' placeholders"),
            ("subject-wildcard", {"subject": "spiffe://nordwind.example.org/core/*", "call": "checkpoint"}, "must not contain '{', '}' or '*' placeholders"),
            ("staging-stream-pattern", {"subject": "spiffe://nordwind.example.org/stream/{stream}", "call": "staging", "objectType": "werk"}, "refused by kernel beyond()"),
            ("staging-read-stream-pattern", {"subject": "spiffe://nordwind.example.org/stream/{stream}", "call": "staging-read", "objectType": "werk"}, "refused by kernel beyond()"),
            ("staging-concrete-stream", {"subject": "spiffe://nordwind.example.org/stream/alpha", "call": "staging", "objectType": "werk"}, "must not grant Cell/Factory-wide call 'staging' to a Stream identity"),
            ("staging-read-concrete-stream", {"subject": "spiffe://nordwind.example.org/stream/alpha", "call": "staging-read", "objectType": "werk"}, "must not grant Cell/Factory-wide call 'staging-read' to a Stream identity"),
            ("staging-spiffe-subject", {"subject": "spiffe://nordwind.example.org/core/ops", "call": "staging", "objectType": "werk"}, "must not grant human-only staging call to a SPIFFE identity"),
            ("staging-read-spiffe-subject", {"subject": "spiffe://nordwind.example.org/core/ops", "call": "staging-read", "objectType": "werk"}, "must not grant human-only staging call to a SPIFFE identity"),
            ("staging-bare-upper-spiffe", {"subject": "SPIFFE://nordwind.example.org/core/ops", "call": "staging", "objectType": "werk"}, "must not grant human-only staging call to a SPIFFE identity"),
            ("staging-mixed-case-spiffe", {"subject": "group:SPIFFE://nordwind.example.org/ops", "call": "staging", "objectType": "werk"}, "must not grant human-only staging call to a SPIFFE identity"),
            ("staging-read-mixed-case-spiffe", {"subject": "group:SPIFFE://nordwind.example.org/ops", "call": "staging-read", "objectType": "werk"}, "must not grant human-only staging call to a SPIFFE identity"),
            ("staging-with-capability", {"subject": "group:/werk/ops", "call": "staging", "capability": "vertragsfrist", "objectType": "werk"}, "requires empty capability and non-empty objectType"),
            ("staging-read-wrong-factory", {"subject": "group:/werk/ops", "call": "staging-read", "objectType": "other"}, "must equal spec.factory"),
            ("staging-missing-object-type", {"subject": "group:/werk/ops", "call": "staging"}, "requires empty capability and non-empty objectType"),
            ("staging-read-with-tasks", {"subject": "group:/werk/ops", "call": "staging-read", "objectType": "werk", "tasks": ["t1"]}, "must not set tasks"),
            ("lift-both-cap-and-obj", {"subject": "spiffe://nordwind.example.org/core/ops", "call": "lift", "capability": "vertragsfrist", "objectType": "werk"}, "requires exactly one of capability or objectType"),
            ("stop-neither-cap-nor-obj", {"subject": "spiffe://nordwind.example.org/core/ops", "call": "stop"}, "requires exactly one of capability or objectType"),
            ("stop-wrong-factory", {"subject": "spiffe://nordwind.example.org/core/ops", "call": "stop", "objectType": "other"}, "must equal spec.factory"),
            ("replay-export-missing-cap", {"subject": "spiffe://nordwind.example.org/core/ops", "call": "replay-export", "objectType": "werk"}, "requires non-empty capability and objectType"),
            ("replay-export-wrong-factory", {"subject": "spiffe://nordwind.example.org/core/ops", "call": "replay-export", "capability": "vertragsfrist", "objectType": "other"}, "must equal spec.factory"),
            ("link-missing-cap", {"subject": "spiffe://nordwind.example.org/core/ci", "call": "link", "objectType": "werk"}, "requires non-empty capability and empty objectType"),
            ("withdraw-with-obj", {"subject": "spiffe://nordwind.example.org/core/ci", "call": "withdraw", "capability": "vertragsfrist", "objectType": "werk"}, "requires non-empty capability and empty objectType"),
            ("decision-cut-missing-cap", {"subject": "spiffe://nordwind.example.org/core/ops", "call": "decision-cut", "objectType": "werk", "tasks": ["t1"]}, "requires non-empty capability and empty objectType"),
            ("decision-cut-missing-tasks", {"subject": "spiffe://nordwind.example.org/core/ops", "call": "decision-cut", "capability": "vertragsfrist"}, "requires non-empty tasks"),
            ("decision-ask-with-cap", {"subject": "spiffe://nordwind.example.org/core/ops", "call": "decision-ask", "capability": "vertragsfrist", "objectType": "q1", "tasks": ["t1"]}, "requires empty capability and non-empty objectType"),
            ("decision-calibrate-missing-obj", {"subject": "spiffe://nordwind.example.org/core/ops", "call": "decision-calibrate", "tasks": ["t1"]}, "requires empty capability and non-empty objectType"),
            ("decision-label-missing-tasks", {"subject": "spiffe://nordwind.example.org/core/ops", "call": "decision-label", "objectType": "q1"}, "requires non-empty tasks"),
            ("decision-ask-stream-task-placeholder", {"subject": "spiffe://nordwind.example.org/core/ops", "call": "decision-ask", "objectType": "q1", "tasks": ["betrieb/{stream}"]}, "invalid placeholder"),
        ):
            def bad_op(spec, item=entry):
                spec["core"] = sample_core()
                spec["core"]["operatorCalls"] = [item]
            with self.subTest(case=label):
                one(self, bad_op, expected)

        def ops_controller(spec):
            spec["core"] = sample_core()
            spec["core"]["operatorCalls"] = [
                {"subject": "spiffe://nordwind.example.org/core/workspace-controller", "call": "checkpoint"},
            ]
        one(self, ops_controller, "controller SPIFFE ID")

        def ops_bad_stream_pattern(spec):
            spec["core"] = sample_core()
            spec["core"]["operatorCalls"] = [
                {"subject": "spiffe://nordwind.example.org/ops/{stream}", "call": "checkpoint"},
            ]
        one(self, ops_bad_stream_pattern, "must not bind {stream} outside")

        def ops_publish_concrete_stream(spec):
            spec["core"] = sample_core()
            spec["core"]["operatorCalls"] = [
                {"subject": "spiffe://nordwind.example.org/stream/alpha", "call": "publish"},
            ]
        one(self, ops_publish_concrete_stream, "must not grant Cell/Factory-wide call 'publish' to a Stream identity")

        def ops_publish_stream_pattern(spec):
            spec["core"] = sample_core()
            spec["core"]["operatorCalls"] = [
                {"subject": "spiffe://nordwind.example.org/stream/{stream}", "call": "publish"},
            ]
        one(self, ops_publish_stream_pattern, "refused by kernel beyond()")

        def ops_mode_stream_pattern(spec):
            spec["core"] = sample_core()
            spec["core"]["operatorCalls"] = [
                {"subject": "spiffe://nordwind.example.org/stream/{stream}", "call": "mode", "objectType": "werk"},
            ]
        one(self, ops_mode_stream_pattern, "refused by kernel beyond()")

        def ops_dup_across_publish_and_ops(spec):
            spec["core"] = sample_core()
            spec["core"]["publish"] = {
                "chain": "authority/blobs",
                "task": "betrieb/authority",
                "max": 65536,
                "subjects": ["spiffe://nordwind.example.org/core/ci"],
            }
            spec["core"]["operatorCalls"] = [
                {"subject": "spiffe://nordwind.example.org/core/ci", "call": "publish"},
            ]
        one(self, ops_dup_across_publish_and_ops, "duplicates an existing installationCalls entry")

        def ops_dup_normalized(spec):
            spec["core"] = sample_core()
            spec["core"]["operatorCalls"] = [
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "checkpoint"},
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "checkpoint", "capability": "", "objectType": ""},
            ]
        one(self, ops_dup_normalized, "duplicates an existing installationCalls entry")

        def ops_checkpoint_with_object_type(spec):
            spec["core"] = sample_core()
            spec["core"]["operatorCalls"] = [
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "checkpoint", "objectType": "werk"},
            ]
        one(self, ops_checkpoint_with_object_type, "requires empty capability and objectType")

        def ops_budget_missing_tasks(spec):
            spec["core"] = sample_core()
            spec["core"]["operatorCalls"] = [
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "budget", "objectType": "werk"},
            ]
        one(self, ops_budget_missing_tasks, "requires non-empty tasks")

        def ops_budget_wrong_factory(spec):
            spec["core"] = sample_core()
            spec["core"]["operatorCalls"] = [
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "budget", "objectType": "other", "tasks": ["betrieb/{stream}"]},
            ]
        one(self, ops_budget_wrong_factory, "must equal spec.factory")

        def ops_checkpoint_with_tasks(spec):
            spec["core"] = sample_core()
            spec["core"]["operatorCalls"] = [
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "checkpoint", "tasks": ["betrieb"]},
            ]
        one(self, ops_checkpoint_with_tasks, "must not set tasks")

        def ops_bad_gate_kind(spec):
            spec["core"] = sample_core()
            spec["core"]["operatorCalls"] = [
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "gate", "objectType": "unknown"},
            ]
        one(self, ops_bad_gate_kind, "requires empty capability and objectType in")

        def ops_double_stream_placeholder(spec):
            spec["core"] = sample_core()
            spec["core"]["operatorCalls"] = [
                {"subject": "spiffe://nordwind.example.org/core/ops", "call": "budget", "objectType": "werk", "tasks": ["{stream}/{stream}"]},
            ]
        one(self, ops_double_stream_placeholder, "invalid placeholder")

        for cap_call in ("fold", "project", "records"):
            def missing_cap(spec, c=cap_call):
                spec["core"] = sample_core()
                spec["core"]["operatorCalls"] = [{"subject": "spiffe://nordwind.example.org/core/ci", "call": c}]
            one(self, missing_cap, f"({cap_call}) requires non-empty capability and empty objectType")

            def with_obj(spec, c=cap_call):
                spec["core"] = sample_core()
                spec["core"]["operatorCalls"] = [{"subject": "spiffe://nordwind.example.org/core/ci", "call": c, "capability": "vertragsfrist", "objectType": "werk"}]
            one(self, with_obj, f"({cap_call}) requires non-empty capability and empty objectType")

            def with_tasks(spec, c=cap_call):
                spec["core"] = sample_core()
                spec["core"]["operatorCalls"] = [{"subject": "spiffe://nordwind.example.org/core/ci", "call": c, "capability": "vertragsfrist", "tasks": ["t1"]}]
            one(self, with_tasks, f"({cap_call}) must not set tasks")

        # Installation-owned declarations.gate bundle (with W2 enterprise/* class and >=/&& CEL expressions).
        gate_rules = {
            "classes": {
                "budgets.yaml": 3,
                "enterprise/*": 3,
                "installation.yaml": 3,
                "kernel/enterprise.generated.yaml": 2,
                "tombstones.yaml": 3,
            },
            "names": {
                "evidenz.befugnis.grant": "int",
                "evidenz.code.approved": "int",
            },
            "required": {
                "authority": ["authority-no-grant"],
                "code": ["code-approved"],
            },
            "rules": [
                {
                    "name": "code-approved",
                    "gilt": 'art == "code"',
                    "regel": "evidenz.code.approved >= 1 && klasse <= 3",
                    "meldung": "at least one peer approval is required",
                },
                {
                    "name": "authority-no-grant",
                    "gilt": 'art == "authority"',
                    "regel": "evidenz.befugnis.grant == 0",
                    "meldung": "authority grant count must be zero",
                },
            ],
        }
        gate_digest = "sha256:" + hashlib.sha256(check._canonical_json_bytes(gate_rules)).hexdigest()

        def valid_gate(spec):
            spec["core"] = sample_core()
            spec["core"]["gate"] = {"digest": gate_digest, "rules": copy.deepcopy(gate_rules)}
        self.assertEqual(findings(valid_gate), [])

        # Confirm check.parse_yaml parses single-quoted CEL, unquoted underscores (evidenz.code.pull_request),
        # and general double-quoted keys ("enterprise/*", "evidenz.code.checks.ci:bind").
        parsed_gate = check.parse_yaml(
            'gate:\n'
            f'  digest: {gate_digest}\n'
            '  rules:\n'
            '    classes:\n'
            '      "enterprise/*": 3\n'
            '      installation.yaml: 3\n'
            '      "kernel/enterprise.generated.yaml": 2\n'
            '      tombstones.yaml: 3\n'
            '    names:\n'
            '      evidenz.code.pull_request: int\n'
            '      "evidenz.code.checks.ci:bind": text\n'
            '    rules:\n'
            '      - name: code-approved\n'
            '        gilt: \'art == "code"\'\n'
            '        regel: \'!evidenz.code.draft && evidenz.code.approved >= 1\'\n'
            '        meldung: \'it\'\'s required\'\n'
        )
        self.assertEqual(parsed_gate["gate"]["rules"]["classes"]["enterprise/*"], 3)
        self.assertEqual(parsed_gate["gate"]["rules"]["names"]["evidenz.code.pull_request"], "int")
        self.assertEqual(parsed_gate["gate"]["rules"]["names"]["evidenz.code.checks.ci:bind"], "text")
        self.assertEqual(parsed_gate["gate"]["rules"]["rules"][0]["gilt"], 'art == "code"')
        self.assertEqual(parsed_gate["gate"]["rules"]["rules"][0]["regel"], "!evidenz.code.draft && evidenz.code.approved >= 1")
        self.assertEqual(parsed_gate["gate"]["rules"]["rules"][0]["meldung"], "it's required")

        def bad_gate_digest(spec):
            valid_gate(spec)
            spec["core"]["gate"]["digest"] = "sha256:" + "0" * 64
        one(self, bad_gate_digest, "does not match canonical JSON sha256")

        def dup_gate_rule(spec):
            valid_gate(spec)
            r0 = copy.deepcopy(spec["core"]["gate"]["rules"]["rules"][0])
            spec["core"]["gate"]["rules"]["rules"].append(r0)
            spec["core"]["gate"]["digest"] = "sha256:" + hashlib.sha256(
                check._canonical_json_bytes(spec["core"]["gate"]["rules"])
            ).hexdigest()
        one(self, dup_gate_rule, "is duplicated")

        def utf8_long_rule_name(spec):
            valid_gate(spec)
            spec["core"]["gate"]["rules"]["rules"].append({
                "name": "ä" * 101,  # 101 chars, 202 UTF-8 bytes
                "gilt": 'art == "code"',
                "regel": "true",
                "meldung": "m1",
            })
            spec["core"]["gate"]["digest"] = "sha256:" + hashlib.sha256(
                check._canonical_json_bytes(spec["core"]["gate"]["rules"])
            ).hexdigest()
        one(self, utf8_long_rule_name, "exceeds 200 UTF-8 bytes")

        def high_codepoint_class_key(spec):
            valid_gate(spec)
            spec["core"]["gate"]["rules"]["classes"]["\uE000"] = 2
            spec["core"]["gate"]["digest"] = "sha256:" + hashlib.sha256(
                check._canonical_json_bytes(spec["core"]["gate"]["rules"])
            ).hexdigest()
        one(self, high_codepoint_class_key, "code point >= U+E000")

    def test_controller_namespace_cannot_collide_with_core_namespaces(self):
        for reserved in ("core", "core-gateway"):
            def collide(spec, ns=reserved):
                spec["core"] = sample_core()
                spec["workspaces"]["controller"]["namespace"] = ns
            one(self, collide, "reserved core namespaces")

        def adapter_prefix_ctrl(spec):
            spec["workspaces"]["controller"]["namespace"] = "adapter-ctrl"
        one(self, adapter_prefix_ctrl, "$.spec.workspaces.controller.namespace")

    def test_w1_binding_adapters_and_gate_classes_validated(self):
        import hashlib
        import tempfile
        from unittest import mock

        valid_chart = {"version": "0.1.0", "digest": "sha256:" + "d" * 64}
        valid_adapters = [
            {"name": "bestand-adapter", "port": 8443},
            {"name": "rechnung-adapter", "port": 9444},
        ]

        def with_adapters(spec):
            spec["core"] = sample_core()
            spec["core"]["adapterChart"] = copy.deepcopy(valid_chart)
            spec["core"]["adapters"] = copy.deepcopy(valid_adapters)

        # Against a pre-W1 layer schema (without installation.core.adapters), spec.core.adapterChart and
        # non-empty spec.core.adapters are refused fail-closed; spec.core without them (or with empty adapters: []) passes.
        pre_w1_layer_schema = json.loads(check.LAYER_SCHEMA.read_text(encoding="utf-8"))
        pre_w1_layer_schema["properties"]["installation"]["properties"]["core"]["properties"].pop("adapters", None)
        with tempfile.TemporaryDirectory(prefix="nw-pre-w1-schema-") as tmp:
            pre_w1_schema_path = pathlib.Path(tmp) / "installation.schema.json"
            pre_w1_schema_path.write_text(json.dumps(pre_w1_layer_schema), encoding="utf-8")
            with mock.patch.object(check, "LAYER_SCHEMA", pre_w1_schema_path):
                self.assertFalse(check.layer_schema_supports_core_adapters())
                self.assertEqual(findings(lambda spec: spec.update(core={**sample_core(), "adapters": []})), [])
                one(
                    self,
                    lambda spec: spec.update(core={**sample_core(), "adapterChart": copy.deepcopy(valid_chart)}),
                    "spec.core.adapterChart is refused until the pinned layer schema",
                )
                one(
                    self,
                    lambda spec: spec.update(core={**sample_core(), "adapterChart": copy.deepcopy(valid_chart), "adapters": []}),
                    "spec.core.adapterChart is refused until the pinned layer schema",
                )
                both_refused = findings(with_adapters)
                self.assertEqual(len(both_refused), 2, both_refused)
                self.assertTrue(any("spec.core.adapterChart is refused until the pinned layer schema" in f for f in both_refused), both_refused)
                self.assertTrue(any("spec.core.adapters is refused until the pinned layer schema" in f for f in both_refused), both_refused)
                adapters_only_refused = findings(lambda spec: spec.update(core={**sample_core(), "adapters": copy.deepcopy(valid_adapters)}))
                self.assertTrue(any("spec.core.adapters is refused until the pinned layer schema" in f for f in adapters_only_refused), adapters_only_refused)
                self.assertTrue(any("spec.core.adapterChart is required" in f for f in adapters_only_refused), adapters_only_refused)

        # kernelPath and controllerPath refuse reserved adapter/ SPIFFE prefix regardless of the layer schema pin.
        for field in ("kernelPath", "controllerPath"):
            for bad_path in ("adapter", "adapter/bestand"):
                def bad_spiffe_path(spec, fld=field, p=bad_path):
                    spec["core"] = sample_core()
                    spec["core"][fld] = p
                with self.subTest(field=field, path=bad_path):
                    one(self, bad_spiffe_path, "reserved adapter/ SPIFFE path")

        # The pinned layer schema (nexus-workspaces PR #113 + #112, since 98c65f4) defines installation.core.adapters, so every
        # W1 adapter & Gate class-floor check applies directly against it.
        self.assertTrue(check.layer_schema_supports_core_adapters())
        self.assertEqual(findings(with_adapters), [])

        # adapterChart with empty adapters list (or omitted adapters) is valid for bootstrap before first adapter.
        def chart_only_empty(spec):
            spec["core"] = sample_core()
            spec["core"]["adapterChart"] = copy.deepcopy(valid_chart)
            spec["core"]["adapters"] = []
        self.assertEqual(findings(chart_only_empty), [])

        def chart_only_omitted(spec):
            spec["core"] = sample_core()
            spec["core"]["adapterChart"] = copy.deepcopy(valid_chart)
        self.assertEqual(findings(chart_only_omitted), [])

        # Non-empty adapters without adapterChart fails closed.
        def missing_adapter_chart(spec):
            spec["core"] = sample_core()
            spec["core"]["adapters"] = copy.deepcopy(valid_adapters)
        one(self, missing_adapter_chart, "spec.core.adapterChart is required when spec.core.adapters is non-empty")

        # Zero digest in adapterChart refused.
        def zero_adapter_chart_digest(spec):
            with_adapters(spec)
            spec["core"]["adapterChart"]["digest"] = "sha256:" + "0" * 64
        one(self, zero_adapter_chart_digest, "$.spec.core.adapterChart.digest")

        # Duplicate adapter names refused even when ports differ.
        def dup_adapter_name_diff_port(spec):
            with_adapters(spec)
            spec["core"]["adapters"] = [
                {"name": "bestand-adapter", "port": 8443},
                {"name": "bestand-adapter", "port": 9444},
            ]
        one(self, dup_adapter_name_diff_port, "is duplicated")

        # Invalid adapter names and ports refused by schema.
        for bad_name in ("a" * 46, "BadName", "1adapter", "bad-"):
            def bad_adapter_name(spec, n=bad_name):
                with_adapters(spec)
                spec["core"]["adapters"] = [{"name": n, "port": 8443}]
            with self.subTest(bad_name=bad_name):
                self.assertTrue(any("$.spec.core.adapters[0].name" in f for f in findings(bad_adapter_name)))

        for bad_port in (0, 443, 1023, 65536):
            def bad_adapter_port(spec, p=bad_port):
                with_adapters(spec)
                spec["core"]["adapters"] = [{"name": "bestand-adapter", "port": p}]
            with self.subTest(bad_port=bad_port):
                one(self, bad_adapter_port, "$.spec.core.adapters[0].port")

        # Reserved host namespaces, controller namespace, and Stream names refused.
        for reserved in ("core", "core-gateway", "zentrale", "kube-system", "spire", "ws-ctrl"):
            def reserved_adapter(spec, r=reserved):
                with_adapters(spec)
                spec["core"]["adapters"] = [{"name": r, "port": 8443}]
            with self.subTest(reserved=reserved):
                one(self, reserved_adapter, "collides with a reserved host namespace")

        def stream_collision(spec):
            with_adapters(spec)
            spec["identity"]["streams"] = ["alpha"]
            spec["core"]["adapters"] = [{"name": "alpha", "port": 8443}]
        one(self, stream_collision, "collides with Stream 'alpha'")

        # Custom spec.core.gate must stay fail-closed (non-empty rules + required.{code,authority} + D21/W2 + W1 class floors).
        def build_gate(classes, rules=None, required=None):
            bundle = {
                "classes": classes,
                "names": {"evidenz.befugnis.grant": "int", "evidenz.code.approved": "int"},
                "required": required if required is not None else {"authority": ["authority-no-grant"], "code": ["code-peer-approvals"]},
                "rules": rules if rules is not None else [
                    {"name": "code-peer-approvals", "gilt": 'art == "code"', "regel": "evidenz.code.approved >= 1 && (klasse < 3 || evidenz.code.approved >= 2)", "meldung": "peer approvals required"},
                    {"name": "authority-no-grant", "gilt": 'art == "authority"', "regel": "evidenz.befugnis.grant == 0", "meldung": "no grants"},
                ],
            }
            return {"digest": "sha256:" + hashlib.sha256(check._canonical_json_bytes(bundle)).hexdigest(), "rules": bundle}

        valid_w1_classes = {
            "adapters/*/adapter.yaml": 3,
            "adapters/*/binding.json": 2,
            "adapters/*/keys.json": 2,
            "budgets.yaml": 3,
            "enterprise/*": 3,
            "installation.yaml": 3,
            "kernel/enterprise.generated.yaml": 2,
            "tombstones.yaml": 3,
        }

        def valid_custom_gate_with_adapters(spec):
            with_adapters(spec)
            spec["core"]["gate"] = build_gate(valid_w1_classes)
        self.assertEqual(findings(valid_custom_gate_with_adapters), [])

        def empty_custom_gate_rules(spec):
            with_adapters(spec)
            spec["core"]["gate"] = build_gate(valid_w1_classes, rules=[], required={})
        self.assertTrue(any("spec.core.gate.rules.rules must be non-empty" in f for f in findings(empty_custom_gate_rules)))

        def missing_required_code_rule(spec):
            with_adapters(spec)
            spec["core"]["gate"] = build_gate(valid_w1_classes, required={"authority": ["authority-no-grant"]})
        one(self, missing_required_code_rule, "spec.core.gate.rules.required.code must be non-empty")

        def unknown_required_rule(spec):
            with_adapters(spec)
            spec["core"]["gate"] = build_gate(valid_w1_classes, required={"authority": ["authority-no-grant"], "code": ["no-such-rule"]})
        one(self, unknown_required_rule, "references unknown rule 'no-such-rule'")

        for key, bad_val in (
            ("installation.yaml", 2),
            ("tombstones.yaml", None),
            ("enterprise/*", 2),
            ("kernel/enterprise.generated.yaml", 1),
            ("budgets.yaml", 2),
            ("budgets.yaml", None),
            ("adapters/*/adapter.yaml", None),
            ("adapters/*/adapter.yaml", 2),
            ("adapters/*/binding.json", None),
            ("adapters/*/binding.json", 1),
            ("adapters/*/keys.json", 1),
        ):
            def weakened_gate(spec, k=key, v=bad_val):
                with_adapters(spec)
                cls = dict(valid_w1_classes)
                if v is None:
                    cls.pop(k)
                else:
                    cls[k] = v
                spec["core"]["gate"] = build_gate(cls)
            with self.subTest(key=key, bad_val=bad_val):
                one(self, weakened_gate, f"spec.core.gate.rules.classes[{key!r}]")

    def test_connect_secret_dual_writer_refused_in_external_secrets_eingabe(self):
        import shutil
        import tempfile

        for section, body in (
            ("namensraeume", "namensraeume:\n  ws-ctrl:\n    - git-token\n    - workspace-connect-oauth2\n"),
            ("uebernahme", "namensraeume:\n  ws-ctrl:\n    - git-token\nuebernahme:\n  ws-ctrl:\n    - workspace-connect-oauth2\n"),
            ("erzeugen", "namensraeume:\n  ws-ctrl:\n    - git-token\nerzeugen:\n  ws-ctrl:\n    workspace-connect-oauth2:\n      zufall:\n        - client-secret\n"),
        ):
            with self.subTest(section=section), tempfile.TemporaryDirectory(prefix="nw-es-dup-") as tmp:
                base = pathlib.Path(tmp)
                (base / "installationen").mkdir()
                (base / "konten").mkdir()
                (base / "external-secrets" / "eingabe").mkdir(parents=True)
                shutil.copy2(HERE / "nordwind.yaml", base / "installationen" / "nordwind.yaml")
                shutil.copy2(HERE.parent / "konten" / "999988887777.yaml", base / "konten" / "999988887777.yaml")
                (base / "external-secrets" / "eingabe" / "nordwind.yaml").write_text(
                    "installation: nordwind\n" + body,
                    encoding="utf-8",
                )
                found = check.manifest_findings([base / "installationen" / "nordwind.yaml"], SCHEMA)
                self.assertEqual(len(found), 1, found)
                self.assertIn(f"{section}.ws-ctrl must not declare 'workspace-connect-oauth2'", found[0])

    def test_views_key_version_and_dual_writer_refused(self):
        import shutil
        import tempfile

        def valid_v2(spec):
            spec["core"] = sample_core()
            spec["core"]["viewsKeyVersion"] = 2
        self.assertEqual(findings(valid_v2), [])

        def zero_ver(spec):
            spec["core"] = sample_core()
            spec["core"]["viewsKeyVersion"] = 0
        one(self, zero_ver, "$.spec.core.viewsKeyVersion")

        def valid_hmac_v2(spec):
            spec["core"] = sample_core()
            spec["core"]["subjectHmacKeyVersion"] = 2
        self.assertEqual(findings(valid_hmac_v2), [])

        def zero_hmac_ver(spec):
            spec["core"] = sample_core()
            spec["core"]["subjectHmacKeyVersion"] = 0
        one(self, zero_hmac_ver, "$.spec.core.subjectHmacKeyVersion")

        for label, body, want in (
            ("missing-core", "namensraeume:\n  ws-ctrl:\n    - git-token\n", "namensraeume must include 'core'"),
            ("namensraeume", "namensraeume:\n  core:\n    - forge-token\n    - kern-views-key\n", "namensraeume.core must not declare 'kern-views-key'"),
            ("uebernahme", "namensraeume:\n  core:\n    - forge-token\nuebernahme:\n  core:\n    - kern-views-key\n", "uebernahme.core must not declare 'kern-views-key'"),
            ("erzeugen", "namensraeume:\n  core:\n    - forge-token\nerzeugen:\n  core:\n    kern-views-key:\n      zufall:\n        - key\n", "erzeugen.core must not declare 'kern-views-key'"),
            ("hmac-namensraeume", "namensraeume:\n  core:\n    - forge-token\n    - kern-subject-hmac-keys\n", "namensraeume.core must not declare 'kern-subject-hmac-keys'"),
            ("hmac-uebernahme", "namensraeume:\n  core:\n    - forge-token\nuebernahme:\n  core:\n    - kern-subject-hmac-keys\n", "uebernahme.core must not declare 'kern-subject-hmac-keys'"),
            ("hmac-erzeugen", "namensraeume:\n  core:\n    - forge-token\nerzeugen:\n  core:\n    kern-subject-hmac-keys:\n      zufall:\n        - keyring\n", "erzeugen.core must not declare 'kern-subject-hmac-keys'"),
        ):
            with self.subTest(case=label), tempfile.TemporaryDirectory(prefix="nw-vk-dup-") as tmp:
                base = pathlib.Path(tmp)
                (base / "installationen").mkdir()
                (base / "konten").mkdir()
                (base / "external-secrets" / "eingabe").mkdir(parents=True)
                shutil.copy2(HERE / "harbor.yaml", base / "installationen" / "harbor.yaml")
                shutil.copy2(HERE.parent / "konten" / "999988887777.yaml", base / "konten" / "999988887777.yaml")
                (base / "external-secrets" / "eingabe" / "harbor.yaml").write_text(
                    "installation: harbor\n" + body,
                    encoding="utf-8",
                )
                found = check.manifest_findings([base / "installationen" / "harbor.yaml"], SCHEMA)
                self.assertEqual(len(found), 1, found)
                self.assertIn(want, found[0])

    def test_spec_core_forbidden_on_disposable_rebuild(self):
        def add_core_rebuild(spec):
            spec["wiederaufbauVon"] = "nordwind"
            spec.pop("namen", None)
            spec.pop("registry", None)
            spec.pop("trustDomain", None)
            spec["core"] = sample_core()
        one(self, add_core_rebuild, "has no spec.core")

    def test_spec_core_admits_1_35_after_native_kernel_placement(self):
        # nexus-kernel 0.2.2 places pods natively without MutatingAdmissionPolicy, so Kubernetes 1.35 is admitted again.
        def core_on_1_35(spec):
            spec["core"] = sample_core()
            spec["kubernetes"]["minor"] = "1.35"
            spec["kubernetes"]["nodeRelease"] = "1.35.9-20261112"
        self.assertEqual(findings(core_on_1_35), [])

    def test_models_auth_and_external_secrets_dual_writer_enforced(self):
        import shutil
        import tempfile
        from unittest import mock

        def valid_models(spec):
            spec["core"] = sample_core()
            spec["core"]["models"] = {
                "maxRequestBytes": 2097152,
                "hosted": {
                    "provider": "hosted-example",
                    "host": "api.models.example.org",
                    "port": 443,
                    "tls": True,
                    "maxTokens": 8192,
                    "auth": {"secretName": "hosted-api-key", "key": "Authorization"},
                },
                "selfHosted": {
                    "provider": "vllm-example",
                    "host": "vllm.inference.svc.cluster.local",
                    "port": 8000,
                    "tls": False,
                    "auth": {"none": True},
                },
            }

        # Pinned layer b7dbe6fd (charts/installation 0.1.6) isolates core-gateway under AppProject/workspace-gateway
        # alongside installation.budgets, so auth.secretName is admitted directly against the pinned schema.
        self.assertTrue(check.layer_schema_supports_gateway_appproject())
        self.assertEqual(findings(valid_models), [])

        def self_hosted_none_only(spec):
            spec["core"] = sample_core()
            spec["core"]["models"] = {
                "selfHosted": {
                    "host": "vllm.inference.svc.cluster.local",
                    "port": 8000,
                    "tls": False,
                    "auth": {"none": True},
                },
            }
        self.assertEqual(findings(self_hosted_none_only), [])

        # R1 regression guard: against a pre-0.1.6 layer schema (lacking installation.budgets / AppProject/workspace-gateway),
        # auth.secretName is refused fail-closed on both hosted and selfHosted while auth.none: true stays admitted.
        pre_gw_schema = json.loads(check.LAYER_SCHEMA.read_text(encoding="utf-8"))
        pre_gw_schema["properties"]["installation"]["properties"].pop("budgets", None)
        with tempfile.TemporaryDirectory(prefix="nw-pre-gw-schema-") as schema_tmp:
            pre_gw_path = pathlib.Path(schema_tmp) / "installation.schema.json"
            pre_gw_path.write_text(json.dumps(pre_gw_schema), encoding="utf-8")
            with mock.patch.object(check, "LAYER_SCHEMA", pre_gw_path):
                self.assertFalse(check.layer_schema_supports_gateway_appproject())
                one(self, valid_models, "isolates core-gateway under AppProject/workspace-gateway")
                self.assertEqual(findings(self_hosted_none_only), [])

                def self_hosted_secret_at_old_pin(spec):
                    spec["core"] = sample_core()
                    spec["core"]["models"] = {
                        "selfHosted": {
                            "host": "vllm.inference.svc.cluster.local",
                            "port": 8000,
                            "tls": False,
                            "auth": {"secretName": "vllm-key"},
                        },
                    }
                one(self, self_hosted_secret_at_old_pin, "isolates core-gateway under AppProject/workspace-gateway")

        # R3: Stream name 'unzugeordnet' is reserved for ledger attribution and refused in spec.identity.streams.
        def reserved_unzugeordnet_stream(spec):
            spec["identity"]["streams"] = ["alpha", "unzugeordnet"]
        one(self, reserved_unzugeordnet_stream, "reserved ledger sentinel 'unzugeordnet'")

        # SF4: schema_findings recurses into oneOf branches and catches missing x-wirkung on object properties.
        bad_one_of_schema = {
            "properties": {
                "sample": {
                    "description": "sample field",
                    "x-optional": True,
                    "x-wirkung": {"kosten": "none", "riskClass": 2, "aenderbar": "jederzeit"},
                    "oneOf": [
                        {
                            "type": "object",
                            "required": ["a"],
                            "properties": {
                                "a": {"description": "branch prop", "type": "string", "pattern": "^x$"},
                            },
                        },
                    ],
                },
            },
        }
        self.assertTrue(
            any("$.sample[oneOf:0].a: x-wirkung missing" in f for f in check.schema_findings(bad_one_of_schema)),
            check.schema_findings(bad_one_of_schema),
        )

        # Schema, TLS, and ESO dual-writer guards directly on the pinned b7dbe6fd schema.
        def hosted_missing_auth(spec):
            valid_models(spec)
            spec["core"]["models"]["hosted"].pop("auth")
        one(self, hosted_missing_auth, "missing property 'auth'")

        def self_hosted_mix_none_and_secret(spec):
            valid_models(spec)
            spec["core"]["models"]["selfHosted"]["auth"] = {"none": True, "secretName": "vllm-key"}
        one(self, self_hosted_mix_none_and_secret, "$.spec.core.models.selfHosted.auth")

        def self_hosted_empty_auth(spec):
            valid_models(spec)
            spec["core"]["models"]["selfHosted"]["auth"] = {}
        one(self, self_hosted_empty_auth, "$.spec.core.models.selfHosted.auth")

        def external_tls_false_with_auth(spec):
            spec["core"] = sample_core()
            spec["core"]["models"] = {
                "hosted": {"host": "api.models.example.org", "port": 443, "tls": False, "auth": {"secretName": "k"}},
            }
        one(self, external_tls_false_with_auth, "refuses tls=false with auth.secretName on external host")

        # MF4 + Round 2 MF1: in-cluster (.svc[.cluster.local]), malformed .svc/.local, non-canonical hostnames,
        # and 2-label <svc>.<ns> short K8s service names targeting reserved/controller/stream/adapter/scheduler namespaces
        # must all fail closed.
        for m_key in ("hosted", "selfHosted"):
            for bad_ns in ("zentrale", "core", "core-gateway", "kube-system", "observability", "spire", "kosten", "ws-ctrl", "stream-alpha", "adapter-ent", "scheduler-tick"):
                for host_val in (f"svc.{bad_ns}.svc.cluster.local", f"svc.{bad_ns}.svc", f"svc.{bad_ns}"):
                    def forbidden_model_ns(spec, key=m_key, host=host_val):
                        spec["core"] = sample_core()
                        entry = {"host": host, "port": 8000, "tls": False}
                        entry["auth"] = {"secretName": "k"} if key == "hosted" else {"none": True}
                        spec["core"]["models"] = {key: entry}
                    with self.subTest(m_key=m_key, host=host_val):
                        self.assertTrue(
                            any("must not target reserved host, controller, stream, adapter, or scheduler namespace" in f for f in findings(forbidden_model_ns)),
                            findings(forbidden_model_ns),
                        )
            for bad_host in ("svc.core.SVC", "svc.core.svc.cluster.local.", "svc.core.svc ", "bad.local", "bad.cluster.local", "127.0.0.1", "192.0.2.1", "svc.123"):
                def non_canonical_host(spec, key=m_key, host=bad_host):
                    spec["core"] = sample_core()
                    entry = {"host": host, "port": 8000, "tls": False}
                    entry["auth"] = {"secretName": "k"} if key == "hosted" else {"none": True}
                    spec["core"]["models"] = {key: entry}
                with self.subTest(m_key=m_key, bad_host=bad_host):
                    res_f = findings(non_canonical_host)
                    self.assertTrue(res_f, f"expected refusal for {bad_host}")

        for label, body, want in (
            ("missing-core-gateway", "namensraeume:\n  core:\n    - forge-token\n", "namensraeume must include 'core-gateway'"),
            ("dup-namensraeume", "namensraeume:\n  core:\n    - forge-token\n  core-gateway:\n    - hosted-api-key\n", "namensraeume.core-gateway must not declare 'hosted-api-key'"),
            ("dup-uebernahme", "namensraeume:\n  core:\n    - forge-token\n  core-gateway: []\nuebernahme:\n  core-gateway:\n    - hosted-api-key\n", "uebernahme.core-gateway must not declare 'hosted-api-key'"),
        ):
            with self.subTest(case=label), tempfile.TemporaryDirectory(prefix="nw-model-es-") as tmp:
                base = pathlib.Path(tmp)
                (base / "installationen").mkdir()
                (base / "konten").mkdir()
                (base / "external-secrets" / "eingabe").mkdir(parents=True)
                shutil.copy2(HERE.parent / "konten" / "999988887777.yaml", base / "konten" / "999988887777.yaml")
                harbor_text = (HERE / "harbor.yaml").read_text(encoding="utf-8")
                harbor_text += (
                    "    models:\n"
                    "      hosted:\n"
                    "        host: api.models.example.org\n"
                    "        port: 443\n"
                    "        auth:\n"
                    "          secretName: hosted-api-key\n"
                )
                (base / "installationen" / "harbor.yaml").write_text(harbor_text, encoding="utf-8")
                (base / "external-secrets" / "eingabe" / "harbor.yaml").write_text("installation: harbor\n" + body, encoding="utf-8")
                found = check.manifest_findings([base / "installationen" / "harbor.yaml"], SCHEMA)
                self.assertEqual(len(found), 1, found)
                self.assertIn(want, found[0])

    def test_models_formats_max_tokens_and_systemone_validated(self):
        import shutil
        from unittest import mock

        def with_models(models_cfg):
            def _apply(spec):
                spec["core"] = sample_core()
                spec["core"]["models"] = copy.deepcopy(models_cfg)
            return _apply

        base_hosted = {
            "provider": "hosted-example",
            "host": "api.models.example.org",
            "port": 443,
            "tls": True,
            "auth": {"secretName": "hosted-api-key"},
        }
        base_self = {
            "provider": "vllm-example",
            "host": "vllm.inference.svc.cluster.local",
            "port": 8000,
            "tls": False,
            "auth": {"none": True},
        }
        base_sysone_in_cluster = {
            "provider": "judge-local",
            "host": "judge.routing.svc.cluster.local",
            "port": 8080,
            "tls": False,
            "auth": {"none": True},
        }
        base_sysone_external = {
            "provider": "judge-remote",
            "host": "judge.models.example.org",
            "port": 443,
            "tls": True,
            "auth": {"secretName": "systemone-api-key", "key": "Authorization"},
        }

        # Valid format combinations (with and without maxTokens) + optional dedicated systemOne backend.
        for valid_cfg in (
            {"hosted": {**base_hosted}},
            {"hosted": {**base_hosted, "formats": ["Completions"], "maxTokens": 8192}},
            {"hosted": {**base_hosted, "formats": ["Responses"]}},
            {"hosted": {**base_hosted, "formats": ["Completions", "Messages"], "maxTokens": 4096}},
            {"hosted": {**base_hosted, "formats": ["Completions", "Responses"]}},
            {"hosted": {**base_hosted, "formats": ["Completions", "Responses", "Messages", "SystemOne"]}},
            {"selfHosted": {**base_self, "formats": ["Completions", "Responses", "SystemOne"]}},
            {"selfHosted": {**base_self, "formats": ["Responses"]}},
            {"hosted": {**base_hosted, "formats": ["Completions", "Responses"]}, "systemOne": base_sysone_in_cluster},
            {"hosted": {**base_hosted, "formats": ["Completions", "Responses"]}, "systemOne": base_sysone_external},
            # Reusing secretName with matching effective key (omitted default Authorization vs explicit Authorization) is admitted.
            {
                "hosted": {**base_hosted, "auth": {"secretName": "shared-api-key"}},
                "systemOne": {**base_sysone_external, "auth": {"secretName": "shared-api-key", "key": "Authorization"}},
            },
        ):
            with self.subTest(valid_cfg=valid_cfg):
                self.assertEqual(findings(with_models(valid_cfg)), [])

        # Invalid, empty, duplicate, wrong-case, or oversized formats fail closed on both hosted and selfHosted.
        for m_key, base_entry in (("hosted", base_hosted), ("selfHosted", base_self)):
            for bad_formats in (
                [],
                ["Unknown"],
                ["responses"],
                ["Completions", "Completions"],
                "Responses",
            ):
                with self.subTest(m_key=m_key, bad_formats=bad_formats):
                    one(self, with_models({m_key: {**base_entry, "formats": bad_formats}}), f"$.spec.core.models.{m_key}.formats")
            oversized = findings(with_models({m_key: {**base_entry, "formats": ["Completions", "Responses", "Messages", "SystemOne", "Embeddings"]}}))
            self.assertTrue(any(f"$.spec.core.models.{m_key}.formats: maxItems" in f for f in oversized), oversized)

        # maxTokens cannot combine with Responses or SystemOne (fail closed; allowed strictly on Completions/Messages).
        for m_key, base_entry in (("hosted", base_hosted), ("selfHosted", base_self)):
            for bad_combo in (
                ["Responses"],
                ["Completions", "Responses"],
                ["Responses", "Messages"],
                ["SystemOne"],
                ["Completions", "Responses", "SystemOne"],
            ):
                with self.subTest(m_key=m_key, bad_combo=bad_combo):
                    one(
                        self,
                        with_models({m_key: {**base_entry, "formats": bad_combo, "maxTokens": 4096}}),
                        f"spec.core.models.{m_key}.maxTokens cannot be combined with formats",
                    )

        # Reusing auth.secretName with conflicting auth.key across {hosted,selfHosted,systemOne} fails closed (eso.yaml parity).
        one(
            self,
            with_models({
                "hosted": {**base_hosted, "auth": {"secretName": "shared-api-key"}},
                "systemOne": {**base_sysone_external, "auth": {"secretName": "shared-api-key", "key": "api-key"}},
            }),
            "reuses secretName 'shared-api-key' with conflicting keys ('Authorization' vs 'api-key')",
        )
        one(
            self,
            with_models({
                "hosted": {**base_hosted, "auth": {"secretName": "shared-api-key", "key": "key-a"}},
                "selfHosted": {**base_self, "auth": {"secretName": "shared-api-key", "key": "key-b"}},
            }),
            "reuses secretName 'shared-api-key' with conflicting keys ('key-a' vs 'key-b')",
        )

        # Dedicated systemOne auth, TLS, host/namespace, layer-pin, and ESO dual-writer guards.
        one(self, with_models({"systemOne": {"host": "judge.models.example.org", "port": 443}}), "missing property 'auth'")
        one(self, with_models({"systemOne": {**base_sysone_external, "auth": {}}}), "$.spec.core.models.systemOne.auth")
        one(self, with_models({"systemOne": {**base_sysone_external, "auth": {"none": True, "secretName": "k"}}}), "$.spec.core.models.systemOne.auth")
        one(self, with_models({"systemOne": {**base_sysone_external, "tls": False}}), "refuses tls=false with auth.secretName on external host")
        one(self, with_models({"systemOne": {**base_sysone_in_cluster, "maxTokens": 100}}), "additional properties 'maxTokens' not allowed")
        one(self, with_models({"systemOne": {**base_sysone_in_cluster, "formats": ["SystemOne"]}}), "additional properties 'formats' not allowed")
        for bad_ns in ("core", "core-gateway", "rule-store", "ws-ctrl", "stream-alpha", "adapter-ent", "scheduler-tick"):
            for host_val in (f"judge.{bad_ns}.svc.cluster.local", f"judge.{bad_ns}.svc", f"judge.{bad_ns}"):
                with self.subTest(host_val=host_val):
                    found = findings(with_models({"systemOne": {**base_sysone_in_cluster, "host": host_val}}))
                    self.assertTrue(
                        any("must not target reserved host, controller, stream, adapter, or scheduler namespace" in f for f in found),
                        found,
                    )

        pre_gw_schema = json.loads(check.LAYER_SCHEMA.read_text(encoding="utf-8"))
        pre_gw_schema["properties"]["installation"]["properties"].pop("budgets", None)
        with tempfile.TemporaryDirectory(prefix="nw-pre-gw-sysone-") as schema_tmp:
            pre_gw_path = pathlib.Path(schema_tmp) / "installation.schema.json"
            pre_gw_path.write_text(json.dumps(pre_gw_schema), encoding="utf-8")
            with mock.patch.object(check, "LAYER_SCHEMA", pre_gw_path):
                one(self, with_models({"systemOne": base_sysone_external}), "isolates core-gateway under AppProject/workspace-gateway")
                self.assertEqual(findings(with_models({"systemOne": base_sysone_in_cluster})), [])

        for label, body, want in (
            ("sysone-missing-core-gateway", "namensraeume:\n  core:\n    - forge-token\n", "namensraeume must include 'core-gateway'"),
            ("sysone-dup-namensraeume", "namensraeume:\n  core:\n    - forge-token\n  core-gateway:\n    - systemone-api-key\n", "namensraeume.core-gateway must not declare 'systemone-api-key'"),
        ):
            with self.subTest(case=label), tempfile.TemporaryDirectory(prefix="nw-sysone-es-") as tmp:
                base = pathlib.Path(tmp)
                (base / "installationen").mkdir()
                (base / "konten").mkdir()
                (base / "external-secrets" / "eingabe").mkdir(parents=True)
                shutil.copy2(HERE.parent / "konten" / "999988887777.yaml", base / "konten" / "999988887777.yaml")
                harbor_text = (HERE / "harbor.yaml").read_text(encoding="utf-8")
                harbor_text += (
                    "    models:\n"
                    "      systemOne:\n"
                    "        host: judge.models.example.org\n"
                    "        port: 443\n"
                    "        auth:\n"
                    "          secretName: systemone-api-key\n"
                )
                (base / "installationen" / "harbor.yaml").write_text(harbor_text, encoding="utf-8")
                (base / "external-secrets" / "eingabe" / "harbor.yaml").write_text("installation: harbor\n" + body, encoding="utf-8")
                found = check.manifest_findings([base / "installationen" / "harbor.yaml"], SCHEMA)
                self.assertEqual(len(found), 1, found)
                self.assertIn(want, found[0])

    def test_workspaces_budgets_and_core_token_cap_validated(self):
        # Default spendConfigMap (kosten/workspace-epic-spend) passes when spec.kosten is set (nordwind has spec.kosten).
        self.assertEqual(findings(lambda spec: spec["workspaces"].update(budgets={"required": True})), [])
        self.assertEqual(
            findings(lambda spec: spec["workspaces"].update(budgets={
                "required": False,
                "spendConfigMap": {"namespace": "kosten", "name": "workspace-epic-spend"},
            })),
            [],
        )

        # Default spendConfigMap without spec.kosten fails closed; custom non-kosten spendConfigMap is admitted.
        def budgets_without_kosten(spec):
            spec.pop("kosten", None)
            spec["workspaces"]["budgets"] = {"required": True}
        one(self, budgets_without_kosten, "requires spec.kosten to populate mtd.json")

        def budgets_custom_cm_without_kosten(spec):
            spec.pop("kosten", None)
            spec["workspaces"]["budgets"] = {
                "required": True,
                "spendConfigMap": {"namespace": "finance", "name": "epic-spend"},
            }
        self.assertEqual(findings(budgets_custom_cm_without_kosten), [])

        # Schema rejects missing required boolean or invalid spendConfigMap namespace.
        one(self, lambda spec: spec["workspaces"].update(budgets={}), "missing property 'required'")
        one(
            self,
            lambda spec: spec["workspaces"].update(budgets={"required": True, "spendConfigMap": {"namespace": "Bad_NS"}}),
            "$.spec.workspaces.budgets.spendConfigMap.namespace",
        )

        # modelTokensPerDay > uint32 max fails closed when spec.core is set (charts/installation 0.1.6 / D22).
        def oversized_core_tokens(spec):
            spec["core"] = sample_core()
            spec["workspaces"]["modelTokensPerDay"] = 4294967296
        one(self, oversized_core_tokens, "exceeds uint32 max 4294967295")

    def test_kosten_price_table_fx_and_provider_invoices_validated(self):
        base_kosten = {
            "abbild": "sha256:" + "c" * 64,
            "zeitplan": "15 6 * * *",
            "waehrung": "EUR",
            "wechselkurs": {"von": "USD", "nach": "EUR", "kurs": 0.92, "quelle": "ECB ref", "datum": "2026-11-01"},
            "preise": {
                "waehrung": "USD",
                "modelle": {
                    "fixture-fast": {"inputNano": 300, "cachedInputNano": 30, "outputNano": 500, "quelle": "fixture price page", "datum": "2026-11-01"},
                },
            },
            "providerRechnungen": [
                {"monat": "2026-11", "provider": "hosted", "waehrung": "USD", "betrag": "12.50", "quelle": "invoice", "datum": "2026-12-01"},
            ],
        }
        self.assertEqual(findings(lambda spec: spec.update(kosten=copy.deepcopy(base_kosten))), [])

        def fx_same_ccy(spec):
            k = copy.deepcopy(base_kosten)
            k["wechselkurs"] = {**k["wechselkurs"], "von": "USD", "nach": "USD"}
            spec["kosten"] = k
        self.assertTrue(any("von and nach must differ" in f for f in findings(fx_same_ccy)))

        def price_ccy_missing_fx(spec):
            k = copy.deepcopy(base_kosten)
            k.pop("wechselkurs")
            spec["kosten"] = k
        one(self, price_ccy_missing_fx, "without matching spec.kosten.wechselkurs")

        def bad_price_date(spec):
            k = copy.deepcopy(base_kosten)
            k["preise"]["modelle"]["fixture-fast"]["datum"] = "2026-02-31"
            spec["kosten"] = k
        one(self, bad_price_date, "not a valid calendar date")

        def dup_provider_invoice(spec):
            k = copy.deepcopy(base_kosten)
            k["providerRechnungen"].append(copy.deepcopy(k["providerRechnungen"][0]))
            spec["kosten"] = k
        one(self, dup_provider_invoice, "duplicates (2026-11, hosted)")

        # M7: effective-dated wechselkurs & preise schedules pass with distinct dates and fail on duplicate dates.
        def effective_dated_schedules(spec):
            k = copy.deepcopy(base_kosten)
            k["wechselkurs"] = [
                {"von": "USD", "nach": "EUR", "kurs": 0.90, "quelle": "ECB Nov 1", "datum": "2026-11-01"},
                {"von": "USD", "nach": "EUR", "kurs": 0.95, "quelle": "ECB Nov 20", "datum": "2026-11-20"},
            ]
            k["preise"]["modelle"]["fixture-fast"] = [
                {"inputNano": 300, "cachedInputNano": 6, "outputNano": 1200, "quelle": "p1", "datum": "2026-11-02"},
                {"inputNano": 400, "cachedInputNano": 10, "outputNano": 1500, "quelle": "p2", "datum": "2026-11-20"},
            ]
            spec["kosten"] = k
        self.assertEqual(findings(effective_dated_schedules), [])

        def dup_price_date(spec):
            k = copy.deepcopy(base_kosten)
            k["preise"]["modelle"]["fixture-fast"] = [
                {"inputNano": 300, "cachedInputNano": 6, "outputNano": 1200, "quelle": "p1", "datum": "2026-11-02"},
                {"inputNano": 400, "cachedInputNano": 10, "outputNano": 1500, "quelle": "p2", "datum": "2026-11-02"},
            ]
            spec["kosten"] = k
        one(self, dup_price_date, "duplicates effective date '2026-11-02'")

    def test_kosten_api_validated(self):
        # Absent or enabled: false passes cleanly (zero drift).
        self.assertEqual(findings(lambda s: s["kosten"].update(api={"enabled": False})), [])
        # enabled: true with declared stream, default/custom werkbankNamespace, and valid replicas on bau passes.
        self.assertEqual(
            findings(lambda s: s["kosten"].update(api={"enabled": True, "stream": "alpha"})),
            [],
        )
        self.assertEqual(
            findings(lambda s: s["kosten"].update(api={"enabled": True, "stream": "alpha", "werkbankNamespace": "werkbank", "replicas": 2})),
            [],
        )
        # prod requires replicas >= 2; replicas: 1 fails closed, replicas: 2 passes.
        one(
            self,
            lambda s: (s.update(typ="prod"), s["kosten"].update(api={"enabled": True, "stream": "alpha", "replicas": 1})),
            "spec.kosten.api.replicas (1) must be >= 2 when spec.typ is 'prod'",
        )
        self.assertEqual(
            findings(lambda s: (s.update(typ="prod"), s["kosten"].update(api={"enabled": True, "stream": "alpha", "replicas": 2}))),
            [],
        )
        # Missing stream when enabled: true fails schema if/then.
        one(self, lambda s: s["kosten"].update(api={"enabled": True}), "missing property 'stream'")
        # Undeclared stream fails check.py.
        one(
            self,
            lambda s: s["kosten"].update(api={"enabled": True, "stream": "beta"}),
            "spec.kosten.api.stream ('beta') is not declared in spec.identity.streams",
        )
        # Reserved unzugeordnet stream and kube-system werkbankNamespace fail closed.
        unzug = findings(lambda s: s["kosten"].update(api={"enabled": True, "stream": "unzugeordnet"}))
        self.assertTrue(any("spec.kosten.api.stream" in f for f in unzug), unzug)
        ks_ns = findings(lambda s: s["kosten"].update(api={"enabled": True, "stream": "alpha", "werkbankNamespace": "kube-system"}))
        self.assertTrue(any("werkbankNamespace" in f for f in ks_ns), ks_ns)
        # Zero abbild digest refused when api.enabled: true.
        one(
            self,
            lambda s: s["kosten"].update(abbild="sha256:" + "0" * 64, api={"enabled": True, "stream": "alpha"}),
            "spec.kosten.abbild must be a non-zero sha256 digest",
        )
        # replicas outside 1..4 and unknown keys fail schema.
        one(self, lambda s: s["kosten"].update(api={"enabled": True, "stream": "alpha", "replicas": 5}), "$.spec.kosten.api.replicas")
        one(self, lambda s: s["kosten"].update(api={"enabled": True, "stream": "alpha", "extra": 1}), "additional properties 'extra' not allowed")

    def test_schema_pg_rds_adapter_validation(self):
        import shutil
        import tempfile
        from unittest import mock

        self.assertEqual(check.schema_findings(SCHEMA), [])
        # Pinned layer schema (b7dbe6fd) includes charts/adapter 0.2.0 + A9 + ResourceQuota for schema-pg-rds.
        self.assertTrue(check.layer_schema_supports_schema_pg_rds())
        pin7 = check.layer_pin_commit()[:7]

        valid_rds = {
            "ready": False,
            "image": {"tag": "0.1.0", "digest": "sha256:" + "e" * 64},
            "schemaConfigMap": "enterprise-schema-bundle",
            "schemaFile": "schema-bundle.json",
            "catalogConfigMap": "enterprise-catalog-bundle",
            "catalogFile": "catalog.json",
            "bundleRevision": "2026-11-26-r1",
            "sealKeyVersion": 1,
            "assertionKeyVersion": 1,
            "migrationDeadlineSeconds": 240,
            "catalogSyncDeadlineSeconds": 240,
        }

        def add_rds_adapter(spec):
            spec["workspaces"]["installationReady"] = True
            spec["core"] = sample_core()
            spec["core"]["adapterChart"] = {"version": f"0.2.0-{pin7}", "digest": "sha256:" + "d" * 64}
            spec["core"]["adapters"] = [{
                "name": "enterprise-store",
                "port": 8443,
                "kind": "schema-pg-rds",
                "rds": copy.deepcopy(valid_rds),
            }]

        # M3 fail-closed guard: against an explicit pre-schema-pg-rds layer schema fixture, kind: schema-pg-rds is refused.
        pre_rds_schema = json.loads(check.LAYER_SCHEMA.read_text(encoding="utf-8"))
        pre_rds_schema["$defs"]["coreAdapterDeclared"]["properties"].pop("kind", None)
        with tempfile.TemporaryDirectory(prefix="nw-rds-layer-schema-") as schema_tmp:
            pre_rds_schema_path = pathlib.Path(schema_tmp) / "installation-pre-rds.schema.json"
            pre_rds_schema_path.write_text(json.dumps(pre_rds_schema), encoding="utf-8")
            with mock.patch.object(check, "LAYER_SCHEMA", pre_rds_schema_path):
                self.assertFalse(check.layer_schema_supports_schema_pg_rds())
                one(self, add_rds_adapter, "admits schema-pg-rds")

            # Live pinned b7dbe6fd layer schema admits kind: schema-pg-rds and enforces all positive & negative NIAC-1 checks.
            with self.subTest(schema="live-b7dbe6fd"):
                self.assertTrue(check.layer_schema_supports_schema_pg_rds())
                self.assertEqual(findings(add_rds_adapter), [])

                # Day-0 guard: kind: schema-pg-rds MUST be refused by BOTH JSON Schema and check.py whenever
                # spec.workspaces.installationReady is false or omitted (even with rds.ready: false), while
                # non-RDS adapters remain admitted during Pass 1 (installationReady: false).
                for label, mutate_ir in (
                    ("installationReady-false", lambda s: s["workspaces"].update(installationReady=False)),
                    ("installationReady-omitted", lambda s: s["workspaces"].pop("installationReady", None)),
                ):
                    with self.subTest(day0_guard=label):
                        doc_bad = check.parse_yaml((HERE / "nordwind.yaml").read_text(encoding="utf-8"))
                        add_rds_adapter(doc_bad["spec"])
                        mutate_ir(doc_bad["spec"])
                        schema_errs = check.validate_schema(copy.deepcopy(doc_bad))
                        self.assertTrue(schema_errs, f"schema must refuse {label}")
                        sem_errs = check.manifest_findings_of(doc_bad, "nordwind.yaml", None)
                        self.assertTrue(
                            any("kind 'schema-pg-rds' requires spec.workspaces.installationReady: true" in e for e in sem_errs),
                            sem_errs,
                        )

                def non_rds_allowed_on_day0(spec):
                    spec["workspaces"]["installationReady"] = False
                    spec["core"] = sample_core()
                    spec["core"]["adapterChart"] = {"version": f"0.2.0-{pin7}", "digest": "sha256:" + "d" * 64}
                    spec["core"]["adapters"] = [{"name": "enterprise-store", "port": 8443, "kind": "reference-pg"}]
                self.assertEqual(findings(non_rds_allowed_on_day0), [])

                for bad_ac_ver in ("0.1.0-48b7ffc", f"0.1.0-{pin7}", "0.2.0", "0.2.0-48b7ffc"):
                    with self.subTest(bad_adapter_chart_version=bad_ac_ver):
                        def bad_ac(spec, _ver=bad_ac_ver):
                            add_rds_adapter(spec)
                            spec["core"]["adapterChart"]["version"] = _ver
                        one(self, bad_ac, "spec.core.adapterChart.version")

                def ready_with_kernel_ready(spec):
                    add_rds_adapter(spec)
                    spec["core"].pop("keyList", None)
                    spec["core"]["kernelReady"] = True
                    spec["core"]["signer"] = {"kms": True, "key": "node-1"}
                    spec["core"]["adapters"][0]["rds"]["ready"] = True
                self.assertEqual(findings(ready_with_kernel_ready), [])

                def ready_without_kernel_ready(spec):
                    add_rds_adapter(spec)
                    spec["core"]["kernelReady"] = False
                    spec["core"]["adapters"][0]["rds"]["ready"] = True
                one(self, ready_without_kernel_ready, "rds.ready requires spec.core.kernelReady: true")

                def missing_rds_block(spec):
                    add_rds_adapter(spec)
                    spec["core"]["adapters"][0].pop("rds")
                one(self, missing_rds_block, "rds is required when kind is 'schema-pg-rds'")

                def rds_on_reference_pg(spec):
                    add_rds_adapter(spec)
                    spec["core"]["adapters"][0]["kind"] = "reference-pg"
                one(self, rds_on_reference_pg, "rds is only allowed when kind is 'schema-pg-rds'")

                def two_rds_adapters(spec):
                    add_rds_adapter(spec)
                    spec["core"]["adapters"].append({
                        "name": "enterprise-two",
                        "port": 8444,
                        "kind": "schema-pg-rds",
                        "rds": copy.deepcopy(valid_rds),
                    })
                one(self, two_rds_adapters, "at most one may target the shared RDS logical database enterprise")

                def too_long_rds_name(spec):
                    add_rds_adapter(spec)
                    spec["core"]["adapters"][0]["name"] = "a" * 33
                one(self, too_long_rds_name, "exceeds 32 chars")

                def old_pg_version(spec):
                    add_rds_adapter(spec)
                    spec["datenbank"]["version"] = "17.9"
                one(self, old_pg_version, "must be PostgreSQL 18 or newer")

                def deadline_sum_exceeds_540(spec):
                    add_rds_adapter(spec)
                    spec["core"]["adapters"][0]["rds"]["migrationDeadlineSeconds"] = 300
                    spec["core"]["adapters"][0]["rds"]["catalogSyncDeadlineSeconds"] = 300
                one(self, deadline_sum_exceeds_540, "exceeds 540s budget")

                def zero_image_digest(spec):
                    add_rds_adapter(spec)
                    spec["core"]["adapters"][0]["rds"]["image"]["digest"] = "sha256:" + "0" * 64
                one(self, zero_image_digest, "$.spec.core.adapters[0].rds.image.digest")

                def traversal_schema_file(spec):
                    add_rds_adapter(spec)
                    spec["core"]["adapters"][0]["rds"]["schemaFile"] = "..data"
                one(self, traversal_schema_file, "$.spec.core.adapters[0].rds.schemaFile")

                def oversized_seal_key_ver(spec):
                    add_rds_adapter(spec)
                    spec["core"]["adapters"][0]["rds"]["sealKeyVersion"] = 9007199254740992
                one(self, oversized_seal_key_ver, "$.spec.core.adapters[0].rds.sealKeyVersion")

                def oversized_assertion_key_ver(spec):
                    add_rds_adapter(spec)
                    spec["core"]["adapters"][0]["rds"]["assertionKeyVersion"] = 9007199254740992
                one(self, oversized_assertion_key_ver, "$.spec.core.adapters[0].rds.assertionKeyVersion")

                def zero_assertion_key_ver(spec):
                    add_rds_adapter(spec)
                    spec["core"]["adapters"][0]["rds"]["assertionKeyVersion"] = 0
                one(self, zero_assertion_key_ver, "$.spec.core.adapters[0].rds.assertionKeyVersion")

                # Issue #174: pin-gated domain-neutral wave-2 sync-bundles mode (catalogConfigMap without catalogFile),
                # catalogConfigMap != schemaConfigMap guard, 0-dataset minimal fixture, and legacy catalogFile guards.
                # Live repo PIN.json pins sync-bundles-capable 0.2.17-f029db9 (adapterSyncBundles: true).
                self.assertTrue(check.adapter_supports_sync_bundles())
                k_pin7 = json.loads(check.KERNEL_PIN.read_text(encoding="utf-8"))["commit"][:7]

                def sync_bundles_directory_mode_ok_on_live_pin(spec):
                    add_rds_adapter(spec)
                    rds = spec["core"]["adapters"][0]["rds"]
                    rds.pop("catalogFile")
                    rds["image"]["tag"] = f"0.2.17-{k_pin7}"
                self.assertEqual(findings(sync_bundles_directory_mode_ok_on_live_pin), [])

                def sync_bundles_same_schema_and_catalog_cm_refused(spec):
                    add_rds_adapter(spec)
                    rds = spec["core"]["adapters"][0]["rds"]
                    rds.pop("catalogFile")
                    rds["image"]["tag"] = f"0.2.17-{k_pin7}"
                    rds["catalogConfigMap"] = "enterprise-schema-bundle"
                one(self, sync_bundles_same_schema_and_catalog_cm_refused, "must differ from rds.schemaConfigMap in directory sync-bundles mode")

                def sync_bundles_stale_image_tag_refused(spec):
                    add_rds_adapter(spec)
                    spec["core"]["adapters"][0]["rds"].pop("catalogFile")
                one(self, sync_bundles_stale_image_tag_refused, f"must end with '-{k_pin7}'")

                # Legacy single-file mode keeps allowing catalogConfigMap == schemaConfigMap for backwards compatibility.
                def legacy_same_schema_and_catalog_cm_ok(spec):
                    add_rds_adapter(spec)
                    spec["core"]["adapters"][0]["rds"]["catalogConfigMap"] = "enterprise-schema-bundle"
                self.assertEqual(findings(legacy_same_schema_and_catalog_cm_ok), [])

                def zero_dataset_minimal_ok(spec):
                    add_rds_adapter(spec)
                    rds = spec["core"]["adapters"][0]["rds"]
                    rds.pop("catalogConfigMap")
                    rds.pop("catalogFile")
                self.assertEqual(findings(zero_dataset_minimal_ok), [])

                def traversal_catalog_file(spec):
                    add_rds_adapter(spec)
                    spec["core"]["adapters"][0]["rds"]["catalogFile"] = "..data"
                one(self, traversal_catalog_file, "$.spec.core.adapters[0].rds.catalogFile")

                def unknown_catalog_files_refused(spec):
                    add_rds_adapter(spec)
                    spec["core"]["adapters"][0]["rds"]["catalogFiles"] = ["a.json"]
                one(self, unknown_catalog_files_refused, "additional properties 'catalogFiles' not allowed")

                # Unpinned kernel-contract/PIN.json (without adapterSyncBundles: true) refuses directory sync-bundles fail-closed.
                unpinned_sb_doc = json.loads(check.KERNEL_PIN.read_text(encoding="utf-8"))
                unpinned_sb_doc.pop("adapterSyncBundles", None)
                unpinned_sb_path = pathlib.Path(schema_tmp) / "kernel-pin-no-sync-bundles.json"
                unpinned_sb_path.write_text(json.dumps(unpinned_sb_doc), encoding="utf-8")
                with mock.patch.object(check, "KERNEL_PIN", unpinned_sb_path):
                    self.assertFalse(check.adapter_supports_sync_bundles())

                    def sync_bundles_refused_before_pin(spec):
                        add_rds_adapter(spec)
                        spec["core"]["adapters"][0]["rds"].pop("catalogFile")
                    one(self, sync_bundles_refused_before_pin, "pins a sync-bundles-capable schema-pg-adapter image")

                # M2: external-secrets/eingabe/<inst>.yaml must declare adapter-<name> in namensraeume, ALL three DB
                # secrets in uebernahme (and never in namensraeume/erzeugen), and never declare enterprise-seal-key.
                with tempfile.TemporaryDirectory(prefix="nw-rds-es-") as tmp:
                    base = pathlib.Path(tmp)
                    (base / "installationen").mkdir()
                    (base / "konten").mkdir()
                    (base / "external-secrets" / "eingabe").mkdir(parents=True)
                    shutil.copy2(HERE.parent / "konten" / "999988887777.yaml", base / "konten" / "999988887777.yaml")
                    harbor_text = (
                        (HERE / "harbor.yaml")
                        .read_text(encoding="utf-8")
                        .replace("installationReady: false", "installationReady: true", 1)
                        .replace("kernelReady: false", "kernelReady: true", 1)
                    )
                    harbor_text += (
                        "    adapterChart:\n"
                        f"      version: 0.2.0-{pin7}\n"
                        f"      digest: sha256:{'d' * 64}\n"
                        "    adapters:\n"
                        "      - name: enterprise-store\n"
                        "        port: 8443\n"
                        "        kind: schema-pg-rds\n"
                        "        rds:\n"
                        "          image:\n"
                        "            tag: 0.1.0\n"
                        f"            digest: sha256:{'e' * 64}\n"
                        "          schemaConfigMap: enterprise-schema-bundle\n"
                    )
                    (base / "installationen" / "harbor.yaml").write_text(harbor_text, encoding="utf-8")

                    for label, body, want_parts in (
                        (
                            "missing-adapter-ns-and-uebernahme",
                            "namensraeume:\n  core:\n    - forge-token\n",
                            ("namensraeume must include 'adapter-enterprise-store'", "uebernahme.adapter-enterprise-store must include 'enterprise-owner-db'"),
                        ),
                        (
                            "missing-uebernahme-entries",
                            "namensraeume:\n  core:\n    - forge-token\n  adapter-enterprise-store: []\n",
                            ("uebernahme.adapter-enterprise-store must include 'enterprise-owner-db'", "uebernahme.adapter-enterprise-store must include 'enterprise-api-db'", "uebernahme.adapter-enterprise-store must include 'catalog-writer-db'"),
                        ),
                        (
                            "db-secret-in-namensraeume-container",
                            "namensraeume:\n  core:\n    - forge-token\n  adapter-enterprise-store:\n    - enterprise-owner-db\nuebernahme:\n  adapter-enterprise-store:\n    - enterprise-owner-db\n    - enterprise-api-db\n    - catalog-writer-db\n",
                            ("namensraeume.adapter-enterprise-store must not declare 'enterprise-owner-db'",),
                        ),
                        (
                            "seal-key-in-uebernahme",
                            "namensraeume:\n  core:\n    - forge-token\n  adapter-enterprise-store: []\nuebernahme:\n  adapter-enterprise-store:\n    - enterprise-owner-db\n    - enterprise-api-db\n    - catalog-writer-db\n    - enterprise-seal-key\n",
                            ("uebernahme.adapter-enterprise-store must not declare 'enterprise-seal-key'",),
                        ),
                        (
                            "assertion-keys-in-adapter-namensraeume",
                            "namensraeume:\n  core:\n    - forge-token\n  adapter-enterprise-store:\n    - enterprise-assertion-keys\nuebernahme:\n  adapter-enterprise-store:\n    - enterprise-owner-db\n    - enterprise-api-db\n    - catalog-writer-db\n",
                            ("namensraeume.adapter-enterprise-store must not declare 'enterprise-assertion-keys'",),
                        ),
                        (
                            "assertion-keys-in-core-namensraeume",
                            "namensraeume:\n  core:\n    - forge-token\n    - adapter-assertion-keys\n  adapter-enterprise-store: []\nuebernahme:\n  adapter-enterprise-store:\n    - enterprise-owner-db\n    - enterprise-api-db\n    - catalog-writer-db\n",
                            ("namensraeume.core must not declare 'adapter-assertion-keys'",),
                        ),
                    ):
                        with self.subTest(case=label):
                            (base / "external-secrets" / "eingabe" / "harbor.yaml").write_text(
                                "installation: harbor\n" + body, encoding="utf-8"
                            )
                            found = check.manifest_findings([base / "installationen" / "harbor.yaml"], SCHEMA)
                            self.assertTrue(found, label)
                            joined = "\n".join(found)
                            for part in want_parts:
                                self.assertIn(part, joined, f"{label}: missing {part!r} in {joined}")

                    (base / "external-secrets" / "eingabe" / "harbor.yaml").write_text(
                        "installation: harbor\n"
                        "namensraeume:\n"
                        "  core:\n"
                        "    - forge-token\n"
                        "  adapter-enterprise-store: []\n"
                        "uebernahme:\n"
                        "  adapter-enterprise-store:\n"
                        "    - enterprise-owner-db\n"
                        "    - enterprise-api-db\n"
                        "    - catalog-writer-db\n",
                        encoding="utf-8",
                    )
                    self.assertEqual(check.manifest_findings([base / "installationen" / "harbor.yaml"], SCHEMA), [])

    def test_non_stream_schedulers_pin_gates_and_validation(self):
        """Verify spec.core.schedulers[] and spec.core.schedulerChart fail-closed pin gates (layer schema +
        kernel installationAuthority) and all manifest/collision/adapter/Gate/SPIFFE/commit-tag guards (NIAC-2 / C3, Issue #120)."""
        import hashlib
        import tempfile
        from unittest import mock

        self.assertEqual(check.schema_findings(SCHEMA), [])
        pin7 = check.layer_pin_commit()[:7]

        def add_scheduler(spec, lifecycle="active"):
            spec["core"] = sample_core()
            spec["core"]["adapterChart"] = {"version": f"0.1.0-{pin7}", "digest": "sha256:" + "d" * 64}
            spec["core"]["adapters"] = [{"name": "enterprise-store", "port": 8443}]
            spec["core"]["schedulerChart"] = {"version": f"0.1.0-{pin7}", "digest": "sha256:" + "c" * 64}
            spec["core"]["schedulers"] = [{
                "name": "schedule-ticker",
                "lifecycle": lifecycle,
                "bindings": ["tick-binding"],
                "startCapabilities": ["tick-cap"],
                "adapters": [{"name": "enterprise-store", "port": 8443}],
            }]

        # Explicit fixed old-schema fixtures (SF1: independent of live PIN.json bumps).
        layer_old = json.loads(check.LAYER_SCHEMA.read_text(encoding="utf-8"))
        layer_old_core = layer_old["properties"]["installation"]["properties"]["core"]["properties"]
        layer_old_core.pop("schedulerRuntime", None)
        layer_old_core.pop("schedulers", None)

        layer_ext = copy.deepcopy(layer_old)
        layer_ext_core = layer_ext["properties"]["installation"]["properties"]["core"]["properties"]
        layer_ext_core["schedulerRuntime"] = {"type": "object"}
        layer_ext_core["schedulers"] = {"type": "array"}

        kernel_old = json.loads(check.KERNEL_SCHEMA.read_text(encoding="utf-8"))
        kernel_old["properties"].pop("installationAuthority", None)

        kernel_ext = copy.deepcopy(kernel_old)
        kernel_ext["properties"]["installationAuthority"] = {"type": "object"}

        with tempfile.TemporaryDirectory(prefix="nw-sched-gates-") as td:
            td_path = pathlib.Path(td)
            layer_old_path = td_path / "layer-old.schema.json"
            layer_old_path.write_text(json.dumps(layer_old), encoding="utf-8")
            layer_ext_path = td_path / "layer-ext.schema.json"
            layer_ext_path.write_text(json.dumps(layer_ext), encoding="utf-8")
            kernel_old_path = td_path / "kernel-old.schema.json"
            kernel_old_bytes = json.dumps(kernel_old).encode("utf-8")
            kernel_old_path.write_bytes(kernel_old_bytes)
            kernel_ext_path = td_path / "kernel-ext.schema.json"
            kernel_ext_bytes = json.dumps(kernel_ext).encode("utf-8")
            kernel_ext_path.write_bytes(kernel_ext_bytes)
            base_pin = json.loads(check.KERNEL_PIN.read_text(encoding="utf-8"))
            kernel_old_pin_path = td_path / "kernel-old.pin.json"
            kernel_old_pin_path.write_text(
                json.dumps({**base_pin, "files": {**base_pin["files"], "values.schema.json": hashlib.sha256(kernel_old_bytes).hexdigest()}}),
                encoding="utf-8",
            )
            kernel_ext_pin_path = td_path / "kernel-ext.pin.json"
            kernel_ext_pin_path.write_text(
                json.dumps({**base_pin, "files": {**base_pin["files"], "values.schema.json": hashlib.sha256(kernel_ext_bytes).hexdigest()}}),
                encoding="utf-8",
            )

            # Against pre-scheduler schemas, BOTH layer schema gate and kernel installationAuthority gate fire fail-closed.
            with (
                mock.patch.object(check, "LAYER_SCHEMA", layer_old_path),
                mock.patch.object(check, "KERNEL_SCHEMA", kernel_old_path),
                mock.patch.object(check, "KERNEL_PIN", kernel_old_pin_path),
            ):
                self.assertFalse(check.layer_schema_supports_core_schedulers())
                self.assertFalse(check.kernel_schema_supports_installation_authority())
                raw_findings = findings(add_scheduler)
                joined = "\n".join(raw_findings)
                self.assertIn("defines installation.core.schedulers and installation.core.schedulerRuntime", joined)
                self.assertIn("defines top-level installationAuthority", joined)

            # Extended layer schema + old kernel schema: disabled scheduler passes layer gate while active fails kernel gate.
            with (
                mock.patch.object(check, "LAYER_SCHEMA", layer_ext_path),
                mock.patch.object(check, "KERNEL_SCHEMA", kernel_old_path),
                mock.patch.object(check, "KERNEL_PIN", kernel_old_pin_path),
            ):
                self.assertTrue(check.layer_schema_supports_core_schedulers())
                self.assertFalse(check.kernel_schema_supports_installation_authority())
                self.assertEqual(findings(lambda s: add_scheduler(s, lifecycle="disabled")), [])
                one(self, add_scheduler, "defines top-level installationAuthority")

            with (
                mock.patch.object(check, "LAYER_SCHEMA", layer_ext_path),
                mock.patch.object(check, "KERNEL_SCHEMA", kernel_ext_path),
                mock.patch.object(check, "KERNEL_PIN", kernel_ext_pin_path),
            ):
                self.assertTrue(check.kernel_schema_supports_installation_authority())
                self.assertEqual(findings(add_scheduler), [])

                # MF2: publish.subjects and operatorCalls must refuse reserved scheduler SPIFFE IDs so disabled revocation holds.
                for bad_sched_spiffe in (
                    "spiffe://nordwind.example.org/scheduler",
                    "spiffe://nordwind.example.org/scheduler/schedule-ticker",
                ):
                    def pub_sched_spiffe(spec, subj=bad_sched_spiffe):
                        spec["core"] = sample_core()
                        spec["core"]["publish"] = {"chain": "authority/blobs", "task": "betrieb", "max": 64, "subjects": [subj]}
                    with self.subTest(publish_subj=bad_sched_spiffe):
                        one(self, pub_sched_spiffe, "reserved scheduler SPIFFE ID")

                    def ops_sched_spiffe(spec, subj=bad_sched_spiffe):
                        spec["core"] = sample_core()
                        spec["core"]["operatorCalls"] = [{"subject": subj, "call": "checkpoint"}]
                    with self.subTest(ops_subj=bad_sched_spiffe):
                        one(self, ops_sched_spiffe, "reserved scheduler SPIFFE ID")

                # SF3: schedulerChart.version and adapterChart.version must carry -<PIN.json commit[:7]> when schedulers are enabled.
                def stale_scheduler_chart_ver(spec):
                    add_scheduler(spec)
                    spec["core"]["schedulerChart"]["version"] = "0.1.0"
                one(self, stale_scheduler_chart_ver, f"must end with -{pin7}")

                def stale_adapter_chart_ver(spec):
                    add_scheduler(spec)
                    spec["core"]["adapterChart"]["version"] = "0.1.0"
                one(self, stale_adapter_chart_ver, f"must end with -{pin7} when spec.core.schedulers is non-empty")

                def missing_chart(spec):
                    add_scheduler(spec)
                    spec["core"].pop("schedulerChart")
                one(self, missing_chart, "spec.core.schedulerChart is required when spec.core.schedulers is non-empty")

                def dup_name(spec):
                    add_scheduler(spec)
                    spec["core"]["schedulers"].append(copy.deepcopy(spec["core"]["schedulers"][0]))
                self.assertTrue(any("unique" in f or "duplicated" in f for f in findings(dup_name)))

                def reserved_name(spec):
                    add_scheduler(spec)
                    spec["core"]["schedulers"][0]["name"] = "core"
                one(self, reserved_name, "collides with a reserved host namespace")

                def stream_collision(spec):
                    add_scheduler(spec)
                    spec["core"]["schedulers"][0]["name"] = "alpha"
                one(self, stream_collision, "collides with Stream")

                def adapter_collision(spec):
                    add_scheduler(spec)
                    spec["core"]["schedulers"][0]["name"] = "enterprise-store"
                one(self, adapter_collision, "collides with binding adapter")

                def undeclared_adapter(spec):
                    add_scheduler(spec)
                    spec["core"]["schedulers"][0]["adapters"] = [{"name": "missing-adapter", "port": 8443}]
                one(self, undeclared_adapter, "targets undeclared adapter")

                def mismatched_port(spec):
                    add_scheduler(spec)
                    spec["core"]["schedulers"][0]["adapters"] = [{"name": "enterprise-store", "port": 9443}]
                one(self, mismatched_port, "mismatches declared port")

                def reserved_spiffe_path(spec):
                    add_scheduler(spec)
                    spec["core"]["kernelPath"] = "scheduler/kernel"
                one(self, reserved_spiffe_path, "reserved scheduler/ SPIFFE path")

                def ctrl_ns_scheduler_prefix(spec):
                    add_scheduler(spec)
                    spec["workspaces"]["controller"]["namespace"] = "scheduler-ctrl"
                self.assertTrue(any("$.spec.workspaces.controller.namespace" in f for f in findings(ctrl_ns_scheduler_prefix)))

                def weakened_gate_class(spec):
                    add_scheduler(spec)
                    bundle = {
                        "classes": {
                            "adapters/*/adapter.yaml": 3,
                            "adapters/*/binding.json": 2,
                            "adapters/*/keys.json": 2,
                            "budgets.yaml": 3,
                            "enterprise/*": 3,
                            "installation.yaml": 3,
                            "kernel/enterprise.generated.yaml": 2,
                            "schedulers/*/scheduler.yaml": 2,
                            "tombstones.yaml": 3,
                        },
                        "names": {"evidenz.befugnis.grant": "int", "evidenz.code.approved": "int"},
                        "required": {"authority": ["authority-no-grant"], "code": ["code-peer-approvals"]},
                        "rules": [
                            {"name": "code-peer-approvals", "gilt": 'art == "code"', "regel": "evidenz.code.approved >= 1", "meldung": "ok"},
                            {"name": "authority-no-grant", "gilt": 'art == "authority"', "regel": "evidenz.befugnis.grant == 0", "meldung": "ok"},
                        ],
                    }
                    spec["core"]["gate"] = {
                        "digest": "sha256:" + hashlib.sha256(check._canonical_json_bytes(bundle)).hexdigest(),
                        "rules": bundle,
                    }
                one(self, weakened_gate_class, "schedulers/*/scheduler.yaml")

                # Round 2 MF2: enforce WS#154 bounds (<= 32 schedulers, <= 16 bindings, <= 16 startCapabilities, <= 32 dataClasses).
                def too_many_schedulers(spec):
                    add_scheduler(spec)
                    spec["core"]["schedulers"] = [
                        {
                            "name": f"sched-{i:02d}",
                            "bindings": [f"b-{i}"],
                            "startCapabilities": [f"c-{i}"],
                            "adapters": [{"name": "enterprise-store", "port": 8443}],
                        }
                        for i in range(33)
                    ]
                one(self, too_many_schedulers, "$.spec.core.schedulers")

                def too_many_bindings(spec):
                    add_scheduler(spec)
                    spec["core"]["schedulers"][0]["bindings"] = [f"b-{i}" for i in range(17)]
                one(self, too_many_bindings, "$.spec.core.schedulers[0].bindings")

                def too_many_start_caps(spec):
                    add_scheduler(spec)
                    spec["core"]["schedulers"][0]["startCapabilities"] = [f"c-{i}" for i in range(17)]
                one(self, too_many_start_caps, "$.spec.core.schedulers[0].startCapabilities")

                # Scheduler projectCapabilities + readBindings admitted on live b7dbe6fd schema, refused when schema lacks them.
                self.assertTrue(check.layer_schema_supports_scheduler_project_capabilities())
                def with_proj_and_read(spec):
                    add_scheduler(spec)
                    spec["core"]["schedulers"][0]["readBindings"] = ["read-a"]
                    spec["core"]["schedulers"][0]["projectCapabilities"] = ["proj-a"]
                self.assertEqual(findings(with_proj_and_read), [])
                with mock.patch.object(check, "layer_schema_supports_scheduler_project_capabilities", return_value=False):
                    one(self, with_proj_and_read, "coreScheduler.properties.{readBindings,projectCapabilities}")
                with mock.patch.object(check, "layer_schema_supports_scheduler_project_capabilities", return_value=True):
                    self.assertEqual(findings(with_proj_and_read), [])

                    def too_many_proj_caps(spec):
                        add_scheduler(spec)
                        spec["core"]["schedulers"][0]["projectCapabilities"] = [f"p-{i}" for i in range(17)]
                    one(self, too_many_proj_caps, "$.spec.core.schedulers[0].projectCapabilities")

                    def too_many_read_bindings(spec):
                        add_scheduler(spec)
                        spec["core"]["schedulers"][0]["readBindings"] = [f"rb-{i}" for i in range(17)]
                    one(self, too_many_read_bindings, "$.spec.core.schedulers[0].readBindings")

                def too_many_data_classes(spec):
                    spec["workspaces"]["dataClasses"] = ["normal"] + [f"cls-{i}" for i in range(32)]
                one(self, too_many_data_classes, "$.spec.workspaces.dataClasses")

    def test_sim_mode_guardrail_and_sim_clock_operator_calls(self):
        """Verify C11 fail-closed spec.typ == 'prod' + spec.core.simMode / sim-clock refusal, kernel clockMode
        pin gate, and CLI acceptance proof via python3 infra/installationen/check.py (NIAC-3, Issue #121)."""
        import hashlib
        import shutil
        import subprocess
        import sys
        import tempfile
        from unittest import mock

        self.assertEqual(check.schema_findings(SCHEMA), [])
        self.assertEqual(check.kernel_contract_integrity_findings(), [])

        def with_sim_mode(spec, typ="exp", sim_mode=True, op_calls=None):
            spec["typ"] = typ
            spec["core"] = sample_core()
            if sim_mode is not None:
                spec["core"]["simMode"] = sim_mode
            if op_calls is not None:
                spec["core"]["operatorCalls"] = op_calls

        # Explicit fixed old/extended/partial kernel schema fixtures (independent of live PIN.json bumps).
        base_pin = json.loads(check.KERNEL_PIN.read_text(encoding="utf-8"))
        kernel_old = json.loads(check.KERNEL_SCHEMA.read_text(encoding="utf-8"))
        kernel_old_inst = kernel_old["properties"]["installation"]["properties"]
        kernel_old_inst.pop("typ", None)
        kernel_old_inst.pop("clockMode", None)

        kernel_ext = copy.deepcopy(kernel_old)
        kernel_ext_inst = kernel_ext["properties"]["installation"]["properties"]
        kernel_ext_inst["typ"] = {"type": "string", "enum": ["prod", "bau", "exp"]}
        kernel_ext_inst["clockMode"] = {"type": "string", "enum": ["system", "sim"]}

        kernel_typ_only = copy.deepcopy(kernel_old)
        kernel_typ_only["properties"]["installation"]["properties"]["typ"] = {"type": "string", "enum": ["prod", "bau", "exp"]}

        kernel_cm_only = copy.deepcopy(kernel_old)
        kernel_cm_only["properties"]["installation"]["properties"]["clockMode"] = {"type": "string", "enum": ["system", "sim"]}

        kernel_bool_partial = copy.deepcopy(kernel_old)
        kernel_bool_partial["properties"]["installation"]["properties"]["typ"] = True

        kernel_bool_both = copy.deepcopy(kernel_old)
        kernel_bool_both["properties"]["installation"]["properties"]["typ"] = True
        kernel_bool_both["properties"]["installation"]["properties"]["clockMode"] = True

        def write_schema_and_pin(base_dir, stem, obj, pin_sha_override=None):
            s_path = base_dir / f"{stem}.schema.json"
            p_path = base_dir / f"{stem}.pin.json"
            raw = json.dumps(obj).encode("utf-8")
            s_path.write_bytes(raw)
            sha = pin_sha_override if pin_sha_override is not None else hashlib.sha256(raw).hexdigest()
            p_path.write_text(
                json.dumps({**base_pin, "files": {**base_pin["files"], "values.schema.json": sha}}),
                encoding="utf-8",
            )
            return s_path, p_path

        with tempfile.TemporaryDirectory(prefix="nw-sim-mode-") as td:
            td_path = pathlib.Path(td)
            kernel_old_path, kernel_old_pin = write_schema_and_pin(td_path, "kernel-old", kernel_old)
            kernel_ext_path, kernel_ext_pin = write_schema_and_pin(td_path, "kernel-ext", kernel_ext)
            kernel_tampered_path, kernel_tampered_pin = write_schema_and_pin(td_path, "kernel-tampered", kernel_ext, pin_sha_override="0" * 64)
            kernel_typ_only_path, kernel_typ_only_pin = write_schema_and_pin(td_path, "kernel-typ-only", kernel_typ_only)
            kernel_cm_only_path, kernel_cm_only_pin = write_schema_and_pin(td_path, "kernel-cm-only", kernel_cm_only)
            kernel_bool_partial_path, kernel_bool_partial_pin = write_schema_and_pin(td_path, "kernel-bool-partial", kernel_bool_partial)
            kernel_bool_both_path, kernel_bool_both_pin = write_schema_and_pin(td_path, "kernel-bool-both", kernel_bool_both)

            # Tampered SHA-256, partial, or non-object installation.{typ,clockMode} contract fails closed on EVERY spec.core manifest.
            with mock.patch.object(check, "KERNEL_SCHEMA", kernel_tampered_path), mock.patch.object(check, "KERNEL_PIN", kernel_tampered_pin):
                self.assertFalse(check.kernel_schema_supports_clock_mode())
                one(self, lambda s: with_sim_mode(s, typ="prod", sim_mode=False), "does not match PIN.json")

            for bad_label, p_schema, p_pin, want_msg in (
                ("typ-only", kernel_typ_only_path, kernel_typ_only_pin, "partial N61 contract is refused fail-closed"),
                ("clockMode-only", kernel_cm_only_path, kernel_cm_only_pin, "partial N61 contract is refused fail-closed"),
                ("bool-typ-only", kernel_bool_partial_path, kernel_bool_partial_pin, "partial N61 contract is refused fail-closed"),
                ("bool-both", kernel_bool_both_path, kernel_bool_both_pin, "must be JSON Schema objects"),
            ):
                with self.subTest(bad_contract=bad_label), mock.patch.object(check, "KERNEL_SCHEMA", p_schema), mock.patch.object(check, "KERNEL_PIN", p_pin):
                    self.assertFalse(check.kernel_schema_supports_clock_mode())
                    one(self, lambda s: with_sim_mode(s, typ="prod", sim_mode=False), want_msg)

            # Against pre-N61 kernel schema: prod + simMode: true fails C11 at BOTH schema and check.py;
            # exp + simMode: true fails the fail-closed pin gate; prod + simMode: false/omitted passes.
            with mock.patch.object(check, "KERNEL_SCHEMA", kernel_old_path), mock.patch.object(check, "KERNEL_PIN", kernel_old_pin):
                self.assertFalse(check.kernel_schema_supports_clock_mode())
                prod_old = findings(lambda s: with_sim_mode(s, typ="prod", sim_mode=True))
                self.assertTrue(any("$.spec: 'allOf' failed" in f and "value must be false" in f for f in prod_old), prod_old)
                self.assertTrue(any("forbidden when spec.typ is 'prod' (C11)" in f for f in prod_old), prod_old)
                one(self, lambda s: with_sim_mode(s, typ="exp", sim_mode=True), "defines installation.typ and installation.clockMode")
                self.assertEqual(findings(lambda s: with_sim_mode(s, typ="prod", sim_mode=False)), [])
                self.assertEqual(findings(lambda s: with_sim_mode(s, typ="prod", sim_mode=None)), [])

            # Against N61-capable kernel schema (installation.{typ,clockMode}):
            # prod + simMode: true STILL fails closed; exp and bau + simMode: true pass cleanly.
            with mock.patch.object(check, "KERNEL_SCHEMA", kernel_ext_path), mock.patch.object(check, "KERNEL_PIN", kernel_ext_pin):
                self.assertTrue(check.kernel_schema_supports_clock_mode())
                self.assertEqual(findings(lambda s: with_sim_mode(s, typ="exp", sim_mode=True)), [])
                self.assertEqual(findings(lambda s: with_sim_mode(s, typ="bau", sim_mode=True)), [])
                self.assertEqual(findings(lambda s: with_sim_mode(s, typ="prod", sim_mode=False)), [])
                self.assertEqual(findings(lambda s: with_sim_mode(s, typ="prod", sim_mode=None)), [])

                prod_ext = findings(lambda s: with_sim_mode(s, typ="prod", sim_mode=True))
                self.assertTrue(any("$.spec: 'allOf' failed" in f and "value must be false" in f for f in prod_ext), prod_ext)
                self.assertTrue(any("forbidden when spec.typ is 'prod' (C11)" in f for f in prod_ext), prod_ext)

                # Direct manifest_findings_of guard catches non-boolean simMode even if schema were bypassed.
                non_bool_doc = check.parse_yaml((HERE / "nordwind.yaml").read_text(encoding="utf-8"))
                with_sim_mode(non_bool_doc["spec"], typ="exp", sim_mode="true")
                self.assertTrue(
                    any("spec.core.simMode must be a boolean" in f for f in check.manifest_findings_of(non_bool_doc, "nb.yaml", None, True))
                )

                # _validate_operator_call still fires C11 prod/simMode checks on sim-clock even when capability/objectType/tasks
                # are malformed or unhashable (never crashing duplicate detection with TypeError).
                for bad_label, bad_typ, bad_sim, bad_entry, bad_want in (
                    (
                        "prod-int-cap",
                        "prod",
                        False,
                        {"subject": "spiffe://nordwind.example.org/ops/sim-driver", "call": "sim-clock", "capability": 123},
                        "(sim-clock) is forbidden when spec.typ is 'prod' (C11)",
                    ),
                    (
                        "prod-list-cap",
                        "prod",
                        False,
                        {"subject": "spiffe://nordwind.example.org/ops/sim-driver", "call": "sim-clock", "capability": []},
                        "(sim-clock) is forbidden when spec.typ is 'prod' (C11)",
                    ),
                    (
                        "prod-dict-obj",
                        "prod",
                        False,
                        {"subject": "spiffe://nordwind.example.org/ops/sim-driver", "call": "sim-clock", "objectType": {}},
                        "(sim-clock) is forbidden when spec.typ is 'prod' (C11)",
                    ),
                    (
                        "prod-nested-list-tasks",
                        "prod",
                        False,
                        {"subject": "spiffe://nordwind.example.org/ops/sim-driver", "call": "sim-clock", "tasks": [[]]},
                        "(sim-clock) is forbidden when spec.typ is 'prod' (C11)",
                    ),
                    (
                        "exp-no-sim-null-obj",
                        "exp",
                        False,
                        {"subject": "spiffe://nordwind.example.org/ops/sim-driver", "call": "sim-clock", "objectType": None},
                        "(sim-clock) requires spec.core.simMode: true",
                    ),
                ):
                    with self.subTest(malformed_sim_clock=bad_label):
                        bad_doc = check.parse_yaml((HERE / "nordwind.yaml").read_text(encoding="utf-8"))
                        with_sim_mode(bad_doc["spec"], typ=bad_typ, sim_mode=bad_sim, op_calls=[bad_entry])
                        bad_res = check.manifest_findings_of(bad_doc, "malformed.yaml", None, True)
                        self.assertTrue(any(bad_want in f for f in bad_res), bad_res)

                # Valid sim-clock operatorCall on exp/bau with simMode: true and fixed non-stream SPIFFE ID.
                good_op = [{"subject": "spiffe://nordwind.example.org/ops/sim-driver", "call": "sim-clock"}]
                self.assertEqual(findings(lambda s: with_sim_mode(s, typ="exp", sim_mode=True, op_calls=good_op)), [])
                self.assertEqual(findings(lambda s: with_sim_mode(s, typ="bau", sim_mode=True, op_calls=good_op)), [])

                # sim-clock on prod (even with simMode: false) fails BOTH schema allOf and check.py C11.
                prod_clock = findings(lambda s: with_sim_mode(s, typ="prod", sim_mode=False, op_calls=good_op))
                self.assertTrue(any("$.spec: 'allOf' failed" in f and "'not' failed" in f for f in prod_clock), prod_clock)
                self.assertTrue(any("(sim-clock) is forbidden when spec.typ is 'prod' (C11)" in f for f in prod_clock), prod_clock)

                # sim-clock on exp without simMode: true fails closed.
                one(self, lambda s: with_sim_mode(s, typ="exp", sim_mode=False, op_calls=good_op), "(sim-clock) requires spec.core.simMode: true")
                one(self, lambda s: with_sim_mode(s, typ="exp", sim_mode=None, op_calls=good_op), "(sim-clock) requires spec.core.simMode: true")

                # sim-clock subject and shape refusals (stream case-insensitive, controller, kernel, scheduler, adapter, non-SPIFFE, foreign TD, cap/obj/tasks).
                for label, entry, want in (
                    ("stream-pattern", {"subject": "spiffe://nordwind.example.org/stream/{stream}", "call": "sim-clock"}, "binds a Stream for Cell/Factory-wide call"),
                    ("stream-lower", {"subject": "spiffe://nordwind.example.org/stream/alpha", "call": "sim-clock"}, "to a Stream identity"),
                    ("stream-mixed-case", {"subject": "spiffe://nordwind.example.org/StReAm/alpha", "call": "sim-clock"}, "to a Stream identity"),
                    ("stream-exact", {"subject": "spiffe://nordwind.example.org/STREAM", "call": "sim-clock"}, "to a Stream identity"),
                    ("controller-spiffe", {"subject": "spiffe://nordwind.example.org/core/workspace-controller", "call": "sim-clock"}, "must not be the controller SPIFFE ID"),
                    ("kernel-spiffe", {"subject": "spiffe://nordwind.example.org/core/kernel", "call": "sim-clock"}, "must not be the kernel SPIFFE ID"),
                    ("scheduler-spiffe", {"subject": "spiffe://nordwind.example.org/Scheduler/tick", "call": "sim-clock"}, "reserved scheduler SPIFFE ID"),
                    ("adapter-spiffe", {"subject": "spiffe://nordwind.example.org/Adapter/store", "call": "sim-clock"}, "reserved adapter SPIFFE ID"),
                    ("non-spiffe-group", {"subject": "group:/werk/ops", "call": "sim-clock"}, "must be a fixed non-stream SPIFFE ID"),
                    ("foreign-trust-domain", {"subject": "spiffe://other.example/ops/sim-driver", "call": "sim-clock"}, "must be a fixed non-stream SPIFFE ID"),
                    ("empty-spiffe-path", {"subject": "spiffe://nordwind.example.org/", "call": "sim-clock"}, "must be a fixed non-stream SPIFFE ID"),
                    ("dotdot-spiffe-path", {"subject": "spiffe://nordwind.example.org/ops/../sim", "call": "sim-clock"}, "invalid SPIFFE path segment"),
                    ("non-empty-cap", {"subject": "spiffe://nordwind.example.org/ops/sim-driver", "call": "sim-clock", "capability": "c"}, "requires empty capability and objectType"),
                    ("non-empty-obj", {"subject": "spiffe://nordwind.example.org/ops/sim-driver", "call": "sim-clock", "objectType": "werk"}, "requires empty capability and objectType"),
                    ("with-tasks", {"subject": "spiffe://nordwind.example.org/ops/sim-driver", "call": "sim-clock", "tasks": ["t1"]}, "must not set tasks"),
                ):
                    with self.subTest(case=label):
                        one(self, lambda s, e=entry: with_sim_mode(s, typ="exp", sim_mode=True, op_calls=[e]), want)

                # Case-insensitive /stream refusal also holds for publish.subjects.
                def pub_mixed_stream(spec):
                    spec["core"] = sample_core()
                    spec["core"]["publish"] = {
                        "chain": "authority/blobs", "task": "betrieb", "max": 64,
                        "subjects": ["spiffe://nordwind.example.org/StReAm/alpha"],
                    }
                one(self, pub_mixed_stream, "must not bind a Stream")

            # CLI acceptance proof against live pinned 0.2.16 contract:
            # 1) Subprocess `python3 infra/installationen/check.py` fails closed (exit 1) on prod + simMode: true.
            # 2) Subprocess `python3 infra/installationen/check.py` exits 0 on BOTH exp + simMode: false AND exp + simMode: true.
            self.assertTrue(check.kernel_schema_supports_clock_mode())
            cli_base = td_path / "cli-repo"
            (cli_base / "infra" / "installationen").mkdir(parents=True)
            (cli_base / "infra" / "konten").mkdir(parents=True)
            shutil.copy2(HERE.parent / "konten" / "999988887777.yaml", cli_base / "infra" / "konten" / "999988887777.yaml")
            harbor_raw = (HERE / "harbor.yaml").read_text(encoding="utf-8")
            prod_fixture = cli_base / "infra" / "installationen" / "harbor.yaml"
            prod_fixture.write_text(
                harbor_raw.replace("  typ: bau\n", "  typ: prod\n", 1).replace("    kernelReady: false\n", "    kernelReady: false\n    simMode: true\n", 1),
                encoding="utf-8",
            )
            proc_prod = subprocess.run(
                [sys.executable, str(HERE / "check.py"), str(prod_fixture)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc_prod.returncode, 1, proc_prod.stdout + proc_prod.stderr)
            self.assertIn("forbidden when spec.typ is 'prod' (C11)", proc_prod.stderr)

            exp_off_fixture = cli_base / "infra" / "installationen" / "harbor.yaml"
            exp_off_fixture.write_text(
                harbor_raw.replace("  typ: bau\n", "  typ: exp\n", 1).replace("    kernelReady: false\n", "    kernelReady: false\n    simMode: false\n", 1),
                encoding="utf-8",
            )
            proc_exp_off = subprocess.run(
                [sys.executable, str(HERE / "check.py"), str(exp_off_fixture)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc_exp_off.returncode, 0, proc_exp_off.stdout + proc_exp_off.stderr)

            exp_fixture = cli_base / "infra" / "installationen" / "harbor.yaml"
            exp_fixture.write_text(
                harbor_raw.replace("  typ: bau\n", "  typ: exp\n", 1).replace("    kernelReady: false\n", "    kernelReady: false\n    simMode: true\n", 1),
                encoding="utf-8",
            )
            proc_exp_on = subprocess.run(
                [sys.executable, str(HERE / "check.py"), str(exp_fixture)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc_exp_on.returncode, 0, proc_exp_on.stdout + proc_exp_on.stderr)
            self.assertEqual(check.main([str(exp_fixture)]), 0)

    def test_nc2_rds_sizing_kernel_resources_pgbouncer_and_rule_store_guards(self):
        """Issue #137 (NC-2): verify schema + cross-field check.py guards for RDS db.m7g/multiAz/gp3Iops,
        spec.core.resources (1Gi..2Gi), spec.core.pgbouncer, adapters[].rds.usePgBouncer, and spec.core.ruleStore."""
        # 1. Production RDS sizing (db.m7g.2xlarge + 500 GiB + multiAz + gp3Iops 16000) passes on prod (non-kernelReady).
        def prod_rds_ok(spec):
            spec["typ"] = "prod"
            spec["datenbank"]["klasse"] = "db.m7g.2xlarge"
            spec["datenbank"]["speicherGb"] = 500
            spec["datenbank"]["multiAz"] = True
            spec["datenbank"]["gp3Iops"] = 16000
        self.assertEqual(findings(prod_rds_ok), [])

        # prod with multiAz: false is refused by BOTH schema allOf and check.py cross-field guard.
        def prod_multi_az_false(spec):
            spec["typ"] = "prod"
            spec["datenbank"]["multiAz"] = False
        f_maz = findings(prod_multi_az_false)
        self.assertTrue(any("allOf" in f for f in f_maz), f_maz)
        self.assertTrue(any("multiAz: false is forbidden when spec.typ is 'prod'" in f for f in f_maz), f_maz)

        # gp3Iops < 12000 refused by BOTH schema minimum and check.py; gp3Iops requires speicherGb >= 400 (schema dependentSchemas + check.py).
        def gp3_iops_below_12000(spec):
            spec["datenbank"]["speicherGb"] = 500
            spec["datenbank"]["gp3Iops"] = 11999
        f_low_iops = findings(gp3_iops_below_12000)
        self.assertTrue(any("12000" in f for f in f_low_iops), f_low_iops)

        def gp3_iops_small_storage(spec):
            spec["datenbank"]["speicherGb"] = 100
            spec["datenbank"]["gp3Iops"] = 16000
        f_small = findings(gp3_iops_small_storage)
        self.assertTrue(any("speicherGb" in f for f in f_small), f_small)
        self.assertTrue(any("gp3Iops" in f for f in f_small), f_small)

        # 2. spec.core.resources bounds (1Gi..2Gi, requests <= limits).
        def resources_ok(spec):
            spec["core"] = sample_core()
            spec["core"]["resources"] = {
                "requests": {"cpu": "500m", "memory": "1Gi"},
                "limits": {"cpu": "2", "memory": "2Gi"},
            }
        self.assertEqual(findings(resources_ok), [])

        def resources_below_1gi(spec):
            spec["core"] = sample_core()
            spec["core"]["resources"] = {"limits": {"memory": "512Mi"}}
        one(self, resources_below_1gi, "between 1Gi")

        def resources_above_2gi(spec):
            spec["core"] = sample_core()
            spec["core"]["resources"] = {"limits": {"memory": "4Gi"}}
        one(self, resources_above_2gi, "between 1Gi")

        def resources_req_exceeds_lim(spec):
            spec["core"] = sample_core()
            spec["core"]["resources"] = {
                "requests": {"memory": "2Gi"},
                "limits": {"memory": "1Gi"},
            }
        one(self, resources_req_exceeds_lim, "exceeds limits.memory")

        # 3. spec.core.pgbouncer + adapters[].rds.usePgBouncer (A9 gated) + RDS max_connections cap guards.
        def pgb_journal_without_enabled(spec):
            spec["core"] = sample_core()
            spec["core"]["pgbouncer"] = {"enabled": False, "journalSessionPool": True}
        one(self, pgb_journal_without_enabled, "journalSessionPool: true requires spec.core.pgbouncer.enabled: true")

        def pgb_min_gt_default(spec):
            spec["core"] = sample_core()
            spec["core"]["pgbouncer"] = {"enabled": True, "defaultPoolSize": 8, "minPoolSize": 16}
        one(self, pgb_min_gt_default, "minPoolSize")

        layer_pin7 = json.loads((HERE.parent / "installation" / "schema" / "PIN.json").read_text(encoding="utf-8"))["commit"][:7]

        def adapter_use_pgb_without_enabled(spec):
            spec["workspaces"]["installationReady"] = True
            spec["core"] = sample_core()
            spec["core"]["adapterChart"] = {"version": f"0.2.0-{layer_pin7}", "digest": "sha256:" + "d" * 64}
            spec["core"]["adapters"] = [{
                "name": "enterprise-store",
                "port": 8443,
                "kind": "schema-pg-rds",
                "rds": {
                    "ready": False,
                    "usePgBouncer": True,
                    "image": {"tag": "0.1.0-abc1234", "digest": "sha256:" + "e" * 64},
                    "schemaConfigMap": "enterprise-schema",
                },
            }]
        one(self, adapter_use_pgb_without_enabled, "usePgBouncer: true requires spec.core.pgbouncer.enabled: true")

        def adapter_use_pgb_refused_by_a9_gate(spec):
            adapter_use_pgb_without_enabled(spec)
            spec["datenbank"]["klasse"] = "db.t4g.small"
            spec["core"]["pgbouncer"] = {"enabled": True}
        one(self, adapter_use_pgb_refused_by_a9_gate, "A9 admission policy")

        # 4. spec.core.ruleStore guards: PG >= 18, ready admitted with kernelReady (refused without), RDS conn cap, combined wave budget.
        def rule_store_valid(spec):
            spec["datenbank"]["klasse"] = "db.t4g.small"
            spec["core"] = sample_core()
            spec["core"]["pgbouncer"] = {"enabled": True, "replicas": 2, "journalSessionPool": True}
            spec["core"]["ruleStore"] = {
                "ready": False,
                "image": {"tag": "0.1.0-abc1234", "digest": "sha256:" + "a" * 64},
                "versionTimelineHashPartitions": 8,
            }
        self.assertEqual(findings(rule_store_valid), [])

        def pgb_exceeds_rds_micro_max_conn(spec):
            rule_store_valid(spec)
            spec["datenbank"]["klasse"] = "db.t4g.micro"
        one(self, pgb_exceeds_rds_micro_max_conn, "exceeds db.t4g.micro max_connections")

        def rule_store_pg17(spec):
            rule_store_valid(spec)
            spec["datenbank"]["version"] = "17.11"
        one(self, rule_store_pg17, "spec.datenbank.version >= 18")

        def rule_store_ready_without_kernel(spec):
            rule_store_valid(spec)
            spec["core"]["ruleStore"]["ready"] = True
        one(self, rule_store_ready_without_kernel, "spec.core.ruleStore.ready: true requires spec.core.kernelReady: true")

        def rule_store_ready_admitted_with_kernel(spec):
            rule_store_valid(spec)
            spec["core"]["kernelReady"] = True
            spec["core"]["signer"] = {"kms": True, "key": "kms-node-1", "from": "1970-01-01T00:00:00Z"}
            spec["core"]["ruleStore"]["ready"] = True
        self.assertEqual(findings(rule_store_ready_admitted_with_kernel), [])

        def rule_store_deadline_over_budget(spec):
            rule_store_valid(spec)
            spec["core"]["ruleStore"]["migrationDeadlineSeconds"] = 240
            spec["core"]["ruleStore"]["auditDeadlineSeconds"] = 120
        f_dl = findings(rule_store_deadline_over_budget)
        self.assertTrue(any("exceeds 540s budget" in f for f in f_dl), f_dl)

        def combined_enterprise_rule_store_wave_over_budget(spec):
            rule_store_valid(spec)
            spec["workspaces"]["installationReady"] = True
            spec["core"]["adapterChart"] = {"version": f"0.2.0-{layer_pin7}", "digest": "sha256:" + "d" * 64}
            spec["core"]["adapters"] = [{
                "name": "enterprise-store",
                "port": 8443,
                "kind": "schema-pg-rds",
                "rds": {
                    "ready": False,
                    "image": {"tag": "0.1.0-abc1234", "digest": "sha256:" + "e" * 64},
                    "schemaConfigMap": "enterprise-schema",
                    "catalogConfigMap": "enterprise-catalog",
                    "catalogFile": "catalog.json",
                    "migrationDeadlineSeconds": 240,
                    "catalogSyncDeadlineSeconds": 240,
                },
            }]
            spec["core"]["ruleStore"]["auditDeadlineSeconds"] = 120
        one(self, combined_enterprise_rule_store_wave_over_budget, "combined enterprise + ruleStore Sync hook wave budget")

        def reserved_rule_store_ctrl_ns(spec):
            spec["core"] = sample_core()
            spec["workspaces"]["controller"]["namespace"] = "rule-store"
        one(self, reserved_rule_store_ctrl_ns, "collides with reserved core namespaces")

        def reserved_rule_store_adapter(spec):
            spec["core"] = sample_core()
            spec["core"]["adapterChart"] = {"version": f"0.2.0-{layer_pin7}", "digest": "sha256:" + "d" * 64}
            spec["core"]["adapters"] = [{"name": "rule-store", "port": 8443}]
        one(self, reserved_rule_store_adapter, "reserved host namespace")


class HarborExample(unittest.TestCase):
    def test_harbor_and_nordwind_pass_together_and_keep_distinct_data_classes(self):
        nordwind_path = HERE / "nordwind.yaml"
        harbor_path = HERE / "harbor.yaml"
        self.assertTrue(harbor_path.is_file())
        self.assertEqual(check.manifest_findings([nordwind_path, harbor_path], SCHEMA), [])

        nordwind = check.parse_yaml(nordwind_path.read_text(encoding="utf-8"))
        harbor = check.parse_yaml(harbor_path.read_text(encoding="utf-8"))

        # OD-NS-09 lattice contract: standalone non-enterprise fixtures (usesKernel: false, no spec.core) may keep the
        # 3-class English default, whereas kernel-integrated enterprise installations use the canonical 5-class German
        # lattice (harbor below) and mixed English 'confidential' + German enterprise lists are refused fail-closed.
        self.assertEqual(nordwind["spec"]["workspaces"]["dataClasses"], ["public", "normal", "confidential"])
        self.assertNotIn("core", nordwind["spec"])

        # harbor holds the enterprise fixture's Factory, Streams, core trust domain, and German data classes (Issue #50).
        self.assertEqual(harbor["metadata"]["name"], "harbor")
        self.assertEqual(harbor["spec"]["account"], "999988887777")
        self.assertEqual(harbor["spec"]["lebensdauer"], "dauerhaft")
        self.assertEqual(harbor["spec"]["factory"], "harbor")
        self.assertEqual(harbor["spec"]["trustDomain"], "harbor.example")
        self.assertEqual(harbor["spec"]["identity"]["groupScheme"], "/{factory}/{stream}/{role}")
        self.assertEqual(harbor["spec"]["identity"]["streams"], ["unternehmen", "kai-daten"])
        self.assertEqual(
            harbor["spec"]["workspaces"]["dataClasses"],
            ["public", "normal", "vertraulich", "streng-vertraulich", "besonders"],
        )
        self.assertEqual(harbor["spec"]["workspaces"]["hostedModelClearance"], "normal")
        self.assertEqual(harbor["spec"]["core"]["kernelPath"], "core/kernel")
        self.assertEqual(harbor["spec"]["core"]["controllerPath"], "workspace-controller")
        self.assertIs(harbor["spec"]["core"]["kernelReady"], False)

    def test_mixed_confidential_and_german_data_classes_refused_and_migration_audit(self):
        # Named non-prod transition state: exact legacy 6-class list with hostedModelClearance: normal passes default
        # check.py on bau/exp (so pre-cutover standing cells never break pre-ci before owner Go), but fails closed on
        # prod, fails closed under --strict-dataclass-lattice, and every other mix fails closed unconditionally.
        def mixed_six_class_bau(spec):
            spec["workspaces"]["dataClasses"] = [
                "public", "normal", "confidential", "vertraulich", "streng-vertraulich", "besonders",
            ]
            spec["workspaces"]["hostedModelClearance"] = "normal"

        self.assertEqual(findings(mixed_six_class_bau), [])

        mixed_doc = check.parse_yaml((HERE / "harbor.yaml").read_text(encoding="utf-8"))
        mixed_doc["spec"]["workspaces"]["dataClasses"] = [
            "public", "normal", "confidential", "vertraulich", "streng-vertraulich", "besonders",
        ]
        strict_f = check.manifest_findings_of(mixed_doc, "harbor.yaml", strict_dataclass_lattice=True)
        self.assertTrue(any("mixes English 'confidential' with German enterprise classes" in f for f in strict_f), strict_f)

        def mixed_six_class_prod(spec):
            mixed_six_class_bau(spec)
            spec["typ"] = "prod"
            spec["datenbank"]["multiAz"] = True

        one(self, mixed_six_class_prod, "mixes English 'confidential' with German enterprise classes")

        def mixed_six_class_wrong_clearance(spec):
            mixed_six_class_bau(spec)
            spec["workspaces"]["hostedModelClearance"] = "vertraulich"

        one(self, mixed_six_class_wrong_clearance, "mixes English 'confidential' with German enterprise classes")

        def mixed_partial(spec):
            spec["workspaces"]["dataClasses"] = ["public", "normal", "confidential", "vertraulich"]
            spec["workspaces"]["hostedModelClearance"] = "normal"

        one(self, mixed_partial, "mixes English 'confidential' with German enterprise classes")

        def inverted_german_order(spec):
            spec["workspaces"]["dataClasses"] = [
                "public", "normal", "besonders", "vertraulich", "streng-vertraulich",
            ]
            spec["workspaces"]["hostedModelClearance"] = "normal"

        one(self, inverted_german_order, "must preserve ascending OD-NS-09 ordinal order")

        def inverted_english_order(spec):
            spec["workspaces"]["dataClasses"] = ["public", "confidential", "normal"]
            spec["workspaces"]["hostedModelClearance"] = "normal"

        one(self, inverted_english_order, "English classes must preserve ascending")

        # Ordinal-safe migration audit: retiring 'confidential' from the legacy 6-class list leaves public (0) and
        # hostedModelClearance normal (1) invariant while monotonically shifting vertraulich..besonders.
        with tempfile.TemporaryDirectory() as tmp:
            decl = pathlib.Path(tmp) / "decl"
            (decl / "streams").mkdir(parents=True)
            (decl / "enterprise").mkdir()
            (decl / "kernel").mkdir()
            (decl / "adapters" / "store").mkdir(parents=True)
            (decl / "installation.yaml").write_text("dataClasses:\n  - confidential\n", encoding="utf-8")
            (decl / "streams" / "unternehmen.yaml").write_text("spec:\n  dataClass: vertraulich\n", encoding="utf-8")
            (decl / "enterprise" / "harbor.yaml").write_text("classes:\n  - public\n  - normal\n  - vertraulich\n", encoding="utf-8")
            (decl / "kernel" / "enterprise.generated.yaml").write_text(
                "declarations:\n  flow:\n    classes:\n      - public\n      - normal\n      - vertraulich\n",
                encoding="utf-8",
            )
            clean_report = check.audit_data_class_migration(mixed_doc, declaration_dir=decl)
            self.assertTrue(clean_report["safe"], clean_report)
            self.assertEqual(clean_report["target_classes"], list(check.ENTERPRISE_DATA_CLASSES))
            self.assertEqual((clean_report["clearance_index_before"], clean_report["clearance_index_after"]), (1, 1))
            self.assertEqual(clean_report["ordinal_shifts"]["vertraulich"], (3, 2))
            self.assertEqual(clean_report["ordinal_shifts"]["besonders"], (5, 4))
            self.assertIn("kernel/enterprise.generated.yaml", clean_report["scanned_files"])

            # Audit fails closed on confidential inside kernel/enterprise.generated.yaml.
            (decl / "kernel" / "enterprise.generated.yaml").write_text(
                "declarations:\n  flow:\n    classes:\n      - public\n      - confidential\n",
                encoding="utf-8",
            )
            blocked_gen = check.audit_data_class_migration(mixed_doc, declaration_dir=decl)
            self.assertFalse(blocked_gen["safe"])
            self.assertTrue(any("kernel/enterprise.generated.yaml" in f for f in blocked_gen["blocking_findings"]))

            # Audit fails closed on confidential as a mapping key inside adapters/**.
            (decl / "kernel" / "enterprise.generated.yaml").write_text("declarations: {}\n", encoding="utf-8")
            (decl / "adapters" / "store" / "adapter.yaml").write_text("rules:\n  confidential: deny\n", encoding="utf-8")
            blocked_key = check.audit_data_class_migration(mixed_doc, declaration_dir=decl)
            self.assertFalse(blocked_key["safe"])
            self.assertTrue(any("<key:confidential>" in f for f in blocked_key["blocking_findings"]))

        # Audit fails closed on empty string, nonexistent dir, or dir lacking streams/.
        for bad_dir, want in (("", "non-empty path"), ("/nonexistent/decl-dir-xyz", "does not exist")):
            bad_rep = check.audit_data_class_migration(mixed_doc, declaration_dir=bad_dir)
            self.assertFalse(bad_rep["safe"])
            self.assertTrue(any(want in f for f in bad_rep["blocking_findings"]), bad_rep)
        with tempfile.TemporaryDirectory() as empty_dir:
            no_streams = check.audit_data_class_migration(mixed_doc, declaration_dir=empty_dir)
            self.assertFalse(no_streams["safe"])
            self.assertTrue(any("lacks required streams/" in f for f in no_streams["blocking_findings"]))

        # Malformed manifest types never crash with AttributeError or iterate string characters.
        self.assertFalse(check.audit_data_class_migration({"spec": {"workspaces": "bad"}})["safe"])
        self.assertFalse(check.audit_data_class_migration({"spec": {"workspaces": {"dataClasses": "public"}}})["safe"])

        # Audit fails closed if any declassification still references 'confidential'.
        mixed_doc["spec"]["workspaces"]["declassifications"] = [
            {"stream": "unternehmen", "service": "export", "outputDataClass": "confidential"},
        ]
        blocked_declass = check.audit_data_class_migration(mixed_doc)
        self.assertFalse(blocked_declass["safe"])
        self.assertTrue(any("declassifications[0]" in f for f in blocked_declass["blocking_findings"]))

        # CLI mode requires exact 3 args (MANIFEST.yaml DECLARATION_DIR); omitting DECLARATION_DIR exits 2.
        self.assertEqual(check.main(["--audit-dataclass-migration", str(HERE / "harbor.yaml")]), 2)

    def test_core_witness_d17_guards(self):
        # Constructed dynamically so tools/guard/guard.py never flags a non-999988887777 literal 12-digit run.
        alt_acct = "8" * 12

        def prod_disjoint_witness(spec):
            spec["typ"] = "prod"
            spec["datenbank"]["multiAz"] = True
            spec["core"] = sample_core()
            spec["core"]["blobRetention"] = True
            spec["core"]["witness"] = {
                "accountId": alt_acct,
                "verifierRoleArn": f"arn:aws:iam::{alt_acct}:role/witness-east-replay-verifier",
            }

        self.assertEqual(findings(prod_disjoint_witness), [])

        def prod_same_account_witness(spec):
            prod_disjoint_witness(spec)
            spec["core"]["witness"]["accountId"] = spec["account"]
            spec["core"]["witness"]["verifierRoleArn"] = f"arn:aws:iam::{spec['account']}:role/witness-east-replay-verifier"

        one(self, prod_same_account_witness, "must be disjoint from spec.account")

        def prod_same_account_override(spec):
            prod_same_account_witness(spec)
            spec["core"]["witness"]["allowSameAccountNonProd"] = True

        f_prod_ov = findings(prod_same_account_override)
        self.assertTrue(any("allowSameAccountNonProd" in f for f in f_prod_ov), f_prod_ov)

        def bau_same_account_explicit_opt_in(spec):
            spec["core"] = sample_core()
            spec["core"]["witness"] = {
                "accountId": spec["account"],
                "verifierRoleArn": f"arn:aws:iam::{spec['account']}:role/witness-bau-replay-verifier",
                "allowSameAccountNonProd": True,
            }

        self.assertEqual(findings(bau_same_account_explicit_opt_in), [])

        def arn_account_mismatch(spec):
            prod_disjoint_witness(spec)
            spec["core"]["witness"]["verifierRoleArn"] = f"arn:aws:iam::{spec['account']}:role/witness-east-replay-verifier"

        one(self, arn_account_mismatch, "must match spec.core.witness.accountId")

        def unexpected_extra_field(spec):
            prod_disjoint_witness(spec)
            spec["core"]["witness"]["cadenceMinutes"] = 5

        self.assertTrue(findings(unexpected_extra_field), "closed spec.core.witness schema must refuse off-host-only fields")

    def test_components_normen_validation_and_prod_guards(self):
        """Issue #153: spec.components.normen schema + cross-field guards (prod fails closed, D19, zero-secret)."""
        def valid_bau_normen(spec):
            spec["typ"] = "bau"
            spec["core"] = sample_core()
            spec["core"]["kernelReady"] = True
            spec["core"]["signer"] = {"kms": True, "key": "kms-node-1"}
            spec["core"]["allowStagingSyntheticKeys"] = True
            spec["core"]["pgbouncer"] = {
                "enabled": True,
                "replicas": 1,
                "defaultPoolSize": 6,
                "minPoolSize": 0,
                "reservePoolSize": 2,
                "maxDbConnections": 12,
                "maxClientConn": 100,
            }
            spec["core"]["ruleStore"] = {
                "ready": True,
                "image": {"tag": "0.1.0-445c431", "digest": "sha256:" + "a" * 64},
            }
            spec["components"] = {
                "normen": {
                    "ready": True,
                    "chart": {"version": "0.1.0-abc1234", "digest": "sha256:" + "b" * 64},
                    "images": {
                        "api": {"tag": "0.1.0-abc1234", "digest": "sha256:" + "c" * 64},
                        "intake": {"tag": "0.1.0-abc1234", "digest": "sha256:" + "d" * 64},
                    },
                    "stream": spec["identity"]["streams"][0],
                    "werkbankNamespace": "werkbank",
                    "replicas": 1,
                    "audience": "nexus-normen-api",
                    "connectComponent": {
                        "enabled": True,
                        "id": "normen",
                        "label": "Normen",
                        "description": "Norm-Katalog und effektive Normen-Linse",
                        "category": "Governance",
                        "path": "/normen",
                    },
                    "seed": {
                        "enabled": True,
                        "demoEntities": True,
                        "allowLocalWitness": True,
                        "corpusConfigMap": "normen-corpus-v1",
                    },
                }
            }

        self.assertEqual(findings(valid_bau_normen), [])

        # Prod valid with replicas >= 2, demoEntities: false, allowLocalWitness: false, external witness attestations.
        def valid_prod_normen(spec):
            valid_bau_normen(spec)
            spec["typ"] = "prod"
            spec["datenbank"]["klasse"] = "db.m7g.large"
            spec["datenbank"]["multiAz"] = True
            spec["core"]["allowStagingSyntheticKeys"] = False
            spec["core"]["kernelReady"] = False
            spec["core"]["ruleStore"]["ready"] = False
            spec["components"]["normen"]["ready"] = False
            spec["components"]["normen"]["replicas"] = 2
            spec["components"]["normen"]["seed"] = {
                "enabled": True,
                "demoEntities": False,
                "allowLocalWitness": False,
                "corpusPvc": "normen-corpus-pvc",
                "witnessAttestationsConfigMapName": "normen-witness-attestations",
            }

        self.assertEqual(findings(valid_prod_normen), [])

        # M1: normen without spec.core must report a finding cleanly (never crash with UnboundLocalError).
        def no_core_with_normen(spec):
            valid_bau_normen(spec)
            del spec["core"]
        self.assertTrue(any("requires spec.core" in f for f in findings(no_core_with_normen)))

        # L3: werkbankNamespace is required (never defaults to default).
        def missing_werkbank_ns(spec):
            valid_bau_normen(spec)
            del spec["components"]["normen"]["werkbankNamespace"]
        self.assertTrue(any("werkbankNamespace" in f for f in findings(missing_werkbank_ns)))

        # H1: upstreamUrl accepts vCluster-mapped workspace service URL and refuses *.svc.cluster.local.
        def valid_upstream_url(spec):
            valid_bau_normen(spec)
            spec["components"]["normen"]["upstreamUrl"] = "https://normen-api.workspace.svc:8443"
        self.assertEqual(findings(valid_upstream_url), [])

        def host_local_upstream_url(spec):
            valid_bau_normen(spec)
            spec["components"]["normen"]["upstreamUrl"] = "https://normen-api.rule-store.svc.cluster.local:8443"
        self.assertTrue(any("svc.cluster.local" in f for f in findings(host_local_upstream_url)))

        # Missing ruleStore or pgbouncer refused.
        def no_rule_store(spec):
            valid_bau_normen(spec)
            del spec["core"]["ruleStore"]
        self.assertTrue(any("requires spec.core.ruleStore" in f for f in findings(no_rule_store)))

        def no_pgbouncer(spec):
            valid_bau_normen(spec)
            spec["core"]["pgbouncer"]["enabled"] = False
        self.assertTrue(any("requires spec.core.pgbouncer.enabled: true" in f for f in findings(no_pgbouncer)))

        def ready_without_rs_ready(spec):
            valid_bau_normen(spec)
            spec["core"]["ruleStore"]["ready"] = False
        self.assertTrue(any("requires spec.core.ruleStore.ready: true" in f for f in findings(ready_without_rs_ready)))

        # D19 + L2: audience must not equal kernelAudience, forgejo, controllerClientId, connect.clientId, or start with stream-.
        def same_audience(spec):
            valid_bau_normen(spec)
            spec["components"]["normen"]["audience"] = spec["core"]["kernelAudience"]
        one(self, same_audience, "D19")

        def forgejo_audience(spec):
            valid_bau_normen(spec)
            spec["components"]["normen"]["audience"] = "forgejo"
        self.assertTrue(any("forgejo" in f for f in findings(forgejo_audience)))

        def controller_audience(spec):
            valid_bau_normen(spec)
            spec["components"]["normen"]["audience"] = spec["identity"]["controllerClientId"]
        one(self, controller_audience, "controllerClientId")

        def connect_audience(spec):
            valid_bau_normen(spec)
            spec["workspaces"]["connect"] = {"clientId": "workspace-connect"}
            spec["components"]["normen"]["audience"] = "workspace-connect"
        one(self, connect_audience, "connect.clientId")

        def stream_audience(spec):
            valid_bau_normen(spec)
            spec["components"]["normen"]["audience"] = "stream-alpha"
        self.assertTrue(any("stream-" in f for f in findings(stream_audience)))

        # Undeclared stream refused.
        def unknown_stream(spec):
            valid_bau_normen(spec)
            spec["components"]["normen"]["stream"] = "ghost"
        one(self, unknown_stream, "not declared in spec.identity.streams")

        # Prod refuses replicas: 1, demoEntities: true, allowLocalWitness: true.
        def prod_replicas_1(spec):
            valid_prod_normen(spec)
            spec["components"]["normen"]["replicas"] = 1
        self.assertTrue(any("replicas (1) must be >= 2" in f for f in findings(prod_replicas_1)))

        def prod_demo_entities(spec):
            valid_prod_normen(spec)
            spec["components"]["normen"]["seed"]["demoEntities"] = True
        self.assertTrue(any("demoEntities: true requires spec.typ: bau" in f for f in findings(prod_demo_entities)))

        def prod_local_witness(spec):
            valid_prod_normen(spec)
            spec["components"]["normen"]["seed"]["allowLocalWitness"] = True
        self.assertTrue(any("allowLocalWitness: true is forbidden when spec.typ is 'prod'" in f for f in findings(prod_local_witness)))

        # Seed fail-closed rules: intake image, corpus mutual exclusion / requirement, witness attestations, disjoint keys.
        def seed_without_intake(spec):
            valid_bau_normen(spec)
            del spec["components"]["normen"]["images"]["intake"]
        one(self, seed_without_intake, "requires spec.components.normen.images.intake")

        def seed_without_corpus(spec):
            valid_bau_normen(spec)
            del spec["components"]["normen"]["seed"]["corpusConfigMap"]
        one(self, seed_without_corpus, "requires seed.corpusConfigMap or seed.corpusPvc")

        def seed_both_corpus(spec):
            valid_bau_normen(spec)
            spec["components"]["normen"]["seed"]["corpusPvc"] = "normen-corpus-pvc"
        one(self, seed_both_corpus, "mutually exclusive")

        def seed_no_witness_att(spec):
            valid_bau_normen(spec)
            spec["components"]["normen"]["seed"]["allowLocalWitness"] = False
        one(self, seed_no_witness_att, "witnessAttestationsConfigMapName")

        def seed_same_key_ids(spec):
            valid_bau_normen(spec)
            spec["components"]["normen"]["seed"]["releaseKeyId"] = "key:normen-seed/same"
            spec["components"]["normen"]["seed"]["witnessKeyId"] = "key:normen-seed/same"
        one(self, seed_same_key_ids, "strictly disjoint")

        # Epochs, SPIFFE paths, and zero-secret guard on connectComponent.
        def bad_epoch(spec):
            valid_bau_normen(spec)
            spec["components"]["normen"]["activeEpoch"] = 3
            spec["components"]["normen"]["announcedReclassEpoch"] = 2
        one(self, bad_epoch, "must be >= activeEpoch")

        def bad_spiffe_dot(spec):
            valid_bau_normen(spec)
            spec["components"]["normen"]["extraCallerSpiffePaths"] = ["ns/rule-store/../core"]
        self.assertTrue(any("dot or empty segments" in f for f in findings(bad_spiffe_dot)))

        def bad_spiffe_cross_stream(spec):
            valid_bau_normen(spec)
            spec["components"]["normen"]["extraCallerSpiffePaths"] = ["stream/other"]
        self.assertTrue(any("stream" in f.lower() for f in findings(bad_spiffe_cross_stream)))

        def bad_spiffe_stream_mixed_case(spec):
            valid_bau_normen(spec)
            spec["components"]["normen"]["extraCallerSpiffePaths"] = ["ns/Stream/sa/x"]
        self.assertTrue(any("stream" in f.lower() for f in findings(bad_spiffe_stream_mixed_case)))

        def bad_spiffe_self_identity(spec):
            valid_bau_normen(spec)
            spec["components"]["normen"]["extraCallerSpiffePaths"] = ["ns/rule-store/sa/normen-api"]
        self.assertTrue(any("normen-api" in f for f in findings(bad_spiffe_self_identity)))

        def connect_secret_marker(spec):
            valid_bau_normen(spec)
            spec["components"]["normen"]["connectComponent"]["description"] = "token:leak-not-allowed"
        one(self, connect_secret_marker, "must not contain secret or token markers")

        # Issue #154: Part B intake & governance validation and prod/exp/RWO guards.
        def valid_bau_part_b(spec):
            valid_bau_normen(spec)
            spec["eintritt"]["appDomain"] = "apps.nordwind.example"
            spec["components"]["normen"]["intake"] = {
                "enabled": True,
                "maxRequestBytes": 52428800,
                "corpusPvc": "normen-intake-corpus-pvc",
            }
            spec["components"]["normen"]["governance"] = {
                "enabled": True,
                "statePvc": "normen-governance-state-pvc",
                "corpusPvc": "normen-gov-corpus-pvc",
                "apiMemoryLimit": "1Gi",
                "forgejo": {"enabled": True},
            }
        self.assertEqual(findings(valid_bau_part_b), [])

        def prod_intake_refused(spec):
            valid_prod_normen(spec)
            spec["eintritt"]["appDomain"] = "apps.nordwind.example"
            spec["components"]["normen"]["intake"] = {"enabled": True}
            spec["components"]["normen"]["governance"] = {"enabled": False}
        fs_prod_in = findings(prod_intake_refused)
        self.assertTrue(any("intake.enabled: true is currently restricted to spec.typ: bau" in f for f in fs_prod_in), fs_prod_in)

        def prod_gov_refused(spec):
            valid_prod_normen(spec)
            spec["components"]["normen"]["replicas"] = 1
            spec["components"]["normen"]["governance"] = {
                "enabled": True,
                "statePvc": "normen-state",
                "corpusPvc": "normen-gov-corpus",
            }
        fs_prod_gov = findings(prod_gov_refused)
        self.assertTrue(any("governance.enabled: true is currently restricted to spec.typ: bau" in f for f in fs_prod_gov), fs_prod_gov)

        def exp_intake_refused(spec):
            valid_bau_part_b(spec)
            spec["typ"] = "exp"
            spec["components"]["normen"]["seed"]["demoEntities"] = False
            spec["components"]["normen"]["governance"]["enabled"] = False
        fs_exp_in = findings(exp_intake_refused)
        self.assertTrue(any("intake.enabled: true is currently restricted to spec.typ: bau" in f for f in fs_exp_in), fs_exp_in)

        def exp_gov_refused(spec):
            valid_bau_part_b(spec)
            spec["typ"] = "exp"
            spec["components"]["normen"]["seed"]["demoEntities"] = False
            spec["components"]["normen"]["intake"]["enabled"] = False
        fs_exp_gov = findings(exp_gov_refused)
        self.assertTrue(any("governance.enabled: true is currently restricted to spec.typ: bau" in f for f in fs_exp_gov), fs_exp_gov)

        def intake_without_governance(spec):
            valid_bau_part_b(spec)
            spec["components"]["normen"]["governance"]["enabled"] = False
        one(self, intake_without_governance, "requires spec.components.normen.governance.enabled: true")

        def intake_over_50mib(spec):
            valid_bau_part_b(spec)
            spec["components"]["normen"]["intake"]["maxRequestBytes"] = 52428801
        self.assertTrue(any("52428800" in f for f in findings(intake_over_50mib)))

        def intake_no_app_domain(spec):
            valid_bau_part_b(spec)
            spec["eintritt"].pop("appDomain", None)
        one(self, intake_no_app_domain, "requires spec.eintritt.appDomain")

        def intake_port_collision(spec):
            valid_bau_part_b(spec)
            spec["components"]["normen"]["intake"]["controlPort"] = 8445
            spec["components"]["normen"]["intake"]["uploadPort"] = 8445
        one(self, intake_port_collision, "must be distinct")

        def gov_replicas_2(spec):
            valid_bau_part_b(spec)
            spec["components"]["normen"]["replicas"] = 2
        one(self, gov_replicas_2, "requires spec.components.normen.replicas: 1")

        def gov_missing_corpus(spec):
            valid_bau_part_b(spec)
            del spec["components"]["normen"]["governance"]["corpusPvc"]
        one(self, gov_missing_corpus, "requires explicit governance.corpusConfigMap or governance.corpusPvc")

        def gov_missing_state_pvc(spec):
            valid_bau_part_b(spec)
            del spec["components"]["normen"]["governance"]["statePvc"]
        one(self, gov_missing_state_pvc, "statePvc")

        def gov_low_memory(spec):
            valid_bau_part_b(spec)
            spec["components"]["normen"]["governance"]["apiMemoryLimit"] = "512Mi"
        self.assertTrue(any("apiMemoryLimit" in f for f in findings(gov_low_memory)))

        def gov_malformed_memory(spec):
            valid_bau_part_b(spec)
            spec["components"]["normen"]["governance"]["apiMemoryLimit"] = "notanintGi"
        self.assertTrue(any("apiMemoryLimit" in f for f in findings(gov_malformed_memory)))

        def rwo_gov_intake_pvc(spec):
            valid_bau_part_b(spec)
            spec["components"]["normen"]["intake"]["corpusPvc"] = "normen-gov-corpus-pvc"
        one(self, rwo_gov_intake_pvc, "same RWO PVC")

        def rwo_state_corpus_pvc(spec):
            valid_bau_part_b(spec)
            spec["components"]["normen"]["governance"]["statePvc"] = "normen-gov-corpus-pvc"
        one(self, rwo_state_corpus_pvc, "distinct from seed/intake/governance corpusPvc")

        # Host chart 0.1.50 Wave-1 pass-through fields: enterpriseBinding + seed primaryCorpusDir/primaryManifestSha256/baselineContractsFile.
        def valid_bau_w1_passthrough(spec):
            valid_bau_normen(spec)
            spec["components"]["normen"]["enterpriseBinding"] = {
                "configMapName": "normen-enterprise-binding",
                "configMapKey": "nexus-enterprise.yaml",
            }
            spec["components"]["normen"]["seed"]["primaryCorpusDir"] = "/opt/normen-corpus/quelle"
            spec["components"]["normen"]["seed"]["primaryManifestSha256"] = "e" * 64
            spec["components"]["normen"]["seed"]["baselineContractsFile"] = "/opt/normen-corpus/basis/contracts.yaml"
        self.assertEqual(findings(valid_bau_w1_passthrough), [])

        def valid_exp_baseline_contracts(spec):
            valid_bau_normen(spec)
            spec["typ"] = "exp"
            spec["components"]["normen"]["seed"]["demoEntities"] = False
            spec["components"]["normen"]["seed"]["baselineContractsFile"] = "/opt/normen-corpus/basis/contracts.yaml"
        self.assertEqual(findings(valid_exp_baseline_contracts), [])

        def valid_prod_w1_passthrough(spec):
            valid_prod_normen(spec)
            spec["components"]["normen"]["enterpriseBinding"] = {"configMapName": "normen-enterprise-binding"}
            spec["components"]["normen"]["seed"]["primaryCorpusDir"] = "/opt/normen-corpus/quelle"
            spec["components"]["normen"]["seed"]["primaryManifestSha256"] = "sha256:" + "f" * 64
        self.assertEqual(findings(valid_prod_w1_passthrough), [])

        # Assert check.py's own semantic diagnostics directly (not only jv schema messages).
        for label, fn, want_semantic in (
            (
                "prod-baseline-contracts",
                lambda s: (valid_prod_normen(s), s["components"]["normen"]["seed"].update(baselineContractsFile="/opt/normen-corpus/basis/contracts.yaml")),
                "baselineContractsFile is unconditionally forbidden when spec.typ is 'prod'",
            ),
            (
                "prod-primary-dir-without-sha",
                lambda s: (valid_prod_normen(s), s["components"]["normen"]["seed"].update(primaryCorpusDir="/opt/normen-corpus/quelle")),
                "primaryCorpusDir requires spec.components.normen.seed.primaryManifestSha256 when spec.typ is 'prod'",
            ),
            (
                "orphan-primary-sha",
                lambda s: (valid_bau_normen(s), s["components"]["normen"]["seed"].update(primaryManifestSha256="e" * 64)),
                "primaryManifestSha256 requires spec.components.normen.seed.primaryCorpusDir",
            ),
            (
                "zero-primary-sha",
                lambda s: (valid_bau_normen(s), s["components"]["normen"]["seed"].update(primaryCorpusDir="/opt/normen-corpus/quelle", primaryManifestSha256="0" * 64)),
                "must be a non-zero 64-char lower-hex SHA-256 digest",
            ),
            (
                "prefixed-zero-primary-sha",
                lambda s: (valid_bau_normen(s), s["components"]["normen"]["seed"].update(primaryCorpusDir="/opt/normen-corpus/quelle", primaryManifestSha256="sha256:" + "0" * 64)),
                "must be a non-zero 64-char lower-hex SHA-256 digest",
            ),
            (
                "uppercase-primary-sha",
                lambda s: (valid_bau_normen(s), s["components"]["normen"]["seed"].update(primaryCorpusDir="/opt/normen-corpus/quelle", primaryManifestSha256="E" * 64)),
                "must be a non-zero 64-char lower-hex SHA-256 digest",
            ),
            (
                "traversal-primary-dir",
                lambda s: (valid_bau_normen(s), s["components"]["normen"]["seed"].update(primaryCorpusDir="/opt/normen-corpus/../etc")),
                "primaryCorpusDir ('/opt/normen-corpus/../etc') must be a clean absolute POSIX path",
            ),
            (
                "relative-primary-dir",
                lambda s: (valid_bau_normen(s), s["components"]["normen"]["seed"].update(primaryCorpusDir="opt/normen-corpus/quelle")),
                "primaryCorpusDir ('opt/normen-corpus/quelle') must be a clean absolute POSIX path",
            ),
            (
                "trailing-slash-primary-dir",
                lambda s: (valid_bau_normen(s), s["components"]["normen"]["seed"].update(primaryCorpusDir="/opt/normen-corpus/quelle/")),
                "primaryCorpusDir ('/opt/normen-corpus/quelle/') must be a clean absolute POSIX path",
            ),
            (
                "double-slash-primary-dir",
                lambda s: (valid_bau_normen(s), s["components"]["normen"]["seed"].update(primaryCorpusDir="/opt//normen-corpus/quelle")),
                "primaryCorpusDir ('/opt//normen-corpus/quelle') must be a clean absolute POSIX path",
            ),
            (
                "dot-segment-primary-dir",
                lambda s: (valid_bau_normen(s), s["components"]["normen"]["seed"].update(primaryCorpusDir="/opt/./normen-corpus/quelle")),
                "primaryCorpusDir ('/opt/./normen-corpus/quelle') must be a clean absolute POSIX path",
            ),
            (
                "traversal-baseline-file",
                lambda s: (valid_bau_normen(s), s["components"]["normen"]["seed"].update(baselineContractsFile="/opt/normen-corpus/../etc/passwd")),
                "baselineContractsFile ('/opt/normen-corpus/../etc/passwd') must be a clean absolute POSIX path",
            ),
            (
                "enterprise-binding-empty",
                lambda s: (valid_bau_normen(s), s["components"]["normen"].update(enterpriseBinding={})),
                "enterpriseBinding.configMapName (None) must be a valid DNS-1123 ConfigMap name",
            ),
            (
                "enterprise-binding-null",
                lambda s: (valid_bau_normen(s), s["components"]["normen"].update(enterpriseBinding=None)),
                "spec.components.normen.enterpriseBinding must be a mapping",
            ),
            (
                "enterprise-binding-key-dot",
                lambda s: (valid_bau_normen(s), s["components"]["normen"].update(enterpriseBinding={"configMapName": "normen-eb", "configMapKey": "."})),
                "enterpriseBinding.configMapKey ('.') must be a safe ConfigMap key",
            ),
            (
                "enterprise-binding-key-dotdot",
                lambda s: (valid_bau_normen(s), s["components"]["normen"].update(enterpriseBinding={"configMapName": "normen-eb", "configMapKey": ".."})),
                "enterpriseBinding.configMapKey ('..') must be a safe ConfigMap key",
            ),
            (
                "enterprise-binding-key-dotdotdata",
                lambda s: (valid_bau_normen(s), s["components"]["normen"].update(enterpriseBinding={"configMapName": "normen-eb", "configMapKey": "..data"})),
                "enterpriseBinding.configMapKey ('..data') must be a safe ConfigMap key",
            ),
            (
                "enterprise-binding-key-slash",
                lambda s: (valid_bau_normen(s), s["components"]["normen"].update(enterpriseBinding={"configMapName": "normen-eb", "configMapKey": "a/b"})),
                "enterpriseBinding.configMapKey ('a/b') must be a safe ConfigMap key",
            ),
        ):
            with self.subTest(w1_neg=label):
                fs = findings(fn)
                self.assertTrue(any(want_semantic in f for f in fs), f"{label}: missing {want_semantic!r} in {fs}")

        # Host chart 0.1.51 Part B proverTools & allowedHold4CallbackSpiffeIds positive and fail-closed negative tests.
        def valid_bau_0151(spec):
            valid_bau_part_b(spec)
            spec["core"]["adapterChart"] = {"version": "0.2.0-b7dbe6f", "digest": "sha256:" + "5" * 64}
            spec["core"]["adapters"] = [{"name": "bestand", "port": 8443}]
            spec["core"]["schedulerChart"] = {"version": "0.1.0-b7dbe6f", "digest": "sha256:" + "6" * 64}
            spec["core"]["schedulers"] = [
                {"name": "ticker", "lifecycle": "active", "bindings": ["vertragsfrist"], "startCapabilities": ["vertragsfrist"], "adapters": [{"name": "bestand", "port": 8443}]},
                {"name": "paused", "lifecycle": "disabled", "bindings": ["vertragsfrist"], "startCapabilities": ["vertragsfrist"], "adapters": [{"name": "bestand", "port": 8443}]},
            ]
            spec["components"]["normen"]["governance"]["proverTools"] = {"pvcName": "normen-prover-tools-pvc"}
            spec["components"]["normen"]["governance"]["allowedHold4CallbackSpiffeIds"] = [
                f"spiffe://{spec['trustDomain']}/{spec['core']['kernelPath']}",
                f"spiffe://{spec['trustDomain']}/adapter/bestand",
                f"spiffe://{spec['trustDomain']}/scheduler/ticker",
                f"spiffe://{spec['trustDomain']}/ns/hold4-cb/sa/confirm-service",
            ]
        self.assertEqual(findings(valid_bau_0151), [])

        def valid_bau_0151_custom_paths(spec):
            valid_bau_0151(spec)
            spec["components"]["normen"]["governance"]["proverTools"] = {
                "pvcName": "normen-prover-tools-pvc",
                "mountPath": "/opt/prover-bin",
                "kernelDir": "/opt/prover-bin/k",
                "solverDir": "/opt/prover-bin/s",
            }
        self.assertEqual(findings(valid_bau_0151_custom_paths), [])

        # Dormant proverTools + allowedHold4CallbackSpiffeIds with governance.enabled: false pass on prod and exp cleanly.
        def valid_dormant_on_tier(tier):
            def _fn(spec):
                valid_bau_0151(spec)
                spec["typ"] = tier
                spec["core"]["allowStagingSyntheticKeys"] = False
                spec["components"]["normen"]["replicas"] = 2
                spec["components"]["normen"]["seed"]["demoEntities"] = False
                spec["components"]["normen"]["seed"]["allowLocalWitness"] = False
                spec["components"]["normen"]["seed"]["witnessAttestationsConfigMapName"] = "normen-witness-att"
                spec["components"]["normen"]["intake"]["enabled"] = False
                spec["components"]["normen"]["governance"]["enabled"] = False
                if tier == "prod":
                    spec["datenbank"]["multiAz"] = True
            return _fn
        self.assertEqual(findings(valid_dormant_on_tier("prod")), [])
        self.assertEqual(findings(valid_dormant_on_tier("exp")), [])

        for label, fn, want_semantic in (
            ("pt-null", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"].update(proverTools=None)), "proverTools must be a mapping"),
            ("pt-empty", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"].update(proverTools={})), "proverTools.pvcName"),
            ("pt-unknown-key", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"]["proverTools"].update(extra="x")), "unsupported key"),
            ("pt-pvc-collides-state", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"]["proverTools"].update(pvcName="normen-governance-state-pvc")), "proverTools.pvcName"),
            ("pt-pvc-collides-gov-corpus", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"]["proverTools"].update(pvcName="normen-gov-corpus-pvc")), "proverTools.pvcName"),
            ("pt-pvc-collides-intake-corpus", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"]["proverTools"].update(pvcName="normen-intake-corpus-pvc")), "proverTools.pvcName"),
            ("pt-mount-shadow-app", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"]["proverTools"].update(mountPath="/opt/nexus-normen")), "does not shadow /opt/nexus-normen"),
            ("pt-mount-shadow-corpus", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"]["proverTools"].update(mountPath="/opt/normen-corpus/sub")), "does not shadow /opt/nexus-normen"),
            ("pt-mount-outside-opt", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"]["proverTools"].update(mountPath="/usr/local/tools")), "clean absolute path under /opt"),
            ("pt-mount-traversal", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"]["proverTools"].update(mountPath="/opt/nexus-tools/../etc")), "clean absolute path under /opt"),
            ("pt-kernel-outside-mount", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"]["proverTools"].update(kernelDir="/opt/nexus-kernel/bin")), "inside mountPath"),
            ("pt-kernel-prefix-spoof", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"]["proverTools"].update(kernelDir="/opt/nexus-tools-evil/kernel")), "inside mountPath"),
            ("pt-solver-outside-mount", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"]["proverTools"].update(solverDir="/opt/nexus-solvers/bin")), "inside mountPath"),
            ("pt-solver-traversal", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"]["proverTools"].update(solverDir="/opt/nexus-tools/../solvers")), "inside mountPath"),
            ("h4-empty", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[])), "non-empty list of 1..8"),
            ("h4-null", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=None)), "non-empty list of 1..8"),
            ("h4-duplicate", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{s['trustDomain']}/core/kernel", f"spiffe://{s['trustDomain']}/core/kernel"])), "is duplicated"),
            ("h4-foreign-td", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=["spiffe://other.example/core/kernel"])), "must match spec.trustDomain"),
            ("h4-spoof-td", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{s['trustDomain']}.evil/core/kernel"])), "must match spec.trustDomain"),
            ("h4-wildcard", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{s['trustDomain']}/ns/*/sa/*"])), "invalid SPIFFE path"),
            ("h4-stream-self", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{s['trustDomain']}/stream/alpha"])), "Stream SPIFFE identity"),
            ("h4-stream-cross", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{s['trustDomain']}/stream/beta"])), "Stream SPIFFE identity"),
            ("h4-ns-same-stream", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{s['trustDomain']}/ns/stream-alpha/sa/hold4-confirm"])), "must not target Stream namespace"),
            ("h4-ns-cross-stream", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{s['trustDomain']}/ns/stream-beta/sa/confirm"])), "must not target Stream namespace"),
            ("h4-caller-overlap", lambda s: (valid_bau_0151(s), s["components"]["normen"].update(extraCallerSpiffePaths=["ns/hold4-cb/sa/confirm-service"])), "strictly disjoint from general normen-api callers"),
            ("h4-reserved-core", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{s['trustDomain']}/ns/core/sa/nexus-kernel-node"])), "reserved host namespace"),
            ("h4-reserved-rule-store-api", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{s['trustDomain']}/ns/rule-store/sa/normen-api"])), "reserved host namespace"),
            ("h4-reserved-rule-store-other", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{s['trustDomain']}/ns/rule-store/sa/other"])), "reserved host namespace"),
            ("h4-reserved-kube-system", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{s['trustDomain']}/ns/kube-system/sa/coredns"])), "reserved host namespace"),
            ("h4-reserved-argocd", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{s['trustDomain']}/ns/argocd/sa/argocd-server"])), "reserved host namespace"),
            ("h4-reserved-kosten", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{s['trustDomain']}/ns/kosten/sa/ledger"])), "reserved host namespace"),
            ("h4-reserved-ctrl-ns", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{s['trustDomain']}/ns/{s['workspaces']['controller']['namespace']}/sa/ctrl"])), "reserved host namespace"),
            ("h4-undeclared-adapter", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{s['trustDomain']}/adapter/ghost"])), "undeclared adapter"),
            ("h4-ns-adapter-refused", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{s['trustDomain']}/ns/adapter-bestand/sa/binding-adapter"])), "must use adapter/<name>"),
            ("h4-disabled-scheduler", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{s['trustDomain']}/scheduler/paused"])), "undeclared or disabled scheduler"),
            ("h4-ns-scheduler-refused", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{s['trustDomain']}/ns/scheduler-ticker/sa/scheduler"])), "must use scheduler/<name>"),
            ("h4-arbitrary-path", lambda s: (valid_bau_0151(s), s["components"]["normen"]["governance"].update(allowedHold4CallbackSpiffeIds=[f"spiffe://{s['trustDomain']}/entry/gateway"])), "must name spec.core.kernelPath"),
        ):
            with self.subTest(gov0151_neg=label):
                fs = findings(fn)
                self.assertTrue(any(want_semantic in f for f in fs), f"{label}: missing {want_semantic!r} in {fs}")

    def test_nonprod_cell_generation_and_reset_triple_gate(self):
        """Verify Issue #175 fail-closed triple-gated Non-Prod Wall across installation.schema.json, check.py,
        PIN.json kernelGeneration gate, and CLI subprocess execution."""
        import shutil
        import subprocess
        import sys
        from unittest import mock

        self.assertEqual(check.schema_findings(SCHEMA), [])
        self.assertEqual(check.kernel_contract_integrity_findings(), [])
        self.assertTrue(check.kernel_supports_generation())

        def make_core(spec, *, typ="bau", datenklasse="synthetisch", nonprod=None, generation=None):
            spec["typ"] = typ
            spec["datenklasse"] = datenklasse
            spec["core"] = sample_core()
            if typ == "prod":
                spec["datenbank"]["multiAz"] = True
            if nonprod is not None:
                spec["nonprod"] = nonprod
            else:
                spec.pop("nonprod", None)
            if generation is not None:
                spec["core"]["generation"] = generation
            else:
                spec["core"].pop("generation", None)

        # Positive cases on live pinned 0.2.16 contract (kernelGeneration: true): bau/exp + synthetisch + generation/allowCellReset.
        self.assertEqual(findings(lambda s: make_core(s, typ="bau", datenklasse="synthetisch", nonprod={"allowCellReset": True})), [])
        self.assertEqual(findings(lambda s: make_core(s, typ="exp", datenklasse="synthetisch", nonprod={"allowCellReset": True})), [])
        self.assertEqual(findings(lambda s: make_core(s, typ="bau", datenklasse="synthetisch", nonprod={"allowCellReset": True}, generation="gen-0001")), [])
        self.assertEqual(findings(lambda s: make_core(s, typ="exp", datenklasse="synthetisch", generation="gen-0002")), [])
        self.assertEqual(findings(lambda s: make_core(s, typ="bau", datenklasse="betrieblich", nonprod={"allowCellReset": False})), [])
        self.assertEqual(findings(lambda s: make_core(s, typ="prod", datenklasse="betrieblich")), [])

        # Prod refuses BOTH spec.nonprod (even empty or allowCellReset: false) AND spec.core.generation at schema + check.py!
        for label, mut, want_schema, want_check in (
            ("prod-nonprod-empty", lambda s: make_core(s, typ="prod", datenklasse="synthetisch", nonprod={}), "'allOf' failed", "spec.nonprod is forbidden when spec.typ is 'prod'"),
            ("prod-nonprod-false", lambda s: make_core(s, typ="prod", datenklasse="synthetisch", nonprod={"allowCellReset": False}), "'allOf' failed", "spec.nonprod is forbidden when spec.typ is 'prod'"),
            ("prod-nonprod-true", lambda s: make_core(s, typ="prod", datenklasse="synthetisch", nonprod={"allowCellReset": True}), "'allOf' failed", "spec.nonprod.allowCellReset: true is forbidden when spec.typ is 'prod'"),
            ("prod-generation", lambda s: make_core(s, typ="prod", datenklasse="synthetisch", generation="gen-0001"), "'allOf' failed", "spec.core.generation is forbidden when spec.typ is 'prod'"),
            ("betrieblich-allow-reset", lambda s: make_core(s, typ="bau", datenklasse="betrieblich", nonprod={"allowCellReset": True}), "'allOf' failed", "spec.nonprod.allowCellReset: true requires spec.datenklasse: 'synthetisch'"),
            ("maskiert-generation", lambda s: make_core(s, typ="exp", datenklasse="personenbezogen-maskiert", generation="gen-0001"), "'allOf' failed", "spec.core.generation requires spec.datenklasse: 'synthetisch'"),
            ("gen-0000-refused", lambda s: make_core(s, typ="bau", datenklasse="synthetisch", generation="gen-0000"), "'not' failed", "must not be 'gen-0000'"),
            ("gen-bad-format", lambda s: make_core(s, typ="bau", datenklasse="synthetisch", generation="gen-12"), "does not match pattern", "must match ^gen-[0-9]{4}$"),
            ("nonprod-unknown-key", lambda s: make_core(s, typ="bau", datenklasse="synthetisch", nonprod={"extra": True}), "additional properties 'extra' not allowed", "unsupported key 'extra'"),
        ):
            with self.subTest(neg=label):
                fs = findings(mut)
                self.assertTrue(any(want_schema in f for f in fs), f"{label}: missing schema finding {want_schema!r} in {fs}")
                self.assertTrue(any(want_check in f for f in fs), f"{label}: missing check finding {want_check!r} in {fs}")

        # P1-4 + P3-1 lockstep integrity: flag without schema, schema without flag, non-object schema,
        # non-boolean flag, and tampered SHA-256 MUST ALL fail closed!
        with tempfile.TemporaryDirectory(prefix="nw-gen-pin-") as tmp:
            import hashlib
            td = pathlib.Path(tmp)
            base_pin = json.loads(check.KERNEL_PIN.read_text(encoding="utf-8"))
            base_pin.pop("kernelGeneration", None)
            base_schema = json.loads(check.KERNEL_SCHEMA.read_text(encoding="utf-8"))
            base_schema["properties"]["installation"]["properties"].pop("generation", None)

            def write_contract(stem, schema_obj, pin_patch, *, corrupt_sha=False):
                d = td / stem
                d.mkdir()
                sp = d / "values.schema.json"
                raw = json.dumps(schema_obj).encode("utf-8")
                sp.write_bytes(raw)
                pin_copy = copy.deepcopy(base_pin)
                pin_copy["files"]["values.schema.json"] = ("0" * 64) if corrupt_sha else hashlib.sha256(raw).hexdigest()
                pin_copy.update(pin_patch)
                pp = d / "PIN.json"
                pp.write_text(json.dumps(pin_copy), encoding="utf-8")
                return sp, pp

            # (0) Both off -> consistent, disabled; spec.core.generation is refused fail-closed on bau/exp + synthetisch.
            sp_off, pp_off = write_contract("both-off", base_schema, {})
            self.assertEqual(check.kernel_contract_integrity_findings(sp_off, pp_off), [])
            with mock.patch.object(check, "KERNEL_PIN", pp_off), mock.patch.object(check, "KERNEL_SCHEMA", sp_off):
                self.assertFalse(check.kernel_supports_generation())
                one(self, lambda s: make_core(s, typ="bau", datenklasse="synthetisch", generation="gen-0001"), "sets kernelGeneration: true")

            # (a) Flag true WITHOUT installation.generation in values.schema.json -> refused fail-closed!
            sp_flag_only, pp_flag_only = write_contract("flag-only", base_schema, {"kernelGeneration": True})
            self.assertTrue(any("disagree" in f for f in check.kernel_contract_integrity_findings(sp_flag_only, pp_flag_only)))
            self.assertFalse(check.kernel_supports_generation(sp_flag_only, pp_flag_only))

            # (b) installation.generation in values.schema.json WITHOUT kernelGeneration: true -> refused fail-closed!
            schema_with_gen = copy.deepcopy(base_schema)
            schema_with_gen["properties"]["installation"]["properties"]["generation"] = {
                "type": "string", "pattern": "^$|^gen-[0-9]{4}$", "not": {"const": "gen-0000"},
            }
            sp_schema_only, pp_schema_only = write_contract("schema-only", schema_with_gen, {})
            self.assertTrue(any("disagree" in f for f in check.kernel_contract_integrity_findings(sp_schema_only, pp_schema_only)))
            self.assertFalse(check.kernel_supports_generation(sp_schema_only, pp_schema_only))

            # (c) Non-object installation.generation in values.schema.json -> refused fail-closed!
            schema_bad_gen = copy.deepcopy(base_schema)
            schema_bad_gen["properties"]["installation"]["properties"]["generation"] = True
            sp_bad_obj, pp_bad_obj = write_contract("bad-obj", schema_bad_gen, {"kernelGeneration": True})
            self.assertTrue(any("JSON Schema object" in f for f in check.kernel_contract_integrity_findings(sp_bad_obj, pp_bad_obj)))
            self.assertFalse(check.kernel_supports_generation(sp_bad_obj, pp_bad_obj))

            # (d) Non-boolean kernelGeneration in PIN.json -> refused fail-closed!
            sp_bad_flag, pp_bad_flag = write_contract("bad-flag", schema_with_gen, {"kernelGeneration": "true"})
            self.assertTrue(any("must be a boolean" in f for f in check.kernel_contract_integrity_findings(sp_bad_flag, pp_bad_flag)))
            self.assertFalse(check.kernel_supports_generation(sp_bad_flag, pp_bad_flag))

            # (e) Tampered SHA-256 -> refused fail-closed!
            sp_bad_sha, pp_bad_sha = write_contract("bad-sha", schema_with_gen, {"kernelGeneration": True}, corrupt_sha=True)
            self.assertTrue(any("does not match PIN.json" in f for f in check.kernel_contract_integrity_findings(sp_bad_sha, pp_bad_sha)))
            self.assertFalse(check.kernel_supports_generation(sp_bad_sha, pp_bad_sha))

            # (f) Consistent lockstep pin + schema -> bau/exp + synthetisch passes; prod & non-synthetisch STILL fail closed!
            sp_ok, pp_ok = write_contract("both-ok", schema_with_gen, {"kernelGeneration": True})
            self.assertEqual(check.kernel_contract_integrity_findings(sp_ok, pp_ok), [])
            with mock.patch.object(check, "KERNEL_PIN", pp_ok), mock.patch.object(check, "KERNEL_SCHEMA", sp_ok):
                self.assertTrue(check.kernel_supports_generation())
                self.assertEqual(findings(lambda s: make_core(s, typ="bau", datenklasse="synthetisch", nonprod={"allowCellReset": True}, generation="gen-0001")), [])
                self.assertEqual(findings(lambda s: make_core(s, typ="exp", datenklasse="synthetisch", generation="gen-0002")), [])
                prod_gen = findings(lambda s: make_core(s, typ="prod", datenklasse="synthetisch", generation="gen-0001"))
                self.assertTrue(any("'allOf' failed" in f for f in prod_gen), prod_gen)
                self.assertTrue(any("spec.core.generation is forbidden when spec.typ is 'prod'" in f for f in prod_gen), prod_gen)
                non_syn_gen = findings(lambda s: make_core(s, typ="bau", datenklasse="betrieblich", generation="gen-0001"))
                self.assertTrue(any("'allOf' failed" in f for f in non_syn_gen), non_syn_gen)
                self.assertTrue(any("requires spec.datenklasse: 'synthetisch'" in f for f in non_syn_gen), non_syn_gen)

            # CLI subprocess proof: prod + nonprod/generation exits 1 fail-closed.
            cli_base = td / "cli-repo"
            (cli_base / "infra" / "installationen").mkdir(parents=True)
            (cli_base / "infra" / "konten").mkdir(parents=True)
            shutil.copy2(HERE.parent / "konten" / "999988887777.yaml", cli_base / "infra" / "konten" / "999988887777.yaml")
            harbor_raw = (HERE / "harbor.yaml").read_text(encoding="utf-8")
            prod_fixture = cli_base / "infra" / "installationen" / "harbor.yaml"
            prod_fixture.write_text(
                harbor_raw
                .replace("  typ: bau\n", "  typ: prod\n  nonprod:\n    allowCellReset: true\n", 1)
                .replace("    kernelReady: false\n", "    kernelReady: false\n    generation: gen-0001\n", 1),
                encoding="utf-8",
            )
            proc = subprocess.run([sys.executable, str(HERE / "check.py"), str(prod_fixture)], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertIn("spec.nonprod is forbidden when spec.typ is 'prod'", proc.stderr)
            self.assertIn("spec.core.generation is forbidden when spec.typ is 'prod'", proc.stderr)

    def test_key_authority_distinct_team_hardware_quorum_and_guards(self):
        """Issue #187 (OD-4 / N13i): fail-closed layer-contract/PIN.json controllerKeyAuthority pin gate,
        distinct-team hardware-backed Kind::KeyAuthority keys in spec.core.keyList across both
        installation.schema.json (non-vacuous jv proof) and check.py (bau & prod), weak small-order
        Ed25519 torsion point & uppercase-hex refusal, and fail-closed custody/isolation guards."""
        import hashlib

        # Genuine, non-weak compressed Edwards25519 public keys (distinct from RFC 8032 / trivial seeds).
        ka_pubs = (
            "274637b1220c9029b26286e7139665e68fc8b6acdbdab757785cc3899af6f715",
            "8dae9d78688540934263b95d9b4655bef8dbc967f6a6bf9b53f0b9b6332543e6",
            "757b133034d2e40e2c2546d4a63829fa077636b6c56dab3e1a0d6805e5b2d183",
            "25887eb04f1348ee114ba2185f54c331fc089e2a98daab954c4cfab25750c112",
            "17842d92f3d62baec56e3217def72ebffd59b74e149f4b0100a9ee5e6d50f7e8",
        )

        def redigest(core):
            canon = json.dumps(core["keyList"]["list"], sort_keys=True, separators=(",", ":")).encode("utf-8")
            core["keyList"]["digest"] = "sha256:" + hashlib.sha256(canon).hexdigest()

        def ka(kid, pub_idx, team, *, hw=True, extra=None):
            entry = {
                "id": kid,
                "scheme": "ed25519",
                "public": ka_pubs[pub_idx] if isinstance(pub_idx, int) else pub_idx,
                "kinds": ["key-authority"],
                "from": "2026-01-01T00:00:00Z",
            }
            if team is not None:
                entry["ownerTeam"] = team
            if hw is not None:
                entry["hardwareBacked"] = hw
            if extra:
                entry.update(extra)
            return entry

        def make_kms_ka(spec, keys, *, typ="bau", allow_staging=False):
            spec["typ"] = typ
            spec["core"] = sample_core()
            spec["core"]["kernelReady"] = True
            spec["core"]["signer"] = {"kms": True, "key": "node-kms-1"}
            if allow_staging:
                spec["core"]["allowStagingSyntheticKeys"] = True
            spec["core"]["keyList"] = {"digest": "", "list": {"keys": keys}}
            redigest(spec["core"])

        # 0. Fail-closed layer-contract/PIN.json controllerKeyAuthority pin gate:
        #    Live b7dbe6f PIN sets controllerKeyAuthority: true -> key-authority is unlocked on the live PIN,
        #    while a locked (controllerKeyAuthority: false) PIN MUST still fail closed.
        self.assertEqual(check.layer_contract_key_authority_findings(), [])
        self.assertTrue(check.layer_supports_key_authority())

        with tempfile.TemporaryDirectory(prefix="nexus-ka-pin-") as tmp:
            td = pathlib.Path(tmp)
            live_pin = json.loads(check.LAYER_CONTRACT_PIN.read_text(encoding="utf-8"))

            def write_layer_pin(stem, patch, *, corrupt_apps_sha=False):
                p = copy.deepcopy(live_pin)
                p.update(patch)
                if corrupt_apps_sha:
                    p["files"]["templates/applications.yaml"] = "0" * 64
                pp = td / f"{stem}.pin.json"
                pp.write_text(json.dumps(p), encoding="utf-8")
                return pp

            locked_pin = write_layer_pin("locked", {"controllerKeyAuthority": False})
            self.assertEqual(check.layer_contract_key_authority_findings(locked_pin), [])
            self.assertFalse(check.layer_supports_key_authority(locked_pin))
            with mock.patch.object(check, "LAYER_CONTRACT_PIN", locked_pin):
                one(
                    self,
                    lambda s: make_kms_ka(s, [
                        ka("key:key-authority/sec-1", 0, "security"),
                        ka("key:key-authority/ops-1", 1, "operations"),
                    ]),
                    "sets controllerKeyAuthority: true",
                )

            # Non-boolean, JSON null, absent controllerKeyAuthority, commit mismatch with schema PIN, and tampered applications.yaml SHA-256.
            absent_pin_doc = copy.deepcopy(live_pin)
            absent_pin_doc.pop("controllerKeyAuthority", None)
            absent_pin = td / "absent.pin.json"
            absent_pin.write_text(json.dumps(absent_pin_doc), encoding="utf-8")
            self.assertEqual(check.layer_contract_key_authority_findings(absent_pin), [])
            self.assertFalse(check.layer_supports_key_authority(absent_pin))

            null_pin = write_layer_pin("null-type", {"controllerKeyAuthority": None})
            self.assertTrue(
                any("controllerKeyAuthority must be a boolean" in f for f in check.layer_contract_key_authority_findings(null_pin))
            )
            self.assertFalse(check.layer_supports_key_authority(null_pin))

            bad_type_pin = write_layer_pin("bad-type", {"controllerKeyAuthority": "true"})
            self.assertTrue(
                any("controllerKeyAuthority must be a boolean" in f for f in check.layer_contract_key_authority_findings(bad_type_pin))
            )
            self.assertFalse(check.layer_supports_key_authority(bad_type_pin))

            commit_mismatch_pin = write_layer_pin("commit-mismatch", {"controllerKeyAuthority": True, "commit": "1" * 40})
            self.assertTrue(
                any("differs from infra/installation/schema/PIN.json" in f for f in check.layer_contract_key_authority_findings(commit_mismatch_pin))
            )
            self.assertFalse(check.layer_supports_key_authority(commit_mismatch_pin))

            bad_sha_pin = write_layer_pin("bad-sha", {"controllerKeyAuthority": True}, corrupt_apps_sha=True)
            self.assertTrue(
                any("does not match PIN.json" in f for f in check.layer_contract_key_authority_findings(bad_sha_pin))
            )
            self.assertFalse(check.layer_supports_key_authority(bad_sha_pin))

            unlocked_pin = write_layer_pin("unlocked", {"controllerKeyAuthority": True})
            self.assertEqual(check.layer_contract_key_authority_findings(unlocked_pin), [])
            self.assertTrue(check.layer_supports_key_authority(unlocked_pin))

            with mock.patch.object(check, "LAYER_CONTRACT_PIN", unlocked_pin):
                # 1. Valid distinct-team hardware-backed quorum on both bau and prod.
                for inst_typ in ("bau", "prod"):
                    self.assertEqual(
                        findings(lambda s, t=inst_typ: make_kms_ka(s, [
                            ka("key:key-authority/sec-1", 0, "security"),
                            ka("key:key-authority/ops-1", 1, "operations"),
                        ], typ=t)),
                        [],
                        f"expected distinct-team hardware-backed key-authority quorum to pass on {inst_typ}",
                    )

                # 2. Routine rotation via `until` (sharing exact ownerTeam spelling), separate emergency
                #    compromise revocation via `revokedAfter` (never deadlocks revocation even at <2 live teams),
                #    and disjoint [from, until) windows.
                self.assertEqual(
                    findings(lambda s: make_kms_ka(s, [
                        ka("key:key-authority/sec-1", 0, "security", extra={"until": "2027-01-01T00:00:00Z"}),
                        ka("key:key-authority/sec-2", 1, "security", extra={"from": "2026-12-01T00:00:00Z"}),
                        ka("key:key-authority/ops-1", 2, "operations", extra={"until": "2028-01-01T00:00:00Z"}),
                    ])),
                    [],
                )
                self.assertEqual(
                    findings(lambda s: make_kms_ka(s, [
                        ka("key:key-authority/sec-1", 0, "security", extra={"revokedAfter": "2026-06-01T00:00:00Z"}),
                        ka("key:key-authority/ops-1", 1, "operations"),
                    ])),
                    [],
                )
                self.assertEqual(
                    findings(lambda s: make_kms_ka(s, [
                        ka("key:key-authority/sec-old", 0, "security", extra={"until": "2026-06-01T00:00:00Z"}),
                        ka("key:key-authority/ops-new", 1, "operations", extra={"from": "2027-01-01T00:00:00Z"}),
                    ])),
                    [],
                )

                # 3. Combined bau manifest (OD-4): allowStagingSyntheticKeys: true for rule-release PLUS
                #    dedicated non-synthetic distinct-team hardware-backed key-authority keys.
                self.assertEqual(
                    findings(lambda s: make_kms_ka(s, [
                        {
                            "id": "key:regelautor/kanzlei-nordlicht-test-1",
                            "scheme": "ed25519",
                            "public": "2e87aa80b909a247f2603207bf543b622694ba75e91ecb6028e3fd78807ee85b",
                            "kinds": ["rule-release"],
                            "from": "2026-01-01T00:00:00Z",
                        },
                        ka("key:key-authority/sec-1", 0, "security"),
                        ka("key:key-authority/ops-1", 1, "operations"),
                    ], typ="bau", allow_staging=True)),
                    [],
                )

                # 4. Negative fail-closed matrix proving BOTH installation.schema.json (when want_schema is set)
                #    AND check.py independently catch each violation.
                for label, mutate, want_check, want_schema in (
                    (
                        "single-ka-key",
                        lambda s: make_kms_ka(s, [ka("key:key-authority/sec-1", 0, "security")]),
                        "key-authority quorum requires at least 2 distinct ownerTeam values",
                        None,
                    ),
                    (
                        "same-team-two-keys",
                        lambda s: make_kms_ka(s, [
                            ka("key:key-authority/sec-1", 0, "security"),
                            ka("key:key-authority/sec-2", 1, "security"),
                        ]),
                        "key-authority quorum requires at least 2 distinct ownerTeam values",
                        None,
                    ),
                    (
                        "case-colliding-two-keys",
                        lambda s: make_kms_ka(s, [
                            ka("key:key-authority/sec-1", 0, "Security"),
                            ka("key:key-authority/sec-2", 1, "security"),
                        ]),
                        "collides case-insensitively",
                        None,
                    ),
                    (
                        "case-colliding-with-third-team",
                        lambda s: make_kms_ka(s, [
                            ka("key:key-authority/sec-1", 0, "Security"),
                            ka("key:key-authority/sec-2", 1, "security"),
                            ka("key:key-authority/ops-1", 2, "operations"),
                        ]),
                        "collides case-insensitively",
                        None,
                    ),
                    (
                        "missing-hardware-backed",
                        lambda s: make_kms_ka(s, [
                            ka("key:key-authority/sec-1", 0, "security", hw=None),
                            ka("key:key-authority/ops-1", 1, "operations"),
                        ]),
                        "requires hardwareBacked: true",
                        "$.spec.core.keyList.list.keys[0]",
                    ),
                    (
                        "false-hardware-backed",
                        lambda s: make_kms_ka(s, [
                            ka("key:key-authority/sec-1", 0, "security", hw=False),
                            ka("key:key-authority/ops-1", 1, "operations"),
                        ]),
                        "requires hardwareBacked: true",
                        "$.spec.core.keyList.list.keys[0]: 'allOf' failed (value must be true)",
                    ),
                    (
                        "non-bool-hardware-backed",
                        lambda s: make_kms_ka(s, [
                            ka("key:key-authority/sec-1", 0, "security", hw="true"),
                            ka("key:key-authority/ops-1", 1, "operations"),
                        ]),
                        "hardwareBacked must be a boolean",
                        "$.spec.core.keyList.list.keys[0].hardwareBacked",
                    ),
                    (
                        "hardware-backed-on-rule-release",
                        lambda s: make_kms_ka(s, [{
                            "id": "key:release-author/legal-1",
                            "scheme": "ed25519",
                            "public": ka_pubs[0],
                            "kinds": ["rule-release"],
                            "from": "2026-01-01T00:00:00Z",
                            "ownerTeam": "legal-board",
                            "hardwareBacked": True,
                        }]),
                        "hardwareBacked is only permitted on 'key-authority' keys",
                        "$.spec.core.keyList.list.keys[0]",
                    ),
                    (
                        "hardware-backed-false-on-witness",
                        lambda s: make_kms_ka(s, [{
                            "id": "key:witness/offhost-1",
                            "scheme": "ed25519",
                            "public": ka_pubs[0],
                            "kinds": ["witness"],
                            "from": "2026-01-01T00:00:00Z",
                            "hardwareBacked": False,
                        }]),
                        "hardwareBacked is only permitted on 'key-authority' keys",
                        "$.spec.core.keyList.list.keys[0]",
                    ),
                    (
                        "missing-owner-team",
                        lambda s: make_kms_ka(s, [
                            ka("key:key-authority/sec-1", 0, None),
                            ka("key:key-authority/ops-1", 1, "operations"),
                        ]),
                        "ownerTeam is required on key-authority key",
                        "$.spec.core.keyList.list.keys[0]",
                    ),
                    (
                        "null-owner-team",
                        lambda s: make_kms_ka(s, [
                            ka("key:key-authority/sec-1", 0, "security", extra={"ownerTeam": None}),
                            ka("key:key-authority/ops-1", 1, "operations"),
                        ]),
                        "ownerTeam must be a non-empty trimmed string",
                        "$.spec.core.keyList.list.keys[0].ownerTeam",
                    ),
                    (
                        "synthetic-owner-team",
                        lambda s: make_kms_ka(s, [
                            ka("key:key-authority/sec-1", 0, "security-test"),
                            ka("key:key-authority/ops-1", 1, "operations"),
                        ]),
                        "synthetic/test team identifier",
                        "$.spec.core.keyList.list.keys[0].ownerTeam",
                    ),
                    (
                        "example-owner-team",
                        lambda s: make_kms_ka(s, [
                            ka("key:key-authority/sec-1", 0, "example-sec"),
                            ka("key:key-authority/ops-1", 1, "operations"),
                        ]),
                        "synthetic/test team identifier",
                        "$.spec.core.keyList.list.keys[0].ownerTeam",
                    ),
                    (
                        "mixed-ka-and-gate",
                        lambda s: make_kms_ka(s, [
                            ka("key:key-authority/sec-1", 0, "security", extra={"kinds": ["key-authority", "gate"]}),
                            ka("key:key-authority/ops-1", 1, "operations"),
                        ]),
                        "mixes 'key-authority' with other kinds",
                        "$.spec.core.keyList.list.keys[0]: 'allOf' failed",
                    ),
                    (
                        "mixed-ka-and-rule-release",
                        lambda s: make_kms_ka(s, [
                            ka("key:key-authority/sec-1", 0, "security", extra={"kinds": ["key-authority", "rule-release"]}),
                            ka("key:key-authority/ops-1", 1, "operations"),
                        ]),
                        "mixes 'key-authority' with other kinds",
                        "$.spec.core.keyList.list.keys[0]: 'allOf' failed",
                    ),
                    (
                        "staging-exemption-never-exempts-ka-id",
                        lambda s: make_kms_ka(s, [
                            ka("key:key-authority/sec-test-1", 0, "security"),
                            ka("key:key-authority/ops-1", 1, "operations"),
                        ], typ="bau", allow_staging=True),
                        "synthetic/test key identifier",
                        "$.spec.core: 'allOf' failed",
                    ),
                    (
                        "staging-exemption-never-exempts-ka-pubkey",
                        lambda s: make_kms_ka(s, [
                            ka("key:key-authority/sec-1", "2e87aa80b909a247f2603207bf543b622694ba75e91ecb6028e3fd78807ee85b", "security"),
                            ka("key:key-authority/ops-1", 1, "operations"),
                        ], typ="bau", allow_staging=True),
                        "denylisted synthetic/RFC 8032",
                        None,
                    ),
                    (
                        "weak-small-order-identity-point",
                        lambda s: make_kms_ka(s, [
                            ka("key:key-authority/sec-1", "01" + "00" * 31, "security"),
                            ka("key:key-authority/ops-1", 1, "operations"),
                        ]),
                        "denylisted synthetic/RFC 8032",
                        None,
                    ),
                    (
                        "weak-small-order-2-point",
                        lambda s: make_kms_ka(s, [
                            ka("key:key-authority/sec-1", "ec" + "ff" * 30 + "7f", "security"),
                            ka("key:key-authority/ops-1", 1, "operations"),
                        ]),
                        "denylisted synthetic/RFC 8032",
                        None,
                    ),
                    (
                        "uppercase-hex-pubkey",
                        lambda s: make_kms_ka(s, [
                            ka("key:key-authority/sec-1", ka_pubs[0].upper(), "security"),
                            ka("key:key-authority/ops-1", 1, "operations"),
                        ]),
                        "must be lowercase hex",
                        "$.spec.core.keyList.list.keys[0].public",
                    ),
                    (
                        "non-ed25519-scheme",
                        lambda s: make_kms_ka(s, [
                            ka("key:key-authority/sec-1", 0, "security", extra={"scheme": "ml-dsa-44"}),
                            ka("key:key-authority/ops-1", 1, "operations"),
                        ]),
                        "scheme must be 'ed25519'",
                        "$.spec.core.keyList.list.keys[0].scheme",
                    ),
                    (
                        "until-not-after-from",
                        lambda s: make_kms_ka(s, [
                            ka("key:key-authority/sec-1", 0, "security", extra={"until": "2026-01-01T00:00:00Z"}),
                            ka("key:key-authority/ops-1", 1, "operations"),
                        ]),
                        "must be after from",
                        None,
                    ),
                    (
                        "dup-ka-public-key",
                        lambda s: make_kms_ka(s, [
                            ka("key:key-authority/sec-1", 0, "security"),
                            ka("key:key-authority/ops-1", 0, "operations"),
                        ]),
                        "duplicates public key",
                        None,
                    ),
                ):
                    found = findings(mutate)
                    self.assertTrue(any(want_check in f for f in found), f"{label}: missing check.py finding {want_check!r} in {found}")
                    if want_schema is not None:
                        self.assertTrue(any(want_schema in f for f in found), f"{label}: missing jv schema finding {want_schema!r} in {found}")

                # 5. KMS signer.kinds and endpoint signer.key both refuse 'key-authority' (both schema and check.py).
                def kms_signer_ka_kind(spec):
                    spec["core"] = sample_core()
                    spec["core"].pop("keyList", None)
                    spec["core"]["signer"] = {"kms": True, "key": "node-kms-1", "kinds": ["gate", "checkpoint", "report", "key-authority"]}
                found_kms = findings(kms_signer_ka_kind)
                self.assertTrue(any("$.spec.core.signer.kinds[3]" in f for f in found_kms), found_kms)
                self.assertTrue(any("must not include 'key-authority'" in f for f in found_kms), found_kms)

                def endpoint_signer_ka_kind(spec):
                    spec["core"] = sample_core()
                    spec["core"]["signer"] = {"endpoint": "signer-unconfigured.core.invalid:8080", "key": "node-1"}
                    spec["core"]["keyList"]["list"]["keys"][0]["kinds"] = ["gate", "checkpoint", "report", "key-authority"]
                    spec["core"]["keyList"]["list"]["keys"][0]["ownerTeam"] = "security"
                    spec["core"]["keyList"]["list"]["keys"][0]["hardwareBacked"] = True
                    spec["core"]["keyList"]["list"]["keys"].append(ka("key:key-authority/ops-1", 1, "operations"))
                    redigest(spec["core"])
                found_ep = findings(endpoint_signer_ka_kind)
                self.assertTrue(any("must not hold kind 'key-authority'" in f for f in found_ep), found_ep)

    def test_backchannel_logout_forge_oidc_offline_tier0_and_hmac_rotation_validation(self):
        """Issue #188 (D-05, D-10, D-11): positive & negative schema + check.py validation for Keycloak
        Back-Channel Logout paths/URLs, opt-in spec.core.forge.oidc (RFC 7523 federated-jwt), offline Tier-0
        Kind::KeyAuthority optional ownerRole / zero forge coupling, and spec.core.subjectHmacPreviousKeyVersions
        rotation continuity + external-secrets collision guards."""
        import hashlib
        import shutil
        import tempfile
        from unittest import mock

        self.assertEqual(check.schema_findings(SCHEMA), [])
        self.assertTrue(check.kernel_schema_supports_forge_oidc())

        # 1. D-05: Back-Channel Logout optional relative connect path & Forgejo in-cluster URL.
        self.assertEqual(
            findings(lambda s: s["workspaces"]["connect"].update(backchannelLogoutPath="/oauth2/backchannel-logout")),
            [],
        )
        self.assertEqual(
            findings(lambda s: s["identity"].update(
                forgejoBackchannelLogoutUrl="https://forgejo.zentrale.svc.cluster.local:8444/user/oauth2/keycloak/backchannel-logout",
            )),
            [],
        )
        for bad_path in (
            "https://evil.example.invalid/logout",
            "/oauth2/../admin",
            "/oauth2/logout?a=1",
            "/oauth2/logout#frag",
            "oauth2/logout",
            "/",
            "/a..b/logout",
        ):
            with self.subTest(bad_bcl_path=bad_path):
                found = findings(lambda s, p=bad_path: s["workspaces"]["connect"].update(backchannelLogoutPath=p))
                self.assertTrue(any("backchannelLogoutPath" in f for f in found), found)
        for bad_fg in (
            "https://evil.example.invalid/logout",
            "http://forgejo.zentrale.svc.cluster.local:8444/logout",
            "https://forgejo.zentrale.svc.cluster.local:8443/logout",
            "https://forgejo.zentrale.svc.cluster.local:8444/a/../b",
            "https://forgejo.zentrale.svc.cluster.local:8444/logout?x=1",
            "https://forgejo.zentrale.svc.cluster.local:8444/",
        ):
            with self.subTest(bad_forgejo_bcl=bad_fg):
                found = findings(lambda s, u=bad_fg: s["identity"].update(forgejoBackchannelLogoutUrl=u))
                self.assertTrue(any("forgejoBackchannelLogoutUrl" in f for f in found), found)

        # 2. D-10: Opt-in spec.core.forge.oidc (Forgejo >= 17.0.1 pin gate + kernel schema pin gate + positive/negative).
        def with_forge_oidc(oidc_cfg, *, extra_spec=None):
            def mut(s):
                s["core"] = sample_core()
                s["core"]["forge"] = {"oidc": copy.deepcopy(oidc_cfg)}
                if extra_spec:
                    extra_spec(s)
            return mut

        # Fail-closed Forgejo pin gate: pinned Forgejo 15.0.11 refuses spec.core.forge.oidc unconditionally.
        self.assertFalse(check.zentrale_supports_forge_oidc())
        one(self, with_forge_oidc({"clientId": "nexus-kernel-forge"}), "Forgejo >= 17.0.1")
        with tempfile.TemporaryDirectory(prefix="nw-forgejo-pin-") as td:
            vpath = pathlib.Path(td) / "values.yaml"
            for flag, tag, want_ok in (
                (True, "15.0.11-rootless", False),
                (False, "17.0.1-rootless", False),
                (True, "17.0.0-rootless", False),
                (True, "17.0.1-rootless", True),
                (True, "18.0.0-rootless", True),
            ):
                vpath.write_text(
                    f"forgejoOidcBearerSupported: {'true' if flag else 'false'}\n"
                    f"images:\n  forgejo: codeberg.org/forgejo/forgejo:{tag}@sha256:{'a' * 64}\n",
                    encoding="utf-8",
                )
                self.assertIs(check.zentrale_supports_forge_oidc(vpath), want_ok, (flag, tag))

        with mock.patch.object(check, "zentrale_supports_forge_oidc", return_value=True):
            self.assertEqual(findings(with_forge_oidc({"clientId": "nexus-kernel-forge"})), [])
            self.assertEqual(
                findings(with_forge_oidc({
                    "clientId": "nexus-kernel-forge",
                    "scope": "forgejo-git",
                    "audience": "https://forgejo.zentrale.svc.cluster.local:8444",
                    "tokenEndpoint": "https://keycloak.zentrale.svc.cluster.local:8443/realms/nordwind/protocol/openid-connect/token",
                })),
                [],
            )

            # Negative forge.oidc cases: collisions, stream- prefix, unpaired scope/audience, privileged/reserved scopes, bad tokenEndpoint.
            for label, oidc_cfg, want in (
                ("stream-prefix", {"clientId": "stream-forge"}, "stream-"),
                ("reserved-forgejo", {"clientId": "forgejo"}, "reserved 'forgejo'"),
                ("collides-controller", {"clientId": "workspace-controller"}, "controllerClientId"),
                ("collides-connect", {"clientId": "workspace-connect"}, "connect.clientId"),
                ("collides-kernel-aud", {"clientId": "nexus-kernel"}, "kernelAudience"),
                ("scope-without-audience", {"clientId": "nexus-kernel-forge", "scope": "forgejo-git"}, "must either both be set"),
                ("audience-without-scope", {"clientId": "nexus-kernel-forge", "audience": "forgejo"}, "must either both be set"),
                ("multi-token-scope", {"clientId": "nexus-kernel-forge", "scope": "a b", "audience": "forgejo"}, "single scope token"),
                ("kc-admin-api-scope", {"clientId": "nexus-kernel-forge", "scope": "kc-admin-api", "audience": "forgejo"}, "privileged scope"),
                ("realm-mgmt-scope", {"clientId": "nexus-kernel-forge", "scope": "realm-management.read", "audience": "forgejo"}, "privileged scope"),
                ("audience-reserved-scope", {"clientId": "nexus-kernel-forge", "scope": "basic", "audience": "forgejo"}, "reserved Keycloak scope"),
                (
                    "wrong-realm-endpoint",
                    {
                        "clientId": "nexus-kernel-forge",
                        "tokenEndpoint": "https://keycloak.zentrale.svc.cluster.local:8443/realms/other/protocol/openid-connect/token",
                    },
                    "spec.core.forge.oidc.tokenEndpoint",
                ),
                (
                    "external-token-endpoint",
                    {
                        "clientId": "nexus-kernel-forge",
                        "tokenEndpoint": "https://evil.example.invalid/realms/nordwind/protocol/openid-connect/token",
                    },
                    "tokenEndpoint",
                ),
            ):
                with self.subTest(forge_oidc_neg=label):
                    found = findings(with_forge_oidc(oidc_cfg))
                    self.assertTrue(any(want in f for f in found), f"{label}: {found}")

            # Pinned kernel schema without forge.oidc refuses spec.core.forge.oidc fail-closed.
            no_oidc_schema = json.loads(check.KERNEL_SCHEMA.read_text(encoding="utf-8"))
            no_oidc_schema["properties"]["forge"]["properties"].pop("oidc", None)
            no_oidc_bytes = json.dumps(no_oidc_schema).encode("utf-8")
            base_pin = json.loads(check.KERNEL_PIN.read_text(encoding="utf-8"))
            with tempfile.TemporaryDirectory(prefix="nw-no-forge-oidc-") as td:
                td_path = pathlib.Path(td)
                s_path = td_path / "values.schema.json"
                s_path.write_bytes(no_oidc_bytes)
                p_path = td_path / "PIN.json"
                p_path.write_text(
                    json.dumps({**base_pin, "files": {**base_pin["files"], "values.schema.json": hashlib.sha256(no_oidc_bytes).hexdigest()}}),
                    encoding="utf-8",
                )
                with mock.patch.object(check, "KERNEL_SCHEMA", s_path), mock.patch.object(check, "KERNEL_PIN", p_path):
                    self.assertFalse(check.kernel_schema_supports_forge_oidc())
                    one(self, with_forge_oidc({"clientId": "nexus-kernel-forge"}), "defines forge.oidc")

        # 3. D-10 / OD-4: Offline Tier-0 KeyAuthority optional ownerRole & refusal of unknown forge coupling.
        ka_pubs = (
            "274637b1220c9029b26286e7139665e68fc8b6acdbdab757785cc3899af6f715",
            "8dae9d78688540934263b95d9b4655bef8dbc967f6a6bf9b53f0b9b6332543e6",
        )
        with mock.patch.object(check, "layer_supports_key_authority", return_value=True):
            def make_ka_with_roles(spec, keys):
                spec["core"] = sample_core()
                spec["core"]["signer"] = {"kms": True, "key": "node-kms-1"}
                doc = {"keys": keys}
                spec["core"]["keyList"] = {
                    "digest": "sha256:" + hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest(),
                    "list": doc,
                }

            self.assertEqual(
                findings(lambda s: make_ka_with_roles(s, [
                    {
                        "id": "key:key-authority/sec-1", "scheme": "ed25519", "public": ka_pubs[0],
                        "kinds": ["key-authority"], "from": "2026-01-01T00:00:00Z",
                        "ownerTeam": "security", "ownerRole": "tier0-custodian", "hardwareBacked": True,
                    },
                    {
                        "id": "key:key-authority/ops-1", "scheme": "ed25519", "public": ka_pubs[1],
                        "kinds": ["key-authority"], "from": "2026-01-01T00:00:00Z",
                        "ownerTeam": "operations", "ownerRole": "tier0-offline", "hardwareBacked": True,
                    },
                ])),
                [],
            )

            # Negative: ownerRole on non-key-authority key, synthetic ownerRole, and unknown forge key field.
            for label, bad_keys, want in (
                (
                    "ownerRole-on-non-ka",
                    [{
                        "id": "key:release-author/legal-1", "scheme": "ed25519", "public": ka_pubs[0],
                        "kinds": ["rule-release"], "from": "2026-01-01T00:00:00Z",
                        "ownerTeam": "legal-board", "ownerRole": "tier0-custodian",
                    }],
                    "ownerRole is only permitted on 'key-authority' keys",
                ),
                (
                    "synthetic-ownerRole",
                    [
                        {
                            "id": "key:key-authority/sec-1", "scheme": "ed25519", "public": ka_pubs[0],
                            "kinds": ["key-authority"], "from": "2026-01-01T00:00:00Z",
                            "ownerTeam": "security", "ownerRole": "demo-custodian", "hardwareBacked": True,
                        },
                        {
                            "id": "key:key-authority/ops-1", "scheme": "ed25519", "public": ka_pubs[1],
                            "kinds": ["key-authority"], "from": "2026-01-01T00:00:00Z",
                            "ownerTeam": "operations", "hardwareBacked": True,
                        },
                    ],
                    "synthetic/test role identifier",
                ),
                (
                    "unknown-forge-field-refused",
                    [
                        {
                            "id": "key:key-authority/sec-1", "scheme": "ed25519", "public": ka_pubs[0],
                            "kinds": ["key-authority"], "from": "2026-01-01T00:00:00Z",
                            "ownerTeam": "security", "hardwareBacked": True, "forge": "alice",
                        },
                        {
                            "id": "key:key-authority/ops-1", "scheme": "ed25519", "public": ka_pubs[1],
                            "kinds": ["key-authority"], "from": "2026-01-01T00:00:00Z",
                            "ownerTeam": "operations", "hardwareBacked": True,
                        },
                    ],
                    "additional properties 'forge' not allowed",
                ),
            ):
                with self.subTest(ka_neg=label):
                    found = findings(lambda s, ks=bad_keys: make_ka_with_roles(s, ks))
                    self.assertTrue(any(want in f for f in found), f"{label}: {found}")

        # 4. D-11: subjectHmacPreviousKeyVersions rotation continuity (positive + negative + external-secrets collisions).
        for label, ver, prev in (
            ("v1-omitted-prev", 1, None),
            ("v1-empty-prev", 1, []),
            ("v2-auto-prev", 2, None),
            ("v2-explicit-prev", 2, [1]),
            ("v2-compromise-purge", 2, []),
            ("v3-multi-prev", 3, [2, 1]),
            ("v17-max-16-prev", 17, list(range(16, 0, -1))),
        ):
            with self.subTest(hmac_ok=label):
                def mut_ok(s, v=ver, p=prev):
                    s["core"] = sample_core()
                    s["core"]["subjectHmacKeyVersion"] = v
                    if p is not None:
                        s["core"]["subjectHmacPreviousKeyVersions"] = p
                self.assertEqual(findings(mut_ok), [])

        for label, ver, prev, want in (
            ("prev-equals-active-v1", 1, [1], "must be strictly less than"),
            ("prev-equals-active-v2", 2, [2], "must be strictly less than"),
            ("prev-above-active", 2, [3], "must be strictly less than"),
            ("prev-duplicate", 4, [2, 2], "duplicates version 2"),
            ("prev-17-exceeds-max", 18, list(range(17, 0, -1)), "exceeds maximum 16"),
            ("prev-zero", 2, [0], "subjectHmacPreviousKeyVersions"),
            ("prev-bool", 2, [True], "subjectHmacPreviousKeyVersions"),
            ("prev-string", 2, ["1"], "subjectHmacPreviousKeyVersions"),
        ):
            with self.subTest(hmac_neg=label):
                def mut_bad(s, v=ver, p=prev):
                    s["core"] = sample_core()
                    s["core"]["subjectHmacKeyVersion"] = v
                    s["core"]["subjectHmacPreviousKeyVersions"] = p
                found = findings(mut_bad)
                self.assertTrue(any(want in f for f in found), f"{label}: {found}")

        # external-secrets/eingabe/<inst>.yaml must refuse kern-subject-hmac-keys-v<N> across namensraeume, uebernahme, erzeugen.
        for label, body, want in (
            ("v2-in-namensraeume", "namensraeume:\n  core:\n    - forge-token\n    - kern-subject-hmac-keys-v2\n", "namensraeume.core must not declare 'kern-subject-hmac-keys-v2'"),
            ("v2-in-uebernahme", "namensraeume:\n  core:\n    - forge-token\nuebernahme:\n  core:\n    - kern-subject-hmac-keys-v2\n", "uebernahme.core must not declare 'kern-subject-hmac-keys-v2'"),
            ("v12-in-erzeugen", "namensraeume:\n  core:\n    - forge-token\nerzeugen:\n  core:\n    kern-subject-hmac-keys-v12:\n      zufall:\n        - key\n", "erzeugen.core must not declare 'kern-subject-hmac-keys-v12'"),
        ):
            with self.subTest(es_collision=label), tempfile.TemporaryDirectory(prefix="nw-hmac-es-") as td:
                base = pathlib.Path(td)
                (base / "installationen").mkdir()
                (base / "konten").mkdir()
                (base / "external-secrets" / "eingabe").mkdir(parents=True)
                shutil.copy2(HERE.parent / "konten" / "999988887777.yaml", base / "konten" / "999988887777.yaml")
                shutil.copy2(HERE / "harbor.yaml", base / "installationen" / "harbor.yaml")
                (base / "external-secrets" / "eingabe" / "harbor.yaml").write_text("installation: harbor\n" + body, encoding="utf-8")
                found = check.manifest_findings([base / "installationen" / "harbor.yaml"], SCHEMA)
                self.assertEqual(len(found), 1, found)
                self.assertIn(want, found[0])

    def test_store2_authority_store_validation_and_kernel_contract_pin_gate(self):
        """Verify Store-2 spec.core.authorityStore validation, prefix disjointness, and kernel-contract pin gate (Issue #189)."""
        from unittest import mock

        self.assertEqual(check.schema_findings(SCHEMA), [])
        self.assertEqual(check.kernel_contract_integrity_findings(), [])
        # Pinned nexus-kernel 0.2.17 declares the exact 9-field Store-2 authorityStore.* contract.
        self.assertTrue(check.kernel_schema_supports_authority_store())

        # Day-0 (enabled: true, ready omitted or false) passes cleanly on bau and prod (with blobRetention: true).
        def day0_bau(spec):
            spec["core"] = sample_core()
            spec["core"]["authorityStore"] = {"enabled": True}

        self.assertEqual(findings(day0_bau), [])

        def day0_custom_prefixes(spec):
            spec["core"] = sample_core()
            spec["core"]["authorityStore"] = {
                "enabled": True,
                "ready": False,
                "ledgerPrefix": "store2/ledger",
                "identityLinkPrefix": "store2/idlinks",
                "dekPrefix": "store2/deks",
            }

        self.assertEqual(findings(day0_custom_prefixes), [])

        # Day-1 (ready: true) is admitted on the pinned 0.2.17 schema, and refused fail-closed when mocked pre-0.2.17 pin lacks authorityStore.*.
        def day1_ready(spec):
            spec["core"] = sample_core()
            spec["core"].pop("keyList", None)
            spec["core"]["kernelReady"] = True
            spec["core"]["signer"] = {"kms": True, "key": "node-1"}
            spec["core"]["authorityStore"] = {"enabled": True, "ready": True}

        self.assertEqual(findings(day1_ready), [])
        with mock.patch.object(check, "kernel_schema_supports_authority_store", return_value=False):
            one(self, day1_ready, "defines authorityStore.*")

        # ready: true requires enabled: true and kernelReady: true.
        def ready_without_enabled(spec):
            day1_ready(spec)
            spec["core"]["authorityStore"]["enabled"] = False
        one(self, ready_without_enabled, "requires spec.core.authorityStore.enabled: true")

        def ready_without_kernel_ready(spec):
            day1_ready(spec)
            spec["core"]["kernelReady"] = False
        one(self, ready_without_kernel_ready, "requires spec.core.kernelReady: true")

        # Negative prefix separation, reserved root, traversal, and prod blobRetention checks.
        for label, bad_auth, want in (
            ("identical-prefixes", {"enabled": True, "ledgerPrefix": "epoche/befugnis", "identityLinkPrefix": "epoche/befugnis"}, "strictly prefix-disjoint"),
            ("child-identity-under-ledger", {"enabled": True, "ledgerPrefix": "epoche/befugnis", "identityLinkPrefix": "epoche/befugnis/id"}, "strictly prefix-disjoint"),
            ("parent-identity-over-ledger", {"enabled": True, "ledgerPrefix": "identity-links/ledger", "identityLinkPrefix": "identity-links"}, "strictly prefix-disjoint"),
            ("dek-overlaps-ledger", {"enabled": True, "dekPrefix": "epoche/befugnis"}, "prefix-disjoint from ledgerPrefix"),
            ("reserved-tlog-tiles", {"enabled": True, "ledgerPrefix": "tlog-tiles/sub"}, "reserved kern_blobs root"),
            ("reserved-checkpoints", {"enabled": True, "identityLinkPrefix": "checkpoints/links"}, "reserved kern_blobs root"),
            ("traversal-prefix", {"enabled": True, "identityLinkPrefix": "../identity-links"}, "identityLinkPrefix"),
            ("wildcard-prefix", {"enabled": True, "dekPrefix": "subject-deks/*"}, "dekPrefix"),
            ("uppercase-prefix", {"enabled": True, "ledgerPrefix": "Epoche/Befugnis"}, "ledgerPrefix"),
            ("unknown-key", {"enabled": True, "extraKey": "bad"}, "additional properties 'extraKey' not allowed"),
        ):
            with self.subTest(authority_neg=label):
                def mut(spec, cfg=bad_auth):
                    spec["core"] = sample_core()
                    spec["core"]["authorityStore"] = copy.deepcopy(cfg)
                found = findings(mut)
                self.assertTrue(any(want in f for f in found), f"{label}: {found}")

        # Verify kernel_contract_integrity_findings refuses partial authorityStore contract and admits complete 9-field contract.
        base_pin = json.loads(check.KERNEL_PIN.read_text(encoding="utf-8"))
        base_schema = json.loads(check.KERNEL_SCHEMA.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory(prefix="nw-auth-pin-") as td:
            td_path = pathlib.Path(td)
            partial_schema = copy.deepcopy(base_schema)
            partial_schema["properties"]["authorityStore"] = {
                "type": "object",
                "additionalProperties": False,
                "properties": {"ledgerPrefix": {"type": "string"}},
            }
            ps_path = td_path / "partial.schema.json"
            ps_bytes = json.dumps(partial_schema).encode("utf-8")
            ps_path.write_bytes(ps_bytes)
            pp_path = td_path / "partial.PIN.json"
            p_pin = copy.deepcopy(base_pin)
            p_pin["files"]["values.schema.json"] = hashlib.sha256(ps_bytes).hexdigest()
            pp_path.write_text(json.dumps(p_pin), encoding="utf-8")
            partial_findings = check.kernel_contract_integrity_findings(schema_path=ps_path, pin_path=pp_path)
            self.assertTrue(any("missing/non-object fields" in f for f in partial_findings), partial_findings)
            self.assertFalse(check.kernel_schema_supports_authority_store(schema_path=ps_path, pin_path=pp_path))

            # Extra 10th unpinned upstream field must ALSO fail closed so Layer-1 can never inject it.
            extra_schema = copy.deepcopy(base_schema)
            extra_schema["properties"]["authorityStore"] = {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    **{k: {"type": "string"} for k in check.AUTHORITY_STORE_SCHEMA_FIELDS},
                    "unpinnedExtraField": {"type": "string"},
                },
            }
            es_path = td_path / "extra.schema.json"
            es_bytes = json.dumps(extra_schema).encode("utf-8")
            es_path.write_bytes(es_bytes)
            ep_path = td_path / "extra.PIN.json"
            e_pin = copy.deepcopy(base_pin)
            e_pin["files"]["values.schema.json"] = hashlib.sha256(es_bytes).hexdigest()
            ep_path.write_text(json.dumps(e_pin), encoding="utf-8")
            extra_findings = check.kernel_contract_integrity_findings(schema_path=es_path, pin_path=ep_path)
            self.assertTrue(any("unpinned extra fields: unpinnedExtraField" in f for f in extra_findings), extra_findings)
            self.assertFalse(check.kernel_schema_supports_authority_store(schema_path=es_path, pin_path=ep_path))

            full_schema = copy.deepcopy(base_schema)
            full_schema["properties"]["authorityStore"] = {
                "type": "object",
                "additionalProperties": False,
                "properties": {k: {"type": "string"} for k in check.AUTHORITY_STORE_SCHEMA_FIELDS},
            }
            fs_path = td_path / "full.schema.json"
            fs_bytes = json.dumps(full_schema).encode("utf-8")
            fs_path.write_bytes(fs_bytes)
            fp_path = td_path / "full.PIN.json"
            f_pin = copy.deepcopy(base_pin)
            f_pin["files"]["values.schema.json"] = hashlib.sha256(fs_bytes).hexdigest()
            fp_path.write_text(json.dumps(f_pin), encoding="utf-8")
            self.assertEqual(check.kernel_contract_integrity_findings(schema_path=fs_path, pin_path=fp_path), [])
            self.assertTrue(check.kernel_schema_supports_authority_store(schema_path=fs_path, pin_path=fp_path))


class EndWhileAsleep(unittest.TestCase):
    """check.py --ende, the runbook's first teardown check, names the wake while an installation sleeps (docs/SPEC.md 7.1)."""

    def end(self, betrieb):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "infra" / "installationen").mkdir(parents=True)
            (root / "infra" / "konten").mkdir()
            extra = f"  betrieb: {betrieb}\n" if betrieb else ""
            (root / "infra" / "installationen" / "probe.yaml").write_text(
                f"metadata:\n  name: probe\nspec:\n  account: \"999988887777\"\n  lebensdauer: \"2099-12-31\"\n{extra}", encoding="utf-8")
            (root / "infra" / "konten" / "999988887777.yaml").write_text("spec:\n  kontoObjekte: vorhanden\n", encoding="utf-8")
            return check.ende_von(root, "probe")

    def test_awake_installation_with_an_end_may_go(self):
        self.assertEqual(str(self.end(None)), "2099-12-31")
        self.assertEqual(str(self.end("wach")), "2099-12-31")

    def test_asleep_installation_is_woken_first(self):
        with self.assertRaisesRegex(ValueError, "wake it first"):
            self.end("schlaf")


class ShopProvenanceAndExpTtl(unittest.TestCase):
    """Issue #201: opt-in spec.shopProvenance fail-closed couplings and 6-month EXP_ENDE_TAGE rollout window."""

    VALID_HOLDS = {
        "betriebsrat": "br-beschluss-2026-42",
        "ciso-sicherheit": "ciso-freigabe-2026-19",
        "datenschutzbeauftragte": "dsb-pruefung-2026-08",
        "geschaeftsleitung": "gl-beschluss-2026-03",
    }

    def test_ausrollbar_exp_six_month_window_and_bau_default(self):
        import datetime

        self.assertEqual(check.ENDE_TAGE, 14)
        self.assertEqual(check.EXP_ENDE_TAGE, 186)
        today = datetime.date(2026, 7, 1)
        self.assertIsNone(check.ausrollbar(None, today))
        self.assertIsNone(check.ausrollbar(None, today, typ="exp"))

        # Past dates are always refused.
        for typ in (None, "bau", "exp", "prod"):
            self.assertIn("lies in the past", check.ausrollbar(today - datetime.timedelta(days=1), today, typ=typ))

        # 14 days passes everywhere; 15 days passes only for exp.
        d14 = today + datetime.timedelta(days=14)
        d15 = today + datetime.timedelta(days=15)
        for typ in (None, "bau", "exp", "prod"):
            self.assertIsNone(check.ausrollbar(d14, today, typ=typ))
        for typ in (None, "bau", "prod"):
            self.assertIn("more than 14 days", check.ausrollbar(d15, today, typ=typ))
        self.assertIsNone(check.ausrollbar(d15, today, typ="exp"))

        # 6 calendar months (184 days from 2026-07-01 -> 2027-01-01) and 186-day margin pass for exp; 187 fails.
        self.assertIsNone(check.ausrollbar(datetime.date(2027, 1, 1), today, typ="exp"))
        self.assertIsNone(check.ausrollbar(today + datetime.timedelta(days=186), today, typ="exp"))
        self.assertIn("more than 186 days", check.ausrollbar(today + datetime.timedelta(days=187), today, typ="exp"))

        # Unknown typ fails closed.
        self.assertIn("is unknown", check.ausrollbar(d14, today, typ="staging"))

        # M1: ausrollbar_von() + check.py --ausrollbar CLI + Makefile ausrollen/ausrollen-plan wiring.
        import subprocess
        import sys

        makefile = (HERE.parents[1] / "Makefile").read_text(encoding="utf-8")
        self.assertIn("check.py --ausrollbar", makefile)
        cli_ok = subprocess.run(
            [sys.executable, str(HERE / "check.py"), "--ausrollbar", "nordwind"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(cli_ok.returncode, 0, cli_ok.stderr)
        cli_bad_name = subprocess.run(
            [sys.executable, str(HERE / "check.py"), "--ausrollbar", "../nordwind"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(cli_bad_name.returncode, 1)

        with tempfile.TemporaryDirectory(prefix="ausrollbar-von-") as tmp:
            root = pathlib.Path(tmp)
            inst_dir = root / "infra" / "installationen"
            inst_dir.mkdir(parents=True)
            (inst_dir / "exp-ok.yaml").write_text(
                'spec:\n  typ: exp\n  lebensdauer: "2027-01-01"\n', encoding="utf-8"
            )
            (inst_dir / "exp-far.yaml").write_text(
                'spec:\n  typ: exp\n  lebensdauer: "2099-12-31"\n', encoding="utf-8"
            )
            (inst_dir / "exp-past.yaml").write_text(
                'spec:\n  typ: exp\n  lebensdauer: "2020-01-01"\n', encoding="utf-8"
            )
            (inst_dir / "bau-far.yaml").write_text(
                'spec:\n  typ: bau\n  lebensdauer: "2026-08-01"\n', encoding="utf-8"
            )
            self.assertEqual(check.ausrollbar_von(root, "exp-ok", today=today), datetime.date(2027, 1, 1))
            with self.assertRaisesRegex(ValueError, "more than 186 days"):
                check.ausrollbar_von(root, "exp-far", today=today)
            with self.assertRaisesRegex(ValueError, "lies in the past"):
                check.ausrollbar_von(root, "exp-past", today=today)
            with self.assertRaisesRegex(ValueError, "more than 14 days"):
                check.ausrollbar_von(root, "bau-far", today=today)

    def test_shop_provenance_positive_and_negative_matrix(self):
        self.assertEqual(check.schema_findings(SCHEMA), [])

        def make_sp(spec, *, typ="exp", datenklasse="synthetisch", lebensdauer="2027-06-01",
                    sp=None, with_core=False, sim_mode=None, disposable=False):
            spec["typ"] = typ
            spec["datenklasse"] = datenklasse
            spec["lebensdauer"] = lebensdauer
            if typ == "prod":
                spec["datenbank"]["multiAz"] = True
            if with_core:
                spec["core"] = sample_core()
                if sim_mode is not None:
                    spec["core"]["simMode"] = sim_mode
            if disposable:
                spec["wiederaufbauVon"] = "suedwind"
                spec.pop("namen", None)
                spec.pop("registry", None)
                spec.pop("trustDomain", None)
                spec.pop("core", None)
            if sp is not None:
                spec["shopProvenance"] = sp

        # Positive cases: exp (with/without core simMode: true), prod-s (<=100, with/without 4-party holds), prod-m (<=500).
        self.assertEqual(findings(lambda s: make_sp(
            s, typ="exp", datenklasse="synthetisch", lebensdauer="2027-06-01",
            sp={"bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 50},
        )), [])
        self.assertEqual(findings(lambda s: make_sp(
            s, typ="exp", datenklasse="synthetisch", lebensdauer="2027-06-01", with_core=True, sim_mode=True,
            sp={"bookingId": "db-000102", "sku": "dk-nexus-tenant-exp", "seatLimit": 180},
        )), [])
        self.assertEqual(findings(lambda s: make_sp(
            s, typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
            sp={"bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100},
        )), [])
        self.assertEqual(findings(lambda s: make_sp(
            s, typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft", with_core=True, sim_mode=False,
            sp={
                "bookingId": "db-000202", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                "expPromotionHolds": dict(self.VALID_HOLDS),
            },
        )), [])
        self.assertEqual(findings(lambda s: make_sp(
            s, typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft", with_core=True, sim_mode=False,
            sp={
                "bookingId": "db-000301", "sku": "dk-nexus-tenant-prod-m", "seatLimit": 500,
                "expPromotionHolds": dict(self.VALID_HOLDS),
            },
        )), [])

        # Positive non-regression (M3): legitimate Betriebsrat ref containing 'Automatisierung' MUST pass!
        self.assertEqual(findings(lambda s: make_sp(
            s, typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft", with_core=True, sim_mode=False,
            sp={
                "bookingId": "db-000203", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                "expPromotionHolds": {**self.VALID_HOLDS, "betriebsrat": "BV-Automatisierung-2026"},
            },
        )), [])

        # Negative matrix: every rule enforced by BOTH JSON Schema and check.py.
        neg_cases = [
            (
                "disposable-rebuild",
                lambda s: make_sp(
                    s, typ="exp", datenklasse="synthetisch", lebensdauer="2027-06-01", disposable=True,
                    sp={"bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 50},
                ),
                "'allOf' failed",
                "has no spec.shopProvenance",
            ),
            (
                "exp-wrong-typ-bau",
                lambda s: make_sp(
                    s, typ="bau", datenklasse="synthetisch", lebensdauer="2027-06-01",
                    sp={"bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 50},
                ),
                "'allOf' failed",
                "requires spec.typ: 'exp'",
            ),
            (
                "exp-wrong-datenklasse",
                lambda s: make_sp(
                    s, typ="exp", datenklasse="betrieblich", lebensdauer="2027-06-01",
                    sp={"bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 50},
                ),
                "'allOf' failed",
                "requires spec.datenklasse: 'synthetisch'",
            ),
            (
                "exp-dauerhaft",
                lambda s: make_sp(
                    s, typ="exp", datenklasse="synthetisch", lebensdauer="dauerhaft",
                    sp={"bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 50},
                ),
                "'allOf' failed",
                "requires a finite calendar date in spec.lebensdauer",
            ),
            (
                "exp-with-promotion-holds",
                lambda s: make_sp(
                    s, typ="exp", datenklasse="synthetisch", lebensdauer="2027-06-01",
                    sp={
                        "bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 50,
                        "expPromotionHolds": dict(self.VALID_HOLDS),
                    },
                ),
                "'allOf' failed",
                "expPromotionHolds is forbidden for sku 'dk-nexus-tenant-exp'",
            ),
            (
                "prod-s-wrong-typ",
                lambda s: make_sp(
                    s, typ="exp", datenklasse="synthetisch", lebensdauer="dauerhaft",
                    sp={"bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100},
                ),
                "'allOf' failed",
                "requires spec.typ: 'prod'",
            ),
            (
                "prod-s-finite-lebensdauer",
                lambda s: make_sp(
                    s, typ="prod", datenklasse="betrieblich", lebensdauer="2027-06-01",
                    sp={"bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100},
                ),
                "'allOf' failed",
                "requires spec.lebensdauer: 'dauerhaft'",
            ),
            (
                "prod-s-seat-limit-101",
                lambda s: make_sp(
                    s, typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                    sp={"bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 101},
                ),
                "'allOf' failed",
                "must be an integer in 1..100",
            ),
            (
                "prod-m-seat-limit-501",
                lambda s: make_sp(
                    s, typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                    sp={"bookingId": "db-000301", "sku": "dk-nexus-tenant-prod-m", "seatLimit": 501},
                ),
                "maximum: got 501, want 500",
                "must be an integer in 1..500",
            ),
            (
                "prod-s-c11-sim-mode-true",
                lambda s: make_sp(
                    s, typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft", with_core=True, sim_mode=True,
                    sp={"bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100},
                ),
                "'allOf' failed",
                "forbids spec.core.simMode=True (C11",
            ),
            (
                "prod-m-c11-sim-mode-true",
                lambda s: make_sp(
                    s, typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft", with_core=True, sim_mode=True,
                    sp={"bookingId": "db-000301", "sku": "dk-nexus-tenant-prod-m", "seatLimit": 500},
                ),
                "'allOf' failed",
                "forbids spec.core.simMode=True (C11",
            ),
            (
                "holds-missing-betriebsrat",
                lambda s: make_sp(
                    s, typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                    sp={
                        "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                        "expPromotionHolds": {k: v for k, v in self.VALID_HOLDS.items() if k != "betriebsrat"},
                    },
                ),
                "missing property 'betriebsrat'",
                "expPromotionHolds.betriebsrat must be a non-empty",
            ),
            (
                "holds-extra-role",
                lambda s: make_sp(
                    s, typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                    sp={
                        "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                        "expPromotionHolds": {**self.VALID_HOLDS, "extra": "ref-1"},
                    },
                ),
                "additional properties 'extra' not allowed",
                "unsupported key 'extra'",
            ),
            (
                "holds-leading-whitespace",
                lambda s: make_sp(
                    s, typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                    sp={
                        "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                        "expPromotionHolds": {**self.VALID_HOLDS, "ciso-sicherheit": " ciso-1"},
                    },
                ),
                "does not match pattern",
                "must be a non-empty ASCII hold/decision ID",
            ),
            (
                "holds-free-text-pii-spaces",
                lambda s: make_sp(
                    s, typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                    sp={
                        "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                        "expPromotionHolds": {**self.VALID_HOLDS, "geschaeftsleitung": "Approved by Jane Doe"},
                    },
                ),
                "does not match pattern",
                "must be a non-empty ASCII hold/decision ID",
            ),
            (
                "holds-unicode-nbsp",
                lambda s: make_sp(
                    s, typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                    sp={
                        "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                        "expPromotionHolds": {**self.VALID_HOLDS, "ciso-sicherheit": "ciso-1\u00a0"},
                    },
                ),
                "does not match pattern",
                "must be a non-empty ASCII hold/decision ID",
            ),
            (
                "holds-cyrillic-homoglyph",
                lambda s: make_sp(
                    s, typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                    sp={
                        "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                        "expPromotionHolds": {**self.VALID_HOLDS, "betriebsrat": "br-\u0430uto-approve"},
                    },
                ),
                "does not match pattern",
                "must be a non-empty ASCII hold/decision ID",
            ),
            (
                "holds-over-128-chars",
                lambda s: make_sp(
                    s, typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                    sp={
                        "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                        "expPromotionHolds": {**self.VALID_HOLDS, "ciso-sicherheit": "a" * 129},
                    },
                ),
                "maxLength",
                "must be a non-empty ASCII hold/decision ID",
            ),
            (
                "holds-betriebsrat-deadline",
                lambda s: make_sp(
                    s, typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                    sp={
                        "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                        "expPromotionHolds": {**self.VALID_HOLDS, "betriebsrat": "DEADLINE-elapsed"},
                    },
                ),
                "'not' failed",
                "must not contain deemed-consent/deadline/timeout/auto-approval",
            ),
            (
                "holds-betriebsrat-timeout",
                lambda s: make_sp(
                    s, typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                    sp={
                        "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                        "expPromotionHolds": {**self.VALID_HOLDS, "betriebsrat": "br-Timeout-99"},
                    },
                ),
                "'not' failed",
                "must not contain deemed-consent/deadline/timeout/auto-approval",
            ),
            (
                "holds-betriebsrat-auto-approve",
                lambda s: make_sp(
                    s, typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                    sp={
                        "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                        "expPromotionHolds": {**self.VALID_HOLDS, "betriebsrat": "AutoApprove-2026"},
                    },
                ),
                "'not' failed",
                "must not contain deemed-consent/deadline/timeout/auto-approval",
            ),
            (
                "holds-betriebsrat-deemed-consent",
                lambda s: make_sp(
                    s, typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                    sp={
                        "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                        "expPromotionHolds": {**self.VALID_HOLDS, "betriebsrat": "deemed-consent-87"},
                    },
                ),
                "'not' failed",
                "must not contain deemed-consent/deadline/timeout/auto-approval",
            ),
            (
                "holds-betriebsrat-zustimmungsfiktion",
                lambda s: make_sp(
                    s, typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                    sp={
                        "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                        "expPromotionHolds": {**self.VALID_HOLDS, "betriebsrat": "br-zustimmungsfiktion-2026"},
                    },
                ),
                "'not' failed",
                "must not contain deemed-consent/deadline/timeout/auto-approval",
            ),
            (
                "holds-betriebsrat-fristablauf",
                lambda s: make_sp(
                    s, typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                    sp={
                        "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                        "expPromotionHolds": {**self.VALID_HOLDS, "betriebsrat": "fristablauf-br-42"},
                    },
                ),
                "'not' failed",
                "must not contain deemed-consent/deadline/timeout/auto-approval",
            ),
            (
                "holds-betriebsrat-stillschweigend",
                lambda s: make_sp(
                    s, typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                    sp={
                        "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                        "expPromotionHolds": {**self.VALID_HOLDS, "betriebsrat": "stillschweigend-erteilt"},
                    },
                ),
                "'not' failed",
                "must not contain deemed-consent/deadline/timeout/auto-approval",
            ),
            (
                "holds-betriebsrat-verfristet",
                lambda s: make_sp(
                    s, typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                    sp={
                        "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                        "expPromotionHolds": {**self.VALID_HOLDS, "betriebsrat": "br-verfristet-2026"},
                    },
                ),
                "'not' failed",
                "must not contain deemed-consent/deadline/timeout/auto-approval",
            ),
            (
                "bad-booking-id",
                lambda s: make_sp(
                    s, typ="exp", datenklasse="synthetisch", lebensdauer="2027-06-01",
                    sp={"bookingId": "db-123", "sku": "dk-nexus-tenant-exp", "seatLimit": 50},
                ),
                "does not match pattern",
                "bookingId ('db-123') must match",
            ),
            (
                "unknown-sku",
                lambda s: make_sp(
                    s, typ="exp", datenklasse="synthetisch", lebensdauer="2027-06-01",
                    sp={"bookingId": "db-000101", "sku": "dk-nexus-tenant-xl", "seatLimit": 50},
                ),
                "value must be one of",
                "sku ('dk-nexus-tenant-xl') must be one of",
            ),
            (
                "unknown-sp-key",
                lambda s: make_sp(
                    s, typ="exp", datenklasse="synthetisch", lebensdauer="2027-06-01",
                    sp={"bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 50, "extra": 1},
                ),
                "additional properties 'extra' not allowed",
                "unsupported key 'extra'",
            ),
        ]
        for label, mut, want_schema, want_check in neg_cases:
            with self.subTest(neg=label):
                fs = findings(mut)
                self.assertTrue(any(want_schema in f for f in fs), f"{label}: missing schema finding {want_schema!r} in {fs}")
                self.assertTrue(any(want_check in f for f in fs), f"{label}: missing check finding {want_check!r} in {fs}")

        # Impossible calendar date (passes regex, refused by check.py datum()!).
        fs_bad_date = findings(lambda s: make_sp(
            s, typ="exp", datenklasse="synthetisch", lebensdauer="2026-02-31",
            sp={"bookingId": "db-000101", "sku": "dk-nexus-tenant-exp", "seatLimit": 50},
        ))
        self.assertTrue(any("requires a finite calendar date in spec.lebensdauer" in f for f in fs_bad_date), fs_bad_date)

        # M2: duplicate and case-variant duplicate expPromotionHolds refused by check.py (JSON Schema cannot compare siblings).
        for dup_label, dup_holds in (
            ("all-identical", {k: "shared-ref-1" for k in self.VALID_HOLDS}),
            ("case-variant", {**self.VALID_HOLDS, "geschaeftsleitung": self.VALID_HOLDS["betriebsrat"].upper()}),
        ):
            with self.subTest(dup=dup_label):
                fs_dup = findings(lambda s, h=dup_holds: make_sp(
                    s, typ="prod", datenklasse="betrieblich", lebensdauer="dauerhaft",
                    sp={
                        "bookingId": "db-000201", "sku": "dk-nexus-tenant-prod-s", "seatLimit": 100,
                        "expPromotionHolds": dict(h),
                    },
                ))
                self.assertTrue(any("4 case-insensitively distinct" in f for f in fs_dup), fs_dup)


if __name__ == "__main__":
    unittest.main()
