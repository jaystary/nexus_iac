#!/usr/bin/env python3
"""Offline contract tests for Edge Gateway TCB (direct immutable Werkbank static bundle + strict 3-route
/kernel-direct allowlist), internal model-gateway-internal N31 estimator route, and kosten-api circuit-breaker
SPIFFE allowlist (docs/SPEC.md 4.4, 6.11, 6.12; Issue #199).
"""

from __future__ import annotations

import copy
import json
import subprocess
import tempfile
import unittest

import yaml

from apps_login_contract_test import dead_hops, helm_template
from connect_test import (
    CORE_GOLDEN,
    HOST_CHART,
    HOST_VALUES,
    MANIFEST,
    ROOT,
    STANDALONE_GOLDEN,
    by_id,
    render_helm,
    tool_bin,
)
from mcp_entry_test import (
    ZENTRALE_CHART,
    ZENTRALE_VALUES,
    _assert_crd_cel_invariants,
    _deep_merge,
    _load_crd_schemas,
    _strip_crd_extensions,
)

CORE_VALUES = HOST_CHART / "ci/core-values.yaml"
VALID_DIGEST = "sha256:" + "a" * 64
OTHER_DIGEST = "sha256:" + "b" * 64
ZERO_DIGEST = "sha256:" + "0" * 64
VALID_BUNDLE_IMAGE = f"registry.example.invalid/werkbank-static@{VALID_DIGEST}"


def _render_core_overlay(overlay: dict, *, host_values_override: dict | None = None) -> list[dict]:
    manifest = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))
    core_vals = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))
    _deep_merge(manifest, core_vals)
    _deep_merge(manifest, overlay)
    hv = yaml.safe_load(HOST_VALUES.read_text(encoding="utf-8"))
    if host_values_override:
        _deep_merge(hv, host_values_override)
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as mf, \
            tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as hf:
        yaml.safe_dump(manifest, mf)
        yaml.safe_dump(hv, hf)
        mf.flush()
        hf.flush()
        return render_helm(mf.name, hf.name)


def _helm_fail_core(overlay: dict) -> subprocess.CompletedProcess[str]:
    manifest = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))
    core_vals = yaml.safe_load(CORE_VALUES.read_text(encoding="utf-8"))
    _deep_merge(manifest, core_vals)
    _deep_merge(manifest, overlay)
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as mf:
        yaml.safe_dump(manifest, mf)
        mf.flush()
        return subprocess.run(
            [
                tool_bin("helm"),
                "template",
                "host",
                "--namespace",
                "argocd",
                str(HOST_CHART),
                "-f",
                mf.name,
                "-f",
                str(HOST_VALUES),
            ],
            capture_output=True,
            text=True,
            check=False,
        )


def _sample_werkbank_overlay(*, kernel_direct: bool = True, entry_port: int = 8443, with_mcp: bool = False) -> dict:
    eintritt: dict = {
        "appDomain": "apps.nordwind.example",
        "werkbank": {
            "entryPort": entry_port,
            "streams": [
                {
                    "name": "alpha",
                    "bffStaticProxyRetired": True,
                    "staticBundle": {
                        "namespace": "werkbank-static",
                        "service": "werkbank-static",
                        "port": 8080,
                        "image": VALID_BUNDLE_IMAGE,
                        "digest": VALID_DIGEST,
                        "podSelector": {"app.kubernetes.io/name": "werkbank-static"},
                    },
                }
            ],
        },
    }
    if kernel_direct:
        eintritt["werkbank"]["kernelDirect"] = {
            "enabled": True,
            "tokenExchangeClientId": "werkbank-kernel-direct",
            "tokenExchangeSecretName": "entry-kernel-direct-oidc",
            "maxRequestBytes": 524288,
        }
    if with_mcp:
        eintritt["mcp"] = {
            "entryPort": entry_port,
            "jwksCacheDuration": "5m",
            "streams": [{"name": "alpha", "namespace": "mcp", "service": "app-mcp", "port": 8081}],
            "intakeBroker": {
                "namespace": "intake-broker",
                "service": "intake-broker",
                "port": 8082,
                "podSelector": {"app.kubernetes.io/name": "intake-broker"},
            },
        }
    return {
        "spec": {
            "eintritt": eintritt,
            "identity": {
                "realm": "nordwind",
                "groupClaim": "groups",
                "groupScheme": "flat",
                "controllerClientId": "workspace-controller",
                "streams": ["alpha"],
            },
        }
    }


def _sample_estimator_overlay() -> dict:
    return {
        "spec": {
            "core": {
                "models": {
                    "estimator": {
                        "host": "di-gateway.decision-intel.svc.cluster.local",
                        "port": 8443,
                        "path": "/v1/di/estimate",
                        "spiffePath": "ns/decision-intel/sa/gateway",
                        "dailyRequestLimit": 25000,
                        "maxRequestBytes": 131072,
                    }
                }
            }
        }
    }


