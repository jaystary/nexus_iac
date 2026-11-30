#!/usr/bin/env python3
"""Offline and live agentgateway v1.7.0 verification for MCP/CLI entry routing, single-owner RFC 9728 discovery,
JWKS private-CA trust/rotation, fail-closed policy attachment, selected-backend Bearer forwarding, and egress +
receiving-side ingress NetworkPolicy parity (SPEC 4.4, Issue #127).

Runs offline checks unconditionally under `make pre-ci`. When `MCP_ENTRY_LIVE_E2E=1` is set (such as in
`.github/workflows/pre-ci.yml` on the build server), additionally boots the pinned `cr.agentgateway.dev/agentgateway`
v1.7.0 image from `infra/spiegel/images.txt` against an ephemeral private-CA HTTPS JWKS server + mock `app-mcp` and
`intake-broker` backends to prove every live runtime invariant end-to-end.
"""

from __future__ import annotations

import base64
import copy
import http.client
import json
import os
import pathlib
import re
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

import yaml

from apps_login_contract_test import dead_hops, helm_template
from connect_test import (
    CORE_GOLDEN,
    HOST_CHART,
    HOST_VALUES,
    IMAGES_TXT,
    MANIFEST,
    ROOT,
    STANDALONE_GOLDEN,
    by_id,
    render_helm,
    tool_bin,
)

AGW_CRDS = HOST_CHART / "vorlagen/agentgateway/crds.yaml"
GW_CRDS = HOST_CHART / "vorlagen/gateway-api/crds.yaml"
ZENTRALE_CHART = ROOT / "infra/zentrale"
ZENTRALE_VALUES = ROOT / "infra/zentrale/ci/nordwind-values.yaml"
APP_DOMAIN = "apps.nordwind.example"


def _render_with_overlay(overlay: dict, host_values_override: dict | None = None) -> list[dict]:
    manifest = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))
    for k, v in overlay.items():
        if isinstance(v, dict) and isinstance(manifest.get(k), dict):
            _deep_merge(manifest[k], v)
        else:
            manifest[k] = v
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


_REMOVE = object()


def _deep_merge(dst: dict, src: dict) -> None:
    for k, v in src.items():
        if v is _REMOVE:
            dst.pop(k, None)
        elif isinstance(v, dict) and isinstance(dst.get(k), dict):
            _deep_merge(dst[k], v)
        else:
            dst[k] = v


def _helm_fail_check(overlay: dict) -> subprocess.CompletedProcess[str]:
    manifest = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))
    _deep_merge(manifest, overlay)
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as mf:
        yaml.safe_dump(manifest, mf)
        mf.flush()
        return subprocess.run(
            [tool_bin("helm"), "template", "host", "--namespace", "argocd", str(HOST_CHART), "-f", mf.name, "-f", str(HOST_VALUES)],
            capture_output=True,
            text=True,
            check=False,
        )


def _load_crd_schemas() -> dict[tuple[str, str], dict]:
    schemas: dict[tuple[str, str], dict] = {}
    for crd_file in (AGW_CRDS, GW_CRDS):
        for doc in yaml.safe_load_all(crd_file.read_text(encoding="utf-8")):
            if not isinstance(doc, dict) or doc.get("kind") != "CustomResourceDefinition":
                continue
            group = doc["spec"]["group"]
            kind = doc["spec"]["names"]["kind"]
            for ver in doc["spec"]["versions"]:
                if ver.get("served"):
                    schemas[(f"{group}/{ver['name']}", kind)] = ver["schema"]["openAPIV3Schema"]
    return schemas


def _strip_crd_extensions(node):
    """Strip Kubernetes OpenAPI vendor extensions so jv validates pure JSON Schema cleanly."""
    if isinstance(node, dict):
        out = {}
        for k, v in node.items():
            if k.startswith("x-kubernetes-"):
                continue
            if k == "format" and v in ("int32", "int64"):
                continue
            out[k] = _strip_crd_extensions(v)
        return out
    if isinstance(node, list):
        return [_strip_crd_extensions(x) for x in node]
    return node


def _pinned_agentgateway_image() -> str:
    text = IMAGES_TXT.read_text(encoding="utf-8")
    m = re.search(r"^(cr\.agentgateway\.dev/agentgateway:v[0-9.]+@sha256:[0-9a-f]{64})$", text, re.M)
    if not m:
        raise AssertionError("agentgateway image pin missing from infra/spiegel/images.txt")
    return m.group(1)


def _assert_crd_cel_invariants(doc: dict) -> None:
    """Explicitly checks AgentgatewayPolicy CRD x-kubernetes-validations CEL rules stripped for jv."""
    if doc.get("kind") != "AgentgatewayPolicy":
        return
    spec = doc.get("spec") or {}
    name = doc["metadata"]["name"]
    has_refs = bool(spec.get("targetRefs"))
    has_sels = bool(spec.get("targetSelectors"))
    if has_refs == has_sels:
        raise AssertionError(f"{name}: exactly one of targetRefs or targetSelectors must be set")
    has_fe = "frontend" in spec
    has_tr = "traffic" in spec
    has_be = "backend" in spec
    if not (has_fe or has_tr or has_be):
        raise AssertionError(f"{name}: at least one of frontend, traffic, or backend must be set")
    if (spec.get("strategy") or {}).get("inheritance") and not (has_tr and not has_fe and not has_be):
        raise AssertionError(f"{name}: strategy.inheritance may only be set on traffic-only policies")
    refs = spec.get("targetRefs") or []
    if has_fe:
        if not all(r.get("kind") == "Gateway" for r in refs):
            raise AssertionError(f"{name}: frontend may only target a Gateway")
        fe = spec["frontend"]
        non_listener_fe = {"tcp", "networkAuthorization", "tls", "http", "proxyProtocol", "connect"}
        if any(k in fe for k in non_listener_fe) and any("sectionName" in r for r in refs):
            raise AssertionError(f"{name}: non-accessLog frontend policy may not set sectionName")
        if "accessLog" in fe:
            attrs = fe["accessLog"].get("attributes")
            if attrs is not None and not (attrs.get("add") or attrs.get("remove")):
                raise AssertionError(f"{name}: frontend.accessLog.attributes requires add or remove")
    if has_tr:
        tr = spec["traffic"]
        if not all(r.get("kind") in {"Gateway", "HTTPRoute", "GRPCRoute", "ListenerSet", "InferencePool"} for r in refs):
            raise AssertionError(f"{name}: traffic targetRefs kind not allowed")
        if tr.get("phase") == "PreRouting" and not all(r.get("kind") in {"Gateway", "ListenerSet"} for r in refs):
            raise AssertionError(f"{name}: traffic.phase=PreRouting may only target Gateway or ListenerSet")
        if "transformation" in tr:
            xf = tr["transformation"]
            if "conditional" in xf:
                if "request" in xf or "response" in xf:
                    raise AssertionError(f"{name}: transformation.conditional cannot be combined with request/response")
                conds = xf["conditional"]
                uncond_indices = [i for i, e in enumerate(conds) if "condition" not in e]
                if len(uncond_indices) > 1 or (uncond_indices and uncond_indices[0] != len(conds) - 1):
                    raise AssertionError(f"{name}: conditional entry without condition must be unique and last")
                for e in conds:
                    rem = ((e.get("policy") or {}).get("request") or {}).get("remove") or []
                    if len(rem) > 16:
                        raise AssertionError(f"{name}: transformation.request.remove exceeds maxItems 16 ({len(rem)})")
        if "buffer" in tr:
            buf = tr["buffer"]
            if not (buf.get("request") or buf.get("response")):
                raise AssertionError(f"{name}: traffic.buffer requires request or response")
            req_mb = (buf.get("request") or {}).get("maxBytes")
            if isinstance(req_mb, int) and not (1 <= req_mb <= 4294967295):
                raise AssertionError(f"{name}: traffic.buffer.request.maxBytes out of uint32 range")
        if "jwtAuthentication" in tr:
            for p in tr["jwtAuthentication"].get("providers") or []:
                cd = ((p.get("jwks") or {}).get("remote") or {}).get("cacheDuration")
                if isinstance(cd, str):
                    m = re.fullmatch(r"(?:([1-9][0-9]{0,4})h)?(?:([1-9][0-9]{0,4})m)?(?:([1-9][0-9]{0,4})s)?", cd)
                    if not cd or not m:
                        raise AssertionError(f"{name}: invalid jwks cacheDuration {cd!r}")
                    secs = int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60 + int(m.group(3) or 0)
                    if secs < 300:
                        raise AssertionError(f"{name}: jwks cacheDuration {cd!r} < 5m CRD CEL minimum")
    if has_be:
        be = spec["backend"]
        if "tls" in be:
            tls = be["tls"]
            if tls.get("certificateSource") == "SPIFFE" and any(k in tls for k in ("mtlsCertificateRef", "caCertificateRefs", "insecureSkipVerify")):
                raise AssertionError(f"{name}: backend.tls.certificateSource=SPIFFE cannot be combined with mtlsCertificateRef/caCertificateRefs/insecureSkipVerify")
            if "insecureSkipVerify" in tls and "verifySubjectAltNames" in tls:
                raise AssertionError(f"{name}: backend.tls.insecureSkipVerify cannot be combined with verifySubjectAltNames")


def _sample_mcp_overlay(
    entry_port: int | None = 8443,
    include_broker: bool = True,
    streams: list[dict] | None = None,
    spiffe_path: str | None = None,
) -> dict:
    mcp: dict = {
        "jwksCacheDuration": "5m",
        "streams": streams if streams is not None else [{"name": "alpha", "namespace": "mcp", "service": "app-mcp", "port": 8081}],
    }
    if entry_port is not None:
        mcp["entryPort"] = entry_port
    if include_broker:
        broker: dict = {
            "namespace": "intake-broker",
            "service": "intake-broker",
            "port": 8082,
            "podSelector": {"app.kubernetes.io/name": "intake-broker"},
            "maxRequestBytes": 10485760,
        }
        if spiffe_path is not None:
            broker["spiffePath"] = spiffe_path
        mcp["intakeBroker"] = broker
    return {
        "spec": {
            "eintritt": {
                "appDomain": APP_DOMAIN,
                "mcp": mcp,
            }
        }
    }


def _stream_mcp_receiving_policy(stream: str = "alpha", app_ns: str = "mcp", port: int = 8081) -> dict:
    """Receiving-side NetworkPolicy rendered in stream-<name> by the workspace boundary chart (UX-1a contract)."""
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": "allow-app-mcp-ingress", "namespace": f"stream-{stream}"},
        "spec": {
            "podSelector": {
                "matchLabels": {
                    "vcluster.loft.sh/managed-by": f"vc-{stream}",
                    "vcluster.loft.sh/namespace": app_ns,
                }
            },
            "policyTypes": ["Ingress"],
            "ingress": [
                {
                    "from": [
                        {
                            "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "agentgateway-system"}},
                            "podSelector": {"matchLabels": {"gateway.networking.k8s.io/gateway-name": "entry"}},
                        }
                    ],
                    "ports": [{"protocol": "TCP", "port": port}],
                }
            ],
        },
    }


