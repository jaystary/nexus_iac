#!/usr/bin/env python3
"""Renders the chart infra/zentrale for every installation with a Zentrale input, with the values infra/zentrale/wurzel
passes (what the root reads back from AWS is invented here), and checks what issue A5 promises of the release.

    python3 infra/zentrale/render_test.py

Needs helm on PATH and PyYAML (make pre-ci puts the pinned ones there).
"""
import importlib.util
import json
import pathlib
import re
import subprocess
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
CHART = ROOT / "infra" / "zentrale"
HOST_GOLDEN = ROOT / "infra" / "host" / "chart" / "ci" / "nordwind-golden.yaml"


def _check():
    spec = importlib.util.spec_from_file_location("installationen_check", ROOT / "infra" / "installationen" / "check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def values(name):
    """The values of local.zentrale_values in wurzel/main.tf for the manifest and Zentrale input of the installation."""
    check = _check()
    spec = check.parse_yaml((ROOT / "infra" / "installationen" / f"{name}.yaml").read_text(encoding="utf-8"))["spec"]
    eingabe = check.parse_yaml((CHART / "eingabe" / f"{name}.yaml").read_text(encoding="utf-8"))
    registry = f"{spec['account']}.dkr.ecr.{spec['region']}.amazonaws.com/{spec.get('registry', {}).get('pfad', '')}".rstrip("/")
    out = {
        "phase": "applications",
        "registry": registry,
        "factory": spec["factory"],
        "identity": {"realm": spec["identity"]["realm"], "host": spec["eintritt"]["identityHost"]},
        "forgejoWebhookHosts": [f"workspace-controller.{spec['workspaces']['controller']['namespace']}.svc.cluster.local"],
        "controllerNamespace": spec["workspaces"]["controller"]["namespace"],
        "labelPrefix": spec["workspaces"]["labelPrefix"],
        "rotation": eingabe.get("rotation", 0),
        "deklaration": {
            "organisation": spec["git"]["declarationRepo"].split("/")[0],
            "url": f"https://forgejo.zentrale.svc.cluster.local:8444/{spec['git']['declarationRepo']}.git",
            "region": spec["region"],
            "secret": f"fabrik/{spec['factory']}/{name}/argocd/argocd-deklaration",
        },
        "datenbank": {
            "host": f"{name}-zentrale.abcdefghijkl.{spec['region']}.rds.amazonaws.com",
            "masterSecretARN": f"arn:aws:secretsmanager:{spec['region']}:{spec['account']}:secret:rds!db-abcdefab-abcd-4abc-8abc-abcdefabcdef-AbCdEf",
            "netzCIDR": spec["netz"]["cidr"],
            "caPEM": (ROOT / "infra" / "datenbank" / "rds-ca" / f"{spec['region']}-bundle.pem").read_text(encoding="utf-8"),
            "rollenSQL": (ROOT / "infra" / "datenbank" / "bootstrap.sql").read_text(encoding="utf-8"),
        },
    }
    if spec.get("grundlageVorForgejo"):
        out["grundlageNetz"] = True
        out["speicherklasse"] = {"kmsKeyId": f"arn:aws:kms:{spec['region']}:{spec['account']}:key/abcdefab-abcd-4abc-8abc-abcdefabcdef",
                                 "wegwerf": False, "installation": name}
    if spec.get("kosten"):
        out["kostenEnabled"] = True
    if eingabe.get("forgejoAdmin"):
        out["forgejoAdmin"] = {"enabled": True, "netzCIDR": spec["netz"]["cidr"]}
    return out


def render(name, **override):
    return render_values(dict(values(name), **override))


def render_values(v):
    with tempfile.TemporaryDirectory() as tmp:
        path = pathlib.Path(tmp) / "values.json"
        path.write_text(json.dumps(v), encoding="utf-8")
        done = subprocess.run(["helm", "template", "zentrale", str(CHART), "--namespace", "zentrale", "--values", str(path)],
                              capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise AssertionError(done.stderr)
    return [doc for doc in re.split(r"(?m)^---\s*$", done.stdout) if doc.strip()]


def kind_name(doc):
    kind = re.search(r"(?m)^kind: (\S+)", doc)
    name = re.search(r"(?m)^metadata:\n(?:  .*\n)*?  name: \"?([^\"\n]+)", doc)
    return (kind.group(1) if kind else "", name.group(1) if name else "")



def secret_writing_hooks(objs, namespace):
    """Hook Jobs whose ServiceAccount a Role or ClusterRole lets create, update or patch Secrets; namespace is the release's."""
    schreibende = {r["metadata"]["name"] for r in objs if r["kind"] in ("Role", "ClusterRole") and any(
        {"secrets", "*"} & set(x.get("resources") or []) and {"create", "update", "patch", "*"} & set(x.get("verbs") or [])
        for x in r.get("rules") or [])}
    konten = {(s.get("namespace") or b["metadata"].get("namespace") or namespace, s["name"]) for b in objs
              if b["kind"] in ("RoleBinding", "ClusterRoleBinding") and b["roleRef"]["name"] in schreibende
              for s in b.get("subjects") or [] if s["kind"] == "ServiceAccount"}
    return {j["metadata"]["name"] for j in objs if j["kind"] == "Job" and "helm.sh/hook" in (j["metadata"].get("annotations") or {})
            and (j["metadata"].get("namespace") or namespace, j["spec"]["template"]["spec"].get("serviceAccountName", "default")) in konten}

class Render(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.names = sorted(p.stem for p in (CHART / "eingabe").glob("*.yaml"))
        cls.docs = {name: render(name) for name in cls.names}

    def test_an_example_exists(self):
        self.assertTrue(self.names)

    def test_keycloak_runs_two_pods_in_one_cache_cluster(self):
        for name, docs in self.docs.items():
            keycloak = [d for d in docs if kind_name(d) == ("Deployment", "keycloak")]
            self.assertEqual(len(keycloak), 1, name)
            host = values(name)["identity"]["host"]
            self.assertRegex(keycloak[0], r"(?m)^  replicas: 2$")
            self.assertIn("{name: KC_CACHE, value: ispn}", keycloak[0])
            self.assertIn(f'{{name: KC_HOSTNAME, value: "https://{host}:8443"}}', keycloak[0])
            self.assertRegex(keycloak[0], r"(?m)^      automountServiceAccountToken: false$")
            self.assertRegex(keycloak[0], r"maxSurge: 0")

    def test_only_forgejo_admin_holds_a_service_account_token(self):
        # Every pod template says false, except forgejo-admin (a projected token; it writes its one Secret). A template without
        # the field mounts one by default and fails here. The Secrets themselves come from the host chart's generators.
        erlaubt = {("Job", "forgejo-admin")}
        for name, docs in self.docs.items():
            pods = [d for d in docs if kind_name(d)[0] in ("Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob", "Pod")]
            self.assertTrue(pods, name)
            tragen = [kind_name(d) for d in pods
                      if not re.search(r"(?m)^\s*automountServiceAccountToken: false$", d) or "serviceAccountToken:" in d]
            self.assertEqual(sorted(set(tragen) - erlaubt), [], name)

    def test_no_secret_value_is_rendered(self):
        # Issue #10: every Secret comes from External Secrets. No Secret with data or stringData in the release or in the host
        # chart's committed render, and no hook Job whose account may write a Secret, but forgejo-admin: only Forgejo mints
        # its token (docs/SPEC.md 6.8).
        host = [d for d in re.split(r"(?m)^---\s*$", HOST_GOLDEN.read_text(encoding="utf-8")) if d.strip()]
        for name, docs in dict(self.docs, host=host).items():
            objs = [o for o in (yaml.safe_load(d) for d in docs) if o]
            for o in objs:
                if o["kind"] == "Secret":
                    self.assertFalse(o.get("data") or o.get("stringData"), (name, o["metadata"]["name"]))
            hooks = secret_writing_hooks(objs, "argocd" if name == "host" else "zentrale")
            self.assertLessEqual(hooks, {"forgejo-admin"}, name)

    def test_a_planted_secret_writing_hook_is_found(self):
        # A wildcard resource and a binding without metadata.namespace (the form of keycloak.yaml) still count.
        role = {"kind": "Role", "metadata": {"name": "w"}, "rules": [{"resources": ["*"], "verbs": ["create"]}]}
        binding = {"kind": "RoleBinding", "metadata": {"name": "w"}, "roleRef": {"name": "w"}, "subjects": [{"kind": "ServiceAccount", "name": "h"}]}
        job = {"kind": "Job", "metadata": {"name": "j", "annotations": {"helm.sh/hook": "pre-upgrade"}},
               "spec": {"template": {"spec": {"serviceAccountName": "h"}}}}
        self.assertEqual(secret_writing_hooks([role, binding, job], "zentrale"), {"j"})

    def test_the_certificate_carries_the_service_name_and_a_distinct_identity_host(self):
        service = "keycloak.zentrale.svc.cluster.local"
        for name, docs in self.docs.items():
            tls = [d for d in docs if kind_name(d) == ("Certificate", "keycloak-tls")]
            self.assertEqual(len(tls), 1, name)
            self.assertEqual(tls[0].count(f"    - {service}\n"), 1, name)
            other = dict(values(name)["identity"], host="id.example.org")
            tls = [d for d in render(name, identity=other) if kind_name(d) == ("Certificate", "keycloak-tls")][0]
            self.assertIn(f"    - {service}\n", tls)
            self.assertIn("    - id.example.org\n", tls)

    def test_keycloak_admits_8443_only_from_its_users(self):
        for name, docs in self.docs.items():
            pol = [d for d in docs if kind_name(d) == ("NetworkPolicy", "zentrale-keycloak")]
            self.assertEqual(len(pol), 1, name)
            self.assertNotIn("namespaceSelector: {}", pol[0])
            self.assertIn(f'key: "{values(name)["labelPrefix"]}/stream", operator: Exists', pol[0])
            self.assertIn(f'kubernetes.io/metadata.name: "{values(name)["controllerNamespace"]}"', pol[0])
            # Without the foundation switch the policy stays: the cache ports and the 8443 rule hold in every installation.
            plain = {k: v for k, v in values(name).items() if k not in ("grundlageNetz", "speicherklasse")}
            docs2 = render_values(plain)
            self.assertEqual(len([d for d in docs2 if kind_name(d) == ("NetworkPolicy", "zentrale-keycloak")]), 1, name)
            # Standalone omits core-gateway and core peers; coreEnabled admits them cleanly.
            self.assertNotIn("core-gateway", pol[0])
            self.assertNotIn("nexus-kernel", pol[0])
            v_core = values(name)
            v_core["coreEnabled"] = True
            v_core["datenbank"] = dict(
                v_core["datenbank"],
                kernRollenSQL=(ROOT / "infra" / "datenbank" / "bootstrap-kern.sql").read_text(encoding="utf-8"),
                kernSecretPraefix=f"fabrik/{v_core['factory']}/{name}/core",
            )
            with_core = render_values(v_core)
            kc_core = [d for d in with_core if kind_name(d) == ("NetworkPolicy", "zentrale-keycloak")][0]
            fg_core = [d for d in with_core if kind_name(d) == ("NetworkPolicy", "zentrale-grundlage-forgejo")][0]
            self.assertIn("kubernetes.io/metadata.name: core-gateway", kc_core)
            self.assertIn("gateway.networking.k8s.io/gateway-name: model-gateway", kc_core)
            self.assertIn("app.kubernetes.io/name: nexus-kernel", kc_core)
            self.assertIn("app.kubernetes.io/name: nexus-kernel", fg_core)
            # Standalone omits agentgateway-system controller JWKS ingress; mcpEnabled admits it cleanly.
            self.assertNotIn("agentgateway-system", pol[0])
            with_mcp = render_values(dict(values(name), mcpEnabled=True))
            kc_mcp = [d for d in with_mcp if kind_name(d) == ("NetworkPolicy", "zentrale-keycloak")][0]
            self.assertIn("kubernetes.io/metadata.name: agentgateway-system", kc_mcp)
            self.assertIn("app.kubernetes.io/name: agentgateway", kc_mcp)
            # Standalone omits apps-login ingress; applicationsEnabled admits both applications and terminal-only Streams.
            self.assertNotIn("apps-login", pol[0])
            with_apps = render_values(dict(values(name), applicationsEnabled=True))
            kc_apps = [d for d in with_apps if kind_name(d) == ("NetworkPolicy", "zentrale-keycloak")][0]
            self.assertIn(f'"{values(name)["labelPrefix"]}/applications":"true"', kc_apps)
            self.assertIn(f'"{values(name)["labelPrefix"]}/terminal":"true"', kc_apps)

    def test_forgejo_admits_the_cost_publisher_only_with_spec_kosten(self):
        for name in self.docs:
            v = values(name)
            if not v.get("grundlageNetz"):
                continue
            def forgejo(vals):
                return [d for d in render_values(vals) if kind_name(d) == ("NetworkPolicy", "zentrale-grundlage-forgejo")][0]
            self.assertIn("app.kubernetes.io/name: kosten-publisher", forgejo({**v, "kostenEnabled": True}), name)
            self.assertIn("kubernetes.io/metadata.name: kosten}", forgejo({**v, "kostenEnabled": True}), name)
            self.assertNotIn("kosten-publisher", forgejo({k: x for k, x in v.items() if k != "kostenEnabled"}), name)
            self.assertIn("app.kubernetes.io/name: normen-api", forgejo({**v, "normenForgejoEnabled": True}), name)
            self.assertIn("kubernetes.io/metadata.name: rule-store}", forgejo({**v, "normenForgejoEnabled": True}), name)
            self.assertNotIn("normen-api", forgejo({k: x for k, x in v.items() if k != "normenForgejoEnabled"}), name)

    def test_core_enabled_bootstraps_kernel_roles_in_zentrale_hooks(self):
        kern_sql = (ROOT / "infra" / "datenbank" / "bootstrap-kern.sql").read_text(encoding="utf-8")
        for name, docs in self.docs.items():
            # Standalone renders zero kernel role ExternalSecrets or bootstrap-kern.sql.
            standalone_text = "\n---\n".join(docs)
            self.assertNotIn("datenbank-rollen-kern-owner", standalone_text, name)
            self.assertNotIn("datenbank-rollen-kern-node", standalone_text, name)
            self.assertNotIn("bootstrap-kern.sql", standalone_text, name)

            v_core = values(name)
            v_core["coreEnabled"] = True
            v_core["datenbank"] = dict(
                v_core["datenbank"],
                kernRollenSQL=kern_sql,
                kernSecretPraefix=f"fabrik/{v_core['factory']}/{name}/core",
            )
            with_core = render_values(v_core)
            for es_name, key_suffix in (
                ("datenbank-rollen-kern-owner", "kern-migration-db"),
                ("datenbank-rollen-kern-node", "kern-node-db"),
            ):
                es = [d for d in with_core if kind_name(d) == ("ExternalSecret", es_name)]
                self.assertEqual(len(es), 1, (name, es_name))
                self.assertIn("helm.sh/hook: pre-install,pre-upgrade", es[0])
                self.assertIn("hook-succeeded,hook-failed", es[0])
                self.assertIn("creationPolicy: Owner", es[0])
                self.assertIn(f"fabrik/{v_core['factory']}/{name}/core/{key_suffix}", es[0])
            jobs = [d for d in with_core if kind_name(d)[0] == "Job" and kind_name(d)[1].startswith("datenbank-rollen-")]
            self.assertEqual(len(jobs), 1, name)
            self.assertIn("bootstrap-kern.sql", jobs[0])
            self.assertIn("datenbank-rollen-kern-owner", jobs[0])
            self.assertIn("datenbank-rollen-kern-node", jobs[0])
            cms = [d for d in with_core if kind_name(d)[0] == "ConfigMap" and kind_name(d)[1] == kind_name(jobs[0])[1]]
            self.assertEqual(len(cms), 1, name)
            self.assertIn("bootstrap-kern.sql:", cms[0])

    def test_enterprise_db_enabled_bootstraps_four_roles_and_btree_gist_in_zentrale_hooks(self):
        kern_sql = (ROOT / "infra" / "datenbank" / "bootstrap-kern.sql").read_text(encoding="utf-8")
        ent_sql = (ROOT / "infra" / "datenbank" / "bootstrap-enterprise.sql").read_text(encoding="utf-8")
        for name, docs in self.docs.items():
            # Standalone renders zero enterprise DB role ExternalSecrets or bootstrap-enterprise.sql.
            standalone_text = "\n---\n".join(docs)
            for absent in (
                "datenbank-rollen-enterprise-owner",
                "datenbank-rollen-enterprise-api",
                "datenbank-rollen-catalog-writer",
                "bootstrap-enterprise.sql",
            ):
                self.assertNotIn(absent, standalone_text, name)

            v_ent = values(name)
            v_ent["coreEnabled"] = True
            v_ent["enterpriseDbEnabled"] = True
            v_ent["datenbank"] = dict(
                v_ent["datenbank"],
                kernRollenSQL=kern_sql,
                kernSecretPraefix=f"fabrik/{v_ent['factory']}/{name}/core",
                enterpriseRollenSQL=ent_sql,
                enterpriseSecretPraefix=f"fabrik/{v_ent['factory']}/{name}/adapter-enterprise-store",
            )
            with_ent = render_values(v_ent)
            for es_name, key_suffix in (
                ("datenbank-rollen-enterprise-owner", "enterprise-owner-db"),
                ("datenbank-rollen-enterprise-api", "enterprise-api-db"),
                ("datenbank-rollen-catalog-writer", "catalog-writer-db"),
            ):
                es = [d for d in with_ent if kind_name(d) == ("ExternalSecret", es_name)]
                self.assertEqual(len(es), 1, (name, es_name))
                self.assertIn("helm.sh/hook: pre-install,pre-upgrade", es[0])
                self.assertIn("hook-succeeded,hook-failed", es[0])
                self.assertIn("creationPolicy: Owner", es[0])
                self.assertIn("deletionPolicy: Delete", es[0])
                self.assertIn(f"fabrik/{v_ent['factory']}/{name}/adapter-enterprise-store/{key_suffix}", es[0])
            # outbox_worker and siegel_eigner are strictly NOLOGIN: zero ExternalSecret or password volume exists for them.
            rendered_ent = "\n---\n".join(with_ent)
            self.assertNotIn("datenbank-rollen-outbox-worker", rendered_ent, name)
            self.assertNotIn("datenbank-rollen-siegel-eigner", rendered_ent, name)
            jobs = [d for d in with_ent if kind_name(d)[0] == "Job" and kind_name(d)[1].startswith("datenbank-rollen-")]
            self.assertEqual(len(jobs), 1, name)
            self.assertIn("bootstrap-enterprise.sql", jobs[0])
            self.assertIn(":5432:enterprise:", jobs[0])
            self.assertIn("datenbank-rollen-enterprise-owner", jobs[0])
            self.assertIn("datenbank-rollen-enterprise-api", jobs[0])
            self.assertIn("datenbank-rollen-catalog-writer", jobs[0])
            cms = [d for d in with_ent if kind_name(d)[0] == "ConfigMap" and kind_name(d)[1] == kind_name(jobs[0])[1]]
            self.assertEqual(len(cms), 1, name)
            self.assertIn("bootstrap-enterprise.sql:", cms[0])
            self.assertIn("CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public;", cms[0])
            self.assertIn("outbox_worker", cms[0])

            # Negative: enterpriseDbEnabled without coreEnabled or with non-adapter prefix fails closed.
            bad_no_core = dict(v_ent, coreEnabled=False)
            with self.assertRaises(AssertionError):
                render_values(bad_no_core)
            bad_prefix = dict(v_ent, datenbank=dict(v_ent["datenbank"], enterpriseSecretPraefix=f"fabrik/{v_ent['factory']}/{name}/core"))
            with self.assertRaises(AssertionError):
                render_values(bad_prefix)

    def test_rule_store_db_enabled_bootstraps_15_logins_and_btree_gist_in_zentrale_hooks(self):
        kern_sql = (ROOT / "infra" / "datenbank" / "bootstrap-kern.sql").read_text(encoding="utf-8")
        rs_sql = (ROOT / "infra" / "datenbank" / "bootstrap-rule-store.sql").read_text(encoding="utf-8")
        rs_roles = (
            ("datenbank-rollen-rule-store-migrator", "rule-store-migrator-db"),
            ("datenbank-rollen-rule-store-auditor", "rule-store-auditor-db"),
            ("datenbank-rollen-rs-writer", "rs-writer-db"),
            ("datenbank-rollen-rs-reader", "rs-reader-db"),
            ("datenbank-rollen-rs-idp-sync", "rs-idp-sync-db"),
            ("datenbank-rollen-rs-declass", "rs-declass-db"),
            ("datenbank-rollen-t6-rs-writer", "t6-rs-writer-db"),
            ("datenbank-rollen-t6-rs-reader", "t6-rs-reader-db"),
            ("datenbank-rollen-t6-declass", "t6-declass-db"),
            ("datenbank-rollen-vertrag-writer", "vertrag-writer-db"),
            ("datenbank-rollen-vertrag-reader", "vertrag-reader-db"),
            ("datenbank-rollen-receipt-registrar", "receipt-registrar-db"),
            ("datenbank-rollen-cohort-publisher", "cohort-publisher-db"),
            ("datenbank-rollen-gate-batch-prover", "gate-batch-prover-db"),
            ("datenbank-rollen-audit-verifikator", "audit-verifikator-db"),
        )
        for name, docs in self.docs.items():
            standalone_text = "\n---\n".join(docs)
            self.assertNotIn("datenbank-rollen-rule-store-migrator", standalone_text, name)
            self.assertNotIn("bootstrap-rule-store.sql", standalone_text, name)

            v_rs = values(name)
            v_rs["coreEnabled"] = True
            v_rs["ruleStoreDbEnabled"] = True
            v_rs["datenbank"] = dict(
                v_rs["datenbank"],
                kernRollenSQL=kern_sql,
                kernSecretPraefix=f"fabrik/{v_rs['factory']}/{name}/core",
                ruleStoreRollenSQL=rs_sql,
                ruleStoreSecretPraefix=f"fabrik/{v_rs['factory']}/{name}/rule-store",
            )
            with_rs = render_values(v_rs)
            for es_name, key_suffix in rs_roles:
                es = [d for d in with_rs if kind_name(d) == ("ExternalSecret", es_name)]
                self.assertEqual(len(es), 1, (name, es_name))
                self.assertIn("helm.sh/hook: pre-install,pre-upgrade", es[0])
                self.assertIn("hook-succeeded,hook-failed", es[0])
                self.assertIn("creationPolicy: Owner", es[0])
                self.assertIn("deletionPolicy: Delete", es[0])
                self.assertIn(f"fabrik/{v_rs['factory']}/{name}/rule-store/{key_suffix}", es[0])
            # Managed NOLOGIN owner roles must NEVER have an ExternalSecret.
            rendered_all = "\n---\n".join(with_rs)
            for nologin_es in ("datenbank-rollen-rule-store-owner", "datenbank-rollen-siegel-rs-eigner", "datenbank-rollen-vertrag-owner"):
                self.assertNotIn(nologin_es, rendered_all, name)
            jobs = [d for d in with_rs if kind_name(d)[0] == "Job" and kind_name(d)[1].startswith("datenbank-rollen-")]
            self.assertEqual(len(jobs), 1, name)
            self.assertIn("bootstrap-rule-store.sql", jobs[0])
            self.assertIn(":5432:rule_store:", jobs[0])
            cms = [d for d in with_rs if kind_name(d)[0] == "ConfigMap" and kind_name(d)[1] == kind_name(jobs[0])[1]]
            self.assertEqual(len(cms), 1, name)
            self.assertIn("bootstrap-rule-store.sql:", cms[0])

            # Negative: ruleStoreDbEnabled without coreEnabled or with non-rule-store prefix fails closed.
            with self.assertRaises(AssertionError):
                render_values(dict(v_rs, coreEnabled=False))
            with self.assertRaises(AssertionError):
                render_values(dict(v_rs, datenbank=dict(v_rs["datenbank"], ruleStoreSecretPraefix=f"fabrik/{v_rs['factory']}/{name}/core")))

    def test_argo_cd_reads_the_declaration_repository_with_its_token(self):
        for name, docs in self.docs.items():
            es = [d for d in docs if kind_name(d) == ("ExternalSecret", "deklaration-repo")]
            self.assertEqual(len(es), 1, name)
            self.assertIn("argocd.argoproj.io/secret-type: repository", es[0])
            self.assertIn(f'url: "{values(name)["deklaration"]["url"]}"', es[0])
            forgejo = "\n".join(d for d in docs if kind_name(d) == ("ConfigMap", "forgejo-init") or "initialize.sh" in d)
            org = values(name)["deklaration"]["organisation"]
            self.assertIn(f"""--group-team-map '{{"/forgejo":{{"{org}":["deklaration"]}}}}'""", forgejo)

    def test_the_master_login_lives_only_in_hooks(self):
        for name, docs in self.docs.items():
            for d in docs:
                if kind_name(d)[1].startswith("datenbank-rollen"):
                    self.assertIn("helm.sh/hook: pre-install,pre-upgrade", d, kind_name(d))
            es = [d for d in docs if kind_name(d) == ("ExternalSecret", "datenbank-rollen-master")][0]
            self.assertIn("hook-succeeded,hook-failed", es)
            self.assertIn("creationPolicy: Owner", es)

    def test_a_throw_away_installation_lets_its_claim_and_volumes_go(self):
        for name, docs in self.docs.items():
            keep = [d for d in docs if kind_name(d) == ("PersistentVolumeClaim", "forgejo-data")][0]
            self.assertIn("helm.sh/resource-policy: keep", keep)
            v = values(name)
            over = {"wegwerf": True}
            if "speicherklasse" in v:
                over["speicherklasse"] = dict(v["speicherklasse"], wegwerf=True)
            gone = render(name, **over)
            self.assertNotIn("helm.sh/resource-policy: keep", [d for d in gone if kind_name(d) == ("PersistentVolumeClaim", "forgejo-data")][0])
            if "speicherklasse" in v:
                sc = [d for d in gone if kind_name(d)[0] == "StorageClass"]
                self.assertEqual(len(sc), 1, name)
                self.assertIn("reclaimPolicy: Delete", sc[0])
                self.assertIn("reclaimPolicy: Retain", [d for d in docs if kind_name(d)[0] == "StorageClass"][0])

    def test_only_identity_git_and_their_database_roles_are_rendered(self):
        # An allowlist: an object of the Factory model (its Management Plane, its workflow engine, a database operator's
        # Cluster) has none of these names, and the issue's grep over this directory stays empty.
        ours = re.compile(r"^(keycloak|forgejo|datenbank-rollen|deklaration|rds-ca|gp3|zentrale-(ca|selfsigned|keycloak|grundlage-[a-z]+))(-[0-9a-f]{12}|-tls|-realm|-login-theme|-config|-data|-db|-master|-admin|-admin-api|-repo)?$")
        for name, docs in self.docs.items():
            self.assertEqual([kind_name(d) for d in docs if not ours.match(kind_name(d)[1])], [], name)
            self.assertEqual([kind_name(d) for d in docs if kind_name(d)[0] in ("Cluster", "Database", "Pooler")], [], name)

    def test_images_come_from_the_registry_path(self):
        for name in self.names:
            registry = values(name)["registry"].split("/")[0] + "/nordwind"
            docs = render(name, registry=registry)
            images = re.findall(r"(?m)^\s*image: \"?([^\"\s]+)", "\n".join(docs))
            self.assertTrue(images, name)
            self.assertEqual([i for i in images if not i.startswith(f"{registry}/")], [], name)
            self.assertIn(f"{registry}/spiegel/quay.io/keycloak/keycloak:", "\n".join(images))

    def test_forgejo_admin_runs_the_forgejo_image_and_reaches_the_api_by_entity(self):
        for name, docs in self.docs.items():
            job = [d for d in docs if kind_name(d) == ("Job", "forgejo-admin")]
            self.assertEqual(len(job), 1, name)
            self.assertIn("/spiegel/codeberg.org/forgejo/forgejo:", job[0])
            api = [d for d in docs if kind_name(d) == ("CiliumNetworkPolicy", "forgejo-admin-api")]
            self.assertEqual(len(api), 1, name)
            self.assertIn("- kube-apiserver", api[0])
            self.assertNotIn("443", [d for d in docs if kind_name(d) == ("NetworkPolicy", "forgejo-admin")][0].replace("5432", ""))

    def test_database_is_the_rds_instance(self):
        for name, docs in self.docs.items():
            host = values(name)["datenbank"]["host"]
            text = "\n---\n".join(docs)
            self.assertIn(f"jdbc:postgresql://{host}:5432/keycloak?sslmode=verify-full", text)
            self.assertIn(f"HOST = {host}:5432", text)
            self.assertNotIn("postgres-rw", text)
            self.assertEqual(len([d for d in docs if kind_name(d)[0] == "Job" and kind_name(d)[1].startswith("datenbank-rollen-")]), 1)

    def test_forgejo_provides_writable_log_root_under_restricted_pod_security(self):
        def assert_log_root(docs, expect_admin, label):
            objs = [o for o in (yaml.safe_load(d) for d in docs) if o]
            cm = [o for o in objs if o["kind"] == "ConfigMap" and o["metadata"]["name"] == "forgejo-config"]
            self.assertEqual(len(cm), 1, label)
            app_ini = cm[0]["data"]["app.ini"]
            self.assertRegex(app_ini, r"(?m)^\[log\]\n(?:[^\[]*\n)*MODE = console\n")
            self.assertRegex(app_ini, r"(?m)^\[log\]\n(?:[^\[]*\n)*ROOT_PATH = /var/log/forgejo\n")

            workloads = [o for o in objs if (o["kind"], o["metadata"]["name"]) in {("Deployment", "forgejo"), ("Job", "forgejo-admin")}]
            expected_kinds = {("Deployment", "forgejo")} | ({("Job", "forgejo-admin")} if expect_admin else set())
            self.assertEqual({(w["kind"], w["metadata"]["name"]) for w in workloads}, expected_kinds, label)
            for wl in workloads:
                pod_spec = wl["spec"]["template"]["spec"]
                pod_sc = pod_spec.get("securityContext") or {}
                self.assertIs(pod_sc.get("runAsNonRoot"), True, (label, wl["metadata"]["name"]))
                self.assertEqual(pod_sc.get("fsGroup"), 1000, (label, wl["metadata"]["name"]))
                self.assertEqual((pod_sc.get("seccompProfile") or {}).get("type"), "RuntimeDefault", (label, wl["metadata"]["name"]))
                vols = {v["name"]: v for v in pod_spec.get("volumes") or []}
                self.assertIn("log", vols, (label, wl["metadata"]["name"]))
                self.assertIn("emptyDir", vols["log"], (label, wl["metadata"]["name"]))
                self.assertTrue(vols["log"]["emptyDir"].get("sizeLimit"), (label, wl["metadata"]["name"]))
                for container in (pod_spec.get("initContainers") or []) + (pod_spec.get("containers") or []):
                    sc = container.get("securityContext") or {}
                    self.assertIs(sc.get("allowPrivilegeEscalation"), False, (label, wl["metadata"]["name"], container["name"]))
                    self.assertEqual((sc.get("capabilities") or {}).get("drop"), ["ALL"], (label, wl["metadata"]["name"], container["name"]))
                    if wl["metadata"]["name"] == "forgejo-admin":
                        self.assertIs(sc.get("readOnlyRootFilesystem"), True, (label, wl["metadata"]["name"], container["name"]))
                    mounts = {m["name"]: m for m in container.get("volumeMounts") or []}
                    self.assertIn("log", mounts, (label, wl["metadata"]["name"], container["name"]))
                    self.assertEqual(mounts["log"]["mountPath"], "/var/log/forgejo")
                    self.assertFalse(mounts["log"]["mountPath"].startswith("/var/lib/gitea"))
                    self.assertFalse(mounts["log"].get("readOnly", False))

        for name, docs in self.docs.items():
            has_admin = bool(values(name).get("forgejoAdmin", {}).get("enabled"))
            assert_log_root(docs, has_admin, name)
            # Explicitly exercise both forgejoAdmin enabled and disabled renders.
            assert_log_root(render(name, forgejoAdmin={"enabled": False, "netzCIDR": ""}), False, f"{name}:no-admin")
            assert_log_root(render(name, forgejoAdmin={"enabled": True, "netzCIDR": "10.0.0.0/16"}), True, f"{name}:with-admin")

    def test_keycloak_realm_admits_controller_mappers_and_keeps_usernames_non_self_editable(self):
        # Least-privilege manage-clients on Keycloak 26.8.2 requires exact mapper-type allowlisting for
        # stream-<name>-{login,apps,kernel,mcp*} clients (including oidc-usermodel-property-mapper for
        # app-preferred-username), while edit_username_allowed stays false so users cannot self-edit display/Git identity.
        expected_mappers = (
            "oidc-audience-mapper,"
            "oidc-group-membership-mapper,"
            "oidc-hardcoded-claim-mapper,"
            "oidc-usermodel-client-role-mapper,"
            "oidc-usermodel-property-mapper"
        )
        keycloak_tf = (CHART / "keycloak" / "main.tf").read_text(encoding="utf-8")
        realm_block = re.search(r'(?s)resource\s+"keycloak_realm"\s+"realm"\s*\{.*?\n\}', keycloak_tf)
        self.assertIsNotNone(realm_block)
        body = realm_block.group(0)
        self.assertRegex(body, r"(?m)^\s*edit_username_allowed\s*=\s*false\s*$")
        attr = re.search(r'(?m)^\s*allowedProtocolMapperTypesForClientAdministrators\s*=\s*"([^"]+)"\s*$', body)
        self.assertIsNotNone(attr)
        self.assertEqual(attr.group(1), expected_mappers)
        # Neither attributes nor edit_username_allowed may be hidden behind ignore_changes, so drift is always repaired.
        ignore = re.search(r"(?s)\bignore_changes\s*=\s*\[([^\]]*)\]", body)
        self.assertIsNotNone(ignore)
        ignored = {item.strip() for item in ignore.group(1).split(",") if item.strip()}
        self.assertNotIn("attributes", ignored)
        self.assertNotIn("edit_username_allowed", ignored)

        for name, docs in self.docs.items():
            cm_docs = [yaml.safe_load(d) for d in docs if kind_name(d) == ("ConfigMap", "keycloak-realm")]
            self.assertEqual(len(cm_docs), 1, name)
            realm_json = json.loads(cm_docs[0]["data"]["realm.json"])
            self.assertFalse(realm_json.get("editUsernameAllowed", False), name)

    def test_forgejo_client_enables_backchannel_logout_attributes_and_guards_url(self):
        # D-05 (Issue #188): realm.json always disables browser-dependent frontchannelLogout and enables Back-Channel
        # Logout session/offline revocation on client forgejo, while omitting backchannel.logout.url by default because
        # pinned Forgejo 15.0.11 exposes no native OIDC back-channel logout route. Opting in via
        # identity.forgejoBackchannelLogoutUrl locks strictly to the in-cluster Forgejo Service, adds
        # KC_TRUSTSTORE_PATHS=/var/run/tls/ca.crt, and opens Keycloak->Forgejo 8444 ingress.
        bcl_url = "https://forgejo.zentrale.svc.cluster.local:8444/user/oauth2/keycloak/backchannel-logout"
        for name, docs in self.docs.items():
            cm_doc = yaml.safe_load([d for d in docs if kind_name(d) == ("ConfigMap", "keycloak-realm")][0])
            realm_json = json.loads(cm_doc["data"]["realm.json"])
            forgejo_client = next(c for c in realm_json["clients"] if c["clientId"] == "forgejo")
            self.assertIs(forgejo_client.get("frontchannelLogout"), False, name)
            attrs = forgejo_client.get("attributes") or {}
            self.assertEqual(attrs.get("backchannel.logout.session.required"), "true", name)
            self.assertEqual(attrs.get("backchannel.logout.revoke.offline.tokens"), "true", name)
            self.assertNotIn("backchannel.logout.url", attrs, name)

            kc_dep = [d for d in docs if kind_name(d) == ("Deployment", "keycloak")][0]
            self.assertNotIn("KC_TRUSTSTORE_PATHS", kc_dep, name)
            fg_nps = [d for d in docs if kind_name(d) == ("NetworkPolicy", "zentrale-grundlage-forgejo")]
            if fg_nps:
                self.assertNotIn("app.kubernetes.io/name: keycloak", fg_nps[0], name)

            # Opt-in forgejoBackchannelLogoutUrl wires backchannel.logout.url, truststore CA, and Forgejo ingress.
            v_bcl = values(name)
            v_bcl["identity"] = dict(v_bcl["identity"], forgejoBackchannelLogoutUrl=bcl_url)
            bcl_docs = render_values(v_bcl)
            bcl_cm = yaml.safe_load([d for d in bcl_docs if kind_name(d) == ("ConfigMap", "keycloak-realm")][0])
            bcl_client = next(c for c in json.loads(bcl_cm["data"]["realm.json"])["clients"] if c["clientId"] == "forgejo")
            self.assertEqual(bcl_client["attributes"]["backchannel.logout.url"], bcl_url, name)
            self.assertEqual(bcl_client["attributes"]["backchannel.logout.session.required"], "true", name)
            self.assertEqual(bcl_client["attributes"]["backchannel.logout.revoke.offline.tokens"], "true", name)
            bcl_kc = [d for d in bcl_docs if kind_name(d) == ("Deployment", "keycloak")][0]
            self.assertIn("{name: KC_TRUSTSTORE_PATHS, value: /var/run/tls/ca.crt}", bcl_kc, name)
            bcl_fg_nps = [d for d in bcl_docs if kind_name(d) == ("NetworkPolicy", "zentrale-grundlage-forgejo")]
            if bcl_fg_nps:
                self.assertIn("app.kubernetes.io/name: keycloak", bcl_fg_nps[0], name)

            # Negative: external SSRF host, wrong port, path traversal, query, fragment, and plaintext http fail closed
            # under BOTH schema validation AND --skip-schema-validation across BOTH phase=applications and phase=database.
            for bad_url in (
                "https://evil.example.invalid/logout",
                "http://forgejo.zentrale.svc.cluster.local:8444/logout",
                "https://forgejo.zentrale.svc.cluster.local:8443/logout",
                "https://forgejo.zentrale.svc.cluster.local:8444/a/../b",
                "https://forgejo.zentrale.svc.cluster.local:8444/logout?x=1",
                "https://forgejo.zentrale.svc.cluster.local:8444/logout#frag",
                "https://forgejo.zentrale.svc.cluster.local:8444/",
            ):
                with self.subTest(name=name, bad_url=bad_url):
                    v_bad = values(name)
                    v_bad["identity"] = dict(v_bad["identity"], forgejoBackchannelLogoutUrl=bad_url)
                    with self.assertRaises(AssertionError):
                        render_values(v_bad)
                    for phase_val in ("applications", "database"):
                        v_phase = dict(v_bad, phase=phase_val, grundlageNetz=True)
                        with tempfile.TemporaryDirectory() as tmp:
                            p = pathlib.Path(tmp) / "values.json"
                            p.write_text(json.dumps(v_phase), encoding="utf-8")
                            proc = subprocess.run(
                                ["helm", "template", "zentrale", str(CHART), "--namespace", "zentrale",
                                 "--skip-schema-validation", "--values", str(p)],
                                capture_output=True, text=True, check=False,
                            )
                        self.assertNotEqual(proc.returncode, 0, (bad_url, phase_val))
                        self.assertIn("identity.forgejoBackchannelLogoutUrl", proc.stderr, (bad_url, phase_val))


if __name__ == "__main__":
    unittest.main()
