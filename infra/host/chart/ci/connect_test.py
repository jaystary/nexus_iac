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
    def _assert_connect_host_render(self, docs, host, forwarded_host, ctrl_ns, secret_name, factory, inst_name, ca_domains, apps=False):
        idx = by_id(docs)
        gw = idx[("Gateway", "agentgateway-system", "entry")]
        listeners = {item["name"]: item for item in gw["spec"]["listeners"]}
        self.assertEqual(set(listeners), {"streams", "connect"} | ({"apps"} if apps else set()))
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
        # A browser that trusts entry-ca accepts it only under the entry domains, never for an IP address (issue #96).
        self.assertEqual(idx[("Certificate", "agentgateway-system", "entry-ca")]["spec"]["nameConstraints"], {
            "critical": True,
            "permitted": {"dnsDomains": ca_domains},
            "excluded": {"ipRanges": ["0.0.0.0/0", "::/0"]},
        })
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
        self.assertEqual(len(egress_4180), 2 if apps else 1)
        egress_4180 = [r for r in egress_4180 if "matchLabels" in r["to"][0]["namespaceSelector"]]  # apps-login's is by Stream label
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
                ca_domains=["streams.nordwind.internal"],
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
            ca_domains=["streams.suedwind.internal", "apps.suedwind.example"],
            apps=True,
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
        connect_client = extract_tf_block(tf, r'resource\s+"keycloak_openid_client"\s+"connect"\s*\{')
        self.assertIsNotNone(connect_client)
        self.assertRegex(connect_client, r'base_url\s*=\s*"\$\{local\.connect_origin\}/"')
        self.assertRegex(connect_client, r'valid_post_logout_redirect_uris\s*=\s*\["\$\{local\.connect_origin\}/"\]')
        # D-05: Back-Channel Logout settings driven by offline-tested ./clients module.
        self.assertRegex(connect_client, r'frontchannel_logout_enabled\s*=\s*module\.clients\.connect_frontchannel_logout_enabled')
        self.assertRegex(connect_client, r'backchannel_logout_url\s*=\s*module\.clients\.connect_backchannel_logout_url')
        self.assertRegex(connect_client, r'backchannel_logout_session_required\s*=\s*module\.clients\.connect_backchannel_logout_session_required')
        self.assertRegex(connect_client, r'backchannel_logout_revoke_offline_sessions\s*=\s*module\.clients\.connect_backchannel_logout_revoke_offline_sessions')

        # D-10: Optional kernel_forge_oidc RFC 7523 federated-jwt client (zero secrets in state, zero realm-management roles).
        forge_client = extract_tf_block(tf, r'resource\s+"keycloak_openid_client"\s+"kernel_forge_oidc"\s*\{')
        self.assertIsNotNone(forge_client)
        self.assertRegex(forge_client, r'client_authenticator_type\s*=\s*"federated-jwt"')
        self.assertRegex(forge_client, r'client_secret_wo\s*=')
        self.assertRegex(forge_client, r'full_scope_allowed\s*=\s*false')
        self.assertRegex(forge_client, r'service_accounts_enabled\s*=\s*true')
        self.assertRegex(forge_client, r'"jwt\.credential\.sub"\s*=\s*module\.clients\.forge_oidc_subject')
        self.assertNotIn("keycloak_openid_client_service_account_role\" \"kernel_forge_oidc\"", tf)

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
        self.assertIn('resource "keycloak_openid_client" "kernel_forge_oidc"', bleibt)
        self.assertIn('resource "keycloak_openid_client_scope" "kernel_forge_oidc"', bleibt)
        self.assertIn('resource "keycloak_openid_audience_protocol_mapper" "kernel_forge_oidc"', bleibt)
        self.assertIn('resource "keycloak_openid_client_default_scopes" "kernel_forge_oidc"', bleibt)
        self.assertIn('resource "keycloak_openid_client_optional_scopes" "kernel_forge_oidc"', bleibt)
        self.assertIn('resource "keycloak_group_admin_permissions" "stream_lead"', bleibt)
        self.assertIn('resource "keycloak_group_admin_permissions" "factory_view"', bleibt)
        self.assertIn('resource "keycloak_generic_role_mapper" "admin_api_lead"', bleibt)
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


def selects(selector, labels):
    """A Kubernetes label selector (matchLabels, matchExpressions In/NotIn/Exists/DoesNotExist) against labels."""
    ok = all(labels.get(k) == v for k, v in (selector.get("matchLabels") or {}).items())
    for e in selector.get("matchExpressions") or []:
        have = e["key"] in labels
        ok = ok and {"Exists": have, "DoesNotExist": not have, "In": have and labels.get(e["key"]) in e.get("values", []),
                     "NotIn": not have or labels.get(e["key"]) not in e.get("values", [])}[e["operator"]]
    return ok


def admitting_listeners(gateway, namespace, ns_labels, hostname):
    """Names of the listeners of gateway that admit an HTTPRoute for hostname from namespace (Gateway API allowedRoutes)."""
    out = []
    for listener in gateway["spec"]["listeners"]:
        allowed = listener.get("allowedRoutes") or {}
        kinds = allowed.get("kinds") or [{"group": "gateway.networking.k8s.io", "kind": "HTTPRoute"}]
        if {"group": "gateway.networking.k8s.io", "kind": "HTTPRoute"} not in kinds:
            continue
        ns = allowed.get("namespaces") or {"from": "Same"}
        if not {"All": True, "Same": namespace == gateway["metadata"]["namespace"],
                "Selector": ns["from"] == "Selector" and selects(ns.get("selector") or {}, ns_labels)}[ns["from"]]:
            continue
        want = listener.get("hostname")
        if want is None or want == hostname or (want.startswith("*.") and hostname.endswith(want[1:])):
            out.append(listener["name"])
    return out