class McpEntryOfflineGuards(unittest.TestCase):
    def test_omitted_mcp_renders_zero_mcp_objects_and_zero_golden_drift(self):
        for golden in (STANDALONE_GOLDEN, CORE_GOLDEN):
            text = golden.read_text(encoding="utf-8")
            for absent in ("entry-identity-ca", "entry-identity-jwks", "entry-mcp-", "allow-entry-to-intake-broker", "allow-entry-mcp-uploads"):
                self.assertNotIn(absent, text, golden.name)
            docs = [d for d in yaml.safe_load_all(text) if isinstance(d, dict)]
            self.assertFalse(any(d.get("kind") == "ReferenceGrant" for d in docs), golden.name)
        plain_app = _render_with_overlay({"spec": {"eintritt": {"appDomain": APP_DOMAIN}}})
        plain_idx = by_id(plain_app)
        self.assertNotIn(("ConfigMap", "agentgateway-system", "entry-identity-ca"), plain_idx)
        self.assertNotIn(("AgentgatewayBackend", "agentgateway-system", "entry-identity-jwks"), plain_idx)
        self.assertFalse(any(k[2].startswith("entry-mcp-") for k in plain_idx))

    def test_rendered_mcp_objects_validate_against_pinned_crds_and_invariants(self):
        jv = tool_bin("jv")
        schemas = _load_crd_schemas()
        docs = _render_with_overlay(_sample_mcp_overlay(entry_port=8443, include_broker=True))
        idx = by_id(docs)

        # Every Gateway API and agentgateway CRD object validates cleanly against the pinned CRD OpenAPI schema.
        validated_kinds = set()
        with tempfile.TemporaryDirectory() as tmp:
            for i, d in enumerate(docs):
                key = (d["apiVersion"], d["kind"])
                if key not in schemas:
                    continue
                validated_kinds.add(d["kind"])
                schema_path = pathlib.Path(tmp) / f"schema-{i}.json"
                doc_path = pathlib.Path(tmp) / f"doc-{i}.json"
                schema_obj = _strip_crd_extensions(schemas[key])
                schema_path.write_text(json.dumps(schema_obj), encoding="utf-8")
                doc_path.write_text(json.dumps(d), encoding="utf-8")
                res = subprocess.run([jv, str(schema_path), str(doc_path)], capture_output=True, text=True, check=False)
                self.assertEqual(res.returncode, 0, f"{d['kind']}/{d['metadata']['name']} failed CRD schema: {res.stdout}{res.stderr}")
                _assert_crd_cel_invariants(d)
        self.assertTrue({"Gateway", "HTTPRoute", "ReferenceGrant", "AgentgatewayBackend", "AgentgatewayPolicy"} <= validated_kinds)

        # Prune=true on stateless MCP routing/policy/permission objects, Prune=false on stateful/namespace objects,
        # and every Prune=true resource carries `delete` in infra/cell-addons/rechte.json.
        rechte = json.loads((ROOT / "infra/cell-addons/rechte.json").read_text(encoding="utf-8"))
        deletable = {
            (g, r)
            for rule in rechte["clusterRules"]
            if "delete" in rule["verbs"]
            for g in rule["apiGroups"]
            for r in rule["resources"]
        }
        kind_to_gr = {
            "HTTPRoute": ("gateway.networking.k8s.io", "httproutes"),
            "ReferenceGrant": ("gateway.networking.k8s.io", "referencegrants"),
            "AgentgatewayPolicy": ("agentgateway.dev", "agentgatewaypolicies"),
            "NetworkPolicy": ("networking.k8s.io", "networkpolicies"),
            "ClusterSPIFFEID": ("spire.spiffe.io", "clusterspiffeids"),
        }
        pruned_keys = [
            ("HTTPRoute", "agentgateway-system", "entry-mcp-alpha"),
            ("HTTPRoute", "agentgateway-system", "entry-apps-uploads-alpha"),
            ("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-access-log"),
            ("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-alpha-headers"),
            ("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-alpha-fail-closed"),
            ("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-alpha-prm-root"),
            ("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-alpha-prm-mcp"),
            ("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-alpha-auth"),
            ("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-alpha-uploads-api"),
            ("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-alpha-uploads"),
            ("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-headers"),
            ("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-fail-closed"),
            ("AgentgatewayPolicy", "agentgateway-system", "entry-apps-uploads-alpha-policy"),
            ("NetworkPolicy", "intake-broker", "allow-entry-to-intake-broker"),
            ("ReferenceGrant", "intake-broker", "allow-entry-mcp-uploads"),
        ]
        for key in pruned_keys:
            obj = idx[key]
            opts = (obj.get("metadata", {}).get("annotations") or {}).get("argocd.argoproj.io/sync-options", "")
            self.assertIn("Prune=true", {o.strip() for o in opts.split(",")}, f"missing Prune=true on {key}")
            self.assertIn(kind_to_gr[key[0]], deletable, f"rechte.json missing delete for {key[0]}")
        for kept_key in (
            ("ConfigMap", "agentgateway-system", "entry-identity-ca"),
            ("AgentgatewayBackend", "agentgateway-system", "entry-identity-jwks"),
            ("Namespace", None, "intake-broker"),
            ("NetworkPolicy", "intake-broker", "intake-broker-default-deny"),
        ):
            opts = (idx[kept_key].get("metadata", {}).get("annotations") or {}).get("argocd.argoproj.io/sync-options", "")
            self.assertNotIn("Prune=true", {o.strip() for o in opts.split(",")}, f"unexpected Prune=true on {kept_key}")

        # HTTPRoute rules: Exact /mcp, Exact POST /v1/cli/risk1/beginnen, POST/GET /v1/uploads/, and POST /uploads/.
        hr = idx[("HTTPRoute", "agentgateway-system", "entry-mcp-alpha")]
        rules_by_name = {r["name"]: r for r in hr["spec"]["rules"]}
        self.assertEqual(rules_by_name["mcp"]["matches"], [{"path": {"type": "Exact", "value": "/mcp"}}])
        self.assertEqual(rules_by_name["cli-risk1"]["matches"], [{"path": {"type": "Exact", "value": "/v1/cli/risk1/beginnen"}, "method": "POST"}])
        self.assertEqual(rules_by_name["cli-risk1"]["backendRefs"], rules_by_name["mcp"]["backendRefs"])
        self.assertEqual(
            rules_by_name["uploads-api"]["matches"],
            [
                {"path": {"type": "PathPrefix", "value": "/v1/uploads/"}, "method": "POST"},
                {"path": {"type": "PathPrefix", "value": "/v1/uploads/"}, "method": "GET"},
            ],
        )
        self.assertEqual(rules_by_name["uploads-api"]["backendRefs"], rules_by_name["uploads"]["backendRefs"])

        # Same-origin First-Party Werkbank HTTPRoute routes ONLY POST /uploads/ (never /v1/uploads/, keeping apps-login intact).
        apps_hr = idx[("HTTPRoute", "agentgateway-system", "entry-apps-uploads-alpha")]
        self.assertEqual(apps_hr["spec"]["hostnames"], [f"alpha.{APP_DOMAIN}"])
        self.assertEqual(apps_hr["spec"]["parentRefs"], [{"group": "gateway.networking.k8s.io", "kind": "Gateway", "name": "entry", "sectionName": "apps-alpha"}])
        self.assertEqual(len(apps_hr["spec"]["rules"]), 1)
        self.assertEqual(apps_hr["spec"]["rules"][0]["name"], "uploads")
        self.assertEqual(apps_hr["spec"]["rules"][0]["matches"], [{"path": {"type": "PathPrefix", "value": "/uploads/"}, "method": "POST"}])

        # Private CA ConfigMap + AgentgatewayBackend in agentgateway-system.
        cm = idx[("ConfigMap", "agentgateway-system", "entry-identity-ca")]
        self.assertIn("-----BEGIN CERTIFICATE-----", cm["data"]["ca.crt"])
        be = idx[("AgentgatewayBackend", "agentgateway-system", "entry-identity-jwks")]
        self.assertEqual(be["spec"]["static"], {"host": "keycloak.zentrale.svc.cluster.local", "port": 8443})
        self.assertEqual(be["spec"]["policies"]["tls"]["sni"], "keycloak.zentrale.svc.cluster.local")
        self.assertEqual(be["spec"]["policies"]["tls"]["caCertificateRefs"], [{"kind": "ConfigMap", "name": "entry-identity-ca", "key": "ca.crt"}])

        # Exact-hostname listeners: mcp-alpha (Same only) and apps-alpha (agentgateway-system + stream-alpha only).
        gw = idx[("Gateway", "agentgateway-system", "entry")]
        listeners = {item["name"]: item for item in gw["spec"]["listeners"]}
        self.assertIn("mcp-alpha", listeners)
        mcp_l = listeners["mcp-alpha"]
        self.assertEqual((mcp_l["protocol"], mcp_l["port"], mcp_l["hostname"]), ("HTTPS", 443, f"alpha-mcp.{APP_DOMAIN}"))
        self.assertEqual(mcp_l["tls"], {"mode": "Terminate", "certificateRefs": [{"group": "", "kind": "Secret", "name": "entry-apps-tls"}]})
        self.assertEqual(mcp_l["allowedRoutes"], {
            "kinds": [{"group": "gateway.networking.k8s.io", "kind": "HTTPRoute"}],
            "namespaces": {"from": "Same"},
        })
        self.assertIn("apps-alpha", listeners)
        apps_l = listeners["apps-alpha"]
        self.assertEqual((apps_l["protocol"], apps_l["port"], apps_l["hostname"]), ("HTTPS", 443, f"alpha.{APP_DOMAIN}"))
        self.assertEqual(apps_l["allowedRoutes"], {
            "kinds": [{"group": "gateway.networking.k8s.io", "kind": "HTTPRoute"}],
            "namespaces": {
                "from": "Selector",
                "selector": {
                    "matchExpressions": [{
                        "key": "kubernetes.io/metadata.name",
                        "operator": "In",
                        "values": ["agentgateway-system", "stream-alpha"],
                    }]
                },
            },
        })

        # Auth policy: Strict single-provider JWT + remote JWKS backendRef + explicit backend.auth.passthrough (NO preserveToken),
        # targeting BOTH /mcp and CLI Risk-1 POST /v1/cli/risk1/beginnen on app-mcp; separate policy on uploads-api.
        auth = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-alpha-auth")]
        self.assertEqual(auth["spec"]["targetRefs"], [
            {"group": "gateway.networking.k8s.io", "kind": "HTTPRoute", "name": "entry-mcp-alpha", "sectionName": "mcp"},
            {"group": "gateway.networking.k8s.io", "kind": "HTTPRoute", "name": "entry-mcp-alpha", "sectionName": "cli-risk1"},
        ])
        jwt_cfg = auth["spec"]["traffic"]["jwtAuthentication"]
        self.assertEqual(jwt_cfg["mode"], "Strict")
        self.assertNotIn("preserveToken", jwt_cfg)
        self.assertEqual(len(jwt_cfg["providers"]), 1)
        prov = jwt_cfg["providers"][0]
        self.assertEqual(prov["issuer"], "https://keycloak.zentrale.svc.cluster.local:8443/realms/nordwind")
        self.assertEqual(prov["audiences"], [f"https://alpha-mcp.{APP_DOMAIN}:8443/mcp"])
        self.assertEqual(prov["validation"]["requiredClaims"], ["exp", "aud", "sub"])
        self.assertEqual(prov["jwks"]["remote"], {
            "backendRef": {"group": "agentgateway.dev", "kind": "AgentgatewayBackend", "name": "entry-identity-jwks"},
            "jwksPath": "/realms/nordwind/protocol/openid-connect/certs",
            "cacheDuration": "5m",
        })
        self.assertEqual(auth["spec"]["backend"], {"auth": {"passthrough": {}}})

        up_api = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-alpha-uploads-api")]
        self.assertEqual(up_api["spec"]["targetRefs"], [{
            "group": "gateway.networking.k8s.io", "kind": "HTTPRoute", "name": "entry-mcp-alpha", "sectionName": "uploads-api",
        }])
        self.assertEqual(up_api["spec"]["traffic"]["jwtAuthentication"], jwt_cfg)
        self.assertEqual(up_api["spec"]["backend"], {"auth": {"passthrough": {}}})

        upload_cond = "request.path.matches('(?i)(^/uploads/|//|(^|/)([.]|%2e){1,2}(/|$))')"
        # Verify the upload-prefix / non-canonical regex matches /uploads/, /UPLOADS/, //uploads/, /x/../uploads/
        # while NEVER false-matching nested app paths like /media/uploads/a.png or /v1/uploads/tickets.
        cond_re = re.compile(r"(?i)(^/uploads/|//|(^|/)([.]|%2e){1,2}(/|$))")
        for blocked_p in ("/uploads/t1", "/UPLOADS/t1", "//uploads/t1", "/x/../uploads/t1", "/v1/uploads/../uploads/t1", "/uploads/%2e%2e"):
            self.assertIsNotNone(cond_re.search(blocked_p), blocked_p)
        for allowed_p in ("/media/uploads/a.png", "/api/uploads/list", "/static/uploads/x.css", "/v1/uploads/tickets", "/.well-known/oauth-protected-resource"):
            self.assertIsNone(cond_re.search(allowed_p), allowed_p)
        # Same-origin Werkbank listener headers + exact fail-closed /uploads/ guard (Override on authz only) + default-inheritance
        # 10 MiB listener buffer + wildcard apps guard + route-level policy.
        apps_hdr = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-headers")]
        apps_conds = apps_hdr["spec"]["traffic"]["transformation"]["conditional"]
        self.assertEqual(len(apps_conds), 2)
        self.assertEqual(apps_conds[0]["condition"], upload_cond)
        self.assertTrue({"authorization", "proxy-authorization", "cookie", "upgrade", "x-forwarded-access-token"} <= set(apps_conds[0]["policy"]["request"]["remove"]))
        self.assertNotIn("cookie", set(apps_conds[1]["policy"]["request"]["remove"]))
        self.assertNotIn("upgrade", set(apps_conds[1]["policy"]["request"]["remove"]))
        self.assertIn("x-forwarded-access-token", set(apps_conds[1]["policy"]["request"]["remove"]))
        apps_fc = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-fail-closed")]
        self.assertEqual(apps_fc["spec"]["strategy"], {"inheritance": "Override"})
        self.assertNotIn("buffer", apps_fc["spec"]["traffic"])
        self.assertEqual(
            apps_fc["spec"]["traffic"]["authorization"]["policy"]["matchExpressions"],
            ["!request.path.matches('(?i)(//|(^|/)([.]|%2e){1,2}(/|$))') && (!request.path.matches('(?i)^/uploads/') || (request.method == 'POST' && !('upgrade' in request.headers) && request.path.matches('^/uploads/[A-Za-z0-9][A-Za-z0-9._~-]{0,127}$')))"],
        )
        apps_buf = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-buffer")]
        self.assertNotIn("strategy", apps_buf["spec"])
        self.assertEqual(apps_buf["spec"]["targetRefs"], [{
            "group": "gateway.networking.k8s.io", "kind": "Gateway", "name": "entry", "sectionName": "apps-alpha",
        }])
        self.assertEqual(apps_buf["spec"]["traffic"]["buffer"]["request"], {"maxBytes": 10485760, "failureMode": "FailClosed"})

        # Small maxRequestBytes (e.g. 4096) caps route-level POST /uploads/* only; both listener fallback buffers remain
        # default-inheritance (no Override) at 10 MiB so /mcp, /v1/cli/risk1/beginnen, /v1/uploads/*, and apps-login stay uncapped below 10 MiB.
        small_ov = _sample_mcp_overlay(entry_port=8443, include_broker=True)
        small_ov["spec"]["eintritt"]["mcp"]["intakeBroker"]["maxRequestBytes"] = 4096
        small_idx = by_id(_render_with_overlay(small_ov))
        for buf_name in ("entry-mcp-alpha-buffer", "entry-apps-alpha-buffer"):
            pol = small_idx[("AgentgatewayPolicy", "agentgateway-system", buf_name)]
            self.assertNotIn("strategy", pol["spec"])
            self.assertEqual(pol["spec"]["traffic"]["buffer"]["request"], {"maxBytes": 10485760, "failureMode": "FailClosed"})
        for fc_name in ("entry-mcp-alpha-fail-closed", "entry-apps-alpha-fail-closed"):
            self.assertNotIn("buffer", small_idx[("AgentgatewayPolicy", "agentgateway-system", fc_name)]["spec"]["traffic"])
        for route_up in ("entry-mcp-alpha-uploads", "entry-apps-uploads-alpha-policy"):
            self.assertEqual(
                small_idx[("AgentgatewayPolicy", "agentgateway-system", route_up)]["spec"]["traffic"]["buffer"]["request"],
                {"maxBytes": 4096, "failureMode": "FailClosed"},
            )

        # Belt-and-suspenders wildcard apps listener guard: denies non-canonical //, dot segments, and /uploads/ prefix (case-insensitively).
        wild_fc = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-apps-wildcard-fail-closed")]
        self.assertEqual(wild_fc["spec"]["targetRefs"], [{
            "group": "gateway.networking.k8s.io", "kind": "Gateway", "name": "entry", "sectionName": "apps",
        }])
        self.assertEqual(wild_fc["spec"]["strategy"], {"inheritance": "Override"})
        self.assertEqual(
            wild_fc["spec"]["traffic"]["authorization"]["policy"]["matchExpressions"],
            ["!request.path.matches('(?i)(^/uploads/|//|(^|/)([.]|%2e){1,2}(/|$))')"],
        )
        wild_hdr = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-apps-headers")]
        wild_conds = wild_hdr["spec"]["traffic"]["transformation"]["conditional"]
        self.assertEqual(len(wild_conds), 2)
        self.assertEqual(wild_conds[0]["condition"], upload_cond)
        self.assertTrue({"authorization", "proxy-authorization", "cookie", "upgrade", "x-forwarded-access-token"} <= set(wild_conds[0]["policy"]["request"]["remove"]))
        self.assertNotIn("cookie", set(wild_conds[1]["policy"]["request"]["remove"]))
        self.assertIn("x-forwarded-access-token", set(wild_conds[1]["policy"]["request"]["remove"]))

        # Gateway API 64-listener limit: 30 streams with connect + intakeBroker renders 63 listeners and passes Gateway CRD validation;
        # 31 streams without connect renders 64 listeners and passes Gateway CRD validation.
        for stream_count, with_connect, want_listeners in ((30, True, 63), (31, False, 64)):
            with self.subTest(listener_budget_streams=stream_count, with_connect=with_connect):
                names = [f"s{i}" for i in range(stream_count)]
                ov_lim = _sample_mcp_overlay(
                    entry_port=8443,
                    include_broker=True,
                    streams=[{"name": nm, "namespace": "mcp"} for nm in names],
                )
                ov_lim["spec"]["identity"] = {"streams": names}
                if with_connect:
                    ov_lim["spec"]["workspaces"] = {"connect": {"clientId": "workspace-connect"}}
                else:
                    ov_lim["spec"]["workspaces"] = {"connect": _REMOVE}
                lim_docs = _render_with_overlay(ov_lim)
                lim_gw = by_id(lim_docs)[("Gateway", "agentgateway-system", "entry")]
                self.assertEqual(len(lim_gw["spec"]["listeners"]), want_listeners)
                with tempfile.TemporaryDirectory() as tmp:
                    sp = pathlib.Path(tmp) / "gw-schema.json"
                    dp = pathlib.Path(tmp) / "gw-doc.json"
                    sp.write_text(json.dumps(_strip_crd_extensions(schemas[("gateway.networking.k8s.io/v1", "Gateway")])), encoding="utf-8")
                    dp.write_text(json.dumps(lim_gw), encoding="utf-8")
                    res = subprocess.run([jv, str(sp), str(dp)], capture_output=True, text=True, check=False)
                    self.assertEqual(res.returncode, 0, f"Gateway with {want_listeners} listeners failed CRD: {res.stdout}{res.stderr}")

        # Optional SPIFFE TLS origination (intakeBroker.spiffePath): enables SPIRE CSI on entry, ClusterSPIFFEID/entry-gateway,
        # and backend.tls.certificateSource=SPIFFE + verifySubjectAltNames on all three intake-broker route policies, passing CRD + CEL.
        self.assertNotIn(("ClusterSPIFFEID", None, "entry-gateway"), idx)
        self.assertNotIn("spiffe", idx[("AgentgatewayParameters", "agentgateway-system", "entry")]["spec"])
        spiffe_docs = _render_with_overlay(_sample_mcp_overlay(entry_port=8443, include_broker=True, spiffe_path="ns/intake-broker/sa/intake-broker"))
        spiffe_idx = by_id(spiffe_docs)
        with tempfile.TemporaryDirectory() as tmp:
            for i, d in enumerate(spiffe_docs):
                key = (d["apiVersion"], d["kind"])
                if key not in schemas:
                    continue
                schema_path = pathlib.Path(tmp) / f"sp-schema-{i}.json"
                doc_path = pathlib.Path(tmp) / f"sp-doc-{i}.json"
                schema_path.write_text(json.dumps(_strip_crd_extensions(schemas[key])), encoding="utf-8")
                doc_path.write_text(json.dumps(d), encoding="utf-8")
                res = subprocess.run([jv, str(schema_path), str(doc_path)], capture_output=True, text=True, check=False)
                self.assertEqual(res.returncode, 0, f"spiffe {d['kind']}/{d['metadata']['name']} failed CRD schema: {res.stdout}{res.stderr}")
                _assert_crd_cel_invariants(d)
        self.assertTrue(spiffe_idx[("AgentgatewayParameters", "agentgateway-system", "entry")]["spec"]["spiffe"]["enabled"])
        csid = spiffe_idx[("ClusterSPIFFEID", None, "entry-gateway")]
        self.assertEqual(csid["spec"]["spiffeIDTemplate"], "spiffe://nordwind.example.org/entry/gateway")
        self.assertIn("Prune=true", (csid.get("metadata", {}).get("annotations") or {}).get("argocd.argoproj.io/sync-options", ""))
        self.assertIn(kind_to_gr["ClusterSPIFFEID"], deletable)
        want_tls = {"certificateSource": "SPIFFE", "verifySubjectAltNames": ["spiffe://nordwind.example.org/ns/intake-broker/sa/intake-broker"]}
        for pol_name in ("entry-mcp-alpha-uploads-api", "entry-mcp-alpha-uploads", "entry-apps-uploads-alpha-policy"):
            self.assertEqual(spiffe_idx[("AgentgatewayPolicy", "agentgateway-system", pol_name)]["spec"]["backend"]["tls"], want_tls)
        self.assertNotIn("tls", spiffe_idx[("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-alpha-auth")]["spec"]["backend"])

        # Fail-closed Gateway-level authorization guard (Override on authorization only) + default-inheritance 10 MiB listener buffer.
        fc = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-alpha-fail-closed")]
        self.assertEqual(fc["spec"]["strategy"], {"inheritance": "Override"})
        self.assertNotIn("buffer", fc["spec"]["traffic"])
        self.assertEqual(fc["spec"]["targetRefs"], [{
            "group": "gateway.networking.k8s.io", "kind": "Gateway", "name": "entry", "sectionName": "mcp-alpha",
        }])
        expr = fc["spec"]["traffic"]["authorization"]["policy"]["matchExpressions"][0]
        self.assertIn("has(jwt.sub) && has(jwt.iss)", expr)
        self.assertIn("!('upgrade' in request.headers)", expr)
        self.assertIn("^/uploads/[A-Za-z0-9][A-Za-z0-9._~-]{0,127}$", expr)
        self.assertIn("!request.path.matches('(?i)(//|(^|/)([.]|%2e){1,2}(/|$))')", expr)
        mcp_buf = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-alpha-buffer")]
        self.assertNotIn("strategy", mcp_buf["spec"])
        self.assertEqual(mcp_buf["spec"]["targetRefs"], [{
            "group": "gateway.networking.k8s.io", "kind": "Gateway", "name": "entry", "sectionName": "mcp-alpha",
        }])
        self.assertEqual(mcp_buf["spec"]["traffic"]["buffer"]["request"], {"maxBytes": 10485760, "failureMode": "FailClosed"})

        # Gateway-wide stdout access-log policy (no sectionName: covers apps + mcp-* even on HTTP/2 coalescing)
        # redacts raw /uploads/<ticket> (including non-canonical //, dot-traversal, and case variants) and query strings.
        self.assertNotIn(("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-alpha-access-log"), idx)
        alog = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-access-log")]
        self.assertEqual(alog["spec"]["targetRefs"], [{
            "group": "gateway.networking.k8s.io", "kind": "Gateway", "name": "entry",
        }])
        alog_attrs = alog["spec"]["frontend"]["accessLog"]["attributes"]
        self.assertTrue({"http.path", "url.path", "url.full"} <= set(alog_attrs["remove"]))
        self.assertEqual(alog_attrs["add"][0]["name"], "http.path_redacted")
        self.assertIn("/uploads/<redacted>", alog_attrs["add"][0]["expression"])
        self.assertIn("<noncanonical>", alog_attrs["add"][0]["expression"])

        # PreRouting headers (with broker): conditional strips credentials and raw Upgrade on /uploads/ at listener level;
        # set and remove remain strictly disjoint in both branches (<= 16 remove items per CRD).
        hdr = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-alpha-headers")]
        conds = hdr["spec"]["traffic"]["transformation"]["conditional"]
        self.assertEqual(len(conds), 2)
        self.assertEqual(conds[0]["condition"], upload_cond)
        self.assertNotIn("condition", conds[1])
        up_req = conds[0]["policy"]["request"]
        self.assertTrue({"authorization", "proxy-authorization", "cookie", "upgrade", "x-forwarded-access-token"} <= set(up_req["remove"]))
        self.assertLessEqual(len(up_req["remove"]), 16)
        self.assertEqual(set(item["name"] for item in up_req["set"]) & set(up_req["remove"]), set())
        def_req = conds[1]["policy"]["request"]
        set_map = {item["name"]: item["value"] for item in def_req["set"]}
        removed = set(def_req["remove"])
        self.assertEqual(set(set_map) & removed, set())
        self.assertIn("x-forwarded-access-token", removed)
        self.assertIn("cookie", removed)
        self.assertIn("upgrade", removed)
        self.assertNotIn("authorization", removed)
        self.assertEqual(set_map["x-forwarded-host"], f'"alpha-mcp.{APP_DOMAIN}:8443"')

        # Upload route policy strips credentials and caps request size <= 10 MiB FailClosed.
        up = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-alpha-uploads")]
        self.assertEqual(set(up["spec"]["traffic"]["headerModifiers"]["request"]["remove"]), {"authorization", "proxy-authorization", "cookie"})
        self.assertEqual(up["spec"]["traffic"]["buffer"]["request"], {"maxBytes": 10485760, "failureMode": "FailClosed"})

        # Intake broker receiving-side Namespace (PodSecurity restricted), default-deny, ingress NP, and ReferenceGrant.
        b_ns = idx[("Namespace", None, "intake-broker")]
        self.assertEqual(b_ns["metadata"]["labels"]["pod-security.kubernetes.io/enforce"], "restricted")
        self.assertIn(("NetworkPolicy", "intake-broker", "intake-broker-default-deny"), idx)
        rg = idx[("ReferenceGrant", "intake-broker", "allow-entry-mcp-uploads")]
        self.assertEqual(rg["spec"]["from"], [{"group": "gateway.networking.k8s.io", "kind": "HTTPRoute", "namespace": "agentgateway-system"}])
        self.assertEqual(rg["spec"]["to"], [{"group": "", "kind": "Service", "name": "intake-broker"}])

    def test_canonical_external_port_and_distinct_per_path_rfc9728_resource_uris(self):
        cases = (
            ("default_443", _sample_mcp_overlay(entry_port=None, include_broker=False), f"alpha-mcp.{APP_DOMAIN}"),
            ("explicit_8443", _sample_mcp_overlay(entry_port=8443, include_broker=False), f"alpha-mcp.{APP_DOMAIN}:8443"),
            (
                "connect_fallback_9443",
                {
                    "spec": {
                        "workspaces": {"connect": {"entryPort": 9443}},
                        "eintritt": {"appDomain": APP_DOMAIN, "mcp": {"streams": [{"name": "alpha", "namespace": "mcp"}]}},
                    }
                },
                f"alpha-mcp.{APP_DOMAIN}:9443",
            ),
        )
        for label, overlay, want_host_port in cases:
            with self.subTest(label=label):
                idx = by_id(_render_with_overlay(overlay))
                root_pol = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-alpha-prm-root")]
                mcp_pol = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-alpha-prm-mcp")]
                auth_pol = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-alpha-auth")]
                hdr_pol = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-alpha-headers")]

                root_doc = json.loads(root_pol["spec"]["traffic"]["directResponse"]["body"])
                mcp_doc = json.loads(mcp_pol["spec"]["traffic"]["directResponse"]["body"])
                self.assertEqual(root_doc["resource"], f"https://{want_host_port}")
                self.assertEqual(mcp_doc["resource"], f"https://{want_host_port}/mcp")
                self.assertNotEqual(root_doc["resource"], mcp_doc["resource"])
                self.assertEqual(root_doc["authorization_servers"], ["https://keycloak.zentrale.svc.cluster.local:8443/realms/nordwind"])
                self.assertEqual(mcp_doc["authorization_servers"], root_doc["authorization_servers"])
                self.assertEqual(root_doc["scopes_supported"], ["nexus:mcp:read", "nexus:mcp:draft", "nexus:upload"])
                self.assertEqual(mcp_doc["scopes_supported"], root_doc["scopes_supported"])
                self.assertEqual(auth_pol["spec"]["traffic"]["jwtAuthentication"]["providers"][0]["audiences"], [f"https://{want_host_port}/mcp"])
                self.assertEqual(auth_pol["spec"]["traffic"]["jwtAuthentication"]["mcp"]["resourceMetadata"]["resource"], f"https://{want_host_port}/mcp")
                set_map = {item["name"]: item["value"] for item in hdr_pol["spec"]["traffic"]["transformation"]["request"]["set"]}
                self.assertEqual(set_map["x-forwarded-host"], f'"{want_host_port}"')
                self.assertIn("cookie", set(hdr_pol["spec"]["traffic"]["transformation"]["request"]["remove"]))
                fc_no_broker = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-alpha-fail-closed")]
                self.assertIn("!request.path.matches('(?i)(//|(^|/)([.]|%2e){1,2}(/|$))')", fc_no_broker["spec"]["traffic"]["authorization"]["policy"]["matchExpressions"][0])
                self.assertNotIn(("AgentgatewayPolicy", "agentgateway-system", "entry-apps-wildcard-fail-closed"), idx)

    def test_egress_and_receiving_ingress_network_policy_parity(self):
        host_docs = _render_with_overlay(_sample_mcp_overlay(entry_port=8443, include_broker=True))
        z_vals = yaml.safe_load(ZENTRALE_VALUES.read_text(encoding="utf-8"))
        z_vals["applicationsEnabled"] = True
        z_vals["mcpEnabled"] = True
        zentrale_docs = helm_template(ZENTRALE_CHART, "zentrale", z_vals)
        for d in zentrale_docs:
            d["metadata"].setdefault("namespace", "zentrale")

        keycloak = [d for d in zentrale_docs if d["kind"] in ("Deployment", "StatefulSet")
                    and d["spec"]["template"]["metadata"]["labels"].get("app.kubernetes.io/name") == "keycloak"]
        self.assertEqual(len(keycloak), 1)

        namespaces = {
            "agentgateway-system": {"kubernetes.io/metadata.name": "agentgateway-system"},
            "zentrale": {"kubernetes.io/metadata.name": "zentrale"},
            "intake-broker": {"kubernetes.io/metadata.name": "intake-broker"},
            "stream-alpha": {"kubernetes.io/metadata.name": "stream-alpha", "ws.nordwind.example.org/stream": "alpha"},
            "kube-system": {"kubernetes.io/metadata.name": "kube-system"},
        }
        pods = {
            ("agentgateway-system", "agentgateway"): {"app.kubernetes.io/name": "agentgateway"},
            ("agentgateway-system", "entry"): {"gateway.networking.k8s.io/gateway-name": "entry"},
            ("zentrale", "keycloak"): keycloak[0]["spec"]["template"]["metadata"]["labels"],
            ("intake-broker", "intake-broker"): {"app.kubernetes.io/name": "intake-broker"},
            ("stream-alpha", "app-mcp"): {"vcluster.loft.sh/managed-by": "vc-alpha", "vcluster.loft.sh/namespace": "mcp"},
        }
        stream_default_deny = {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": "default-deny-all", "namespace": "stream-alpha"},
            "spec": {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]},
        }
        docs_ok = host_docs + zentrale_docs + [stream_default_deny, _stream_mcp_receiving_policy()]
        checked, dead = dead_hops(docs_ok, namespaces, pods, [
            ("agentgateway-system", "agentgateway"),
            ("agentgateway-system", "entry"),
        ])
        self.assertEqual(dead, [])
        self.assertIn((("agentgateway-system", "agentgateway"), ("zentrale", "keycloak"), 8443), checked)
        self.assertIn((("agentgateway-system", "entry"), ("stream-alpha", "app-mcp"), 8081), checked)
        self.assertIn((("agentgateway-system", "entry"), ("intake-broker", "intake-broker"), 8082), checked)

        # Negative 1: disabling mcpEnabled in zentrale turns controller -> Keycloak into a dead hop.
        z_no_mcp = helm_template(ZENTRALE_CHART, "zentrale", {**z_vals, "mcpEnabled": False})
        for d in z_no_mcp:
            d["metadata"].setdefault("namespace", "zentrale")
        _, dead_no_kc = dead_hops(host_docs + z_no_mcp + [stream_default_deny, _stream_mcp_receiving_policy()],
                                  namespaces, pods, [("agentgateway-system", "agentgateway")])
        self.assertEqual(len(dead_no_kc), 1, dead_no_kc)
        self.assertIn("zentrale/keycloak:8443", dead_no_kc[0])

        # Negative 2: omitting receiving-side allow-app-mcp-ingress turns entry -> app-mcp into a dead hop.
        _, dead_no_mcp_in = dead_hops(host_docs + zentrale_docs + [stream_default_deny],
                                      namespaces, pods, [("agentgateway-system", "entry")])
        self.assertEqual(len(dead_no_mcp_in), 1, dead_no_mcp_in)
        self.assertIn("stream-alpha/app-mcp:8081", dead_no_mcp_in[0])

        # Negative 3: a Stream pod attempting to reach intake-broker is NOT admitted by allow-entry-to-intake-broker.
        rogue_egress = {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": "rogue-egress", "namespace": "stream-alpha"},
            "spec": {
                "podSelector": {"matchLabels": {"vcluster.loft.sh/managed-by": "vc-alpha"}},
                "policyTypes": ["Egress"],
                "egress": [{
                    "to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "intake-broker"}}}],
                    "ports": [{"protocol": "TCP", "port": 8082}],
                }],
            },
        }
        _, dead_rogue = dead_hops(host_docs + [rogue_egress], namespaces, pods, [("stream-alpha", "app-mcp")])
        self.assertEqual(len(dead_rogue), 1, dead_rogue)
        self.assertIn("intake-broker/intake-broker:8082", dead_rogue[0])

    def test_missing_zentrale_ca_skips_mcp_file_cleanly(self):
        docs = _render_with_overlay(
            _sample_mcp_overlay(),
            host_values_override={"rueck": {"zentraleCa": "<<rueck:zentraleCa>>"}},
        )
        idx = by_id(docs)
        self.assertNotIn(("ConfigMap", "agentgateway-system", "entry-identity-ca"), idx)
        self.assertNotIn(("AgentgatewayBackend", "agentgateway-system", "entry-identity-jwks"), idx)
        self.assertFalse(any(k[2].startswith("entry-mcp-") for k in idx))
        self.assertFalse(any(k[2].startswith("entry-apps-uploads-") for k in idx))
        gw_listeners = {item["name"] for item in idx[("Gateway", "agentgateway-system", "entry")]["spec"]["listeners"]}
        self.assertNotIn("apps-alpha", gw_listeners)

    def test_template_guards_refuse_invalid_mcp_configurations(self):
        long_prefix = ".".join(["a" * 50, "b" * 50, "c" * 50, "d" * 50, "e" * 51])
        self.assertEqual(len(long_prefix), 255)
        bad_cases = (
            ("missing-app-domain", {"spec": {"eintritt": {"mcp": {"streams": [{"name": "alpha", "namespace": "mcp"}]}}}}, "appDomain"),
            ("missing-stream-namespace", {"spec": {"eintritt": {"appDomain": APP_DOMAIN, "mcp": {"streams": [{"name": "alpha"}]}}}}, "namespace"),
            ("kube-system-stream-namespace", {"spec": {"eintritt": {"appDomain": APP_DOMAIN, "mcp": {"streams": [{"name": "alpha", "namespace": "kube-system"}]}}}}, "namespace"),
            ("short-jwks-cache", {"spec": {"eintritt": {"appDomain": APP_DOMAIN, "mcp": {"jwksCacheDuration": "30s", "streams": [{"name": "alpha", "namespace": "mcp"}]}}}}, "at least 5m"),
            ("repeating-jwks-cache-4m1m", {"spec": {"eintritt": {"appDomain": APP_DOMAIN, "mcp": {"jwksCacheDuration": "4m1m", "streams": [{"name": "alpha", "namespace": "mcp"}]}}}}, "jwksCacheDuration"),
            ("repeating-jwks-cache-5m5m", {"spec": {"eintritt": {"appDomain": APP_DOMAIN, "mcp": {"jwksCacheDuration": "5m5m", "streams": [{"name": "alpha", "namespace": "mcp"}]}}}}, "jwksCacheDuration"),
            ("leading-zero-jwks-cache-08m", {"spec": {"eintritt": {"appDomain": APP_DOMAIN, "mcp": {"jwksCacheDuration": "08m", "streams": [{"name": "alpha", "namespace": "mcp"}]}}}}, "jwksCacheDuration"),
            ("leading-zero-jwks-cache-0300s", {"spec": {"eintritt": {"appDomain": APP_DOMAIN, "mcp": {"jwksCacheDuration": "0300s", "streams": [{"name": "alpha", "namespace": "mcp"}]}}}}, "jwksCacheDuration"),
            ("dup-stream", _sample_mcp_overlay(include_broker=False, streams=[{"name": "alpha", "namespace": "mcp"}, {"name": "alpha", "namespace": "mcp"}]), "duplicates stream"),
            ("undeclared-stream", _sample_mcp_overlay(include_broker=False, streams=[{"name": "unknown", "namespace": "mcp"}]), "not declared in spec.identity.streams"),
            (
                "mcp-suffix-collision",
                {
                    "spec": {
                        "identity": {"streams": ["alpha", "alpha-mcp"]},
                        "eintritt": {"appDomain": APP_DOMAIN, "mcp": {"streams": [{"name": "alpha", "namespace": "mcp"}]}},
                    }
                },
                "collides with Stream",
            ),
            (
                "mcp-suffix-collision-empty-identity-streams",
                {
                    "spec": {
                        "identity": {"streams": []},
                        "eintritt": {"appDomain": APP_DOMAIN, "mcp": {"streams": [{"name": "alpha", "namespace": "mcp"}, {"name": "alpha-mcp", "namespace": "mcp"}]}},
                    }
                },
                "collides with Stream",
            ),
            (
                "reserved-broker-ns",
                {
                    "spec": {
                        "eintritt": {
                            "appDomain": APP_DOMAIN,
                            "mcp": {
                                "streams": [{"name": "alpha", "namespace": "mcp"}],
                                "intakeBroker": {
                                    "namespace": "core",
                                    "service": "intake-broker",
                                    "port": 8082,
                                    "podSelector": {"app": "intake"},
                                },
                            },
                        }
                    }
                },
                "reserved host",
            ),
            (
                "stream-broker-ns",
                {
                    "spec": {
                        "eintritt": {
                            "appDomain": APP_DOMAIN,
                            "mcp": {
                                "streams": [{"name": "alpha", "namespace": "mcp"}],
                                "intakeBroker": {
                                    "namespace": "stream-intake",
                                    "service": "intake-broker",
                                    "port": 8082,
                                    "podSelector": {"app": "intake"},
                                },
                            },
                        }
                    }
                },
                "/spec/eintritt/mcp/intakeBroker/namespace",
            ),
            (
                "oversize-upload-limit",
                {
                    "spec": {
                        "eintritt": {
                            "appDomain": APP_DOMAIN,
                            "mcp": {
                                "streams": [{"name": "alpha", "namespace": "mcp"}],
                                "intakeBroker": {
                                    "namespace": "intake-broker",
                                    "service": "intake-broker",
                                    "port": 8082,
                                    "podSelector": {"app": "intake"},
                                    "maxRequestBytes": 10485761,
                                },
                            },
                        }
                    }
                },
                "/spec/eintritt/mcp/intakeBroker/maxRequestBytes",
            ),
            (
                "reserved-pod-selector-key",
                {
                    "spec": {
                        "eintritt": {
                            "appDomain": APP_DOMAIN,
                            "mcp": {
                                "streams": [{"name": "alpha", "namespace": "mcp"}],
                                "intakeBroker": {
                                    "namespace": "intake-broker",
                                    "service": "intake-broker",
                                    "port": 8082,
                                    "podSelector": {"io.kubernetes.pod.name": "intake"},
                                },
                            },
                        }
                    }
                },
                "io.kubernetes",
            ),
            (
                "overlong-pod-selector-prefix-255",
                {
                    "spec": {
                        "eintritt": {
                            "appDomain": APP_DOMAIN,
                            "mcp": {
                                "streams": [{"name": "alpha", "namespace": "mcp"}],
                                "intakeBroker": {
                                    "namespace": "intake-broker",
                                    "service": "intake-broker",
                                    "port": 8082,
                                    "podSelector": {f"{long_prefix}/x": "intake"},
                                },
                            },
                        }
                    }
                },
                "prefix (<=253)",
            ),
            ("spiffe-path-stream", _sample_mcp_overlay(spiffe_path="stream/alpha"), "reserved stream/ SPIFFE path"),
            ("spiffe-path-stream-upper", _sample_mcp_overlay(spiffe_path="STREAM/alpha"), "reserved stream/ SPIFFE path"),
            ("spiffe-path-adapter", _sample_mcp_overlay(spiffe_path="adapter/bestand"), "reserved adapter/ SPIFFE path"),
            ("spiffe-path-scheduler", _sample_mcp_overlay(spiffe_path="scheduler/ticker"), "reserved scheduler/ SPIFFE path"),
            ("spiffe-path-entry-gw", _sample_mcp_overlay(spiffe_path="entry/gateway"), "reserved platform SPIFFE path"),
            ("spiffe-path-entry-gw-upper", _sample_mcp_overlay(spiffe_path="ENTRY/gateway"), "reserved platform SPIFFE path"),
            ("spiffe-path-core-gw", _sample_mcp_overlay(spiffe_path="core/gateway"), "reserved platform SPIFFE path"),
            ("spiffe-path-core-gw-int", _sample_mcp_overlay(spiffe_path="core/gateway-internal"), "reserved platform SPIFFE path"),
            ("spiffe-path-kernel", _sample_mcp_overlay(spiffe_path="core/kernel"), "reserved platform SPIFFE path"),
            ("spiffe-path-ctrl", _sample_mcp_overlay(spiffe_path="core/workspace-controller"), "reserved platform SPIFFE path"),
            ("spiffe-path-dotdot", _sample_mcp_overlay(spiffe_path="ns/../intake"), "empty or dot segments"),
            (
                "spiffe-uri-over-256",
                {
                    "spec": {
                        "trustDomain": "a" * 60 + "." + "b" * 20,
                        "eintritt": _sample_mcp_overlay(spiffe_path="ns/" + "p" * 180)["spec"]["eintritt"],
                    }
                },
                "verifySubjectAltNames maxLength 256",
            ),
            (
                "listener-budget-exceeded-with-connect",
                {
                    "spec": {
                        "identity": {"streams": [f"s{i}" for i in range(31)]},
                        "workspaces": {"connect": {"clientId": "workspace-connect"}},
                        "eintritt": _sample_mcp_overlay(
                            include_broker=True,
                            streams=[{"name": f"s{i}", "namespace": "mcp"} for i in range(31)],
                        )["spec"]["eintritt"],
                    }
                },
                "exceeds Gateway API maxItems 64",
            ),
            (
                "listener-budget-exceeded-no-connect",
                {
                    "spec": {
                        "identity": {"streams": [f"s{i}" for i in range(32)]},
                        "workspaces": {"connect": _REMOVE},
                        "eintritt": _sample_mcp_overlay(
                            include_broker=True,
                            streams=[{"name": f"s{i}", "namespace": "mcp"} for i in range(32)],
                        )["spec"]["eintritt"],
                    }
                },
                "exceeds Gateway API maxItems 64",
            ),
        )
        for label, overlay, expected in bad_cases:
            with self.subTest(label=label):
                res = _helm_fail_check(overlay)
                self.assertNotEqual(res.returncode, 0, f"{label} unexpectedly succeeded")
                self.assertIn(expected, res.stdout + res.stderr)

    def test_normen_uploads_route_combined_and_standalone_with_crd_validation(self):
        """Issue #154: /normen-uploads/{ticket} (<= 50 MiB) on Gateway/entry validates against CRDs across all 5 ownership modes."""
        crd_schemas = _load_crd_schemas()
        core_ov = yaml.safe_load((HOST_CHART / "ci" / "core-values.yaml").read_text(encoding="utf-8"))
        normen_base = {
            "typ": "bau",
            "identity": {"streams": ["alpha"]},
            "core": {
                **core_ov["spec"]["core"],
                "allowStagingSyntheticKeys": True,
                "pgbouncer": {"enabled": True, "replicas": 1, "defaultPoolSize": 6, "minPoolSize": 0, "reservePoolSize": 2, "maxDbConnections": 12, "maxClientConn": 100},
                "ruleStore": {"ready": True, "image": {"tag": "0.1.0-445c431", "digest": "sha256:" + "a" * 64}},
            },
            "components": {
                "normen": {
                    "ready": True,
                    "chart": {"version": "0.1.0-b3e066f", "digest": "sha256:" + "b" * 64},
                    "images": {
                        "api": {"tag": "0.1.0-b3e066f", "digest": "sha256:" + "c" * 64},
                        "intake": {"tag": "0.1.0-b3e066f", "digest": "sha256:" + "d" * 64},
                    },
                    "stream": "alpha",
                    "werkbankNamespace": "default",
                    "replicas": 1,
                    "intake": {"enabled": True, "maxRequestBytes": 52428800, "corpusPvc": "normen-intake-corpus-pvc"},
                    "governance": {
                        "enabled": True,
                        "statePvc": "normen-governance-state-pvc",
                        "corpusPvc": "normen-gov-corpus-pvc",
                    },
                }
            },
        }
        hv_ov = {"rueck": {**core_ov["rueck"], "pgbouncerRuleStoreCa": "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n", "zentraleCa": "-----BEGIN CERTIFICATE-----\nMIIC\n-----END CERTIFICATE-----\n"}}
        jv = tool_bin("jv")

        def validate_docs_unique_and_crds(docs: list[dict], mode: str) -> dict:
            seen = set()
            for d in docs:
                key = (d["kind"], d["metadata"].get("namespace"), d["metadata"]["name"])
                self.assertNotIn(key, seen, f"duplicate object {key} in mode {mode}")
                seen.add(key)
            gw = next(d for d in docs if d["kind"] == "Gateway" and d["metadata"]["name"] == "entry")
            l_names = [l["name"] for l in gw["spec"]["listeners"]]
            self.assertEqual(len(l_names), len(set(l_names)), f"duplicate Gateway listeners {l_names} in mode {mode}")
            with tempfile.TemporaryDirectory() as tmp:
                for i, doc in enumerate(docs):
                    ck = (doc.get("apiVersion"), doc.get("kind"))
                    if ck in crd_schemas and (doc["metadata"].get("name", "").startswith("entry-") or doc["kind"] == "ReferenceGrant"):
                        sp = pathlib.Path(tmp) / f"s-{i}.json"
                        dp = pathlib.Path(tmp) / f"d-{i}.json"
                        sp.write_text(json.dumps(_strip_crd_extensions(crd_schemas[ck])), encoding="utf-8")
                        dp.write_text(json.dumps(doc), encoding="utf-8")
                        r = subprocess.run([jv, str(sp), str(dp)], capture_output=True, text=True, check=False)
                        self.assertEqual(r.returncode, 0, f"[{mode}] {doc['kind']}/{doc['metadata']['name']}: {r.stdout}{r.stderr}")
                        _assert_crd_cel_invariants(doc)
            return by_id(docs)

        # 1. Combined mode: BOTH operational intakeBroker (/uploads/ <= 10 MiB) AND normen-intake (/normen-uploads/ <= 50 MiB).
        comb_ov = _sample_mcp_overlay(entry_port=8443, include_broker=True)
        _deep_merge(comb_ov["spec"], copy.deepcopy(normen_base))
        comb_docs = _render_with_overlay(comb_ov, host_values_override=hv_ov)
        comb_idx = validate_docs_unique_and_crds(comb_docs, "combined-same-stream")
        # /uploads/ stays strictly at 10 MiB while /normen-uploads/ gets 50 MiB + SPIFFE TLS to normen-intake.
        up_pol = comb_idx[("AgentgatewayPolicy", "agentgateway-system", "entry-apps-uploads-alpha-policy")]
        self.assertEqual(up_pol["spec"]["traffic"]["buffer"]["request"], {"maxBytes": 10485760, "failureMode": "FailClosed"})
        nu_pol = comb_idx[("AgentgatewayPolicy", "agentgateway-system", "entry-apps-normen-uploads-alpha-policy")]
        self.assertEqual(nu_pol["spec"]["traffic"]["buffer"]["request"], {"maxBytes": 52428800, "failureMode": "FailClosed"})
        self.assertEqual(nu_pol["spec"]["backend"]["tls"], {
            "certificateSource": "SPIFFE",
            "verifySubjectAltNames": ["spiffe://nordwind.example.org/ns/rule-store/sa/normen-intake"],
        })
        # L1: PreRouting headers, fail-closed authz, wildcard fail-closed, and access-log redaction all harden ^/normen-uploads(/|$).
        apps_hdr = comb_idx[("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-headers")]
        self.assertIn("^/normen-uploads(/|$)", apps_hdr["spec"]["traffic"]["transformation"]["conditional"][0]["condition"])
        apps_fc = comb_idx[("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-fail-closed")]
        self.assertIn("^/normen-uploads(/|$)", apps_fc["spec"]["traffic"]["authorization"]["policy"]["matchExpressions"][0])
        self.assertIn("^/normen-uploads/[A-Za-z0-9][A-Za-z0-9._~-]{0,127}$", apps_fc["spec"]["traffic"]["authorization"]["policy"]["matchExpressions"][0])
        wild_fc = comb_idx[("AgentgatewayPolicy", "agentgateway-system", "entry-apps-wildcard-fail-closed")]
        self.assertIn("^/normen-uploads(/|$)", wild_fc["spec"]["traffic"]["authorization"]["policy"]["matchExpressions"][0])
        alog = comb_idx[("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-access-log")]
        self.assertIn("^/normen-uploads(/|$)", alog["spec"]["frontend"]["accessLog"]["attributes"]["add"][0]["expression"])
        self.assertIn("/normen-uploads/<redacted>", alog["spec"]["frontend"]["accessLog"]["attributes"]["add"][0]["expression"])
        self.assertNotIn(("AgentgatewayPolicy", "agentgateway-system", "entry-normen-access-log"), comb_idx)
        # Egress NetworkPolicy from Gateway/entry + ReferenceGrant in rule-store.
        entry_np = comb_idx[("NetworkPolicy", "agentgateway-system", "entry-proxy")]
        self.assertTrue(any(
            r.get("ports") == [{"protocol": "TCP", "port": 8445}]
            and r["to"][0]["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"] == "rule-store"
            and r["to"][0]["podSelector"]["matchLabels"]["app.kubernetes.io/name"] == "normen-intake"
            for r in entry_np["spec"]["egress"]
        ))
        self.assertIn(("ReferenceGrant", "rule-store", "allow-entry-normen-uploads"), comb_idx)
        self.assertNotIn(("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-buffer"), comb_idx)
        comb_login_buf = comb_idx[("AgentgatewayPolicy", "stream-alpha", "entry-apps-login-alpha-buffer")]
        self.assertEqual(comb_login_buf["metadata"]["annotations"]["argocd.argoproj.io/sync-options"], "Prune=true")
        self.assertEqual(
            comb_login_buf["spec"]["targetRefs"],
            [{"group": "gateway.networking.k8s.io", "kind": "HTTPRoute", "name": "apps-login"}],
        )
        self.assertEqual(comb_login_buf["spec"]["traffic"]["buffer"]["request"], {"maxBytes": 10485760, "failureMode": "FailClosed"})

        # 2. Standalone mode: normen.intake WITHOUT spec.eintritt.mcp still creates apps-alpha, SPIFFE identity, guards, and access-log redaction.
        st_ov = {"spec": copy.deepcopy(normen_base)}
        st_ov["spec"]["eintritt"] = {"appDomain": APP_DOMAIN}
        st_idx = validate_docs_unique_and_crds(_render_with_overlay(st_ov, host_values_override=hv_ov), "standalone")
        self.assertIn(("ClusterSPIFFEID", None, "entry-gateway"), st_idx)
        self.assertIn(("HTTPRoute", "agentgateway-system", "entry-apps-normen-uploads-alpha"), st_idx)
        self.assertIn(("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-headers"), st_idx)
        self.assertIn(("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-fail-closed"), st_idx)
        self.assertNotIn(("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-buffer"), st_idx)
        self.assertIn(("AgentgatewayPolicy", "stream-alpha", "entry-apps-login-alpha-buffer"), st_idx)
        self.assertIn(("AgentgatewayPolicy", "agentgateway-system", "entry-apps-wildcard-fail-closed"), st_idx)
        self.assertIn(("AgentgatewayPolicy", "agentgateway-system", "entry-normen-access-log"), st_idx)
        self.assertNotIn(("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-access-log"), st_idx)

        # 3. L4 ownership-flip mode A: mcp WITHOUT intakeBroker + normen.intake.
        mcp_no_broker = _sample_mcp_overlay(entry_port=8443, include_broker=False)
        _deep_merge(mcp_no_broker["spec"], copy.deepcopy(normen_base))
        mnb_idx = validate_docs_unique_and_crds(_render_with_overlay(mcp_no_broker, host_values_override=hv_ov), "mcp-no-broker-plus-intake")
        self.assertIn(("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-access-log"), mnb_idx)
        self.assertNotIn(("AgentgatewayPolicy", "agentgateway-system", "entry-normen-access-log"), mnb_idx)
        self.assertIn(("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-headers"), mnb_idx)
        self.assertIn(("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-fail-closed"), mnb_idx)
        self.assertNotIn(("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-buffer"), mnb_idx)
        self.assertIn(("AgentgatewayPolicy", "stream-alpha", "entry-apps-login-alpha-buffer"), mnb_idx)
        self.assertIn(("AgentgatewayPolicy", "agentgateway-system", "entry-apps-wildcard-fail-closed"), mnb_idx)
        self.assertIn("^/normen-uploads(/|$)", mnb_idx[("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-access-log")]["spec"]["frontend"]["accessLog"]["attributes"]["add"][0]["expression"])

        # 4. L4 ownership-flip mode B: mcp + intakeBroker on Stream beta, normen.intake on Stream alpha (disjoint streams).
        disjoint_ov = _sample_mcp_overlay(entry_port=8443, include_broker=True, streams=[{"name": "beta", "namespace": "mcp"}])
        _deep_merge(disjoint_ov["spec"], copy.deepcopy(normen_base))
        disjoint_ov["spec"]["identity"]["streams"] = ["alpha", "beta"]
        disj_idx = validate_docs_unique_and_crds(_render_with_overlay(disjoint_ov, host_values_override=hv_ov), "broker-disjoint-stream")
        self.assertIn(("AgentgatewayPolicy", "agentgateway-system", "entry-apps-beta-headers"), disj_idx)
        self.assertIn(("AgentgatewayPolicy", "agentgateway-system", "entry-apps-beta-buffer"), disj_idx)
        self.assertIn(("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-headers"), disj_idx)
        self.assertIn(("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-fail-closed"), disj_idx)
        self.assertNotIn(("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-buffer"), disj_idx)
        self.assertIn(("AgentgatewayPolicy", "stream-alpha", "entry-apps-login-alpha-buffer"), disj_idx)
        self.assertIn(("AgentgatewayPolicy", "agentgateway-system", "entry-apps-wildcard-fail-closed"), disj_idx)
        self.assertIn(("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-access-log"), disj_idx)
        self.assertNotIn(("AgentgatewayPolicy", "agentgateway-system", "entry-normen-access-log"), disj_idx)
        gw_disj_listeners = [l["name"] for l in disj_idx[("Gateway", "agentgateway-system", "entry")]["spec"]["listeners"]]
        self.assertIn("apps-alpha", gw_disj_listeners)
        self.assertIn("apps-beta", gw_disj_listeners)

        # 5. L4 ownership-flip mode C: Pass 1 (zentraleCa placeholder) + mcp/intakeBroker + normen.intake.
        hv_p1 = {"rueck": {**hv_ov["rueck"], "zentraleCa": "<<rueck:zentraleCa>>"}}
        p1_idx = validate_docs_unique_and_crds(_render_with_overlay(comb_ov, host_values_override=hv_p1), "pass1-no-zentrale-ca")
        self.assertNotIn(("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-access-log"), p1_idx)
        self.assertIn(("AgentgatewayPolicy", "agentgateway-system", "entry-normen-access-log"), p1_idx)
        self.assertIn(("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-headers"), p1_idx)
        self.assertIn(("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-fail-closed"), p1_idx)
        self.assertNotIn(("AgentgatewayPolicy", "agentgateway-system", "entry-apps-alpha-buffer"), p1_idx)
        self.assertIn(("AgentgatewayPolicy", "stream-alpha", "entry-apps-login-alpha-buffer"), p1_idx)
        self.assertIn(("AgentgatewayPolicy", "agentgateway-system", "entry-apps-wildcard-fail-closed"), p1_idx)

        # 6. L8: normen.intake with appDomain but missing spec.eintritt.domain fails closed.
        no_dom = {"spec": copy.deepcopy(normen_base)}
        no_dom["spec"]["eintritt"] = {"domain": _REMOVE, "appDomain": APP_DOMAIN}
        res_no_dom = _helm_fail_check(no_dom)
        self.assertNotEqual(res_no_dom.returncode, 0)
        self.assertIn("domain", res_no_dom.stdout + res_no_dom.stderr)


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _make_rsa_key(tmp: pathlib.Path, kid: str) -> tuple[pathlib.Path, dict]:
    pem = tmp / f"{kid}.pem"
    subprocess.run(["openssl", "genrsa", "-out", str(pem), "2048"], check=True, stderr=subprocess.DEVNULL)
    txt = subprocess.check_output(["openssl", "rsa", "-in", str(pem), "-text", "-noout"], text=True, stderr=subprocess.DEVNULL)
    mod_m = re.search(r"modulus:\s*((?:\s*[0-9a-f:]+\n)+)", txt)
    assert mod_m is not None
    mod_hex = re.sub(r"[^0-9a-f]", "", mod_m.group(1))
    if mod_hex.startswith("00"):
        mod_hex = mod_hex[2:]
    jwk = {
        "kty": "RSA",
        "use": "sig",
        "alg": "RS256",
        "kid": kid,
        "n": base64.urlsafe_b64encode(bytes.fromhex(mod_hex)).rstrip(b"=").decode(),
        "e": base64.urlsafe_b64encode((65537).to_bytes(3, "big")).rstrip(b"=").decode(),
    }
    return pem, jwk


