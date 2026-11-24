#!/usr/bin/env python3
"""Planted counter-examples of access_check.py (issue #10): the root, the input and the example renders pass as committed,
and each widening of a grant, of a store's identity or of what an object reads fails. Needs PyYAML."""
import copy
import importlib.util
import io
import pathlib
import tempfile
import unittest
from contextlib import redirect_stdout

import yaml

HERE = pathlib.Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("access_check", HERE / "access_check.py")
ac = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ac)

INST = "nordwind"
E = yaml.safe_load((HERE / "eingabe" / f"{INST}.yaml").read_text(encoding="utf-8"))
SPEC = yaml.safe_load((HERE.parent / "installationen" / f"{INST}.yaml").read_text(encoding="utf-8"))["spec"]
TF = (HERE / "main.tf").read_text(encoding="utf-8")
HOST_TF = (HERE.parent / "cell-addons" / "host.tf").read_text(encoding="utf-8")
PREFIX = lambda ns: f"fabrik/{SPEC['factory']}/{INST}/{ns}/"  # noqa: E731
PUSH_NS = next(iter(E["uebernahme"]))
OTHER = str(int(SPEC["account"]) + 1).zfill(12)  # another account, never written as a literal
MASTER = f"arn:aws:secretsmanager:{SPEC['region']}:{SPEC['account']}:secret:rds!db-0a1b2c3d-aBcDeF"


def store(ns):
    return {"kind": "SecretStore", "metadata": {"name": "secrets-manager", "namespace": ns},
            "spec": {"provider": {"aws": {"service": "SecretsManager", "region": SPEC["region"],
                                          "auth": {"jwt": {"serviceAccountRef": {"name": "external-secrets"}}}}}}}


def konto(ns):
    return {"kind": "ServiceAccount", "metadata": {"name": "external-secrets", "namespace": ns,
            "annotations": {"eks.amazonaws.com/role-arn": f"arn:aws:iam::{SPEC['account']}:role/{INST}-eso-{ns}"}}}


def gut():
    ref = {"kind": "SecretStore", "name": "secrets-manager"}
    # Avoid duplicating zentrale's ServiceAccount and SecretStore when zentrale is the only uebernahme namespace.
    base = [konto("zentrale"), store("zentrale"), store("argocd")]
    if PUSH_NS != "zentrale":
        base += [konto(PUSH_NS), store(PUSH_NS)]
    return base + [
        {"kind": "ExternalSecret", "metadata": {"name": "keycloak-db", "namespace": "zentrale"},
         "spec": {"secretStoreRef": ref, "dataFrom": [{"extract": {"key": PREFIX("zentrale") + "keycloak-db"}}],
                  "data": [{"secretKey": "m", "remoteRef": {"key": MASTER}}]}},
        {"kind": "PushSecret", "metadata": {"name": "p", "namespace": PUSH_NS},
         "spec": {"secretStoreRefs": [ref], "data": [{"match": {"remoteRef": {"remoteKey": PREFIX(PUSH_NS) + E["uebernahme"][PUSH_NS][0]}}}]}}]


def render(docs):
    return ac.render_findings(E, SPEC, docs, HOST_TF)


class Root(unittest.TestCase):
    def test_the_committed_root_passes(self):
        self.assertEqual(ac.root_findings({"main.tf": TF}), [])

    def test_each_widening_of_a_grant_fails(self):
        rds = 'Condition = { StringLike = { "secretsmanager:ResourceTag/aws:rds:primaryDBInstanceArn" = [local.rds_instanz, "${local.rds_instanz}-????????????"] } }'
        planted = {
            "secrets manager on every resource": TF.replace('    { Sid = "EcrToken"', '    { Sid = "X", Effect = "Allow", Action = ["secretsmanager:GetSecretValue"], Resource = ["*"] },\n    { Sid = "EcrToken"'),
            "any region and account": TF.replace(':secret:${each.value}*"]', ':secret:${each.value}*", "arn:aws:secretsmanager:*:*:*"]'),
            "RDS master for every namespace": TF.replace(' && each.key == "zentrale"', ""),
            "RDS master of every instance": TF.replace(rds, ""),
            "trust of every ServiceAccount": TF.replace("system:serviceaccount:${each.key}:external-secrets", "system:serviceaccount:*"),
            "no boundary": TF.replace("  permissions_boundary = aws_iam_policy.leser[each.key].arn\n", ""),
        }
        for was, tf in planted.items():
            self.assertNotEqual(tf, TF, was)
            self.assertTrue(ac.root_findings({"main.tf": tf}), was)

    def test_a_grant_in_another_file_fails(self):
        extra = 'resource "aws_iam_role_policy_attachment" "x" {\n  policy_arn = "arn:aws:iam::aws:policy/SecretsManagerReadWrite"\n}\n'
        self.assertTrue(ac.root_findings({"main.tf": TF, "extra.tf": extra}))