class StreamApplicationsEntry(unittest.TestCase):
    """The entry side of the layer's applications in a Stream (layer SPEC.md 5.9, Issue #91)."""

    def _render(self, app_domain, without_connect=False):
        manifest = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))
        manifest["spec"]["eintritt"]["appDomain"] = app_domain
        if without_connect:
            manifest["spec"]["workspaces"].pop("connect")
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
            yaml.safe_dump(manifest, f)
            f.flush()
            return by_id(render_helm(f.name, HOST_VALUES))

    def test_without_app_domain_the_goldens_hold_nothing_of_it(self):
        # make pre-ci holds both goldens equal to a fresh render, so an installation without the input changes nothing.
        for golden in (STANDALONE_GOLDEN, CORE_GOLDEN):
            text = golden.read_text(encoding="utf-8")
            for absent in ("entry-apps-tls", "entry-apps-headers", "apps-login", "name: apps\n"):
                self.assertNotIn(absent, text, golden.name)

    def test_listener_certificate_headers_and_entry_egress(self):
        for without_connect in (False, True):
            with self.subTest(without_connect=without_connect):
                idx = self._render("apps.nordwind.example", without_connect)
                gw = idx[("Gateway", "agentgateway-system", "entry")]
                listeners = {item["name"]: item for item in gw["spec"]["listeners"]}
                self.assertEqual(set(listeners), {"streams", "apps"} | (set() if without_connect else {"connect"}))
                apps = listeners["apps"]
                self.assertEqual((apps["protocol"], apps["port"], apps["hostname"]), ("HTTPS", 443, "*.apps.nordwind.example"))
                self.assertEqual(apps["tls"], {"mode": "Terminate", "certificateRefs": [{"group": "", "kind": "Secret", "name": "entry-apps-tls"}]})
                cert = idx[("Certificate", "agentgateway-system", "entry-apps-tls")]
                self.assertEqual(cert["spec"]["dnsNames"], ["*.apps.nordwind.example"])
                self.assertEqual(cert["spec"]["issuerRef"], {"name": "entry-ca", "kind": "Issuer"})
                self.assertIn(("Issuer", "agentgateway-system", "entry-ca"), idx)
                self.assertEqual(idx[("Certificate", "agentgateway-system", "entry-ca")]["spec"]["nameConstraints"]["permitted"],
                                 {"dnsDomains": ["streams.nordwind.internal", "apps.nordwind.example"]})
                self.assertEqual(("Certificate", "agentgateway-system", "entry-connect-tls") in idx, not without_connect)

                pol = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-apps-headers")]
                self.assertEqual(pol["spec"]["targetRefs"], [{"group": "gateway.networking.k8s.io", "kind": "Gateway", "name": "entry", "sectionName": "apps"}])
                req = pol["spec"]["traffic"]["transformation"]["request"]
                self.assertEqual({i["name"]: i["value"] for i in req["set"]}, {
                    "x-forwarded-for": "string(source.address)", "x-forwarded-host": "request.host", "x-forwarded-proto": '"https"'})
                self.assertTrue({"forwarded", "x-forwarded-user", "x-forwarded-groups", "x-forwarded-email",
                                 "x-forwarded-preferred-username", "x-real-ip"} <= set(req["remove"]))

                np = idx[("NetworkPolicy", "agentgateway-system", "entry-proxy")]
                to_login = [r for r in np["spec"]["egress"] if {"protocol": "TCP", "port": 4180} in r.get("ports", [])
                            and "matchExpressions" in r["to"][0].get("namespaceSelector", {})]
                self.assertEqual(len(to_login), 1)
                self.assertEqual(to_login[0]["to"], [{
                    "namespaceSelector": {"matchExpressions": [{"key": "ws.nordwind.example.org/stream", "operator": "Exists"}]},
                    "podSelector": {"matchLabels": {"app.kubernetes.io/name": "apps-login"},
                                    "matchExpressions": [{"key": "vcluster.loft.sh/managed-by", "operator": "DoesNotExist"}]},
                }])

    def test_a_route_is_admitted_only_from_a_stream_namespace(self):
        gw = self._render("apps.nordwind.example")[("Gateway", "agentgateway-system", "entry")]
        host = "alpha.apps.nordwind.example"
        stream_ns = {"kubernetes.io/metadata.name": "stream-alpha", "ws.nordwind.example.org/stream": "alpha"}
        self.assertEqual(admitting_listeners(gw, "stream-alpha", stream_ns, host), ["apps"])
        for ns, labels in (("ws-ctrl", {"kubernetes.io/metadata.name": "ws-ctrl"}),
                           ("default", {"kubernetes.io/metadata.name": "default"}),
                           ("stream-fake", {"kubernetes.io/metadata.name": "stream-fake", "ws.nordwind.example.org/streams": "x"})):
            with self.subTest(namespace=ns):
                self.assertEqual(admitting_listeners(gw, ns, labels, host), [])
        # The connect page's route keeps its own listener and never reaches the applications' one.
        self.assertEqual(admitting_listeners(gw, "ws-ctrl", {"kubernetes.io/metadata.name": "ws-ctrl"},
                                             "connect.streams.nordwind.internal"), ["connect"])

    def test_installation_tf_passes_the_mirrored_login_proxy_also_without_connect(self):
        inst_tf = INSTALLATION_TF.read_text(encoding="utf-8")
        self.assertIn("local.connect_cfg != null || local.app_domain != null ? {", inst_tf)
        self.assertIn("app_domain         = try(local.spec.eintritt.appDomain, null)", inst_tf)


if __name__ == "__main__":
    unittest.main()