def _sign_jwt(key_path: pathlib.Path, kid: str, payload: dict) -> str:
    hdr = base64.urlsafe_b64encode(json.dumps({"alg": "RS256", "typ": "JWT", "kid": kid}, separators=(",", ":")).encode()).rstrip(b"=")
    pld = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).rstrip(b"=")
    inp = hdr + b"." + pld
    sig = subprocess.check_output(["openssl", "dgst", "-sha256", "-sign", str(key_path)], input=inp)
    return (inp + b"." + base64.urlsafe_b64encode(sig).rstrip(b"=")).decode()


def _translate_rendered_access_log(docs: list[dict]) -> dict:
    """Translate rendered Gateway-wide frontend.accessLog AgentgatewayPolicy into standalone frontendPolicies.accessLog."""
    idx = by_id(docs)
    alog = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-mcp-access-log")]
    attrs = alog["spec"]["frontend"]["accessLog"]["attributes"]
    return {
        "accessLog": {
            "remove": list(attrs["remove"]),
            "add": {item["name"]: item["expression"] for item in attrs["add"]},
        }
    }


def _translate_rendered_listener_prerouting(docs: list[dict], stream: str) -> dict:
    """Translate rendered PreRouting AgentgatewayPolicy/entry-mcp-<stream>-headers into standalone
    listener-level PreRouting policies (which run before PostRouting authorization/buffer)."""
    idx = by_id(docs)
    hdr_pol = idx[("AgentgatewayPolicy", "agentgateway-system", f"entry-mcp-{stream}-headers")]
    xf = hdr_pol["spec"]["traffic"]["transformation"]
    if "conditional" in xf:
        up_hdr_req = next(e["policy"]["request"] for e in xf["conditional"] if "condition" in e)
        def_hdr_req = next(e["policy"]["request"] for e in xf["conditional"] if "condition" not in e)
        common_remove = [h for h in def_hdr_req["remove"] if h in set(up_hdr_req["remove"])]
        base_set = {item["name"]: item["value"] for item in def_hdr_req["set"]}
    else:
        hdr_req = xf["request"]
        common_remove = list(hdr_req["remove"])
        base_set = {item["name"]: item["value"] for item in hdr_req["set"]}
    return {
        "transformations": {
            "request": {
                "set": base_set,
                "remove": common_remove,
            }
        }
    }


