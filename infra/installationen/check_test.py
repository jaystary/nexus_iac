"""Input lint of the keys the host roots and the Zentrale read (docs/SPEC.md 4.12): each refusal names its key."""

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
    return check.validate(copy.deepcopy(doc), SCHEMA) + check.manifest_findings_of(doc, "nordwind.yaml", konto)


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
        one(self, lambda spec: spec["kubernetes"].pop("nodeRelease"), "$.spec.kubernetes: nodeRelease missing")
        one(self, lambda spec: spec["kubernetes"]["addons"].pop("ebsCsi"), "$.spec.kubernetes.addons: ebsCsi missing")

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
        one(self, lambda spec: spec["knoten"].update(sandboxed={"unknown": True}), "$.spec.knoten.sandboxed: unknown field unknown")

    def test_keys_of_the_factory_model_are_gone(self):
        one(self, lambda spec: spec.update(factoryKnoten=1), "unknown field factoryKnoten")
        one(self, lambda spec: spec["registry"].update(bauRepositories=["werkbank"]), "unknown field bauRepositories")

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
            self.assertEqual(check.validate(copy.deepcopy(doc), SCHEMA), [], keys)  # optional for the schema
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
        for keys in check.ZENTRALE_PFLICHT:
            self.assertIsNotNone(check.dig(example["spec"], *keys), keys)

if __name__ == "__main__":
    unittest.main()
