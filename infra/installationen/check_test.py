"""Input lint of the keys the host roots, Zentrale, and infra/installation read (docs/SPEC.md 4.12): each refusal names its key."""

import copy
import json
import pathlib
import unittest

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
        self.assertEqual(findings(lambda spec: spec["knoten"].pop("sandboxed", None)), [])
        self.assertEqual(findings(lambda spec: spec["knoten"].update(sandboxed={"nestedVirtualization": False, "instanceFamilies": ["m7i", "c7i"]})), [])
        self.assertEqual(findings(lambda spec: spec["knoten"].update(sandboxed={"nestedVirtualization": True, "instanceFamilies": ["m7i", "m8i", "c7i-flex"]})), [])
        one(self, lambda spec: spec["knoten"].update(sandboxed={"nestedVirtualization": True, "instanceFamilies": ["m7g"]}), "does not support AWS EC2 nested virtualization")
        one(self, lambda spec: spec["knoten"].update(sandboxed={"nestedVirtualization": True, "instanceFamilies": ["m6i"]}), "does not support AWS EC2 nested virtualization")
        one(self, lambda spec: spec["knoten"].update(sandboxed={"nestedVirtualization": False, "instanceFamilies": ["m7g"]}), "does not support x86_64 bare-metal")
        one(self, lambda spec: spec["knoten"].update(sandboxed={"nestedVirtualization": False, "instanceFamilies": ["m7i-flex"]}), "does not support x86_64 bare-metal")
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
            bare = copy.deepcopy(doc)  # no Zentrale at all: neither its input nor spec.identity or spec.git
            for key in ("identity", "git"):
                bare["spec"].pop(key, None)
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


if __name__ == "__main__":
    unittest.main()