def _merge_listener_and_route_buffer(listener_fc: dict, listener_buf_pol: dict | None, route_pol: dict | None) -> dict | None:
    """Model agentgateway v1.7.0 RequestPolicy::merge_with_inheritance (crates/agentgateway/src/store/policy.rs:295-307):
    an Override policy declaring buffer locks out route-level buffer (retained as a regression model so putting buffer
    back on an Override policy fails tests); a Default-inheritance listener buffer lets route-level buffer override it."""
    def _to_standalone(buf_req: dict) -> dict:
        mode = buf_req["failureMode"]
        return {"request": {"maxBytes": int(buf_req["maxBytes"]), "failureMode": mode[0].lower() + mode[1:]}}

    fc_traffic = listener_fc["spec"]["traffic"]
    fc_is_override = (listener_fc["spec"].get("strategy") or {}).get("inheritance") == "Override"
    if fc_is_override and "buffer" in fc_traffic:
        return _to_standalone(fc_traffic["buffer"]["request"])
    if route_pol is not None and "buffer" in route_pol["spec"]["traffic"]:
        return _to_standalone(route_pol["spec"]["traffic"]["buffer"]["request"])
    if listener_buf_pol is not None and "buffer" in listener_buf_pol["spec"]["traffic"]:
        return _to_standalone(listener_buf_pol["spec"]["traffic"]["buffer"]["request"])
    if "buffer" in fc_traffic:
        return _to_standalone(fc_traffic["buffer"]["request"])
    return None


