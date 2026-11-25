#!/usr/bin/env python3
"""Compact offline guards for the Stream connect page route, sidecar NetworkPolicy, ExternalSecret,
Keycloak realm clients (connect OIDC + W5 bearerOnly kernelAudience), FGAP v2 per-Stream lead-group
read-only boundary, and zero-secret-in-state hygiene (SPEC 4.4, 4.6, 4.7, 5, 6.8, Issue #59).
"""

import copy
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[3]
HOST_CHART = HERE.parent
MANIFEST = ROOT / "infra/installationen/nordwind.yaml"
HOST_VALUES = HERE / "nordwind-values.yaml"
SECOND_VALUES = HERE / "second-values.yaml"
STANDALONE_GOLDEN = HERE / "nordwind-golden.yaml"
CORE_GOLDEN = HERE / "core-golden.yaml"
KEYCLOAK_DIR = ROOT / "infra/zentrale/keycloak"
KEYCLOAK_TF = KEYCLOAK_DIR / "main.tf"
INSTALLATION_TF = ROOT / "infra/cell-addons/installation.tf"
IMAGES_TXT = ROOT / "infra/spiegel/images.txt"


def tool_bin(name):
    found = shutil.which(name)
    if found:
        return found
    tc = subprocess.check_output([sys.executable, str(ROOT / "tools/toolchain/fetch.py"), "--dir"], text=True).strip()
    return str(pathlib.Path(tc) / "bin" / name)


def by_id(docs):
    return {(d["kind"], d["metadata"].get("namespace"), d["metadata"]["name"]): d for d in docs}


def render_helm(*value_files):
    cmd = [tool_bin("helm"), "template", "host", "--namespace", "argocd", str(HOST_CHART)]
    for vf in value_files:
        cmd += ["-f", str(vf)]
    res = subprocess.run(cmd, check=True, capture_output=True, text=True)
    return [d for d in yaml.safe_load_all(res.stdout) if isinstance(d, dict) and d.get("kind")]


def extract_tf_block(text, header_re):
    m = re.search(header_re, text, re.M)
    if not m:
        return None
    depth, start = 0, m.end() - 1
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[m.start():i + 1]
    return None