class Input(unittest.TestCase):
    def test_the_committed_input_passes(self):
        self.assertEqual(ac.input_findings(E), [])

    def test_a_version_without_fields_fails(self):
        e = copy.deepcopy(E)
        e.setdefault("erzeugen", {}).setdefault("zentrale", {})["leer"] = {"version": 2}
        self.assertTrue(ac.input_findings(e))
        e["erzeugen"]["zentrale"]["leer"] = {"zufall": ["current"], "version": 0}
        self.assertTrue(ac.input_findings(e))


class Render(unittest.TestCase):
    def test_the_planted_good_render_passes(self):
        self.assertEqual(render(gut()), [])

    def test_each_counter_example_fails(self):
        def an(kind, ns, f):
            docs = gut()
            f(next(d for d in docs if d["kind"] == kind and d["metadata"].get("namespace") == ns))
            return docs

        aws = lambda d: d["spec"]["provider"]["aws"]  # noqa: E731
        planted = {
            "dataFrom.find": an("ExternalSecret", "zentrale", lambda d: d["spec"]["dataFrom"].append({"find": {"path": PREFIX("zentrale"), "name": {"regexp": ".*"}}})),
            "store assumes another role": an("SecretStore", PUSH_NS, lambda d: aws(d).update(role=f"arn:aws:iam::{SPEC['account']}:role/{INST}-eso-zentrale")),
            "store with a static key": an("SecretStore", PUSH_NS, lambda d: aws(d).update(auth={"secretRef": {"accessKeyIDSecretRef": {"name": "k"}}})),
            "store of another region": an("SecretStore", PUSH_NS, lambda d: aws(d).update(region="us-east-1")),
            "role of another account": an("ServiceAccount", "zentrale", lambda d: d["metadata"]["annotations"].update({"eks.amazonaws.com/role-arn": f"arn:aws:iam::{OTHER}:role/{INST}-eso-zentrale"})),
            "read through a cluster store": an("ExternalSecret", "zentrale", lambda d: d["spec"]["secretStoreRef"].update(kind="ClusterSecretStore")),
            "push through a cluster store": an("PushSecret", PUSH_NS, lambda d: d["spec"]["secretStoreRefs"][0].update(kind="ClusterSecretStore")),
            "RDS master of another account": an("ExternalSecret", "zentrale", lambda d: d["spec"]["data"][0]["remoteRef"].update(key=MASTER.replace(str(SPEC["account"]), OTHER))),
            "RDS master of another region": an("ExternalSecret", "zentrale", lambda d: d["spec"]["data"][0]["remoteRef"].update(key=MASTER.replace(SPEC["region"], "us-east-1"))),
        }
        for was, docs in planted.items():
            self.assertTrue(render(docs), was)
        ohne = [d for d in gut() if not (d["kind"] == "ServiceAccount" and d["metadata"]["namespace"] == PUSH_NS)]
        self.assertTrue(render(ohne), "store without its ServiceAccount")
        for kind in ("ClusterSecretStore", "ClusterExternalSecret", "ClusterPushSecret"):
            self.assertTrue(render(gut() + [{"kind": kind, "metadata": {"name": "x"}, "spec": {}}]), kind)

    def test_a_render_without_objects_of_external_secrets_fails(self):
        with tempfile.TemporaryDirectory() as d:
            gut_ = pathlib.Path(d, "gut.yaml")
            gut_.write_text(yaml.safe_dump_all(gut()), encoding="utf-8")
            leer = pathlib.Path(d, "leer.yaml")
            leer.write_text(yaml.safe_dump_all([{"kind": "ConfigMap", "metadata": {"name": "x"}}]), encoding="utf-8")
            with redirect_stdout(io.StringIO()):
                self.assertEqual(ac.main([INST, str(gut_)]), 0)
                self.assertEqual(ac.main([INST, str(gut_), str(leer)]), 1)


if __name__ == "__main__":
    unittest.main()