def _translate_rendered_mcp_to_proxy_routes(
    docs: list[dict],
    stream: str,
    issuer_override: str,
    jwks_spec: dict | str,
    mcp_backend: str,
    broker_backend: str | None,
    include_broken_missing_policy: bool = True,
) -> list[dict]:
    """Translate rendered HTTPRoute + AgentgatewayPolicy objects directly into agentgateway v1.7.0 route specs."""
    idx = by_id(docs)
    route_name = f"entry-mcp-{stream}"
    hr = idx[("HTTPRoute", "agentgateway-system", route_name)]
    host = hr["spec"]["hostnames"][0]
    hdr_pol = idx[("AgentgatewayPolicy", "agentgateway-system", f"{route_name}-headers")]
    fc_pol = idx[("AgentgatewayPolicy", "agentgateway-system", f"{route_name}-fail-closed")]
    buf_pol = idx.get(("AgentgatewayPolicy", "agentgateway-system", f"{route_name}-buffer"))
    prm_root_pol = idx[("AgentgatewayPolicy", "agentgateway-system", f"{route_name}-prm-root")]
    prm_mcp_pol = idx[("AgentgatewayPolicy", "agentgateway-system", f"{route_name}-prm-mcp")]
    auth_pol = idx[("AgentgatewayPolicy", "agentgateway-system", f"{route_name}-auth")]

    xf = hdr_pol["spec"]["traffic"]["transformation"]
    if "conditional" in xf:
        up_hdr_req = next(e["policy"]["request"] for e in xf["conditional"] if "condition" in e)
        def_hdr_req = next(e["policy"]["request"] for e in xf["conditional"] if "condition" not in e)
        upload_only_remove = [h for h in up_hdr_req["remove"] if h not in set(def_hdr_req["remove"])]
    else:
        upload_only_remove = []

    fc_traffic = fc_pol["spec"]["traffic"]
    fc_rules = list(fc_traffic["authorization"]["policy"]["matchExpressions"])
    fc_buf_policy = _merge_listener_and_route_buffer(fc_pol, buf_pol, None)

    def _direct_response_policy(pol: dict) -> dict:
        dr = pol["spec"]["traffic"]["directResponse"]
        body_obj = json.loads(dr["body"])
        body_obj["authorization_servers"] = [issuer_override]
        return {
            "status": dr["status"],
            "headers": {h["name"]: h["value"] for h in dr["headers"]},
            "body": json.dumps(body_obj, separators=(",", ":")),
        }

    jwt_cfg = auth_pol["spec"]["traffic"]["jwtAuthentication"]
    prov = jwt_cfg["providers"][0]
    mcp_meta = copy.deepcopy(jwt_cfg["mcp"]["resourceMetadata"])
    mcp_meta["authorization_servers"] = [issuer_override]

    mcp_rule = next(r for r in hr["spec"]["rules"] if r["name"] == "mcp")
    mcp_match_path = mcp_rule["matches"][0]["path"]
    mcp_standalone_path = {"exact": mcp_match_path["value"]} if mcp_match_path["type"] == "Exact" else {"pathPrefix": mcp_match_path["value"]}
    cli_rule = next(r for r in hr["spec"]["rules"] if r["name"] == "cli-risk1")
    cli_match = cli_rule["matches"][0]
    cli_standalone_match = {
        "path": {"exact": cli_match["path"]["value"]} if cli_match["path"]["type"] == "Exact" else {"pathPrefix": cli_match["path"]["value"]},
        "method": cli_match["method"],
    }

    mcp_policies: dict = {
        "mcpAuthentication": {
            "issuer": issuer_override,
            "audiences": list(prov["audiences"]),
            "jwks": jwks_spec,
            "resourceMetadata": mcp_meta,
        },
        "authorization": {"rules": fc_rules},
        "backendAuth": copy.deepcopy(auth_pol["spec"]["backend"]["auth"]),
    }
    if fc_buf_policy is not None:
        mcp_policies["buffer"] = fc_buf_policy

    routes = [
        {
            "name": f"{route_name}-prm-root",
            "hostnames": [host],
            "matches": [{"path": {"exact": "/.well-known/oauth-protected-resource"}, "method": "GET"}],
            "policies": {
                "authorization": {"rules": fc_rules},
                "directResponse": _direct_response_policy(prm_root_pol),
            },
        },
        {
            "name": f"{route_name}-prm-mcp",
            "hostnames": [host],
            "matches": [{"path": {"exact": "/.well-known/oauth-protected-resource/mcp"}, "method": "GET"}],
            "policies": {
                "authorization": {"rules": fc_rules},
                "directResponse": _direct_response_policy(prm_mcp_pol),
            },
        },
        {
            "name": f"{route_name}-mcp",
            "hostnames": [host],
            "matches": [{"path": mcp_standalone_path}],
            "policies": mcp_policies,
            "backends": [{"host": mcp_backend}],
        },
        {
            "name": f"{route_name}-cli-risk1",
            "hostnames": [host],
            "matches": [cli_standalone_match],
            "policies": copy.deepcopy(mcp_policies),
            "backends": [{"host": mcp_backend}],
        },
    ]

    if broker_backend is not None:
        up_api_pol = idx[("AgentgatewayPolicy", "agentgateway-system", f"{route_name}-uploads-api")]
        up_api_rule = next(r for r in hr["spec"]["rules"] if r["name"] == "uploads-api")
        up_api_matches = [
            {"path": {"pathPrefix": m["path"]["value"]}, "method": m["method"]}
            for m in up_api_rule["matches"]
        ]
        up_api_prov = up_api_pol["spec"]["traffic"]["jwtAuthentication"]["providers"][0]
        up_api_meta = copy.deepcopy(up_api_pol["spec"]["traffic"]["jwtAuthentication"]["mcp"]["resourceMetadata"])
        up_api_meta["authorization_servers"] = [issuer_override]
        up_api_policies: dict = {
            "mcpAuthentication": {
                "issuer": issuer_override,
                "audiences": list(up_api_prov["audiences"]),
                "jwks": jwks_spec,
                "resourceMetadata": up_api_meta,
            },
            "authorization": {"rules": fc_rules},
            "backendAuth": copy.deepcopy(up_api_pol["spec"]["backend"]["auth"]),
        }
        if fc_buf_policy is not None:
            up_api_policies["buffer"] = fc_buf_policy
        routes.append({
            "name": f"{route_name}-uploads-api",
            "hostnames": [host],
            "matches": up_api_matches,
            "policies": up_api_policies,
            "backends": [{"host": broker_backend}],
        })
        up_pol = idx[("AgentgatewayPolicy", "agentgateway-system", f"{route_name}-uploads")]
        up_traffic = up_pol["spec"]["traffic"]
        merged_up_buf = _merge_listener_and_route_buffer(fc_pol, buf_pol, up_pol)
        routes.append({
            "name": f"{route_name}-uploads",
            "hostnames": [host],
            "matches": [{"path": {"pathPrefix": "/uploads/"}, "method": "POST"}],
            "policies": {
                "authorization": {"rules": fc_rules},
                "requestHeaderModifier": {"remove": sorted(set(upload_only_remove) | set(up_traffic["headerModifiers"]["request"]["remove"]))},
                "buffer": merged_up_buf,
            },
            "backends": [{"host": broker_backend}],
        })

    if include_broken_missing_policy:
        # Negative test: routes with missing/rejected route-level JWT policy,
        # guarded ONLY by the Gateway-level fail-closed authorization policy.
        missing_matches = [{"path": mcp_standalone_path}, cli_standalone_match]
        if broker_backend is not None:
            missing_matches.extend(up_api_matches)
        routes.append({
            "name": f"{route_name}-missing-policy",
            "hostnames": [f"broken-mcp.{APP_DOMAIN}"],
            "matches": missing_matches,
            "policies": {
                "authorization": {"rules": fc_rules},
            },
            "backends": [{"host": mcp_backend}],
        })
        # Negative test: upload route with missing route-level `entry-mcp-<stream>-uploads` policy,
        # guarded ONLY by listener-level `headers` conditional + listener-level `fail-closed` buffer/authz!
        if broker_backend is not None and fc_buf_policy is not None:
            routes.append({
                "name": f"{route_name}-missing-upload-policy",
                "hostnames": [f"broken-uploads-mcp.{APP_DOMAIN}"],
                "matches": [{"path": {"pathPrefix": "/uploads/"}, "method": "POST"}],
                "policies": {
                    "authorization": {"rules": fc_rules},
                    "requestHeaderModifier": {"remove": list(upload_only_remove)},
                    "buffer": fc_buf_policy,
                },
                "backends": [{"host": broker_backend}],
            })
        # Negative control: identical authenticated route WITHOUT backendAuth.passthrough,
        # proving agentgateway v1.7.0 strips Authorization by default unless passthrough is explicit.
        routes.append({
            "name": f"{route_name}-no-passthrough",
            "hostnames": [f"stripped-mcp.{APP_DOMAIN}"],
            "matches": [{"path": mcp_standalone_path}],
            "policies": {
                "mcpAuthentication": {
                    "issuer": issuer_override,
                    "audiences": list(prov["audiences"]),
                    "jwks": jwks_spec,
                    "resourceMetadata": mcp_meta,
                },
                "authorization": {"rules": fc_rules},
            },
            "backends": [{"host": mcp_backend}],
        })
    return routes