class ConnectHostAndKeycloakGuards(unittest.TestCase):
    def _assert_connect_host_render(self, docs, host, forwarded_host, ctrl_ns, secret_name, factory, inst_name):
        idx = by_id(docs)
        gw = idx[("Gateway", "agentgateway-system", "entry")]
        listeners = {item["name"]: item for item in gw["spec"]["listeners"]}
        self.assertEqual(set(listeners), {"streams", "connect"})
        conn = listeners["connect"]
        self.assertEqual(conn["protocol"], "HTTPS")
        self.assertEqual(conn["port"], 443)
        self.assertEqual(conn["hostname"], host)
        self.assertEqual(conn["tls"], {
            "mode": "Terminate",
            "certificateRefs": [{"group": "", "kind": "Secret", "name": "entry-connect-tls"}],
        })
        self.assertEqual(conn["allowedRoutes"], {
            "kinds": [{"group": "gateway.networking.k8s.io", "kind": "HTTPRoute"}],
            "namespaces": {"from": "Selector", "selector": {"matchLabels": {"kubernetes.io/metadata.name": ctrl_ns}}},
        })

        self.assertIn(("Issuer", "agentgateway-system", "entry-selfsigned"), idx)
        self.assertIn(("Certificate", "agentgateway-system", "entry-ca"), idx)
        self.assertIn(("Issuer", "agentgateway-system", "entry-ca"), idx)
        leaf = idx[("Certificate", "agentgateway-system", "entry-connect-tls")]
        self.assertEqual(leaf["spec"]["dnsNames"], [host])
        self.assertEqual(leaf["spec"]["secretName"], "entry-connect-tls")

        pol = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-connect-headers")]
        self.assertEqual(pol["spec"]["targetRefs"], [{
            "group": "gateway.networking.k8s.io", "kind": "Gateway", "name": "entry", "sectionName": "connect",
        }])
        self.assertEqual(pol["spec"]["traffic"]["phase"], "PreRouting")
        req = pol["spec"]["traffic"]["transformation"]["request"]
        set_map = {item["name"]: item["value"] for item in req["set"]}
        self.assertEqual(set_map["x-forwarded-for"], "string(source.address)")
        self.assertEqual(set_map["x-forwarded-host"], f'"{forwarded_host}"')
        self.assertEqual(set_map["x-forwarded-proto"], '"https"')
        removed = set(req["remove"])
        self.assertTrue({
            "forwarded",
            "x-forwarded-uri",
            "x-forwarded-port",
            "x-real-ip",
            "x-forwarded-user",
            "x-forwarded-groups",
            "x-forwarded-email",
            "x-forwarded-preferred-username",
            "x-forwarded-client-cert",
        } <= removed)
        self.assertEqual(set(set_map) & removed, set(), "agentgateway runs set before remove; headers must be disjoint")

        # Sidecar form: entry-proxy reaches workspace-controller pod on TCP 4180 (never a separate proxy Deployment).
        np = idx[("NetworkPolicy", "agentgateway-system", "entry-proxy")]
        egress_4180 = [r for r in np["spec"]["egress"] if {"protocol": "TCP", "port": 4180} in r.get("ports", [])]
        self.assertEqual(len(egress_4180), 1)
        self.assertEqual(egress_4180[0]["to"], [{
            "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": ctrl_ns}},
            "podSelector": {"matchLabels": {"app.kubernetes.io/name": "workspace-controller"}},
        }])

        es = idx[("ExternalSecret", ctrl_ns, secret_name)]
        self.assertEqual(es["spec"]["target"]["name"], secret_name)
        self.assertEqual(es["spec"]["dataFrom"], [{"extract": {"key": f"fabrik/{factory}/{inst_name}/{ctrl_ns}/{secret_name}"}}])

    def test_goldens_and_second_example_render_connect_route_and_credentials_secret(self):
        for golden in (STANDALONE_GOLDEN, CORE_GOLDEN):
            docs = [d for d in yaml.safe_load_all(golden.read_text(encoding="utf-8")) if isinstance(d, dict) and d.get("kind")]
            self._assert_connect_host_render(
                docs,
                host="connect.streams.nordwind.internal",
                forwarded_host="connect.streams.nordwind.internal",
                ctrl_ns="ws-ctrl",
                secret_name="workspace-connect-oauth2",
                factory="werk",
                inst_name="nordwind",
            )

        second_docs = render_helm(MANIFEST, HOST_VALUES, SECOND_VALUES)
        self._assert_connect_host_render(
            second_docs,
            host="portal.streams.suedwind.internal",
            forwarded_host="portal.streams.suedwind.internal:8443",
            ctrl_ns="suedwind-controller",
            secret_name="suedwind-connect-oauth2",
            factory="halle",
            inst_name="suedwind",
        )

    def test_omitted_connect_renders_zero_connect_objects(self):
        manifest = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))
        manifest["spec"]["workspaces"].pop("connect", None)
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
            yaml.safe_dump(manifest, f)
            f.flush()
            docs = render_helm(f.name, HOST_VALUES)
        idx = by_id(docs)
        gw = idx[("Gateway", "agentgateway-system", "entry")]
        self.assertEqual([item["name"] for item in gw["spec"]["listeners"]], ["streams"])
        for absent in (
            ("Issuer", "agentgateway-system", "entry-selfsigned"),
            ("Certificate", "agentgateway-system", "entry-ca"),
            ("Issuer", "agentgateway-system", "entry-ca"),
            ("Certificate", "agentgateway-system", "entry-connect-tls"),
            ("AgentgatewayPolicy", "agentgateway-system", "entry-connect-headers"),
            ("ExternalSecret", "ws-ctrl", "workspace-connect-oauth2"),
        ):
            self.assertNotIn(absent, idx)
        np = idx[("NetworkPolicy", "agentgateway-system", "entry-proxy")]
        self.assertFalse(any({"protocol": "TCP", "port": 4180} in r.get("ports", []) for r in np["spec"]["egress"]))

    def test_keycloak_root_zero_secrets_in_state_and_fgap_v2_read_only_boundary(self):
        tf_raw = KEYCLOAK_TF.read_text(encoding="utf-8")
        tf = "\n".join(line for line in tf_raw.splitlines() if not line.lstrip().startswith("#"))
        # Zero secrets in OpenTofu state: never set plain client_secret/secret_string, never use openid_client data source for admin-permissions.
        self.assertIsNone(re.search(r"(?m)^\s*client_secret\s*=", tf))
        self.assertIsNone(re.search(r"(?m)^\s*secret_string\s*=", tf))
        self.assertNotIn('data "keycloak_openid_client" "admin_permissions"', tf)
        self.assertIn('data "keycloak_saml_client" "admin_permissions"', tf)

        # FGAP v2 per-Stream lead-group role: strictly read-only (never manage-* / view-users / query-users, and factory_view never grants view-members).
        for forbidden in ("view-users", "query-users", "manage-users", "view-realm", "manage-realm", "manage-members", "manage-membership", "impersonate-members"):
            self.assertNotIn(forbidden, tf)
        for perm_name, forbidden_scopes in (("stream_lead", ("manage",)), ("factory_view", ("manage", "view-members"))):
            block = extract_tf_block(tf, rf'resource\s+"keycloak_group_admin_permissions"\s+"{perm_name}"\s*\{{')
            self.assertIsNotNone(block)
            for scope in forbidden_scopes:
                self.assertNotIn(f'"{scope}"', block)

        # Permanent installations protect aws_secretsmanager_secret.connect and every Keycloak object while excluding
        # aws_secretsmanager_secret_version so secretVersion rotation (ForceNew in hashicorp/aws 6.69.1) works.
        env = os.environ.copy()
        env["INSTALLATION"] = "nordwind"
        env["KEYCLOAK_PROXY"] = "http://127.0.0.1:18443"
        env["TG_NO_COLOR"] = "true"
        rendered = json.loads(subprocess.check_output(
            [tool_bin("terragrunt"), "render", "--working-dir", str(KEYCLOAK_DIR), "--no-dependency-outputs", "--json"],
            env=env,
            text=True,
        ))
        bleibt = rendered["generate"]["keycloak_bleibt"]["contents"]
        self.assertIn('resource "aws_secretsmanager_secret" "connect"', bleibt)
        self.assertIn('resource "keycloak_openid_client" "connect"', bleibt)
        self.assertIn('resource "keycloak_openid_client" "kernel_audience"', bleibt)
        self.assertIn('resource "keycloak_group_admin_permissions" "stream_lead"', bleibt)
        self.assertIn('resource "keycloak_group_admin_permissions" "factory_view"', bleibt)
        self.assertNotIn('resource "aws_secretsmanager_secret_version"', bleibt)

    def test_installation_tf_wires_mirrored_oauth2_proxy_sidecar_pin(self):
        inst_tf = INSTALLATION_TF.read_text(encoding="utf-8")
        images = IMAGES_TXT.read_text(encoding="utf-8")
        pin_m = re.search(r"^quay\.io/oauth2-proxy/oauth2-proxy:(v[0-9.]+)@(sha256:[0-9a-f]{64})$", images, re.M)
        self.assertIsNotNone(pin_m, "oauth2-proxy pin missing from infra/spiegel/images.txt")
        self.assertIn('gatewaySectionName = "connect"', inst_tf)
        self.assertIn('${local.registry}/quay.io/oauth2-proxy/oauth2-proxy', inst_tf)
        self.assertIn(f'tag        = "{pin_m.group(1)}"', inst_tf)
        self.assertIn(f'digest     = "{pin_m.group(2)}"', inst_tf)
        self.assertIn('name = local.connect_secret', inst_tf)


if __name__ == "__main__":
    unittest.main()
