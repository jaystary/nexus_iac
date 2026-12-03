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
    hook_anns = {
        "helm.sh/hook": "pre-install,pre-upgrade",
        "helm.sh/hook-delete-policy": "before-hook-creation,hook-succeeded,hook-failed",
    }
    ephemeral_target = {"creationPolicy": "Owner", "deletionPolicy": "Delete"}
    # Avoid duplicating zentrale's ServiceAccount and SecretStore when zentrale is the only uebernahme namespace.
    base = [konto("zentrale"), store("zentrale"), store("argocd")]
    if PUSH_NS != "zentrale":
        base += [konto(PUSH_NS), store(PUSH_NS)]
    return base + [
        {"kind": "ExternalSecret", "metadata": {"name": "keycloak-db", "namespace": "zentrale", "annotations": hook_anns},
         "spec": {"secretStoreRef": ref, "target": ephemeral_target,
                  "dataFrom": [{"extract": {"key": PREFIX("zentrale") + "keycloak-db"}}],
                  "data": [{"secretKey": "m", "remoteRef": {"key": MASTER}}]}},
        {"kind": "PushSecret", "metadata": {"name": "p", "namespace": PUSH_NS},
         "spec": {"updatePolicy": "IfNotExists", "deletionPolicy": "None", "secretStoreRefs": [ref], "data": [{"match": {"remoteRef": {"remoteKey": PREFIX(PUSH_NS) + E["uebernahme"][PUSH_NS][0]}}}]}}]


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
            "RDS master granted to core": TF.replace(
                'local.rds_master && each.key == "zentrale"',
                'local.rds_master && (each.key == "zentrale" || (local.has_core && each.key == "core"))',
            ),
            "kern DB roles widened to core/*": TF.replace(
                '[for n in ["kern-migration-db", "kern-node-db"] : "arn:aws:secretsmanager:${local.spec.region}:${local.spec.account}:secret:fabrik/${local.spec.factory}/${local.installation}/core/${n}-??????"]',
                '["arn:aws:secretsmanager:${local.spec.region}:${local.spec.account}:secret:fabrik/${local.spec.factory}/${local.installation}/core/*"]',
            ),
            "enterprise DB roles widened to adapter/*": TF.replace(
                '[for n in ["enterprise-owner-db", "enterprise-api-db", "catalog-writer-db"] : "arn:aws:secretsmanager:${local.spec.region}:${local.spec.account}:secret:fabrik/${local.spec.factory}/${local.installation}/${local.enterprise_adapter_ns}/${n}-??????"]',
                '["arn:aws:secretsmanager:${local.spec.region}:${local.spec.account}:secret:fabrik/${local.spec.factory}/${local.installation}/${local.enterprise_adapter_ns}/*"]',
            ),
            "enterprise DB roles granted to every namespace": TF.replace(
                'local.has_enterprise_db && each.key == "zentrale"',
                "local.has_enterprise_db",
            ),
            "enterprise adapter namespace widened": TF.replace(
                'enterprise_adapter_ns                 = local.has_enterprise_db ? "adapter-${local.enterprise_rds_adapters[0].name}" : null',
                'enterprise_adapter_ns                 = local.has_enterprise_db ? "*" : null',
            ),
            "enterprise seal key KMS decrypt for every namespace": TF.replace(
                "local.has_enterprise_db && each.key == local.enterprise_adapter_ns",
                "local.has_enterprise_db",
            ),
            "enterprise seal key KMS decrypt without SecretARN condition": TF.replace(
                '          "kms:EncryptionContext:SecretARN" = aws_secretsmanager_secret.enterprise_seal_key[0].arn\n',
                "",
            ),
            "enterprise seal key secret name moved out of adapter": TF.replace(
                'enterprise_seal_key_name              = local.has_enterprise_db ? "fabrik/${local.spec.factory}/${local.installation}/${local.enterprise_adapter_ns}/enterprise-seal-key" : null',
                'enterprise_seal_key_name              = local.has_enterprise_db ? "fabrik/${local.spec.factory}/${local.installation}/zentrale/enterprise-seal-key" : null',
            ),
            "core adapter assertion keys KMS decrypt for every namespace": TF.replace(
                'local.has_enterprise_db && each.key == "core"',
                "local.has_enterprise_db",
            ),
            "core adapter assertion keys KMS decrypt without SecretARN condition": TF.replace(
                '          "kms:EncryptionContext:SecretARN" = aws_secretsmanager_secret.kern_adapter_assertion_keys[0].arn\n',
                "",
            ),
            "core adapter assertion keys secret name moved out of core": TF.replace(
                'enterprise_assertion_key_core_name    = local.has_enterprise_db ? "fabrik/${local.spec.factory}/${local.installation}/core/adapter-assertion-keys" : null',
                'enterprise_assertion_key_core_name    = local.has_enterprise_db ? "fabrik/${local.spec.factory}/${local.installation}/zentrale/adapter-assertion-keys" : null',
            ),
            "enterprise adapter assertion keys KMS decrypt without SecretARN condition": TF.replace(
                '          "kms:EncryptionContext:SecretARN" = aws_secretsmanager_secret.enterprise_assertion_keys[0].arn\n',
                "",
            ),
            "enterprise adapter assertion keys secret name moved out of adapter": TF.replace(
                'enterprise_assertion_key_adapter_name = local.has_enterprise_db ? "fabrik/${local.spec.factory}/${local.installation}/${local.enterprise_adapter_ns}/enterprise-assertion-keys" : null',
                'enterprise_assertion_key_adapter_name = local.has_enterprise_db ? "fabrik/${local.spec.factory}/${local.installation}/zentrale/enterprise-assertion-keys" : null',
            ),
            "rule_store DB roles widened to rule-store/*": TF.replace(
                '[for n in local.rule_store_db_secret_names : "arn:aws:secretsmanager:${local.spec.region}:${local.spec.account}:secret:fabrik/${local.spec.factory}/${local.installation}/rule-store/${n}-??????"]',
                '["arn:aws:secretsmanager:${local.spec.region}:${local.spec.account}:secret:fabrik/${local.spec.factory}/${local.installation}/rule-store/*"]',
            ),
            "rule_store DB roles granted to every namespace": TF.replace(
                'local.has_rule_store_db && each.key == "zentrale"',
                "local.has_rule_store_db",
            ),
            "rule_store seal keys KMS decrypt for every namespace": TF.replace(
                'local.has_rule_store_db && each.key == "rule-store"',
                "local.has_rule_store_db",
            ),
            "rule_store seal keys KMS decrypt without SecretARN condition": TF.replace(
                '          "kms:EncryptionContext:SecretARN" = [aws_secretsmanager_secret.rule_store_seal_key[0].arn, aws_secretsmanager_secret.rule_store_t6_seal_key[0].arn]\n',
                "",
            ),
            "rule_store seal key secret name moved out of rule-store": TF.replace(
                'rule_store_seal_key_name    = local.has_rule_store_db ? "fabrik/${local.spec.factory}/${local.installation}/rule-store/rule-store-seal-key" : null',
                'rule_store_seal_key_name    = local.has_rule_store_db ? "fabrik/${local.spec.factory}/${local.installation}/zentrale/rule-store-seal-key" : null',
            ),
            "kern views key KMS decrypt for every namespace": TF.replace('local.has_core && each.key == "core"', "local.has_core"),
            "kern views key KMS decrypt widened to key/*": TF.replace(
                "Resource = [data.terraform_remote_state.cell[0].outputs.ebs_key_arn]",
                'Resource = ["arn:aws:kms:${local.spec.region}:${local.spec.account}:key/*"]',
            ),
            "kern views key KMS decrypt without SecretARN condition": TF.replace(
                '          "kms:EncryptionContext:SecretARN" = aws_secretsmanager_secret.kern_views_key[0].arn\n',
                "",
            ),
            "kern views key KMS decrypt without ViaService condition": TF.replace(
                '          "kms:ViaService"                  = "secretsmanager.${local.spec.region}.amazonaws.com"\n',
                "",
            ),
            "kern views key without installation KMS key": TF.replace(
                "  kms_key_id              = data.terraform_remote_state.cell[0].outputs.ebs_key_arn\n",
                "",
            ),
            "kern views key secret name moved out of core": TF.replace(
                'kern_views_key_name         = "fabrik/${local.spec.factory}/${local.installation}/core/kern-views-key"',
                'kern_views_key_name         = "fabrik/${local.spec.factory}/${local.installation}/zentrale/kern-views-key"',
            ),
            "kern subject hmac keys KMS decrypt without SecretARN condition": TF.replace(
                '          "kms:EncryptionContext:SecretARN" = concat(local.kern_subject_hmac_uses_v1 ? [aws_secretsmanager_secret.kern_subject_hmac_keys[0].arn] : [], [for v in sort(tolist(local.kern_subject_hmac_versioned_secrets)) : aws_secretsmanager_secret.kern_subject_hmac_key_version[v].arn])\n',
                "",
            ),
            "kern subject hmac keys secret name moved out of core": TF.replace(
                'kern_subject_hmac_keys_name = "fabrik/${local.spec.factory}/${local.installation}/core/kern-subject-hmac-keys"',
                'kern_subject_hmac_keys_name = "fabrik/${local.spec.factory}/${local.installation}/zentrale/kern-subject-hmac-keys"',
            ),
            "kern subject hmac versioned secret without installation KMS key": TF.replace(
                '  name                    = "${local.kern_subject_hmac_keys_name}-v${each.key}"\n'
                '  description             = "N11c subject HMAC key (v${each.key}) for nexus-kernel-node in namespace core of ${local.installation}."\n'
                '  kms_key_id              = data.terraform_remote_state.cell[0].outputs.ebs_key_arn\n',
                '  name                    = "${local.kern_subject_hmac_keys_name}-v${each.key}"\n'
                '  description             = "N11c subject HMAC key (v${each.key}) for nexus-kernel-node in namespace core of ${local.installation}."\n',
            ),
            "core-gateway model KMS decrypt for every namespace": TF.replace(
                'length(local.core_gateway_model_secrets) > 0 && each.key == "core-gateway"',
                'length(local.core_gateway_model_secrets) > 0',
            ),
            "core-gateway model KMS decrypt without SecretARN condition": TF.replace(
                '          "kms:EncryptionContext:SecretARN" = [for k in sort(tolist(local.core_gateway_model_secrets)) : aws_secretsmanager_secret.core_gateway_model[k].arn]\n',
                "",
            ),
            "core-gateway model prefix moved out of core-gateway": TF.replace(
                'core_gateway_model_prefix = "fabrik/${local.spec.factory}/${local.installation}/core-gateway/"',
                'core_gateway_model_prefix = "fabrik/${local.spec.factory}/${local.installation}/zentrale/"',
            ),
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
            "standing RDS master ExternalSecret in zentrale": an("ExternalSecret", "zentrale", lambda d: d["metadata"].pop("annotations")),
            "retained RDS master hook ExternalSecret in zentrale": an("ExternalSecret", "zentrale", lambda d: d["spec"]["target"].update(deletionPolicy="Retain")),
            "PushSecret overwrites existing secret": an("PushSecret", PUSH_NS, lambda d: d["spec"].update(updatePolicy="Replace")),
            "PushSecret deletes secret on permanent installation": an("PushSecret", PUSH_NS, lambda d: d["spec"].update(deletionPolicy="Delete")),
        }
        for was, docs in planted.items():
            self.assertTrue(render(docs), was)
        ohne = [d for d in gut() if not (d["kind"] == "ServiceAccount" and d["metadata"]["namespace"] == PUSH_NS)]
        self.assertTrue(render(ohne), "store without its ServiceAccount")
        for kind in ("ClusterSecretStore", "ClusterExternalSecret", "ClusterPushSecret"):
            self.assertTrue(render(gut() + [{"kind": kind, "metadata": {"name": "x"}, "spec": {}}]), kind)

    def test_core_namespace_isolation_and_rds_master_denied(self):
        ref = {"kind": "SecretStore", "name": "secrets-manager"}
        hook_anns = {
            "helm.sh/hook": "pre-install,pre-upgrade",
            "helm.sh/hook-delete-policy": "before-hook-creation,hook-succeeded,hook-failed",
        }
        e_core = copy.deepcopy(E)
        e_core["namensraeume"]["core"] = ["forge-token"]
        e_core["uebernahme"]["core"] = ["kern-migration-db", "kern-node-db"]
        spec_core = copy.deepcopy(SPEC)
        spec_core["core"] = {"kernelAudience": "nexus-kernel"}

        ephemeral_target = {"creationPolicy": "Owner", "deletionPolicy": "Delete"}
        core_docs = gut() + [
            konto("core"),
            store("core"),
            {"kind": "ExternalSecret", "metadata": {"name": "kern-node-db", "namespace": "core"},
             "spec": {"secretStoreRef": ref, "data": [{"secretKey": "password", "remoteRef": {"key": PREFIX("core") + "kern-node-db"}}]}},
            {"kind": "ExternalSecret", "metadata": {"name": "kern-views-key", "namespace": "core"},
             "spec": {"secretStoreRef": ref, "data": [{"secretKey": "key", "remoteRef": {"key": PREFIX("core") + "kern-views-key", "property": "key"}}]}},
            {"kind": "ExternalSecret", "metadata": {"name": "kern-subject-hmac-keys", "namespace": "core"},
             "spec": {"secretStoreRef": ref, "data": [{"secretKey": "keyring", "remoteRef": {"key": PREFIX("core") + "kern-subject-hmac-keys", "property": "keyring"}}]}},
            {"kind": "PushSecret", "metadata": {"name": "kern-node-db", "namespace": "core"},
             "spec": {"updatePolicy": "IfNotExists", "deletionPolicy": "None", "secretStoreRefs": [ref], "dataTo": [{"remoteKey": PREFIX("core") + "kern-node-db"}]}},
            {"kind": "ExternalSecret", "metadata": {"name": "datenbank-rollen-kern-owner", "namespace": "zentrale", "annotations": hook_anns},
             "spec": {"secretStoreRef": ref, "target": copy.deepcopy(ephemeral_target), "data": [{"secretKey": "password", "remoteRef": {"key": PREFIX("core") + "kern-migration-db"}}]}},
            {"kind": "ExternalSecret", "metadata": {"name": "datenbank-rollen-kern-node", "namespace": "zentrale", "annotations": hook_anns},
             "spec": {"secretStoreRef": ref, "target": copy.deepcopy(ephemeral_target), "data": [{"secretKey": "password", "remoteRef": {"key": PREFIX("core") + "kern-node-db"}}]}},
        ]
        self.assertEqual(ac.render_findings(e_core, spec_core, core_docs, HOST_TF), [])
        # Namespace core must NEVER be allowed to read the RDS master secret, even with spec.core enabled.
        core_master = copy.deepcopy(core_docs) + [
            {"kind": "ExternalSecret", "metadata": {"name": "kern-datenbank-rollen-master", "namespace": "core", "annotations": hook_anns},
             "spec": {"secretStoreRef": ref, "target": copy.deepcopy(ephemeral_target), "data": [{"secretKey": "password", "remoteRef": {"key": MASTER}}]}},
        ]
        self.assertTrue(ac.render_findings(e_core, spec_core, core_master, HOST_TF), "core read RDS master with spec.core")
        self.assertTrue(ac.render_findings(e_core, SPEC, core_master, HOST_TF), "core read RDS master without spec.core")
        # Without spec.core, zentrale may NOT read core's DB role passwords.
        self.assertTrue(ac.render_findings(e_core, SPEC, core_docs, HOST_TF), "zentrale read core DB roles without spec.core")
        # A standing (non-hook) ExternalSecret in zentrale may NOT read core's DB role passwords.
        standing_zentrale = copy.deepcopy(core_docs)
        standing_zentrale[-1]["metadata"].pop("annotations")
        self.assertTrue(ac.render_findings(e_core, spec_core, standing_zentrale, HOST_TF), "standing zentrale ExternalSecret read core DB role")
        # A hook ExternalSecret in zentrale that retains the target Secret must also fail.
        retained_zentrale = copy.deepcopy(core_docs)
        retained_zentrale[-1]["spec"]["target"]["deletionPolicy"] = "Retain"
        self.assertTrue(ac.render_findings(e_core, spec_core, retained_zentrale, HOST_TF), "retained zentrale hook ExternalSecret read core DB role")
        # Cross-namespace read from zentrale into any other core/* secret (such as forge-token or kern-views-key) must fail.
        cross_zentrale_forge = copy.deepcopy(core_docs)
        cross_zentrale_forge[-1]["spec"]["data"][0]["remoteRef"]["key"] = PREFIX("core") + "forge-token"
        self.assertTrue(ac.render_findings(e_core, spec_core, cross_zentrale_forge, HOST_TF), "zentrale read core/forge-token")
        cross_zentrale_views = copy.deepcopy(core_docs)
        cross_zentrale_views[-1]["spec"]["data"][0]["remoteRef"]["key"] = PREFIX("core") + "kern-views-key"
        self.assertTrue(ac.render_findings(e_core, spec_core, cross_zentrale_views, HOST_TF), "zentrale read core/kern-views-key")
        cross_zentrale_hmac = copy.deepcopy(core_docs)
        cross_zentrale_hmac[-1]["spec"]["data"][0]["remoteRef"]["key"] = PREFIX("core") + "kern-subject-hmac-keys"
        self.assertTrue(ac.render_findings(e_core, spec_core, cross_zentrale_hmac, HOST_TF), "zentrale read core/kern-subject-hmac-keys")
        # Multi-version D-11 subject HMAC ExternalSecret inside namespace core passes, while cross-namespace read of -v2 fails.
        rotated_hmac_docs = copy.deepcopy(core_docs)
        rotated_hmac_docs[next(i for i, d in enumerate(rotated_hmac_docs) if d["metadata"]["name"] == "kern-subject-hmac-keys")] = {
            "kind": "ExternalSecret",
            "metadata": {"name": "kern-subject-hmac-keys", "namespace": "core"},
            "spec": {
                "secretStoreRef": ref,
                "data": [
                    {"secretKey": "active_key", "remoteRef": {"key": PREFIX("core") + "kern-subject-hmac-keys-v2", "property": "key"}},
                    {"secretKey": "prev_v1_keyring", "remoteRef": {"key": PREFIX("core") + "kern-subject-hmac-keys", "property": "keyring"}},
                ],
            },
        }
        self.assertEqual(ac.render_findings(e_core, spec_core, rotated_hmac_docs, HOST_TF), [])
        cross_zentrale_hmac_v2 = copy.deepcopy(core_docs)
        cross_zentrale_hmac_v2[-1]["spec"]["data"][0]["remoteRef"]["key"] = PREFIX("core") + "kern-subject-hmac-keys-v2"
        self.assertTrue(ac.render_findings(e_core, spec_core, cross_zentrale_hmac_v2, HOST_TF), "zentrale read core/kern-subject-hmac-keys-v2")
        # Cross-namespace read from core into zentrale/* must fail.
        cross_core = copy.deepcopy(core_docs)
        cross_core[-6]["spec"]["data"][0]["remoteRef"]["key"] = PREFIX("zentrale") + "keycloak-db"
        self.assertTrue(ac.render_findings(e_core, spec_core, cross_core, HOST_TF), "core read zentrale secret")
        # Another namespace (argocd) still cannot read RDS master even with spec.core enabled.
        argocd_master = copy.deepcopy(core_docs) + [
            {"kind": "ExternalSecret", "metadata": {"name": "bad-master", "namespace": "argocd"},
             "spec": {"secretStoreRef": ref, "data": [{"secretKey": "p", "remoteRef": {"key": MASTER}}]}},
        ]
        self.assertTrue(ac.render_findings(e_core, spec_core, argocd_master, HOST_TF), "argocd read RDS master")

    def test_enterprise_rds_adapter_isolation_and_rds_master_denied(self):
        ref = {"kind": "SecretStore", "name": "secrets-manager"}
        hook_anns = {
            "helm.sh/hook": "pre-install,pre-upgrade",
            "helm.sh/hook-delete-policy": "before-hook-creation,hook-succeeded,hook-failed",
        }
        ephemeral_target = {"creationPolicy": "Owner", "deletionPolicy": "Delete"}
        adapter_ns = "adapter-enterprise-store"
        e_rds = copy.deepcopy(E)
        e_rds["namensraeume"][adapter_ns] = []
        e_rds["uebernahme"][adapter_ns] = ["enterprise-owner-db", "enterprise-api-db", "catalog-writer-db"]
        spec_rds = copy.deepcopy(SPEC)
        spec_rds["core"] = {
            "kernelAudience": "nexus-kernel",
            "adapters": [{"name": "enterprise-store", "port": 8443, "kind": "schema-pg-rds"}],
        }

        rds_docs = gut() + [
            konto(adapter_ns),
            store(adapter_ns),
            {"kind": "ExternalSecret", "metadata": {"name": "enterprise-api-db", "namespace": adapter_ns},
             "spec": {"secretStoreRef": ref, "data": [{"secretKey": "password", "remoteRef": {"key": PREFIX(adapter_ns) + "enterprise-api-db"}}]}},
            {"kind": "PushSecret", "metadata": {"name": "enterprise-api-db", "namespace": adapter_ns},
             "spec": {"updatePolicy": "IfNotExists", "deletionPolicy": "None", "secretStoreRefs": [ref], "dataTo": [{"remoteKey": PREFIX(adapter_ns) + "enterprise-api-db"}]}},
            {"kind": "ExternalSecret", "metadata": {"name": "datenbank-rollen-enterprise-owner", "namespace": "zentrale", "annotations": hook_anns},
             "spec": {"secretStoreRef": ref, "target": copy.deepcopy(ephemeral_target), "data": [{"secretKey": "password", "remoteRef": {"key": PREFIX(adapter_ns) + "enterprise-owner-db"}}]}},
            {"kind": "ExternalSecret", "metadata": {"name": "datenbank-rollen-enterprise-api", "namespace": "zentrale", "annotations": hook_anns},
             "spec": {"secretStoreRef": ref, "target": copy.deepcopy(ephemeral_target), "data": [{"secretKey": "password", "remoteRef": {"key": PREFIX(adapter_ns) + "enterprise-api-db"}}]}},
            {"kind": "ExternalSecret", "metadata": {"name": "datenbank-rollen-catalog-writer", "namespace": "zentrale", "annotations": hook_anns},
             "spec": {"secretStoreRef": ref, "target": copy.deepcopy(ephemeral_target), "data": [{"secretKey": "password", "remoteRef": {"key": PREFIX(adapter_ns) + "catalog-writer-db"}}]}},
        ]
        self.assertEqual(ac.render_findings(e_rds, spec_rds, rds_docs, HOST_TF), [])

        # adapter-<name> must NEVER read RDS master, core/*, or zentrale/*.
        adapter_master = copy.deepcopy(rds_docs) + [
            {"kind": "ExternalSecret", "metadata": {"name": "bad-rds-master", "namespace": adapter_ns, "annotations": hook_anns},
             "spec": {"secretStoreRef": ref, "target": copy.deepcopy(ephemeral_target), "data": [{"secretKey": "password", "remoteRef": {"key": MASTER}}]}},
        ]
        self.assertTrue(ac.render_findings(e_rds, spec_rds, adapter_master, HOST_TF), "adapter read RDS master")
        adapter_cross_core = copy.deepcopy(rds_docs)
        adapter_cross_core[-5]["spec"]["data"][0]["remoteRef"]["key"] = PREFIX("core") + "kern-node-db"
        self.assertTrue(ac.render_findings(e_rds, spec_rds, adapter_cross_core, HOST_TF), "adapter read core secret")

        # Without kind: schema-pg-rds declared, zentrale may NOT read adapter-<name> DB role passwords.
        spec_no_rds = copy.deepcopy(SPEC)
        spec_no_rds["core"] = {"kernelAudience": "nexus-kernel", "adapters": [{"name": "enterprise-store", "port": 8443}]}
        self.assertTrue(ac.render_findings(e_rds, spec_no_rds, rds_docs, HOST_TF), "zentrale read adapter DB roles without kind: schema-pg-rds")

        # Standing (non-hook) or retained hook ExternalSecret in zentrale must fail.
        standing_ent = copy.deepcopy(rds_docs)
        standing_ent[-1]["metadata"].pop("annotations")
        self.assertTrue(ac.render_findings(e_rds, spec_rds, standing_ent, HOST_TF), "standing zentrale ExternalSecret read enterprise DB role")
        retained_ent = copy.deepcopy(rds_docs)
        retained_ent[-1]["spec"]["target"]["deletionPolicy"] = "Retain"
        self.assertTrue(ac.render_findings(e_rds, spec_rds, retained_ent, HOST_TF), "retained zentrale hook ExternalSecret read enterprise DB role")

        # zentrale may NOT read arbitrary secrets under adapter-<name>/* (including enterprise-seal-key and enterprise-assertion-keys)
        # or core/adapter-assertion-keys.
        for bad_leaf in ("other-secret", "enterprise-seal-key", "enterprise-assertion-keys"):
            other_ent = copy.deepcopy(rds_docs)
            other_ent[-1]["spec"]["data"][0]["remoteRef"]["key"] = PREFIX(adapter_ns) + bad_leaf
            self.assertTrue(ac.render_findings(e_rds, spec_rds, other_ent, HOST_TF), f"zentrale read {bad_leaf}")
        zentrale_core_assert = copy.deepcopy(rds_docs)
        zentrale_core_assert[-1]["spec"]["data"][0]["remoteRef"]["key"] = PREFIX("core") + "adapter-assertion-keys"
        self.assertTrue(ac.render_findings(e_rds, spec_rds, zentrale_core_assert, HOST_TF), "zentrale read core/adapter-assertion-keys")

        # Namespace-scoped shared N21b assertion-key ExternalSecrets pass only inside their own namespace (Issue #134).
        e_rds_core = copy.deepcopy(e_rds)
        e_rds_core["namensraeume"]["core"] = ["forge-token"]
        assert_docs = rds_docs + [
            konto("core"),
            store("core"),
            {"kind": "ExternalSecret", "metadata": {"name": "kern-adapter-assertion-keys", "namespace": "core"},
             "spec": {"secretStoreRef": ref, "data": [{"secretKey": "keyring", "remoteRef": {"key": PREFIX("core") + "adapter-assertion-keys", "property": "keyring"}}]}},
            {"kind": "ExternalSecret", "metadata": {"name": "enterprise-assertion-keys", "namespace": adapter_ns},
             "spec": {"secretStoreRef": ref, "data": [{"secretKey": "keyring", "remoteRef": {"key": PREFIX(adapter_ns) + "enterprise-assertion-keys", "property": "keyring"}}]}},
        ]
        self.assertEqual(ac.render_findings(e_rds_core, spec_rds, assert_docs, HOST_TF), [])
        core_reads_adapter_assert = copy.deepcopy(assert_docs)
        core_reads_adapter_assert[-2]["spec"]["data"][0]["remoteRef"]["key"] = PREFIX(adapter_ns) + "enterprise-assertion-keys"
        self.assertTrue(ac.render_findings(e_rds_core, spec_rds, core_reads_adapter_assert, HOST_TF), "core read adapter assertion keys")
        adapter_reads_core_assert = copy.deepcopy(assert_docs)
        adapter_reads_core_assert[-1]["spec"]["data"][0]["remoteRef"]["key"] = PREFIX("core") + "adapter-assertion-keys"
        self.assertTrue(ac.render_findings(e_rds_core, spec_rds, adapter_reads_core_assert, HOST_TF), "adapter read core assertion keys")

    def test_rule_store_namespace_isolation_and_rds_master_denied(self):
        ref = {"kind": "SecretStore", "name": "secrets-manager"}
        hook_anns = {
            "helm.sh/hook": "pre-install,pre-upgrade",
            "helm.sh/hook-delete-policy": "before-hook-creation,hook-succeeded,hook-failed",
        }
        ephemeral_target = {"creationPolicy": "Owner", "deletionPolicy": "Delete"}
        rs_secrets = [
            "rule-store-migrator-db", "rule-store-auditor-db", "rs-writer-db", "rs-reader-db", "rs-idp-sync-db", "rs-declass-db",
            "t6-rs-writer-db", "t6-rs-reader-db", "t6-declass-db",
            "vertrag-writer-db", "vertrag-reader-db", "receipt-registrar-db",
            "cohort-publisher-db", "gate-batch-prover-db", "audit-verifikator-db",
        ]
        e_rs = copy.deepcopy(E)
        e_rs["namensraeume"]["rule-store"] = []
        e_rs["uebernahme"]["rule-store"] = rs_secrets
        spec_rs = copy.deepcopy(SPEC)
        spec_rs["core"] = {
            "kernelAudience": "nexus-kernel",
            "ruleStore": {
                "ready": False,
                "image": {"tag": "0.1.0-abc1234", "digest": "sha256:" + "a" * 64},
            },
        }
        rs_docs = gut() + [
            konto("rule-store"),
            store("rule-store"),
            {"kind": "ExternalSecret", "metadata": {"name": "rs-writer-db", "namespace": "rule-store"},
             "spec": {"secretStoreRef": ref, "data": [{"secretKey": "password", "remoteRef": {"key": PREFIX("rule-store") + "rs-writer-db"}}]}},
            {"kind": "ExternalSecret", "metadata": {"name": "rule-store-seal-key", "namespace": "rule-store"},
             "spec": {"secretStoreRef": ref, "data": [{"secretKey": "key", "remoteRef": {"key": PREFIX("rule-store") + "rule-store-seal-key", "property": "key"}}]}},
            {"kind": "ExternalSecret", "metadata": {"name": "rule-store-t6-seal-key", "namespace": "rule-store"},
             "spec": {"secretStoreRef": ref, "data": [{"secretKey": "key", "remoteRef": {"key": PREFIX("rule-store") + "rule-store-t6-seal-key", "property": "key"}}]}},
            {"kind": "PushSecret", "metadata": {"name": "rs-writer-db", "namespace": "rule-store"},
             "spec": {"updatePolicy": "IfNotExists", "deletionPolicy": "None", "secretStoreRefs": [ref], "dataTo": [{"remoteKey": PREFIX("rule-store") + "rs-writer-db"}]}},
            {"kind": "ExternalSecret", "metadata": {"name": "datenbank-rollen-rule-store-migrator", "namespace": "zentrale", "annotations": hook_anns},
             "spec": {"secretStoreRef": ref, "target": copy.deepcopy(ephemeral_target), "data": [{"secretKey": "password", "remoteRef": {"key": PREFIX("rule-store") + "rule-store-migrator-db"}}]}},
            {"kind": "ExternalSecret", "metadata": {"name": "datenbank-rollen-rs-writer", "namespace": "zentrale", "annotations": hook_anns},
             "spec": {"secretStoreRef": ref, "target": copy.deepcopy(ephemeral_target), "data": [{"secretKey": "password", "remoteRef": {"key": PREFIX("rule-store") + "rs-writer-db"}}]}},
        ]
        self.assertEqual(ac.render_findings(e_rs, spec_rs, rs_docs, HOST_TF), [])

        # rule-store must NEVER read RDS master or core/*.
        rs_master = copy.deepcopy(rs_docs) + [
            {"kind": "ExternalSecret", "metadata": {"name": "bad-rds-master", "namespace": "rule-store", "annotations": hook_anns},
             "spec": {"secretStoreRef": ref, "target": copy.deepcopy(ephemeral_target), "data": [{"secretKey": "password", "remoteRef": {"key": MASTER}}]}},
        ]
        self.assertTrue(ac.render_findings(e_rs, spec_rs, rs_master, HOST_TF), "rule-store read RDS master")
        # Without spec.core.ruleStore declared, zentrale may NOT read rule-store DB role passwords.
        spec_no_rs = copy.deepcopy(SPEC)
        spec_no_rs["core"] = {"kernelAudience": "nexus-kernel"}
        self.assertTrue(ac.render_findings(e_rs, spec_no_rs, rs_docs, HOST_TF), "zentrale read rule-store DB roles without spec.core.ruleStore")
        # Standing or retained hook ExternalSecret in zentrale fails.
        standing_rs = copy.deepcopy(rs_docs)
        standing_rs[-1]["metadata"].pop("annotations")
        self.assertTrue(ac.render_findings(e_rs, spec_rs, standing_rs, HOST_TF), "standing zentrale read rule-store DB role")
        retained_rs = copy.deepcopy(rs_docs)
        retained_rs[-1]["spec"]["target"]["deletionPolicy"] = "Retain"
        self.assertTrue(ac.render_findings(e_rs, spec_rs, retained_rs, HOST_TF), "retained zentrale hook read rule-store DB role")
        # zentrale may NEVER read rule-store seal keys.
        for bad_leaf in ("rule-store-seal-key", "rule-store-t6-seal-key", "other-secret"):
            other_rs = copy.deepcopy(rs_docs)
            other_rs[-1]["spec"]["data"][0]["remoteRef"]["key"] = PREFIX("rule-store") + bad_leaf
            self.assertTrue(ac.render_findings(e_rs, spec_rs, other_rs, HOST_TF), f"zentrale read rule-store/{bad_leaf}")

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