def _translate_rendered_apps_to_proxy_routes(
    docs: list[dict],
    stream: str,
    apps_login_backend: str,
    broker_backend: str,
) -> tuple[dict, list[dict]]:
    """Translate rendered same-origin First-Party Werkbank apps-<stream> listener policies + HTTPRoute/entry-apps-uploads-<stream>
    alongside stream-<stream>/HTTPRoute/apps-login (/oauth2/ + root app path / matching layer-contract/templates/applications.yaml)
    into standalone agentgateway v1.7.0 listener policies & routes. Note: standalone agentgateway JSON lacks CRD conditional
    PreRouting, so /uploads/-only removals (including upgrade) attach at route level here whereas Kubernetes xDS runs them in PreRouting."""
    idx = by_id(docs)
    apps_hr = idx[("HTTPRoute", "agentgateway-system", f"entry-apps-uploads-{stream}")]
    host = apps_hr["spec"]["hostnames"][0]
    hdr_pol = idx[("AgentgatewayPolicy", "agentgateway-system", f"entry-apps-{stream}-headers")]
    fc_pol = idx[("AgentgatewayPolicy", "agentgateway-system", f"entry-apps-{stream}-fail-closed")]
    buf_pol = idx[("AgentgatewayPolicy", "agentgateway-system", f"entry-apps-{stream}-buffer")]
    up_pol = idx[("AgentgatewayPolicy", "agentgateway-system", f"entry-apps-uploads-{stream}-policy")]

    conds = hdr_pol["spec"]["traffic"]["transformation"]["conditional"]
    up_hdr_req = next(e["policy"]["request"] for e in conds if "condition" in e)
    def_hdr_req = next(e["policy"]["request"] for e in conds if "condition" not in e)
    common_remove = [h for h in def_hdr_req["remove"] if h in set(up_hdr_req["remove"])]
    upload_only_remove = [h for h in up_hdr_req["remove"] if h not in set(def_hdr_req["remove"])]
    base_set = {item["name"]: item["value"] for item in def_hdr_req["set"]}
    listener_policies = {
        "transformations": {
            "request": {
                "set": base_set,
                "remove": common_remove,
            }
        }
    }

    fc_rules = list(fc_pol["spec"]["traffic"]["authorization"]["policy"]["matchExpressions"])
    fc_buf_policy = _merge_listener_and_route_buffer(fc_pol, buf_pol, None)
    merged_up_buf = _merge_listener_and_route_buffer(fc_pol, buf_pol, up_pol)
    up_traffic = up_pol["spec"]["traffic"]
    routes = [
        {
            "name": f"entry-apps-uploads-{stream}",
            "hostnames": [host],
            "matches": [{"path": {"pathPrefix": "/uploads/"}, "method": "POST"}],
            "policies": {
                "authorization": {"rules": fc_rules},
                "requestHeaderModifier": {"remove": sorted(set(upload_only_remove) | set(up_traffic["headerModifiers"]["request"]["remove"]))},
                "buffer": merged_up_buf,
            },
            "backends": [{"host": broker_backend}],
        },
        {
            "name": f"stream-{stream}-apps-login",
            "hostnames": [host],
            "matches": [{"path": {"pathPrefix": "/oauth2/"}}, {"path": {"pathPrefix": "/"}}],
            "policies": {
                "authorization": {"rules": fc_rules},
                "buffer": fc_buf_policy,
            },
            "backends": [{"host": apps_login_backend}],
        },
    ]
    return listener_policies, routes


def _translate_rendered_wildcard_apps_to_proxy(
    docs: list[dict],
    apps_login_backend: str,
) -> tuple[dict, list[dict]]:
    """Translate rendered wildcard apps (*.<appDomain>) listener policies (entry-apps-headers + entry-apps-wildcard-fail-closed)
    for single-port TLS HTTP/2 connection-coalescing and non-MCP Stream /uploads/ guard verification."""
    idx = by_id(docs)
    hdr_pol = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-apps-headers")]
    wild_fc = idx[("AgentgatewayPolicy", "agentgateway-system", "entry-apps-wildcard-fail-closed")]
    conds = hdr_pol["spec"]["traffic"]["transformation"]["conditional"]
    def_hdr_req = next(e["policy"]["request"] for e in conds if "condition" not in e)
    up_hdr_req = next(e["policy"]["request"] for e in conds if "condition" in e)
    common_remove = [h for h in def_hdr_req["remove"] if h in set(up_hdr_req["remove"])]
    base_set = {item["name"]: item["value"] for item in def_hdr_req["set"]}
    listener_policies = {
        "transformations": {
            "request": {
                "set": base_set,
                "remove": common_remove,
            }
        }
    }
    wild_rules = list(wild_fc["spec"]["traffic"]["authorization"]["policy"]["matchExpressions"])
    routes = [
        {
            "name": "stream-alpha-on-wildcard-apps",
            "hostnames": [f"alpha.{APP_DOMAIN}"],
            "matches": [{"path": {"pathPrefix": "/oauth2/"}}, {"path": {"pathPrefix": "/"}}],
            "policies": {"authorization": {"rules": wild_rules}},
            "backends": [{"host": apps_login_backend}],
        },
        {
            "name": "stream-beta-on-wildcard-apps",
            "hostnames": [f"beta.{APP_DOMAIN}"],
            "matches": [{"path": {"pathPrefix": "/oauth2/"}}, {"path": {"pathPrefix": "/"}}],
            "policies": {"authorization": {"rules": wild_rules}},
            "backends": [{"host": apps_login_backend}],
        },
    ]
    return listener_policies, routes