def _validate_crds_with_jv(docs: list[dict]) -> None:
    schemas = _load_crd_schemas()
    jv = tool_bin("jv")
    with tempfile.TemporaryDirectory() as tmp:
        schema_files: dict[tuple[str, str], str] = {}
        for idx, doc in enumerate(docs):
            if not isinstance(doc, dict):
                continue
            _assert_crd_cel_invariants(doc)
            key = (doc.get("apiVersion", ""), doc.get("kind", ""))
            if key not in schemas:
                continue
            if key not in schema_files:
                sp = f"{tmp}/schema-{len(schema_files)}.json"
                with open(sp, "w", encoding="utf-8") as fh:
                    json.dump(_strip_crd_extensions(schemas[key]), fh)
                schema_files[key] = sp
            ip = f"{tmp}/doc-{idx}.json"
            with open(ip, "w", encoding="utf-8") as fh:
                json.dump(doc, fh)
            proc = subprocess.run([jv, schema_files[key], ip], capture_output=True, text=True, check=False)
            if proc.returncode != 0:
                meta = doc.get("metadata") or {}
                raise AssertionError(
                    f"CRD validation failed for {key[1]} {meta.get('namespace')}/{meta.get('name')}:\n{proc.stdout}{proc.stderr}"
                )


def _assert_unique_objects(docs: list[dict]) -> None:
    seen: set[tuple[str, str, str]] = set()
    for d in docs:
        if not isinstance(d, dict) or "kind" not in d:
            continue
        meta = d.get("metadata") or {}
        ident = (d["kind"], meta.get("namespace", ""), meta.get("name", ""))
        if ident in seen:
            raise AssertionError(f"Duplicate rendered Kubernetes object: {ident}")
        seen.add(ident)