@unittest.skipUnless(os.environ.get("MCP_ENTRY_LIVE_E2E") == "1", "set MCP_ENTRY_LIVE_E2E=1 to run live agentgateway v1.7.0 E2E")
class McpEntryLiveAgentgatewayE2E(unittest.TestCase):
    def test_live_agentgateway_v170_end_to_end(self):
        img = _pinned_agentgateway_image()
        jwks_port = _free_port()
        mcp_port = _free_port()
        broker_port = _free_port()
        apps_login_port = _free_port()
        agw_port = _free_port()
        agw_apps_port = _free_port()
        agw_tls_port = _free_port()
        agw_port_443 = _free_port()

        tmp = pathlib.Path(tempfile.mkdtemp(prefix="niac-mcp-e2e-"))
        os.chmod(tmp, 0o755)
        cname_8443 = f"niac-mcp-e2e-8443-{os.getpid()}-{agw_port}"
        cname_443 = f"niac-mcp-e2e-443-{os.getpid()}-{agw_port_443}"
        proc_8443 = None
        proc_443 = None
        try:
            # 1. Generate ephemeral private CA + HTTPS cert for localhost/127.0.0.1 JWKS server.
            subprocess.run([
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                "-keyout", str(tmp / "ca.key"), "-out", str(tmp / "ca.crt"),
                "-days", "1", "-subj", "/CN=test-zentrale-ca",
            ], check=True, stderr=subprocess.DEVNULL)
            (tmp / "ext.cnf").write_text("subjectAltName=IP:127.0.0.1,DNS:localhost\n", encoding="utf-8")
            subprocess.run([
                "openssl", "req", "-newkey", "rsa:2048", "-nodes",
                "-keyout", str(tmp / "srv.key"), "-out", str(tmp / "srv.csr"),
                "-subj", "/CN=localhost",
            ], check=True, stderr=subprocess.DEVNULL)
            subprocess.run([
                "openssl", "x509", "-req", "-in", str(tmp / "srv.csr"),
                "-CA", str(tmp / "ca.crt"), "-CAkey", str(tmp / "ca.key"),
                "-CAcreateserial", "-out", str(tmp / "srv.crt"),
                "-days", "1", "-extfile", str(tmp / "ext.cnf"),
            ], check=True, stderr=subprocess.DEVNULL)
            os.chmod(tmp / "ca.crt", 0o644)
            # Ephemeral wildcard TLS certificate for *.apps.nordwind.example matching Secret/entry-apps-tls
            # so the single-port HTTPS multi-listener bind exercises live HTTP/2 & HTTP/1.1 connection coalescing (421).
            subprocess.run([
                "openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
                "-keyout", str(tmp / "apps-wild.key"), "-out", str(tmp / "apps-wild.crt"),
                "-days", "1", "-subj", f"/CN=*.{APP_DOMAIN}",
                "-addext", f"subjectAltName=DNS:*.{APP_DOMAIN}",
            ], check=True, stderr=subprocess.DEVNULL)
            os.chmod(tmp / "apps-wild.crt", 0o644)
            os.chmod(tmp / "apps-wild.key", 0o644)

            k1_pem, k1_jwk = _make_rsa_key(tmp, "k1")
            k2_pem, k2_jwk = _make_rsa_key(tmp, "k2")
            jwks_state = {"keys": [k1_jwk], "fetches": 0}
            mcp_hits: list[dict] = []
            broker_hits: list[dict] = []
            apps_login_hits: list[dict] = []

            class JWKSHandler(BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def do_GET(self):
                    jwks_state["fetches"] += 1
                    body = json.dumps({"keys": jwks_state["keys"]}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, *args):
                    pass

            class EchoHandler(BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"
                sink: list[dict] = []

                def _handle(self):
                    length = int(self.headers.get("Content-Length") or 0)
                    raw_body = self.rfile.read(length) if length > 0 else b""
                    rec = {
                        "method": self.command,
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body_len": len(raw_body),
                    }
                    self.sink.append(rec)
                    resp = json.dumps(rec).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(resp)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(resp)

                do_GET = _handle
                do_POST = _handle
                do_DELETE = _handle

                def log_message(self, *args):
                    pass

            class McpEcho(EchoHandler):
                sink = mcp_hits

            class BrokerEcho(EchoHandler):
                sink = broker_hits

            class AppsLoginEcho(EchoHandler):
                sink = apps_login_hits

            jwks_srv = HTTPServer(("127.0.0.1", jwks_port), JWKSHandler)
            ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ssl_ctx.load_cert_chain(str(tmp / "srv.crt"), str(tmp / "srv.key"))
            jwks_srv.socket = ssl_ctx.wrap_socket(jwks_srv.socket, server_side=True)
            mcp_srv = HTTPServer(("127.0.0.1", mcp_port), McpEcho)
            broker_srv = HTTPServer(("127.0.0.1", broker_port), BrokerEcho)
            apps_login_srv = HTTPServer(("127.0.0.1", apps_login_port), AppsLoginEcho)
            for srv in (jwks_srv, mcp_srv, broker_srv, apps_login_srv):
                threading.Thread(target=srv.serve_forever, daemon=True).start()

            issuer = f"https://localhost:{jwks_port}/realms/nordwind"
            jwks_url = f"{issuer}/protocol/openid-connect/certs"

            # Render real Helm manifests for :8443 and :443.
            docs_8443 = _render_with_overlay(_sample_mcp_overlay(entry_port=8443, include_broker=True))
            docs_443 = _render_with_overlay(_sample_mcp_overlay(entry_port=None, include_broker=False))

            # 2. Prove private CA trust: HTTPS JWKS fetch FAILS without private CA and SUCCEEDS with private CA!
            ephemeral_mgmt = {"adminAddr": "127.0.0.1:0", "statsAddr": "127.0.0.1:0", "readinessAddr": "127.0.0.1:0"}
            cfg_remote_tls = {
                "config": ephemeral_mgmt,
                "binds": [{
                    "port": agw_port,
                    "listeners": [{
                        "protocol": "HTTP",
                        "routes": _translate_rendered_mcp_to_proxy_routes(
                            docs_8443, "alpha", issuer, {"url": jwks_url},
                            f"127.0.0.1:{mcp_port}", f"127.0.0.1:{broker_port}",
                        ),
                    }],
                }],
            }
            cfg_tls_path = tmp / "cfg-tls.json"
            cfg_tls_path.write_text(json.dumps(cfg_remote_tls), encoding="utf-8")
            os.chmod(cfg_tls_path, 0o644)

            no_ca = subprocess.run(
                ["docker", "run", "--rm", "--network", "host", "-v", f"{tmp}:/cfg:ro", img, "--validate-only", "-f", "/cfg/cfg-tls.json"],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(no_ca.returncode, 0, "private-CA HTTPS JWKS unexpectedly succeeded without CA trust")

            with_ca = subprocess.run(
                ["docker", "run", "--rm", "--network", "host", "-v", f"{tmp}:/cfg:ro", "-e", "SSL_CERT_FILE=/cfg/ca.crt",
                 img, "--validate-only", "-f", "/cfg/cfg-tls.json"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(with_ca.returncode, 0, f"private-CA HTTPS JWKS failed with CA trust: {with_ca.stdout}{with_ca.stderr}")
            self.assertGreaterEqual(jwks_state["fetches"], 1)

            # 3. Boot live agentgateway v1.7.0 (:8443 canonical origin with hot-reloadable JWKS snapshot, mirroring controller xDS).
            cfg_8443_path = tmp / "cfg-8443.json"

            def _write_8443_cfg(keys_list: list[dict]) -> None:
                mcp_listener_pol = _translate_rendered_listener_prerouting(docs_8443, "alpha")
                mcp_routes = _translate_rendered_mcp_to_proxy_routes(
                    docs_8443, "alpha", issuer, json.dumps({"keys": keys_list}),
                    f"127.0.0.1:{mcp_port}", f"127.0.0.1:{broker_port}",
                )
                apps_listener_pol, apps_routes = _translate_rendered_apps_to_proxy_routes(
                    docs_8443, "alpha", f"127.0.0.1:{apps_login_port}", f"127.0.0.1:{broker_port}",
                )
                wild_listener_pol, wild_routes = _translate_rendered_wildcard_apps_to_proxy(
                    docs_8443, f"127.0.0.1:{apps_login_port}",
                )
                wild_tls = {"cert": "/cfg/apps-wild.crt", "key": "/cfg/apps-wild.key"}
                cfg = {
                    "config": ephemeral_mgmt,
                    "frontendPolicies": _translate_rendered_access_log(docs_8443),
                    "binds": [
                        {
                            "port": agw_port,
                            "listeners": [{
                                "name": "mcp-alpha",
                                "protocol": "HTTP",
                                "policies": mcp_listener_pol,
                                "routes": mcp_routes,
                            }],
                        },
                        {
                            "port": agw_apps_port,
                            "listeners": [{
                                "name": "apps-alpha",
                                "protocol": "HTTP",
                                "policies": apps_listener_pol,
                                "routes": apps_routes,
                            }],
                        },
                        {
                            # Single shared HTTPS port carrying wildcard apps + exact apps-alpha + exact mcp-alpha behind
                            # one wildcard cert (*.apps.nordwind.example), proving live HTTP/2 & HTTP/1.1 421 Misdirected Request.
                            "port": agw_tls_port,
                            "listeners": [
                                {
                                    "name": "apps",
                                    "protocol": "HTTPS",
                                    "hostname": f"*.{APP_DOMAIN}",
                                    "tls": wild_tls,
                                    "policies": wild_listener_pol,
                                    "routes": wild_routes,
                                },
                                {
                                    "name": "apps-alpha-tls",
                                    "protocol": "HTTPS",
                                    "hostname": f"alpha.{APP_DOMAIN}",
                                    "tls": wild_tls,
                                    "policies": apps_listener_pol,
                                    "routes": apps_routes,
                                },
                                {
                                    "name": "mcp-alpha-tls",
                                    "protocol": "HTTPS",
                                    "hostname": f"alpha-mcp.{APP_DOMAIN}",
                                    "tls": wild_tls,
                                    "policies": mcp_listener_pol,
                                    "routes": mcp_routes,
                                },
                            ],
                        },
                    ],
                }
                cfg_8443_path.write_text(json.dumps(cfg), encoding="utf-8")
                os.chmod(cfg_8443_path, 0o644)

            _write_8443_cfg([k1_jwk])
            proc_8443 = subprocess.Popen(
                ["docker", "run", "--rm", "--network", "host", "--name", cname_8443, "-v", f"{tmp}:/cfg:ro", img, "-f", "/cfg/cfg-8443.json"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )

            # Also boot live :443 canonical origin instance to prove canonical port omission on 443!
            cfg_443_path = tmp / "cfg-443.json"
            cfg_443_path.write_text(json.dumps({
                "config": ephemeral_mgmt,
                "binds": [{
                    "port": agw_port_443,
                    "listeners": [{
                        "protocol": "HTTP",
                        "policies": _translate_rendered_listener_prerouting(docs_443, "alpha"),
                        "routes": _translate_rendered_mcp_to_proxy_routes(
                            docs_443, "alpha", issuer, json.dumps({"keys": [k1_jwk]}),
                            f"127.0.0.1:{mcp_port}", None, include_broken_missing_policy=False,
                        ),
                    }],
                }],
            }), encoding="utf-8")
            os.chmod(cfg_443_path, 0o644)
            proc_443 = subprocess.Popen(
                ["docker", "run", "--rm", "--network", "host", "--name", cname_443, "-v", f"{tmp}:/cfg:ro", img, "-f", "/cfg/cfg-443.json"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )

            for port, proc in ((agw_port, proc_8443), (agw_apps_port, proc_8443), (agw_tls_port, proc_8443), (agw_port_443, proc_443)):
                for _ in range(50):
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                            break
                    except OSError:
                        time.sleep(0.1)
                else:
                    logs = proc.stdout.read() if proc.stdout and proc.poll() is not None else ""
                    raise AssertionError(f"agentgateway failed to listen on port {port}: {logs}")

            def _req(port: int, host: str, path: str, method: str = "GET", headers: dict | None = None, body: bytes | None = None):
                hdrs = {"Host": host}
                if headers:
                    hdrs.update(headers)
                req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=hdrs, method=method, data=body)
                try:
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read().decode()
                except urllib.error.HTTPError as exc:
                    return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read().decode()

            host_8443 = f"alpha-mcp.{APP_DOMAIN}:8443"
            host_443 = f"alpha-mcp.{APP_DOMAIN}"

            # 4. Both RFC 9728 GET endpoints return distinct accurate per-path resource URIs (for BOTH :8443 and :443).
            st, hdrs, body = _req(agw_port, host_8443, "/.well-known/oauth-protected-resource")
            self.assertEqual(st, 200)
            self.assertEqual(hdrs.get("content-type"), "application/json")
            self.assertEqual(hdrs.get("cache-control"), "no-store")
            self.assertEqual(json.loads(body)["resource"], f"https://{host_8443}")

            st, hdrs, body = _req(agw_port, host_8443, "/.well-known/oauth-protected-resource/mcp")
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(body)["resource"], f"https://{host_8443}/mcp")

            st, _, body = _req(agw_port_443, host_443, "/.well-known/oauth-protected-resource")
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(body)["resource"], f"https://{host_443}")

            st, _, body = _req(agw_port_443, host_443, "/.well-known/oauth-protected-resource/mcp")
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(body)["resource"], f"https://{host_443}/mcp")

            # 5. Missing token -> 401 + RFC 9728 WWW-Authenticate with canonical external :port (both 8443 & 443);
            #    Exact /mcp match rejects /mcp/subpath and /mcp/client-registration (404, zero 404 PRM URL leak).
            st, hdrs, _ = _req(agw_port, host_8443, "/mcp")
            self.assertEqual(st, 401)
            self.assertEqual(hdrs.get("www-authenticate"), f'Bearer resource_metadata="https://{host_8443}/.well-known/oauth-protected-resource/mcp"')
            self.assertEqual(_req(agw_port, host_8443, "/mcp/extra")[0], 404)
            self.assertEqual(_req(agw_port, host_8443, "/mcp/client-registration")[0], 404)

            st, hdrs, _ = _req(agw_port_443, host_443, "/mcp")
            self.assertEqual(st, 401)
            self.assertEqual(hdrs.get("www-authenticate"), f'Bearer resource_metadata="https://{host_443}/.well-known/oauth-protected-resource/mcp"')

            now = int(time.time())
            tok_valid_k1 = _sign_jwt(k1_pem, "k1", {"iss": issuer, "aud": f"https://{host_8443}/mcp", "sub": "user-1", "exp": now + 300})
            tok_expired = _sign_jwt(k1_pem, "k1", {"iss": issuer, "aud": f"https://{host_8443}/mcp", "sub": "user-1", "exp": now - 120})
            tok_no_exp = _sign_jwt(k1_pem, "k1", {"iss": issuer, "aud": f"https://{host_8443}/mcp", "sub": "user-1"})
            tok_wrong_aud = _sign_jwt(k1_pem, "k1", {"iss": issuer, "aud": f"https://beta-mcp.{APP_DOMAIN}:8443/mcp", "sub": "user-1", "exp": now + 300})
            tok_root_aud = _sign_jwt(k1_pem, "k1", {"iss": issuer, "aud": f"https://{host_8443}", "sub": "user-1", "exp": now + 300})
            tok_wrong_iss = _sign_jwt(k1_pem, "k1", {"iss": "https://evil.example/realms/x", "aud": f"https://{host_8443}/mcp", "sub": "user-1", "exp": now + 300})

            # 6. Expired, missing-exp, wrong-audience (including root-only URI without /mcp), and wrong-issuer tokens all rejected (401); ZERO hits on app-mcp!
            for label, tok in (
                ("expired", tok_expired),
                ("no-exp", tok_no_exp),
                ("wrong-aud", tok_wrong_aud),
                ("root-aud-without-mcp", tok_root_aud),
                ("wrong-iss", tok_wrong_iss),
            ):
                with self.subTest(rejected_token=label):
                    st, _, _ = _req(agw_port, host_8443, "/mcp", headers={"Authorization": f"Bearer {tok}"})
                    self.assertEqual(st, 401, label)

            # 7. NEGATIVE TEST: missing/rejected route JWT policy fails closed (403) even with a validly signed Bearer JWT!
            st_no_tok, _, _ = _req(agw_port, f"broken-mcp.{APP_DOMAIN}:8443", "/mcp")
            st_with_tok, _, _ = _req(agw_port, f"broken-mcp.{APP_DOMAIN}:8443", "/mcp", headers={"Authorization": f"Bearer {tok_valid_k1}"})
            self.assertEqual(st_no_tok, 403)
            self.assertEqual(st_with_tok, 403)
            self.assertEqual(len(mcp_hits), 0, f"unauthenticated/unattached requests reached app-mcp: {mcp_hits}")

            # 8. Valid token -> 200, intact Authorization: Bearer forwarded to app-mcp, spoofed headers & ambient Cookie stripped, canonical host set!
            st, _, body = _req(agw_port, host_8443, "/mcp", headers={
                "Authorization": f"Bearer {tok_valid_k1}",
                "Cookie": "__Host-ws_app=browser-sess",
                "X-Forwarded-User": "spoofed-admin",
                "X-Forwarded-Access-Token": "spoofed-tok",
            })
            self.assertEqual(st, 200)
            echo = json.loads(body)
            self.assertEqual(echo["headers"].get("authorization"), f"Bearer {tok_valid_k1}")
            self.assertNotIn("cookie", echo["headers"])
            self.assertNotIn("x-forwarded-user", echo["headers"])
            self.assertNotIn("x-forwarded-access-token", echo["headers"])
            self.assertEqual(echo["headers"].get("x-forwarded-host"), host_8443)
            self.assertEqual(echo["headers"].get("x-forwarded-proto"), "https")

            # 9. Negative control proving default v1.7.0 behavior strips Authorization without backendAuth.passthrough!
            st, _, body = _req(agw_port, f"stripped-mcp.{APP_DOMAIN}:8443", "/mcp", headers={"Authorization": f"Bearer {tok_valid_k1}"})
            self.assertEqual(st, 200)
            self.assertNotIn("authorization", json.loads(body)["headers"])

            # 10. Live JWKS key rotation (k1 -> k2): k2 rejected before rotation, accepted after, revoked k1 rejected after!
            tok_k2 = _sign_jwt(k2_pem, "k2", {"iss": issuer, "aud": f"https://{host_8443}/mcp", "sub": "user-1", "exp": now + 300})
            self.assertEqual(_req(agw_port, host_8443, "/mcp", headers={"Authorization": f"Bearer {tok_k2}"})[0], 401)
            _write_8443_cfg([k2_jwk])
            rotated = False
            for _ in range(30):
                if _req(agw_port, host_8443, "/mcp", headers={"Authorization": f"Bearer {tok_k2}"})[0] == 200:
                    rotated = True
                    break
                time.sleep(0.2)
            self.assertTrue(rotated, "JWKS rotation to k2 did not take effect")
            self.assertEqual(_req(agw_port, host_8443, "/mcp", headers={"Authorization": f"Bearer {tok_valid_k1}"})[0], 401)

            # 11. Ticketed Non-Stream Intake Broker route: POST /uploads/<ticket>?sig=... strips Authorization/Proxy-Authorization/Cookie,
            #     GET /uploads/<ticket>, dot-segments, multi-segment traversal /uploads/a/b, and oversized > 10 MiB bodies are rejected!
            st, _, body = _req(
                agw_port, host_8443, "/uploads/tkt-0123456789?sig=query-secret-999", method="POST",
                headers={
                    "Authorization": f"Bearer {tok_k2}",
                    "Proxy-Authorization": "Basic dXNlcjpwYXNz",
                    "Cookie": "__Host-ws_app=secret",
                },
                body=b"%PDF-1.7 sample",
            )
            self.assertEqual(st, 200)
            up_echo = json.loads(body)
            self.assertNotIn("authorization", up_echo["headers"])
            self.assertNotIn("proxy-authorization", up_echo["headers"])
            self.assertNotIn("cookie", up_echo["headers"])
            self.assertEqual(up_echo["body_len"], len(b"%PDF-1.7 sample"))

            self.assertEqual(_req(agw_port, host_8443, "/uploads/tkt-0123456789", method="GET")[0], 404)
            self.assertEqual(_req(agw_port, host_8443, "/uploads/nested/path", method="POST", body=b"x")[0], 403)
            self.assertEqual(_req(agw_port, host_8443, "/uploads/.hidden", method="POST", body=b"x")[0], 403)
            # Oversized upload (> default 10 MiB FailClosed request buffer ceiling) must fail closed with 413
            # and never reach the intake broker backend.
            st_big, _, _ = _req(
                agw_port, host_8443, "/uploads/tkt-oversized", method="POST",
                body=b"A" * (10 * 1024 * 1024 + 1),
            )
            self.assertEqual(st_big, 413)

            # 12. Real Upgrade-header buffer-bypass attempts (BOTH UTF-8 `Upgrade: websocket` and non-UTF-8
            #     `Upgrade: \xff` via http.client so Connection: Upgrade is preserved):
            #     - On <= 10 MiB: PreRouting strips `upgrade` at raw HeaderName level (or CEL rejects 403), so
            #       ZERO `upgrade` header ever reaches intake-broker.
            #     - On > 10 MiB: MUST fail closed with 413 (or 403 for UTF-8) and ZERO hits on intake-broker!
            def _send_upgrade_upload(ticket: str, upg_val: str, payload: bytes) -> tuple[int, bytes]:
                conn_u = http.client.HTTPConnection("127.0.0.1", agw_port, timeout=10)
                try:
                    conn_u.putrequest("POST", f"/uploads/{ticket}", skip_host=True)
                    conn_u.putheader("Host", host_8443)
                    conn_u.putheader("Upgrade", upg_val)
                    conn_u.putheader("Connection", "Upgrade")
                    conn_u.putheader("Content-Length", str(len(payload)))
                    conn_u.endheaders()
                    for off in range(0, len(payload), 262144):
                        try:
                            conn_u.send(payload[off:off + 262144])
                        except (BrokenPipeError, ConnectionResetError):
                            break
                    resp_u = conn_u.getresponse()
                    return resp_u.status, resp_u.read()
                finally:
                    conn_u.close()

            for upg_ticket, upg_val in (
                ("tkt-upgrade-small", "websocket"),
                ("tkt-upgrade-nonutf8-small", "\xff"),
            ):
                st_u, raw_u = _send_upgrade_upload(upg_ticket, upg_val, b"small")
                self.assertIn(st_u, (200, 403), f"unexpected status {st_u} for small {upg_ticket}")
                if st_u == 200:
                    self.assertNotIn("upgrade", json.loads(raw_u.decode())["headers"], f"Upgrade header leaked to broker on {upg_ticket}")

            hits_before_oversized = len(broker_hits)
            st_u_big, _ = _send_upgrade_upload("tkt-upgrade-secret", "websocket", b"B" * (10 * 1024 * 1024 + 1))
            self.assertIn(st_u_big, (403, 413), f"UTF-8 Upgrade oversized upload was not blocked: {st_u_big}")
            st_u_nonutf8_big, _ = _send_upgrade_upload("tkt-upgrade-nonutf8-secret", "\xff", b"B" * (10 * 1024 * 1024 + 1))
            self.assertEqual(st_u_nonutf8_big, 413, f"non-UTF-8 Upgrade oversized upload bypassed 10 MiB buffer: {st_u_nonutf8_big}")
            self.assertEqual(len(broker_hits), hits_before_oversized, "oversized Upgrade uploads reached intake-broker")

            # 13. Transfer-Encoding: chunked > 10 MiB upload MUST fail closed with 413 (zero broker hits)!
            conn = http.client.HTTPConnection("127.0.0.1", agw_port, timeout=10)
            try:
                conn.putrequest("POST", "/uploads/tkt-chunked-secret", skip_host=True)
                conn.putheader("Host", host_8443)
                conn.putheader("Transfer-Encoding", "chunked")
                conn.endheaders()
                chunk = b"C" * (1024 * 1024)
                chunk_hdr = f"{len(chunk):x}\r\n".encode()
                for _ in range(11):
                    try:
                        conn.send(chunk_hdr + chunk + b"\r\n")
                    except OSError:
                        break
                try:
                    conn.send(b"0\r\n\r\n")
                except OSError:
                    pass
                resp_chunked = conn.getresponse()
                self.assertEqual(resp_chunked.status, 413)
                resp_chunked.read()
            finally:
                conn.close()
            self.assertEqual(len(broker_hits), hits_before_oversized, "oversized chunked upload reached intake-broker")

            # 14. Missing route-level `uploads` policy STILL strips credentials & enforces 413 via listener-level policies!
            st_fb, _, body_fb = _req(
                agw_port, f"broken-uploads-mcp.{APP_DOMAIN}:8443", "/uploads/tkt-fallback-secret", method="POST",
                headers={
                    "Authorization": f"Bearer {tok_k2}",
                    "Proxy-Authorization": "Basic dXNlcjpwYXNz",
                    "Cookie": "__Host-ws_app=secret",
                },
                body=b"small",
            )
            self.assertEqual(st_fb, 200)
            fb_echo = json.loads(body_fb)
            self.assertNotIn("authorization", fb_echo["headers"])
            self.assertNotIn("proxy-authorization", fb_echo["headers"])
            self.assertNotIn("cookie", fb_echo["headers"])
            hits_after_fb_small = len(broker_hits)
            st_fb_big, _, _ = _req(
                agw_port, f"broken-uploads-mcp.{APP_DOMAIN}:8443", "/uploads/tkt-fallback-big", method="POST",
                body=b"D" * (10 * 1024 * 1024 + 1),
            )
            self.assertEqual(st_fb_big, 413)
            self.assertEqual(len(broker_hits), hits_after_fb_small)

            # 14b. CLI Risk-1 route (POST /v1/cli/risk1/beginnen) + MCP/CLI /v1/uploads/* API routes on <stream>-mcp.<appDomain>.
            self.assertEqual(_req(agw_port, host_8443, "/v1/cli/risk1/beginnen", method="POST", body=b"{}")[0], 401)
            self.assertEqual(_req(agw_port, host_8443, "/v1/cli/risk1/beginnen", method="GET")[0], 404)
            self.assertEqual(_req(agw_port, host_8443, "/v1/cli/risk1/beginnen/extra", method="POST", body=b"{}")[0], 404)
            self.assertEqual(_req(agw_port, f"broken-mcp.{APP_DOMAIN}:8443", "/v1/cli/risk1/beginnen", method="POST", headers={"Authorization": f"Bearer {tok_k2}"}, body=b"{}")[0], 403)
            st_cli, _, body_cli = _req(
                agw_port, host_8443, "/v1/cli/risk1/beginnen", method="POST",
                headers={"Authorization": f"Bearer {tok_k2}", "X-Forwarded-User": "spoofed"},
                body=b'{"capability":"cap-1"}',
            )
            self.assertEqual(st_cli, 200)
            cli_echo = json.loads(body_cli)
            self.assertEqual(cli_echo["path"], "/v1/cli/risk1/beginnen")
            self.assertEqual(cli_echo["headers"].get("authorization"), f"Bearer {tok_k2}")
            self.assertNotIn("x-forwarded-user", cli_echo["headers"])

            self.assertEqual(_req(agw_port, host_8443, "/v1/uploads/tickets", method="POST", body=b"{}")[0], 401)
            self.assertEqual(_req(agw_port, host_8443, "/v1/uploads/up-1", method="DELETE", headers={"Authorization": f"Bearer {tok_k2}"})[0], 404)
            self.assertEqual(_req(agw_port, f"broken-mcp.{APP_DOMAIN}:8443", "/v1/uploads/tickets", method="POST", headers={"Authorization": f"Bearer {tok_k2}"}, body=b"{}")[0], 403)
            st_tkt, _, body_tkt = _req(
                agw_port, host_8443, "/v1/uploads/tickets", method="POST",
                headers={
                    "Authorization": f"Bearer {tok_k2}",
                    "Cookie": "__Host-ws_app=browser-sess",
                    "X-Forwarded-Access-Token": "spoofed",
                },
                body=b'{"name":"a.pdf"}',
            )
            self.assertEqual(st_tkt, 200)
            tkt_echo = json.loads(body_tkt)
            self.assertEqual(tkt_echo["path"], "/v1/uploads/tickets")
            self.assertEqual(tkt_echo["headers"].get("authorization"), f"Bearer {tok_k2}")
            self.assertNotIn("cookie", tkt_echo["headers"])
            self.assertNotIn("x-forwarded-access-token", tkt_echo["headers"])
            st_stat, _, body_stat = _req(
                agw_port, host_8443, "/v1/uploads/up-1/status", method="GET",
                headers={"Authorization": f"Bearer {tok_k2}"},
            )
            self.assertEqual(st_stat, 200)
            self.assertEqual(json.loads(body_stat)["path"], "/v1/uploads/up-1/status")

            # 14c. Same-origin First-Party Werkbank listener apps-alpha (alpha.<appDomain>:8443):
            #      - GET /oauth2/*, GET /ws (including WebSocket Upgrade), and POST /v1/uploads/tickets keep Cookie and route to apps-login.
            #      - POST /uploads/<ticket> routes directly to intake-broker stripping Cookie/Authorization/Proxy-Authorization.
            #      - GET /uploads/*, nested, dot, percent-encoded dot (%2e%2e), and Upgrade on /uploads/* fail closed 403 (ZERO hits on apps-login or intake-broker!).
            #      - Oversized > 10 MiB POST /uploads/* fails closed 413 (ZERO hits on intake-broker!).
            apps_host = f"alpha.{APP_DOMAIN}:8443"
            st_wb, _, body_wb = _req(
                agw_apps_port, apps_host, "/v1/uploads/tickets", method="POST",
                headers={
                    "Cookie": "__Host-ws_app=browser-sess",
                    "X-Forwarded-User": "spoofed-admin",
                    "X-Forwarded-Access-Token": "spoofed-tok",
                },
                body=b'{"name":"a.pdf"}',
            )
            self.assertEqual(st_wb, 200)
            wb_echo = json.loads(body_wb)
            self.assertEqual(wb_echo["headers"].get("cookie"), "__Host-ws_app=browser-sess")
            self.assertNotIn("x-forwarded-user", wb_echo["headers"])
            self.assertNotIn("x-forwarded-access-token", wb_echo["headers"])
            self.assertEqual(len(apps_login_hits), 1)

            # Verify Upgrade: websocket header is preserved on non-/uploads/ requests forwarded to apps-login
            # (not stripped as on /uploads/; the HTTP echo stub returns 200 rather than performing a 101 protocol switch).
            conn_ws = http.client.HTTPConnection("127.0.0.1", agw_apps_port, timeout=5)
            try:
                conn_ws.putrequest("GET", "/ws", skip_host=True)
                conn_ws.putheader("Host", apps_host)
                conn_ws.putheader("Upgrade", "websocket")
                conn_ws.putheader("Connection", "Upgrade")
                conn_ws.putheader("Cookie", "__Host-ws_app=browser-sess")
                conn_ws.endheaders()
                resp_ws = conn_ws.getresponse()
                ws_echo = json.loads(resp_ws.read().decode())
                self.assertEqual(resp_ws.status, 200)
                self.assertEqual(ws_echo["headers"].get("upgrade"), "websocket")
                self.assertEqual(ws_echo["headers"].get("cookie"), "__Host-ws_app=browser-sess")
            finally:
                conn_ws.close()

            # Nested app path containing /uploads/ as a non-leading segment (e.g. /media/uploads/a.png) MUST pass through
            # to apps-login with Cookie intact (not blocked by the ^/uploads/ prefix guard!).
            st_media, _, body_media = _req(
                agw_apps_port, apps_host, "/media/uploads/a.png", method="GET",
                headers={"Cookie": "__Host-ws_app=browser-sess"},
            )
            self.assertEqual(st_media, 200)
            media_echo = json.loads(body_media)
            self.assertEqual(media_echo["path"], "/media/uploads/a.png")
            self.assertEqual(media_echo["headers"].get("cookie"), "__Host-ws_app=browser-sess")

            hits_apps_before = len(apps_login_hits)
            st_wb_up, _, body_wb_up = _req(
                agw_apps_port, apps_host, "/uploads/tkt-werkbank-secret?tok=wb-999", method="POST",
                headers={
                    "Cookie": "__Host-ws_app=browser-sess",
                    "Authorization": f"Bearer {tok_k2}",
                    "Proxy-Authorization": "Basic dXNlcjpwYXNz",
                },
                body=b"%PDF-1.7 werkbank",
            )
            self.assertEqual(st_wb_up, 200)
            wb_up_echo = json.loads(body_wb_up)
            self.assertNotIn("cookie", wb_up_echo["headers"])
            self.assertNotIn("authorization", wb_up_echo["headers"])
            self.assertNotIn("proxy-authorization", wb_up_echo["headers"])
            self.assertEqual(len(apps_login_hits), hits_apps_before)

            hits_broker_before_wb_neg = len(broker_hits)
            self.assertEqual(_req(agw_apps_port, apps_host, "/uploads/tkt-werkbank-get", method="GET")[0], 403)
            self.assertEqual(_req(agw_apps_port, apps_host, "/uploads/nested/path", method="POST", body=b"x")[0], 403)
            self.assertEqual(_req(agw_apps_port, apps_host, "/uploads/.hidden", method="POST", body=b"x")[0], 403)
            self.assertEqual(_req(agw_apps_port, apps_host, "/uploads/%2e%2e", method="POST", body=b"x")[0], 403)
            self.assertEqual(_req(agw_port, host_8443, "/uploads/%2e%2e", method="POST", body=b"x")[0], 403)
            # Non-canonical / case-variant / traversal upload paths MUST fail closed with exact status codes (zero apps-login
            # or intake-broker hits, and redacted to /uploads/<redacted> in stdout access logs).
            for raw_smug, want_mcp_st in (
                ("/x/../uploads/tkt-trav-secret", 404),
                ("//uploads/tkt-dblslash-secret", 404),
                ("/UPLOADS/tkt-upper-secret", 404),
                ("/v1/uploads/../uploads/tkt-v1trav-secret", 403),
            ):
                st_smug_wb, _, _ = _req(agw_apps_port, apps_host, raw_smug, method="POST", body=b"x")
                self.assertEqual(st_smug_wb, 403, f"expected 403 on apps-alpha for {raw_smug}, got {st_smug_wb}")
                st_smug_mcp, _, _ = _req(agw_port, host_8443, raw_smug, method="POST", headers={"Authorization": f"Bearer {tok_k2}"}, body=b"x")
                self.assertEqual(st_smug_mcp, want_mcp_st, f"expected {want_mcp_st} on mcp-alpha for {raw_smug}, got {st_smug_mcp}")
            # Explicit Upgrade on /uploads/ rejected with 403 on apps-alpha (zero leak to apps-login or intake-broker).
            conn_wbu = http.client.HTTPConnection("127.0.0.1", agw_apps_port, timeout=5)
            try:
                conn_wbu.putrequest("POST", "/uploads/tkt-wb-upgrade", skip_host=True)
                conn_wbu.putheader("Host", apps_host)
                conn_wbu.putheader("Upgrade", "websocket")
                conn_wbu.putheader("Connection", "Upgrade")
                conn_wbu.putheader("Content-Length", "5")
                conn_wbu.endheaders()
                conn_wbu.send(b"small")
                resp_wbu = conn_wbu.getresponse()
                resp_wbu.read()
                self.assertEqual(resp_wbu.status, 403)
            finally:
                conn_wbu.close()
            st_wb_big, _, _ = _req(agw_apps_port, apps_host, "/uploads/tkt-werkbank-big", method="POST", body=b"E" * (10 * 1024 * 1024 + 1))
            self.assertEqual(st_wb_big, 413)
            self.assertEqual(len(apps_login_hits), hits_apps_before, "rejected/smuggled Werkbank /uploads/ leaked into apps-login!")
            self.assertEqual(len(broker_hits), hits_broker_before_wb_neg, "rejected/smuggled Werkbank /uploads/ reached intake-broker!")

            # 14d. Single-port HTTPS multi-listener HTTP/2 & HTTP/1.1 connection-coalescing proof (apps + apps-alpha + mcp-alpha
            #      sharing one *.apps.nordwind.example wildcard certificate):
            #      - Matching SNI + Host routes cleanly (200) to the right listener.
            #      - Cross-listener SNI != Host returns 421 Misdirected Request in ALL four directions on BOTH HTTP/2 and HTTP/1.1,
            #        with ZERO requests reaching apps-login or intake-broker!
            #      - Wildcard apps listener denies /uploads/* (403) even for a non-MCP Stream (beta.<appDomain>).
            def _curl_tls(
                http_flag: str,
                sni: str,
                req_host: str,
                method: str,
                path: str,
                body: str | None = None,
                extra_headers: list[str] | None = None,
            ) -> tuple[int, str]:
                cmd = [
                    "curl", "-sS", "-k", http_flag, "-w", "\n%{http_code}", "-X", method,
                    "--connect-to", f"{sni}:{agw_tls_port}:127.0.0.1:{agw_tls_port}",
                    "-H", f"Host: {req_host}",
                ]
                for h in (extra_headers or []):
                    cmd += ["-H", h]
                if body is not None:
                    cmd += ["--data-binary", body]
                cmd.append(f"https://{sni}:{agw_tls_port}{path}")
                res = subprocess.run(cmd, capture_output=True, text=True, check=True)
                lines = res.stdout.rsplit("\n", 1)
                return int(lines[-1].strip()), lines[0]

            for hflag in ("--http2", "--http1.1"):
                st_ok_a, body_ok_a = _curl_tls(hflag, f"alpha.{APP_DOMAIN}", f"alpha.{APP_DOMAIN}", "POST", "/uploads/tkt-tls-ok", "ok")
                self.assertEqual(st_ok_a, 200, (hflag, body_ok_a))
                st_ok_b, body_ok_b = _curl_tls(hflag, f"beta.{APP_DOMAIN}", f"beta.{APP_DOMAIN}", "GET", "/")
                self.assertEqual(st_ok_b, 200, (hflag, body_ok_b))
                # Nested /media/uploads/a.png on wildcard apps listener (beta) reaches apps-login with Cookie intact!
                st_med_b, body_med_b = _curl_tls(
                    hflag, f"beta.{APP_DOMAIN}", f"beta.{APP_DOMAIN}", "GET", "/media/uploads/a.png",
                    extra_headers=["Cookie: __Host-ws_app=browser-sess"],
                )
                self.assertEqual(st_med_b, 200, (hflag, body_med_b))
                self.assertEqual(json.loads(body_med_b)["headers"].get("cookie"), "__Host-ws_app=browser-sess")

            hits_apps_coal = len(apps_login_hits)
            hits_broker_coal = len(broker_hits)
            for hflag, tag in (("--http2", "h2"), ("--http1.1", "h11")):
                # beta (wildcard apps) SNI coalescing alpha POST /uploads/ -> MUST 421 (NEVER apps-login OAuth redirect!).
                self.assertEqual(_curl_tls(hflag, f"beta.{APP_DOMAIN}", f"alpha.{APP_DOMAIN}", "POST", f"/uploads/tkt-{tag}-coal-secret", "x")[0], 421, hflag)
                # alpha (exact apps-alpha) SNI coalescing beta GET / -> MUST 421 (NEVER 404 breaking sibling Streams!).
                self.assertEqual(_curl_tls(hflag, f"alpha.{APP_DOMAIN}", f"beta.{APP_DOMAIN}", "GET", "/")[0], 421, hflag)
                # alpha-mcp SNI <-> alpha Host in both directions -> MUST 421!
                self.assertEqual(_curl_tls(hflag, f"alpha-mcp.{APP_DOMAIN}", f"alpha.{APP_DOMAIN}", "POST", f"/uploads/tkt-{tag}-mcp-coal-secret", "x")[0], 421, hflag)
                self.assertEqual(_curl_tls(hflag, f"alpha.{APP_DOMAIN}", f"alpha-mcp.{APP_DOMAIN}", "POST", f"/uploads/tkt-{tag}-rev-coal-secret", "x")[0], 421, hflag)
                # Wildcard apps listener belt-and-suspenders guard denies /uploads/* on non-MCP Stream beta (403, ZERO apps-login hits!).
                self.assertEqual(_curl_tls(hflag, f"beta.{APP_DOMAIN}", f"beta.{APP_DOMAIN}", "POST", f"/uploads/tkt-{tag}-beta-wild-secret", "x")[0], 403, hflag)
            self.assertEqual(len(apps_login_hits), hits_apps_coal, "coalesced or wildcard /uploads/ leaked into apps-login!")
            self.assertEqual(len(broker_hits), hits_broker_coal, "coalesced /uploads/ reached intake-broker!")

            # 15. Stop proxy and inspect stdout access logs: MUST contain redacted upload and non-canonical markers and ZERO raw tickets or query strings!
            subprocess.run(["docker", "stop", "-t", "2", cname_8443], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            agw_logs = proc_8443.stdout.read() if proc_8443.stdout is not None else ""
            self.assertIn("/uploads/<redacted>", agw_logs, f"expected redacted upload path in access logs:\n{agw_logs}")
            self.assertIn("<noncanonical>", agw_logs, f"expected noncanonical redaction marker in access logs:\n{agw_logs}")
            for secret_marker in (
                "tkt-0123456789",
                "query-secret-999",
                "tkt-oversized",
                "tkt-upgrade-small",
                "tkt-upgrade-nonutf8-small",
                "tkt-upgrade-secret",
                "tkt-upgrade-nonutf8-secret",
                "tkt-chunked-secret",
                "tkt-fallback-secret",
                "tkt-fallback-big",
                "tkt-werkbank-secret",
                "wb-999",
                "tkt-werkbank-get",
                "tkt-werkbank-big",
                "tkt-wb-upgrade",
                "tkt-trav-secret",
                "tkt-dblslash-secret",
                "tkt-upper-secret",
                "tkt-v1trav-secret",
                "tkt-tls-ok",
                "tkt-h2-coal-secret",
                "tkt-h11-coal-secret",
                "tkt-h2-mcp-coal-secret",
                "tkt-h11-mcp-coal-secret",
                "tkt-h2-rev-coal-secret",
                "tkt-h11-rev-coal-secret",
                "tkt-h2-beta-wild-secret",
                "tkt-h11-beta-wild-secret",
            ):
                self.assertNotIn(secret_marker, agw_logs, f"raw upload ticket/query {secret_marker!r} leaked in access logs!")
        finally:
            for cname in (cname_8443, cname_443):
                subprocess.run(["docker", "rm", "-f", cname], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for p in (proc_8443, proc_443):
                if p is not None:
                    try:
                        p.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        p.kill()
                    if p.stdout is not None:
                        p.stdout.close()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