class EdgeAndEstimatorContractTests(unittest.TestCase):
    def test_zero_drift_on_goldens_when_omitted(self) -> None:
        for golden in (STANDALONE_GOLDEN, CORE_GOLDEN):
            text = golden.read_text(encoding="utf-8")
            for marker in ("entry-apps-werkbank-static", "entry-apps-kernel-direct", "core-gateway-internal-estimator", "estimator-service"):
                self.assertNotIn(marker, text, f"unexpected opt-in object {marker} in {golden.name}")

    def test_edge_gateway_tcb_static_bundle_and_strict_3route_kernel_direct(self) -> None:
        docs = _render_core_overlay(_sample_werkbank_overlay(kernel_direct=True, entry_port=8443))
        _assert_unique_objects(docs)
        _validate_crds_with_jv(docs)
        idx = by_id(docs)

        # 1. Gateway/entry enables SPIRE CSI + ClusterSPIFFEID/entry-gateway + exact apps-alpha listener.
        params = idx[("AgentgatewayParameters", "agentgateway-system", "entry")]
        self.assertTrue(params["spec"]["spiffe"]["enabled"])
        self.assertIn(("ClusterSPIFFEID", None, "entry-gateway"), idx)
        gw = idx[("Gateway", "agentgateway-system", "entry")]
        listener_names = {l["name"] for l in gw["spec"]["listeners"]}
        self.assertIn("apps-alpha", listener_names)

        # 2. Direct immutable static Werkbank bundle route, split assets/html policies (CSP/HSTS/cache-control), and admission image pin.
        static_rt = idx[("HTTPRoute", "agentgateway-system", "entry-apps-werkbank-static-alpha")]
        self.assertEqual(static_rt["spec"]["hostnames"], ["alpha.apps.nordwind.example"])
        static_rules = {r["name"]: r for r in static_rt["spec"]["rules"]}
        self.assertEqual(set(static_rules), {"werkbank-static-assets", "werkbank-static-html"})
        self.assertEqual(static_rules["werkbank-static-assets"]["backendRefs"][0]["namespace"], "werkbank-static")
        self.assertEqual(static_rules["werkbank-static-html"]["backendRefs"][0]["name"], "werkbank-static")

        assets_pol = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-apps-werkbank-static-alpha-assets-policy")]
        html_pol = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-apps-werkbank-static-alpha-html-policy")]
        self.assertEqual(
            assets_pol["spec"]["traffic"]["headerModifiers"]["request"]["remove"],
            ["authorization", "proxy-authorization", "cookie", "x-auth-request-access-token"],
        )
        assets_hdrs = {h["name"]: h["value"] for h in assets_pol["spec"]["traffic"]["headerModifiers"]["response"]["set"]}
        html_hdrs = {h["name"]: h["value"] for h in html_pol["spec"]["traffic"]["headerModifiers"]["response"]["set"]}
        for hdrs in (assets_hdrs, html_hdrs):
            self.assertEqual(hdrs["x-nexus-werkbank-bundle-digest"], VALID_DIGEST)
            self.assertIn("default-src 'self'", hdrs["content-security-policy"])
            self.assertIn("frame-ancestors 'none'", hdrs["content-security-policy"])
            self.assertEqual(hdrs["strict-transport-security"], "max-age=63072000; includeSubDomains")
            self.assertEqual(hdrs["x-content-type-options"], "nosniff")
            self.assertEqual(hdrs["x-frame-options"], "DENY")
            self.assertEqual(hdrs["referrer-policy"], "no-referrer")
        self.assertEqual(assets_hdrs["cache-control"], "public, max-age=31536000, immutable")
        self.assertEqual(html_hdrs["cache-control"], "no-cache, no-store, must-revalidate")

        vap = idx[("ValidatingAdmissionPolicy", None, "werkbank-static-image-pin-1")]
        self.assertEqual(vap["spec"]["failurePolicy"], "Fail")
        self.assertEqual(vap["spec"]["matchConstraints"]["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"], "werkbank-static")
        self.assertIn(VALID_BUNDLE_IMAGE, vap["spec"]["validations"][0]["expression"])
        self.assertIn(("ValidatingAdmissionPolicyBinding", None, "werkbank-static-image-pin-1"), idx)

        # 3. Strict 3-route /kernel-direct allowlist + explicit 404 deny catch-all.
        kd_rt = idx[("HTTPRoute", "agentgateway-system", "entry-apps-kernel-direct-alpha")]
        rules = {r["name"]: r for r in kd_rt["spec"]["rules"]}
        self.assertEqual(set(rules), {"hold-v3-inspect", "hold-v3-challenge", "webauthn-list", "kernel-direct-deny"})
        for rname, expected_path, rewrite_path in (
            ("hold-v3-inspect", "/kernel-direct/v1/hold-v3-inspect", "/v1/hold-v3-inspect"),
            ("hold-v3-challenge", "/kernel-direct/v1/hold-v3-challenge", "/v1/hold-v3-challenge"),
            ("webauthn-list", "/kernel-direct/v1/webauthn-list", "/v1/webauthn-list"),
        ):
            r = rules[rname]
            self.assertEqual(r["matches"], [{"path": {"type": "Exact", "value": expected_path}, "method": "POST"}])
            self.assertEqual(r["filters"][0]["urlRewrite"]["path"]["replaceFullPath"], rewrite_path)
            self.assertEqual(r["backendRefs"][0]["namespace"], "core")
            self.assertEqual(r["backendRefs"][0]["name"], "nexus-kernel-node")
            self.assertEqual(r["backendRefs"][0]["port"], 8443)

        # Unallowlisted /kernel-direct/* (e.g. /v1/webauthn-revoke, /v1/hold-v3-open) has ZERO backendRefs and returns HTTP 404.
        deny_rule = rules["kernel-direct-deny"]
        self.assertNotIn("backendRefs", deny_rule)
        self.assertEqual(deny_rule["matches"], [{"path": {"type": "PathPrefix", "value": "/kernel-direct"}}])
        deny_pol = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-apps-kernel-direct-alpha-deny")]
        self.assertEqual(deny_pol["spec"]["traffic"]["directResponse"]["status"], 404)
        self.assertIn("kernel_direct_route_not_allowed", deny_pol["spec"]["traffic"]["directResponse"]["body"])

        # 4. H1: Listener Override policy authoritatively enforces CSRF & case-variant denial (route policy has NO shadowed authorization).
        listener_fc = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-fail-closed")]
        self.assertEqual(listener_fc["spec"]["strategy"]["inheritance"], "Override")
        expr = listener_fc["spec"]["traffic"]["authorization"]["policy"]["matchExpressions"][0]
        self.assertIn("request.method == 'POST'", expr)
        self.assertIn("application/json", expr)
        self.assertIn("request.headers['sec-fetch-site'] == 'same-origin'", expr)
        self.assertIn("request.headers['origin'] == 'https://alpha.apps.nordwind.example:8443'", expr)
        self.assertIn("(?i)^/kernel-direct(/|$)", expr)

        kd_pol = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-apps-kernel-direct-alpha-policy")]
        self.assertEqual(
            {ref["sectionName"] for ref in kd_pol["spec"]["targetRefs"]},
            {"hold-v3-inspect", "hold-v3-challenge", "webauthn-list"},
        )
        self.assertNotIn("authorization", kd_pol["spec"]["traffic"])

        # M-C: Route-level traffic.headerModifiers.request.remove MUST NOT strip x-auth-request-access-token
        # (PreRouting strips client-supplied copies; stripping at route level would wipe extAuth's token before token exchange!).
        kd_req_rm = kd_pol["spec"]["traffic"]["headerModifiers"]["request"]["remove"]
        self.assertNotIn("x-auth-request-access-token", kd_req_rm)
        self.assertIn("authorization", kd_req_rm)
        self.assertIn("proxy-authorization", kd_req_rm)
        hdr_pol = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-headers")]
        kd_pre_conds = [
            c for c in hdr_pol["spec"]["traffic"]["transformation"]["conditional"] if "/kernel-direct" in c.get("condition", "")
        ]
        self.assertEqual(len(kd_pre_conds), 1)
        self.assertIn("x-auth-request-access-token", kd_pre_conds[0]["policy"]["request"]["remove"])

        # M-B: Listener-level response sanitization AND route-level response modifiers strip all 5 X-Auth-Request-*
        # oauth2-proxy headers so --set-xauthrequest=true never leaks bearer tokens or user claims to same-origin JS.
        expected_resp_rm = {
            "x-auth-request-access-token",
            "x-auth-request-user",
            "x-auth-request-email",
            "x-auth-request-groups",
            "x-auth-request-preferred-username",
        }
        resp_san = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-response-sanitize")]
        self.assertEqual(
            resp_san["spec"]["targetRefs"],
            [{"group": "gateway.networking.k8s.io", "kind": "Gateway", "name": "entry", "sectionName": "apps-alpha"}],
        )
        self.assertTrue(expected_resp_rm.issubset(set(resp_san["spec"]["traffic"]["headerModifiers"]["response"]["remove"])))
        self.assertTrue(expected_resp_rm.issubset(set(kd_pol["spec"]["traffic"]["headerModifiers"]["response"]["remove"])))
        for pol_name in ("entry-apps-werkbank-static-alpha-assets-policy", "entry-apps-werkbank-static-alpha-html-policy"):
            p = idx[("AgentgatewayPolicy", "agentgateway-system", pol_name)]
            self.assertTrue(expected_resp_rm.issubset(set(p["spec"]["traffic"]["headerModifiers"]["response"]["remove"])))

        # M1: apps-login --set-xauthrequest=true -> x-auth-request-access-token + ESO ExternalSecret + RFC 8693 aud=kernel + SPIFFE h2.
        ext = kd_pol["spec"]["traffic"]["extAuth"]
        self.assertEqual(ext["failureMode"], "FailClosed")
        self.assertEqual(ext["backendRef"]["namespace"], "stream-alpha")
        self.assertEqual(ext["backendRef"]["name"], "apps-login")
        self.assertEqual(ext["backendRef"]["port"], 4180)
        self.assertEqual(ext["http"]["path"], "'/oauth2/auth'")
        self.assertEqual(ext["http"]["allowedResponseHeaders"], ["x-auth-request-access-token"])

        ote = kd_pol["spec"]["backend"]["auth"]["oauthTokenExchange"]
        self.assertEqual(ote["grantType"], "TokenExchange")
        self.assertEqual(ote["requestedTokenType"], "AccessToken")
        self.assertEqual(ote["audiences"], ["nexus-kernel"])
        self.assertEqual(ote["additionalParams"], {"nexus_channel": "'first-party'"})
        self.assertEqual(ote["subjectToken"]["source"]["header"]["name"], "x-auth-request-access-token")
        self.assertEqual(ote["location"]["header"], {"name": "authorization", "prefix": "Bearer "})

        es = idx[("ExternalSecret", "agentgateway-system", "entry-kernel-direct-oidc")]
        self.assertEqual(es["spec"]["target"]["name"], "entry-kernel-direct-oidc")
        self.assertEqual(es["spec"]["data"][0]["secretKey"], "clientSecret")
        self.assertIn(("SecretStore", "agentgateway-system", "secrets-manager"), idx)
        self.assertIn(("ServiceAccount", "agentgateway-system", "external-secrets"), idx)

        be_rm = kd_pol["spec"]["backend"]["transformation"]["request"]["remove"]
        self.assertIn("cookie", be_rm)
        self.assertIn("x-auth-request-access-token", be_rm)
        self.assertIn("x-forwarded-access-token", be_rm)
        self.assertEqual(kd_pol["spec"]["backend"]["tls"]["certificateSource"], "SPIFFE")
        self.assertEqual(kd_pol["spec"]["backend"]["tls"]["alpnProtocols"], ["h2"])
        self.assertEqual(
            kd_pol["spec"]["backend"]["tls"]["verifySubjectAltNames"],
            ["spiffe://nordwind.example.org/core/kernel"],
        )

        # Verify infra/zentrale/keycloak/main.tf provisions write-only secret, confidential client, all 4 kernel mappers,
        # and the reusable Keycloak V2 RFC 8693 subject-audience client scope for stream-*-apps tokens.
        kc_tf = (ROOT / "infra/zentrale/keycloak/main.tf").read_text(encoding="utf-8")
        self.assertIn('resource "aws_secretsmanager_secret" "werkbank_kernel_direct"', kc_tf)
        self.assertIn('resource "keycloak_openid_client" "werkbank_kernel_direct"', kc_tf)
        self.assertRegex(kc_tf, r"standard_token_exchange_enabled\s*=\s*true")
        self.assertIn('resource "keycloak_openid_audience_protocol_mapper" "werkbank_kernel_direct"', kc_tf)
        self.assertIn('resource "keycloak_openid_group_membership_protocol_mapper" "werkbank_kernel_direct_roles"', kc_tf)
        self.assertIn('resource "keycloak_openid_hardcoded_claim_protocol_mapper" "werkbank_kernel_direct_human"', kc_tf)
        self.assertIn('resource "keycloak_openid_hardcoded_claim_protocol_mapper" "werkbank_kernel_direct_channel"', kc_tf)
        self.assertIn('resource "keycloak_openid_client_scope" "werkbank_kernel_direct_subject"', kc_tf)
        self.assertIn('resource "keycloak_openid_audience_protocol_mapper" "werkbank_kernel_direct_subject"', kc_tf)
        self.assertRegex(kc_tf, r"included_client_audience\s*=\s*keycloak_openid_client\.werkbank_kernel_direct\[0\]\.client_id")

        # 5. ReferenceGrants and kernel caller ingress parity.
        self.assertIn(("ReferenceGrant", "core", "allow-entry-kernel-direct"), idx)
        self.assertIn(("ReferenceGrant", "stream-alpha", "allow-entry-extauth-apps-login"), idx)
        self.assertIn(("ReferenceGrant", "werkbank-static", "allow-entry-werkbank-static-1"), idx)
        core_app = idx[("Application", "argocd", "kernel")]
        core_vals = core_app["spec"]["sources"][1]["helm"]["valuesObject"]
        callers = core_vals["callers"]
        self.assertTrue(
            any(
                c["namespaceSelector"]["matchLabels"].get("kubernetes.io/metadata.name") == "agentgateway-system"
                and c["podSelector"]["matchLabels"].get("gateway.networking.k8s.io/gateway-name") == "entry"
                for c in callers
            )
        )

    def test_edge_gateway_coexistence_with_mcp_and_cross_namespace_dead_hops(self) -> None:
        host_docs = _render_core_overlay(_sample_werkbank_overlay(kernel_direct=True, entry_port=443, with_mcp=True))
        _assert_unique_objects(host_docs)
        _validate_crds_with_jv(host_docs)
        idx = by_id(host_docs)

        # H1 coexistence proof: mcp.yaml owns entry-apps-alpha-fail-closed Override AND includes /kernel-direct CSRF clause!
        mcp_fc = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-fail-closed")]
        self.assertEqual(mcp_fc["spec"]["strategy"]["inheritance"], "Override")
        mcp_expr = mcp_fc["spec"]["traffic"]["authorization"]["policy"]["matchExpressions"][0]
        self.assertIn("request.headers['sec-fetch-site'] == 'same-origin'", mcp_expr)
        self.assertIn("request.headers['origin'] == 'https://alpha.apps.nordwind.example'", mcp_expr)
        self.assertIn("(?i)^/kernel-direct(/|$)", mcp_expr)
        # PreRouting header sanitization on mcp.yaml also has dedicated /kernel-direct strip preserving cookie.
        mcp_hdr = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-headers")]
        kd_conds = [c for c in mcp_hdr["spec"]["traffic"]["transformation"]["conditional"] if "/kernel-direct" in c.get("condition", "")]
        self.assertEqual(len(kd_conds), 1)
        self.assertIn("x-auth-request-access-token", kd_conds[0]["policy"]["request"]["remove"])
        self.assertNotIn("cookie", kd_conds[0]["policy"]["request"]["remove"])

        # M-B: Wildcard apps + exact apps-<stream> listeners (incl. non-Werkbank MCP-only streams) strip all 5 X-Auth-Request-* headers.
        multi_ov = _sample_werkbank_overlay(kernel_direct=True, entry_port=443, with_mcp=True)
        multi_ov["spec"]["identity"]["streams"].append("beta")
        multi_ov["spec"]["eintritt"]["mcp"]["streams"].append(
            {"name": "beta", "namespace": "mcp", "service": "app-mcp", "port": 8081}
        )
        multi_docs = _render_core_overlay(multi_ov)
        _assert_unique_objects(multi_docs)
        _validate_crds_with_jv(multi_docs)
        multi_idx = by_id(multi_docs)
        expected_resp_rm = {
            "x-auth-request-access-token",
            "x-auth-request-user",
            "x-auth-request-email",
            "x-auth-request-groups",
            "x-auth-request-preferred-username",
        }
        wc_san = multi_idx[("AgentgatewayPolicy", "agentgateway-system", "entry-apps-wildcard-response-sanitize")]
        self.assertEqual(
            wc_san["spec"]["targetRefs"],
            [{"group": "gateway.networking.k8s.io", "kind": "Gateway", "name": "entry", "sectionName": "apps"}],
        )
        self.assertTrue(expected_resp_rm.issubset(set(wc_san["spec"]["traffic"]["headerModifiers"]["response"]["remove"])))
        for sname in ("alpha", "beta"):
            s_san = multi_idx[("AgentgatewayPolicy", "agentgateway-system", f"entry-apps-{sname}-response-sanitize")]
            self.assertEqual(
                s_san["spec"]["targetRefs"],
                [{"group": "gateway.networking.k8s.io", "kind": "Gateway", "name": "entry", "sectionName": f"apps-{sname}"}],
            )
            self.assertTrue(expected_resp_rm.issubset(set(s_san["spec"]["traffic"]["headerModifiers"]["response"]["remove"])))
            up_pol = multi_idx[("AgentgatewayPolicy", "agentgateway-system", f"entry-apps-uploads-{sname}-policy")]
            self.assertTrue(expected_resp_rm.issubset(set(up_pol["spec"]["traffic"]["headerModifiers"]["response"]["remove"])))

        # Render zentrale WITH werkbankKernelDirectEnabled=true and verify zero dead hops!
        z_vals_base = yaml.safe_load(ZENTRALE_VALUES.read_text(encoding="utf-8"))
        z_vals_ok = copy.deepcopy(z_vals_base)
        z_vals_ok.update({
            "grundlageNetz": True,
            "applicationsEnabled": True,
            "mcpEnabled": True,
            "werkbankKernelDirectEnabled": True,
        })
        z_vals_missing = copy.deepcopy(z_vals_ok)
        z_vals_missing["werkbankKernelDirectEnabled"] = False
        z_ok = helm_template(ZENTRALE_CHART, "zentrale", z_vals_ok)
        z_missing = helm_template(ZENTRALE_CHART, "zentrale", z_vals_missing)
        for d in z_ok + z_missing:
            d.setdefault("metadata", {}).setdefault("namespace", "zentrale")

        # Synthetic receiving-side policies mirroring core kernel & stream-alpha apps-login pods.
        core_kernel_netpol = {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": "nexus-kernel-ingress", "namespace": "core"},
            "spec": {
                "podSelector": {"matchLabels": {"app.kubernetes.io/name": "nexus-kernel", "app.kubernetes.io/component": "node"}},
                "policyTypes": ["Ingress"],
                "ingress": [
                    {
                        "from": [
                            {
                                "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "agentgateway-system"}},
                                "podSelector": {"matchLabels": {"gateway.networking.k8s.io/gateway-name": "entry"}},
                            }
                        ],
                        "ports": [{"protocol": "TCP", "port": 8443}],
                    }
                ],
            },
        }
        apps_login_netpol = {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": "apps-login-ingress", "namespace": "stream-alpha"},
            "spec": {
                "podSelector": {"matchLabels": {"app.kubernetes.io/name": "apps-login"}},
                "policyTypes": ["Ingress"],
                "ingress": [
                    {
                        "from": [
                            {
                                "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "agentgateway-system"}},
                                "podSelector": {"matchLabels": {"gateway.networking.k8s.io/gateway-name": "entry"}},
                            }
                        ],
                        "ports": [{"protocol": "TCP", "port": 4180}],
                    }
                ],
            },
        }
        stream_default_deny = {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": "default-deny", "namespace": "stream-alpha"},
            "spec": {"podSelector": {}, "policyTypes": ["Ingress"]},
        }
        namespaces = {
            "agentgateway-system": {"kubernetes.io/metadata.name": "agentgateway-system"},
            "zentrale": {"kubernetes.io/metadata.name": "zentrale"},
            "core": {"kubernetes.io/metadata.name": "core"},
            "werkbank-static": {"kubernetes.io/metadata.name": "werkbank-static"},
            "stream-alpha": {
                "kubernetes.io/metadata.name": "stream-alpha",
                "ws.nordwind.example.org/stream": "alpha",
                "ws.nordwind.example.org/applications": "true",
            },
        }
        pods = {
            ("agentgateway-system", "entry"): {"gateway.networking.k8s.io/gateway-name": "entry"},
            ("zentrale", "keycloak"): {"app.kubernetes.io/name": "keycloak"},
            ("core", "nexus-kernel"): {"app.kubernetes.io/name": "nexus-kernel", "app.kubernetes.io/component": "node"},
            ("werkbank-static", "werkbank-static"): {"app.kubernetes.io/name": "werkbank-static"},
            ("stream-alpha", "apps-login"): {"app.kubernetes.io/name": "apps-login"},
        }
        checked, dead = dead_hops(
            host_docs + z_ok + [core_kernel_netpol, apps_login_netpol, stream_default_deny],
            namespaces,
            pods,
            [("agentgateway-system", "entry")],
        )
        self.assertGreaterEqual(len(checked), 4)
        self.assertEqual(dead, [], f"unexpected dead hops with werkbankKernelDirectEnabled=true: {dead}")

        # Negative check: omitting werkbankKernelDirectEnabled in zentrale breaks entry -> keycloak:8443!
        _, dead_missing = dead_hops(
            host_docs + z_missing + [core_kernel_netpol, apps_login_netpol, stream_default_deny],
            namespaces,
            pods,
            [("agentgateway-system", "entry")],
        )
        self.assertTrue(
            any("zentrale/keycloak:8443" in msg for msg in dead_missing),
            f"expected dead hop to zentrale/keycloak:8443 without werkbankKernelDirectEnabled, got {dead_missing}",
        )

    def test_edge_gateway_fail_closed_validation(self) -> None:
        # 1. bffStaticProxyRetired=false rejected
        bad_bff = _sample_werkbank_overlay(kernel_direct=False)
        bad_bff["spec"]["eintritt"]["werkbank"]["streams"][0]["bffStaticProxyRetired"] = False
        self.assertNotEqual(_helm_fail_core(bad_bff).returncode, 0)

        # 2. Zero digest rejected
        bad_digest = _sample_werkbank_overlay(kernel_direct=False)
        bad_digest["spec"]["eintritt"]["werkbank"]["streams"][0]["staticBundle"]["digest"] = ZERO_DIGEST
        self.assertNotEqual(_helm_fail_core(bad_digest).returncode, 0)

        # 3. Stream namespace rejected for staticBundle
        bad_ns = _sample_werkbank_overlay(kernel_direct=False)
        bad_ns["spec"]["eintritt"]["werkbank"]["streams"][0]["staticBundle"]["namespace"] = "stream-alpha"
        self.assertNotEqual(_helm_fail_core(bad_ns).returncode, 0)

        # 4. M2: Missing or mismatched staticBundle.image digest rejected fail-closed!
        bad_img_missing = _sample_werkbank_overlay(kernel_direct=False)
        del bad_img_missing["spec"]["eintritt"]["werkbank"]["streams"][0]["staticBundle"]["image"]
        self.assertNotEqual(_helm_fail_core(bad_img_missing).returncode, 0)

        bad_img_mismatch = _sample_werkbank_overlay(kernel_direct=False)
        bad_img_mismatch["spec"]["eintritt"]["werkbank"]["streams"][0]["staticBundle"]["image"] = f"registry.example.invalid/werkbank-static@{OTHER_DIGEST}"
        self.assertNotEqual(_helm_fail_core(bad_img_mismatch).returncode, 0)

    def test_internal_gateway_n31_estimator_route_and_isolation(self) -> None:
        docs = _render_core_overlay(_sample_estimator_overlay())
        _assert_unique_objects(docs)
        _validate_crds_with_jv(docs)
        idx = by_id(docs)

        # 1. AgentgatewayBackend/estimator-service enforces SPIFFE h2 TLS.
        be = idx[("AgentgatewayBackend", "core-gateway", "estimator-service")]
        self.assertEqual(be["spec"]["static"], {"host": "di-gateway.decision-intel.svc.cluster.local", "port": 8443})
        self.assertEqual(be["spec"]["policies"]["tls"]["certificateSource"], "SPIFFE")
        self.assertEqual(be["spec"]["policies"]["tls"]["alpnProtocols"], ["h2"])
        self.assertEqual(
            be["spec"]["policies"]["tls"]["verifySubjectAltNames"],
            ["spiffe://nordwind.example.org/ns/decision-intel/sa/gateway"],
        )

        # 2. HTTPRoute attaches strictly to disjoint model-gateway-internal:kernel-mtls (never model-gateway).
        rt = idx[("HTTPRoute", "core-gateway", "core-gateway-internal-estimator")]
        self.assertEqual(
            rt["spec"]["parentRefs"],
            [{"group": "gateway.networking.k8s.io", "kind": "Gateway", "name": "model-gateway-internal", "sectionName": "kernel-mtls"}],
        )
        rule = rt["spec"]["rules"][0]
        self.assertEqual(rule["matches"], [{"path": {"type": "Exact", "value": "/v1/estimator/estimate"}, "method": "POST"}])
        self.assertEqual(rule["filters"][0]["urlRewrite"]["path"]["replaceFullPath"], "/v1/di/estimate")

        # 3. Policy enforces source.spiffeId == core.kernelSpiffeId, 24h RLS, and backend header sanitization.
        pol = idx[("AgentgatewayPolicy", "core-gateway", "core-gateway-internal-estimator")]
        expr = pol["spec"]["traffic"]["authorization"]["policy"]["matchExpressions"][0]
        self.assertIn("source.spiffeId == 'spiffe://nordwind.example.org/core/kernel'", expr)
        self.assertIn("request.method == 'POST'", expr)
        self.assertIn("request.path == '/v1/estimator/estimate'", expr)
        rl = pol["spec"]["traffic"]["rateLimit"]["global"]
        self.assertEqual(rl["domain"], "workspace-tokens")
        self.assertEqual(rl["failureMode"], "FailClosed")
        self.assertEqual(rl["backendRef"]["name"], "gateway-ratelimit")
        self.assertEqual(rl["backendRef"]["port"], 8081)
        # M3: limitOverride MUST be a bare CEL map expression, NEVER a quoted CEL string literal!
        self.assertEqual(rl["descriptors"][0]["limitOverride"], '{"unit":"day","requestsPerUnit":25000}')
        rm_hdrs = set(pol["spec"]["backend"]["transformation"]["request"]["remove"])
        for h in ("authorization", "x-nexus-stream", "x-nexus-epic", "x-nexus-task", "x-nexus-data-class",
                  "x-agw-verified-stream", "x-agw-verified-epic", "x-agw-verified-task", "x-agw-verified-data-class"):
            self.assertIn(h, rm_hdrs)

        # 4. NetworkPolicy isolation: model-gateway-internal reaches decision-intel:8443; Stream-facing model-gateway does NOT!
        np_int = idx[("NetworkPolicy", "core-gateway", "model-gateway-internal")]
        np_stream = idx[("NetworkPolicy", "core-gateway", "model-gateway")]
        int_ns_targets = [
            t["namespaceSelector"]["matchLabels"].get("kubernetes.io/metadata.name")
            for e in np_int["spec"]["egress"]
            for t in e.get("to", [])
            if "namespaceSelector" in t and "matchLabels" in t["namespaceSelector"]
        ]
        stream_ns_targets = [
            t["namespaceSelector"]["matchLabels"].get("kubernetes.io/metadata.name")
            for e in np_stream["spec"]["egress"]
            for t in e.get("to", [])
            if "namespaceSelector" in t and "matchLabels" in t["namespaceSelector"]
        ]
        self.assertIn("decision-intel", int_ns_targets)
        self.assertNotIn("decision-intel", stream_ns_targets)

        # 5. M4 fail-closed validation: missing spiffePath, reserved namespace, reserved spiffePath, and forbidden tls field.
        for bad_est in (
            {"host": "di.decision-intel.svc.cluster.local", "port": 8443},
            {"host": "di.stream-alpha.svc.cluster.local", "port": 8443, "spiffePath": "ns/di/sa/gw"},
            {"host": "di.core.svc.cluster.local", "port": 8443, "spiffePath": "ns/di/sa/gw"},
            {"host": "di.decision-intel.svc.cluster.local", "port": 8443, "spiffePath": "stream/alpha"},
            {"host": "di.decision-intel.svc.cluster.local", "port": 8443, "spiffePath": "core/kernel"},
            {"host": "di.decision-intel.svc.cluster.local", "port": 8443, "spiffePath": "ns/di/sa/gw", "tls": False},
            {"host": "di.decision-intel.svc.cluster.local", "port": 8443, "spiffePath": "ns/di/sa/gw", "tls": True},
        ):
            with self.subTest(bad_est=bad_est):
                proc = _helm_fail_core({"spec": {"core": {"models": {"estimator": bad_est}}}})
                self.assertNotEqual(proc.returncode, 0)

    def test_kosten_api_circuit_breaker_spiffe_allowlist_and_netpol_dead_hops(self) -> None:
        base_kosten = {
            "spec": {
                "identity": {
                    "realm": "nordwind",
                    "groupClaim": "groups",
                    "groupScheme": "flat",
                    "controllerClientId": "workspace-controller",
                    "streams": ["alpha"],
                },
                "kosten": {
                    "abbild": VALID_DIGEST,
                    "api": {
                        "enabled": True,
                        "stream": "alpha",
                        "replicas": 2,
                        "taskCircuitBreakers": [
                            {
                                "spiffeId": "spiffe://nordwind.example.org/core/workspace-controller",
                                "namespace": "workspace-controller",
                                "podSelector": {"app.kubernetes.io/name": "workspace-controller"},
                            }
                        ],
                    },
                },
            }
        }
        docs = _render_core_overlay(base_kosten)
        idx = by_id(docs)
        cm = idx[("ConfigMap", "kosten", "kosten-api-config")]
        cfg = json.loads(cm["data"]["api-config.json"])
        self.assertEqual(
            cfg["taskAllowedCallerSpiffeIds"],
            ["spiffe://nordwind.example.org/core/workspace-controller"],
        )

        # M5: NetworkPolicy/kosten/kosten-api-ingress admits workspace-controller -> kosten/kosten-api:8443 with zero dead hops!
        ws_ctrl_egress = {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": "workspace-controller-egress", "namespace": "workspace-controller"},
            "spec": {
                "podSelector": {"matchLabels": {"app.kubernetes.io/name": "workspace-controller"}},
                "policyTypes": ["Egress"],
                "egress": [
                    {
                        "to": [
                            {
                                "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kosten"}},
                                "podSelector": {"matchLabels": {"app.kubernetes.io/name": "kosten-api"}},
                            }
                        ],
                        "ports": [{"protocol": "TCP", "port": 8443}],
                    }
                ],
            },
        }
        namespaces = {
            "workspace-controller": {"kubernetes.io/metadata.name": "workspace-controller"},
            "kosten": {"kubernetes.io/metadata.name": "kosten"},
        }
        pods = {
            ("workspace-controller", "workspace-controller"): {"app.kubernetes.io/name": "workspace-controller"},
            ("kosten", "kosten-api"): {"app.kubernetes.io/name": "kosten-api"},
        }
        checked, dead = dead_hops(docs + [ws_ctrl_egress], namespaces, pods, [("workspace-controller", "workspace-controller")])
        self.assertGreaterEqual(len(checked), 1)
        self.assertEqual(dead, [], f"unexpected dead hops for circuit breaker -> kosten-api: {dead}")

        # Reject non-allowlisted SPIFFE IDs and stream namespaces fail-closed!
        for bad_cb in (
            {"spiffeId": "spiffe://nordwind.example.org/stream/alpha", "namespace": "workspace-controller", "podSelector": {"app": "x"}},
            {"spiffeId": "spiffe://nordwind.example.org/ns/stream-alpha/sa/bff", "namespace": "workspace-controller", "podSelector": {"app": "x"}},
            {"spiffeId": "spiffe://nordwind.example.org/ns/werkbank/sa/frontend", "namespace": "werkbank", "podSelector": {"app": "frontend"}},
            {"spiffeId": "spiffe://nordwind.example.org/core/workspace-controller", "namespace": "stream-alpha", "podSelector": {"app": "x"}},
        ):
            with self.subTest(bad_cb=bad_cb):
                bad_cfg = copy.deepcopy(base_kosten)
                bad_cfg["spec"]["kosten"]["api"]["taskCircuitBreakers"] = [bad_cb]
                self.assertNotEqual(_helm_fail_core(bad_cfg).returncode, 0)


if __name__ == "__main__":
    unittest.main()
