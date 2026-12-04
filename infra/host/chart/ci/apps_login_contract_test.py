#!/usr/bin/env python3
"""Contract of a Stream's application path between the layer and this base (docs/SPEC.md 4.4, issue #103).

Renders the layer's boundary chart at the pin (layer-contract/, files of nexus-workspaces charts/boundary at the commit of
PIN.json, checked by sha256) for a Stream with one application, with the installation.yaml this base generates
(infra/installation/golden), beside the host chart and the zentrale chart. Every cross-namespace egress peer of the
login proxy and of the entry proxy must be admitted by an ingress policy on the other side, or the hop is dead on an
installation although each repository's own render looks right.
"""

import copy
import hashlib
import json
import pathlib
import subprocess
import tempfile
import unittest

import yaml

from connect_test import HOST_VALUES, MANIFEST, ROOT, admitting_listeners, by_id, render_helm, tool_bin

HERE = pathlib.Path(__file__).resolve().parent
CONTRACT = HERE / "layer-contract"
INSTALLATION_GOLDEN = ROOT / "infra/installation/golden/nordwind.installation.yaml"
INSTALLATION_SCHEMA = ROOT / "infra/installation/schema/installation.schema.json"
STREAM_SCHEMA = CONTRACT / "stream.schema.json"
APP_DOMAIN = "apps.nordwind.example"
STREAM_SCHEMA_DEFAULTS = {"modelTokensPerDay": 0, "offers": [], "reaches": []}
CORE_INSTALLATION_BLOCK = {
    "kernel": {
        "service": "core/nexus-kernel-node",
        "port": 8443,
        "podSelector": {
            "app.kubernetes.io/name": "nexus-kernel",
            "app.kubernetes.io/instance": "nexus-kernel",
            "app.kubernetes.io/component": "node",
        },
    },
    "gateway": {
        "service": "core-gateway/model-gateway",
        "port": 8443,
        "podSelector": {"gateway.networking.k8s.io/gateway-name": "model-gateway"},
        "gatewayName": "model-gateway",
        "hostedBackend": "hosted-models",
        "selfHostedBackend": "self-hosted-models",
        "identityBackend": "identity-token-endpoint",
        "identityTokenPath": "/realms/nordwind/protocol/openid-connect/token",
        "internalGatewayName": "model-gateway-internal",
        "internalPort": 9443,
        "tokenLimitService": {"name": "gateway-ratelimit", "port": 8081, "domain": "workspace-tokens"},
    },
    "telemetry": {
        "service": "observability/otel-collector",
        "port": 4320,
        "podSelector": {"app.kubernetes.io/name": "otel-collector"},
    },
    "trustDomain": "nordwind.example.org",
    "kernelAudience": "nexus-kernel",
    "kernelSpiffeId": "spiffe://nordwind.example.org/core/kernel",
    "controllerSpiffeId": "spiffe://nordwind.example.org/core/workspace-controller",
    "spiffeTrustBundleConfigMap": "spire/spire-bundle",
    "metricsQuery": "https://mimir.observability.svc.cluster.local:9009/prometheus/api/v1/query",
    "usageKinds": {
        "cpu": {"name": "workspace-cpu", "unit": "mcpu-s"},
        "memory": {"name": "workspace-memory", "unit": "mib-s"},
        "storage": {"name": "workspace-storage", "unit": "gib-h"},
        "ownNode": {"name": "workspace-own-node", "unit": "node-s"},
    },
}
STREAM = {
    "name": "probe", "lifecycle": "active", "size": "small", "pool": "shared", "runtime": "default", "access": "admin",
    "usesKernel": False, "dataClass": "normal", "ring": 0,
    "applications": [{"namespace": "web", "service": "echo", "port": 8080, "path": "/"}], "applicationRoles": ["admin"],
}
TERMINAL_STREAM = {
    "name": "probe", "lifecycle": "active", "size": "small", "pool": "shared", "runtime": "default", "access": "admin",
    "usesKernel": False, "dataClass": "normal", "ring": 0,
    "applications": [{"namespace": "web", "service": "echo", "port": 8080, "path": "/"}],
    "applicationRoles": ["admin", "developer"],
    "terminal": {
        "namespace": "terminal-workbench",
        "service": "terminal-broker",
        "port": 7681,
        "path": "/terminal/",
        "roles": ["developer"],
        "allowNativeAttach": True,
    },
}
TERMINAL_ONLY_STREAM = {
    "name": "probe", "lifecycle": "active", "size": "small", "pool": "shared", "runtime": "default", "access": "admin",
    "usesKernel": False, "dataClass": "normal", "ring": 0,
    "terminal": {
        "namespace": "terminal-workbench",
        "service": "terminal-broker",
        "port": 7681,
        "path": "/terminal/",
        "roles": ["developer"],
        "allowNativeAttach": False,
    },
}
TERMINAL_DESKTOP_STREAM = {
    **STREAM_SCHEMA_DEFAULTS,
    **TERMINAL_STREAM,
    "terminal": {
        **TERMINAL_STREAM["terminal"],
        "desktop": {"enabled": True},
    },
}
TERMINAL_DESKTOP_CUSTOM_STREAM = {
    **STREAM_SCHEMA_DEFAULTS,
    "name": "probe", "lifecycle": "active", "size": "small", "pool": "shared", "runtime": "sandboxed", "access": "admin",
    "usesKernel": False, "dataClass": "normal", "ring": 0,
    "terminal": {
        "namespace": "terminal-workbench",
        "service": "terminal-broker",
        "port": 7681,
        "path": "/terminal/",
        "roles": ["developer"],
        "allowNativeAttach": False,
        "desktop": {
            "enabled": True,
            "path": "/ide-desktop/",
            "codexMode": "tab",
            "storageMode": "browser-cache",
            "routingJudge": "gateway-systemone",
            "workVolume": {"mode": "persistent-per-user", "size": "20Gi"},
        },
    },
}
POLICY = "NetworkPolicy"


def verify_pinned_stream_schema(pin, schema_path=STREAM_SCHEMA):
    entry = (pin.get("schemas") or {}).get("stream.schema.json")
    assert isinstance(entry, dict), "layer-contract PIN.json missing schemas['stream.schema.json']"
    assert entry.get("path") == "schemas/stream.schema.json", f"unexpected stream schema path {entry.get('path')!r}"
    actual = hashlib.sha256(pathlib.Path(schema_path).read_bytes()).hexdigest()
    assert actual == entry.get("sha256"), f"layer-contract stream.schema.json: sha256 {actual} differs from PIN.json"
    return pathlib.Path(schema_path)


def jv_validate(schema_path, doc):
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
        yaml.safe_dump(doc, f, sort_keys=False)
        f.flush()
        proc = subprocess.run([tool_bin("jv"), str(schema_path), f.name], check=False, capture_output=True, text=True)
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def _materialize_layer_chart(tmp):
    pin = json.loads((CONTRACT / "PIN.json").read_text(encoding="utf-8"))
    chart = pathlib.Path(tmp) / "boundary"
    (chart / "templates").mkdir(parents=True, exist_ok=True)
    for rel, sha in pin["files"].items():
        src = (CONTRACT / rel).resolve()
        assert src.is_relative_to(CONTRACT.resolve()), f"layer-contract path escapes contract dir: {rel!r}"
        raw = src.read_bytes()
        assert hashlib.sha256(raw).hexdigest() == sha, f"layer-contract {rel}: sha256 differs from PIN.json"
        dst = (chart / ("Chart.yaml" if rel == "Chart.yaml.pinned" else rel)).resolve()
        assert dst.is_relative_to(chart.resolve()), f"layer-contract path escapes chart dir: {rel!r}"
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(raw)
    verify_pinned_stream_schema(pin)
    return pin, chart


def _layer_values(stream, *, with_core=False):
    installation = yaml.safe_load(INSTALLATION_GOLDEN.read_text(encoding="utf-8"))["installation"]
    installation["entry"]["appDomain"] = APP_DOMAIN
    if with_core:
        installation["core"] = copy.deepcopy(CORE_INSTALLATION_BLOCK)
    return {
        "schema": "workspaces/v1", "installation": installation, "stream": stream,
        "loginProxyImage": "999988887777.dkr.ecr.eu-central-1.amazonaws.com/nordwind/spiegel/quay.io/oauth2-proxy/oauth2-proxy@sha256:" + "a" * 64,
    }


def helm_template(chart, namespace, values):
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
        yaml.safe_dump(values, f)
        f.flush()
        out = subprocess.run([tool_bin("helm"), "template", "t", str(chart), "--namespace", namespace, "-f", f.name],
                             check=True, capture_output=True, text=True).stdout
    return [d for d in yaml.safe_load_all(out) if isinstance(d, dict) and d.get("kind")]


def layer_render(tmp, stream=STREAM, *, with_core=False):
    pin, chart = _materialize_layer_chart(tmp)
    return pin, helm_template(chart, "argocd", _layer_values(stream, with_core=with_core))


def layer_render_result(tmp, stream, *, with_core=False):
    _, chart = _materialize_layer_chart(tmp)
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
        yaml.safe_dump(_layer_values(stream, with_core=with_core), f)
        f.flush()
        return subprocess.run(
            [tool_bin("helm"), "template", "t", str(chart), "--namespace", "argocd", "-f", f.name],
            check=False, capture_output=True, text=True,
        )


def base_render(applications):
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
        yaml.safe_dump({"spec": {"eintritt": {"appDomain": APP_DOMAIN}}}, f)
        f.flush()
        host = render_helm(MANIFEST, HOST_VALUES, f.name)
    values = yaml.safe_load((ROOT / "infra/zentrale/ci/nordwind-values.yaml").read_text(encoding="utf-8"))
    values["applicationsEnabled"] = applications
    zentrale = helm_template(ROOT / "infra/zentrale", "zentrale", values)
    for d in zentrale:
        d["metadata"].setdefault("namespace", "zentrale")
    return host + zentrale


def matches(selector, labels):
    """Kubernetes label selector semantics: matchLabels and matchExpressions; {} matches everything."""
    selector = selector or {}
    if any(labels.get(k) != str(v) for k, v in (selector.get("matchLabels") or {}).items()):
        return False
    for e in selector.get("matchExpressions") or []:
        has, value, op = e["key"] in labels, labels.get(e["key"]), e["operator"]
        assert op in ("In", "NotIn", "Exists", "DoesNotExist"), f"unsupported label selector operator {op!r}"
        if (op == "Exists" and not has) or (op == "DoesNotExist" and has) or (op == "In" and value not in e["values"]) \
                or (op == "NotIn" and has and value in e["values"]):
            return False
    return True


def ports_cover(ports, port):
    """Kubernetes NetworkPolicyPort semantics for TCP: omitted/empty ports or protocol-only entry matches all TCP ports."""
    if not ports:
        return True
    for p in ports:
        if (p.get("protocol") or "TCP") != "TCP":
            continue
        p_port = p.get("port")
        if p_port is None:
            return True
        assert not isinstance(p_port, str), f"named NetworkPolicy port {p_port!r} is unsupported by offline evaluator"
        end_port = p.get("endPort")
        if end_port is not None:
            assert not isinstance(end_port, str), f"named NetworkPolicy endPort {end_port!r} is unsupported by offline evaluator"
            if p_port <= port <= end_port:
                return True
        elif p_port == port:
            return True
    return False


def peers(peer_list, policy_ns, namespaces, pods):
    """Kubernetes NetworkPolicyPeer list semantics: omitted/empty matches all pods; ipBlocks select no cluster pods."""
    if not peer_list:
        return set(pods)
    out = set()
    for peer in peer_list:
        if "ipBlock" in peer:
            continue
        nss = [n for n, labels in namespaces.items() if matches(peer["namespaceSelector"], labels)] \
            if "namespaceSelector" in peer else [policy_ns]
        out |= {(ns, name) for (ns, name), labels in pods.items() if ns in nss and matches(peer.get("podSelector"), labels)}
    return out


def policies_selecting(docs, kind_type, ns, labels):
    def types(spec):
        return spec.get("policyTypes") or (["Ingress"] + (["Egress"] if spec.get("egress") else []))
    return [d for d in docs if d["kind"] == POLICY and d["metadata"].get("namespace") == ns
            and kind_type in types(d["spec"]) and matches(d["spec"]["podSelector"], labels)]


def ingress_admits(docs, namespaces, pods, src, dst, port):
    """Evaluate Kubernetes NetworkPolicy Ingress rules on dst for TCP traffic from src on port."""
    dst_ns = dst[0]
    ingress = policies_selecting(docs, "Ingress", dst_ns, pods[dst])
    return (not ingress) or any(
        src in peers(r.get("from"), dst_ns, namespaces, pods) and ports_cover(r.get("ports"), port)
        for p in ingress for r in p["spec"].get("ingress") or []
    )


def dead_hops(docs, namespaces, pods, sources):
    """Each cross-namespace egress (source, target, port) that no ingress policy on the target's side admits."""
    checked, dead = set(), []
    for src in sources:
        src_ns, _ = src
        for pol in policies_selecting(docs, "Egress", src_ns, pods[src]):
            for rule in pol["spec"].get("egress") or []:
                for dst in peers(rule.get("to"), src_ns, namespaces, pods):
                    if dst[0] == src_ns:
                        continue
                    assert rule.get("ports"), f"cross-namespace egress rule without ports in {pol['metadata']['name']}"
                    for port in [p["port"] for p in rule["ports"] if (p.get("protocol") or "TCP") == "TCP"]:
                        checked.add((src, dst, port))
                        if not ingress_admits(docs, namespaces, pods, src, dst, port):
                            dead.append(f"{src[0]}/{src[1]} -> {dst[0]}/{dst[1]}:{port} ({pol['metadata']['name']}) is admitted by no ingress policy")
    return checked, dead


def egress_admits(docs, namespaces, pods, src, dst, port):
    """Evaluate Kubernetes NetworkPolicy Egress rules on src for TCP traffic to dst on port."""
    src_ns = src[0]
    egress = policies_selecting(docs, "Egress", src_ns, pods[src])
    return (not egress) or any(
        dst in peers(r.get("to"), src_ns, namespaces, pods) and ports_cover(r.get("ports"), port)
        for p in egress for r in p["spec"].get("egress") or []
    )


def hop_allowed(docs, namespaces, pods, src, dst, port):
    """Evaluate Kubernetes NetworkPolicy semantics on both egress (src) and ingress (dst) for a single TCP hop."""
    return egress_admits(docs, namespaces, pods, src, dst, port) and ingress_admits(docs, namespaces, pods, src, dst, port)


class ApplicationPathContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            cls.pin, cls.layer = layer_render(tmp)

    def world(self, applications=True):
        docs = base_render(applications) + self.layer
        idx = by_id(self.layer)
        stream_ns = idx[("Namespace", None, "stream-probe")]
        namespaces = {n: {"kubernetes.io/metadata.name": n} for n in ("zentrale", "agentgateway-system", "kube-system", "argocd", "ws-ctrl")}
        namespaces["stream-probe"] = {**stream_ns["metadata"]["labels"], "kubernetes.io/metadata.name": "stream-probe"}
        keycloak = [d for d in docs if d["kind"] in ("Deployment", "StatefulSet") and d["metadata"]["namespace"] == "zentrale"
                    and d["spec"]["template"]["metadata"]["labels"].get("app.kubernetes.io/name") == "keycloak"]
        self.assertEqual(len(keycloak), 1)
        pods = {
            ("stream-probe", "apps-login"): idx[("Deployment", "stream-probe", "apps-login")]["spec"]["template"]["metadata"]["labels"],
            ("zentrale", "keycloak"): keycloak[0]["spec"]["template"]["metadata"]["labels"],
            # The agentgateway controller makes the proxy pods; the base selects them by this label (entry-proxy, installation.yaml).
            ("agentgateway-system", "entry"): {"gateway.networking.k8s.io/gateway-name": "entry"},
        }
        return docs, namespaces, pods

    def test_the_contract_files_are_the_layer_pin(self):
        layer_pin = json.loads((ROOT / "infra/installation/schema/PIN.json").read_text(encoding="utf-8"))
        self.assertEqual(self.pin["commit"], layer_pin["commit"], "raise layer-contract/ with infra/installation/schema/PIN.json")
        # charts/boundary 0.1.1 adds RP-Initiated Logout whitelist-domain matching installation.identity.issuer.
        idx = by_id(self.layer)
        args = idx[("Deployment", "stream-probe", "apps-login")]["spec"]["template"]["spec"]["containers"][0]["args"]
        self.assertIn("--whitelist-domain=keycloak.zentrale.svc.cluster.local:8443", args)

    def test_every_hop_of_an_application_request_is_admitted_on_both_sides(self):
        docs, namespaces, pods = self.world()
        checked, dead = dead_hops(docs, namespaces, pods, [("stream-probe", "apps-login"), ("agentgateway-system", "entry")])
        self.assertEqual(dead, [])
        self.assertIn((("stream-probe", "apps-login"), ("zentrale", "keycloak"), 8443), checked)
        self.assertIn((("agentgateway-system", "entry"), ("stream-probe", "apps-login"), 4180), checked)

    def test_without_app_domain_the_identity_service_admits_no_login_proxy(self):
        docs, namespaces, pods = self.world(applications=False)
        _, dead = dead_hops(docs, namespaces, pods, [("stream-probe", "apps-login")])
        self.assertEqual(len(dead), 1, dead)
        self.assertIn("-> zentrale/keycloak:8443", dead[0])

    def test_stage2_mcp_receiving_contract_and_isolated_confirmation_origin(self):
        """Pinned b7dbe6fd boundary chart renders isolated-confirmation-origin label, allow-app-mcp-ingress,
        and ReferenceGrant/allow-entry-mcp-backend matching Gateway/entry HTTPRoute/entry-mcp-probe with zero dead hops."""
        with tempfile.TemporaryDirectory() as tmp:
            _, mcp_layer = layer_render(tmp, {
                **STREAM,
                "isolatedConfirmationOrigin": True,
                "mcp": {"namespace": "mcp", "service": "mcp", "port": 8081},
            })
        l_idx = by_id(mcp_layer)
        ns_labels = l_idx[("Namespace", None, "stream-probe")]["metadata"]["labels"]
        self.assertEqual(ns_labels.get("ws.nordwind.example.org/isolated-confirmation-origin"), "true")
        self.assertEqual(ns_labels.get("ws.nordwind.example.org/mcp"), "true")
        self.assertNotIn(
            "ws.nordwind.example.org/isolated-confirmation-origin",
            by_id(self.layer)[("Namespace", None, "stream-probe")]["metadata"]["labels"],
        )

        rg = l_idx[("ReferenceGrant", "stream-probe", "allow-entry-mcp-backend")]
        self.assertEqual(rg["spec"]["from"], [{"group": "gateway.networking.k8s.io", "kind": "HTTPRoute", "namespace": "agentgateway-system"}])
        self.assertEqual(rg["spec"]["to"], [{"group": "", "kind": "Service", "name": "app-mcp"}])

        with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
            yaml.safe_dump({
                "spec": {
                    "identity": {"streams": ["probe"]},
                    "eintritt": {
                        "appDomain": APP_DOMAIN,
                        "mcp": {"streams": [{"name": "probe", "namespace": "mcp", "service": "app-mcp", "port": 8081}]},
                    },
                }
            }, f)
            f.flush()
            host = render_helm(MANIFEST, HOST_VALUES, f.name)
        z_vals = yaml.safe_load((ROOT / "infra/zentrale/ci/nordwind-values.yaml").read_text(encoding="utf-8"))
        z_vals["applicationsEnabled"] = True
        z_vals["mcpEnabled"] = True
        zentrale = helm_template(ROOT / "infra/zentrale", "zentrale", z_vals)
        for d in zentrale:
            d["metadata"].setdefault("namespace", "zentrale")
        docs = host + zentrale + mcp_layer

        h_idx = by_id(host)
        mcp_hr = h_idx[("HTTPRoute", "agentgateway-system", "entry-mcp-probe")]
        mcp_rule = next(r for r in mcp_hr["spec"]["rules"] if r["name"] == "mcp")
        self.assertEqual(mcp_rule["backendRefs"][0]["name"], rg["spec"]["to"][0]["name"])
        self.assertEqual(mcp_rule["backendRefs"][0]["namespace"], "stream-probe")

        namespaces = {n: {"kubernetes.io/metadata.name": n} for n in ("zentrale", "agentgateway-system", "kube-system", "argocd", "ws-ctrl")}
        namespaces["stream-probe"] = {**ns_labels, "kubernetes.io/metadata.name": "stream-probe"}
        keycloak = [d for d in docs if d["kind"] in ("Deployment", "StatefulSet") and d["metadata"]["namespace"] == "zentrale"
                    and d["spec"]["template"]["metadata"]["labels"].get("app.kubernetes.io/name") == "keycloak"]
        pods = {
            ("stream-probe", "apps-login"): l_idx[("Deployment", "stream-probe", "apps-login")]["spec"]["template"]["metadata"]["labels"],
            ("stream-probe", "app-mcp"): {"vcluster.loft.sh/managed-by": "vc-probe", "vcluster.loft.sh/namespace": "mcp"},
            ("zentrale", "keycloak"): keycloak[0]["spec"]["template"]["metadata"]["labels"],
            ("agentgateway-system", "entry"): {"gateway.networking.k8s.io/gateway-name": "entry"},
            ("agentgateway-system", "agentgateway"): {"app.kubernetes.io/name": "agentgateway"},
        }
        checked, dead = dead_hops(docs, namespaces, pods, [
            ("stream-probe", "apps-login"),
            ("agentgateway-system", "entry"),
            ("agentgateway-system", "agentgateway"),
        ])
        self.assertEqual(dead, [])
        self.assertIn((("agentgateway-system", "entry"), ("stream-probe", "app-mcp"), 8081), checked)
        self.assertIn((("agentgateway-system", "agentgateway"), ("zentrale", "keycloak"), 8443), checked)


class TerminalWorkbenchContract(unittest.TestCase):
    """Cross-repo contract checks for stream.terminal behind apps-login (SPEC 4.4, Issue #139)."""

    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            cls.pin, cls.combined = layer_render(tmp, TERMINAL_STREAM)
        with tempfile.TemporaryDirectory() as tmp:
            _, cls.terminal_only = layer_render(tmp, TERMINAL_ONLY_STREAM)
        cls.base_apps = base_render(applications=True)
        cls.base_no_apps = base_render(applications=False)

    def _world(self, layer_docs, *, applications=True):
        base = self.base_apps if applications else self.base_no_apps
        docs = base + layer_docs
        idx = by_id(layer_docs)
        stream_ns = idx[("Namespace", None, "stream-probe")]
        namespaces = {n: {"kubernetes.io/metadata.name": n} for n in ("zentrale", "agentgateway-system", "kube-system", "argocd", "ws-ctrl")}
        namespaces["stream-probe"] = {**stream_ns["metadata"]["labels"], "kubernetes.io/metadata.name": "stream-probe"}
        keycloak = [d for d in docs if d["kind"] in ("Deployment", "StatefulSet") and d["metadata"]["namespace"] == "zentrale"
                    and d["spec"]["template"]["metadata"]["labels"].get("app.kubernetes.io/name") == "keycloak"]
        self.assertEqual(len(keycloak), 1)
        pods = {
            ("stream-probe", "apps-login"): idx[("Deployment", "stream-probe", "apps-login")]["spec"]["template"]["metadata"]["labels"],
            ("zentrale", "keycloak"): keycloak[0]["spec"]["template"]["metadata"]["labels"],
            ("agentgateway-system", "entry"): {"gateway.networking.k8s.io/gateway-name": "entry"},
        }
        return docs, namespaces, pods

    def test_terminal_apps_login_websockets_route_and_header_spoof_stripping(self):
        idx = by_id(self.combined)
        args = idx[("Deployment", "stream-probe", "apps-login")]["spec"]["template"]["spec"]["containers"][0]["args"]
        for required_flag in (
            "--proxy-websockets=true",
            "--flush-interval=100ms",
            "--upstream-timeout=60s",
            "--upstream=http://app-terminal-broker.stream-probe.svc.cluster.local.:7681/terminal/",
            "--skip-auth-strip-headers=true",
            "--reverse-proxy=true",
            "--cookie-expire=15m",
            "--pass-authorization-header=false",
        ):
            self.assertIn(required_flag, args)
        self.assertEqual(
            [a for a in args if a.startswith("--skip-auth")],
            [
                "--skip-auth-strip-headers=true",
                "--skip-auth-route=GET=^/terminal/ws/attach/[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$",
            ],
        )

        # HTTPRoute routes /terminal/ to apps-login:4180 and strips X-Forwarded-Uri + X-Original-URL on every rule.
        route = idx[("HTTPRoute", "stream-probe", "apps-login")]
        rules = route["spec"]["rules"]
        paths = [r["matches"][0]["path"]["value"] for r in rules]
        self.assertEqual(paths, ["/oauth2/", "/", "/terminal/"])
        for rule in rules:
            self.assertEqual(rule["backendRefs"], [{"name": "apps-login", "port": 4180}])
            removed = [
                h for f in (rule.get("filters") or [])
                if f.get("type") == "RequestHeaderModifier"
                for h in (f.get("requestHeaderModifier", {}).get("remove") or [])
            ]
            self.assertIn("X-Forwarded-Uri", removed)
            self.assertIn("X-Original-URL", removed)

        # Host gateway PreRouting policy strips client-supplied identity & forwarding headers on the apps listener.
        base_idx = by_id(self.base_apps)
        hdr_policy = base_idx[("AgentgatewayPolicy", "agentgateway-system", "entry-apps-headers")]
        self.assertEqual(hdr_policy["spec"]["traffic"]["phase"], "PreRouting")
        gw_removed = set(hdr_policy["spec"]["traffic"]["transformation"]["request"]["remove"])
        for hdr in ("x-forwarded-uri", "x-forwarded-user", "x-forwarded-groups", "x-forwarded-email", "x-forwarded-preferred-username"):
            self.assertIn(hdr, gw_removed)

        # Namespace metadata marks stream.terminal and publishes terminal-json.
        ns_meta = idx[("Namespace", None, "stream-probe")]["metadata"]
        self.assertEqual(ns_meta["labels"]["ws.nordwind.example.org/terminal"], "true")
        t_json = json.loads(ns_meta["annotations"]["ws.nordwind.example.org/terminal-json"])
        self.assertEqual(t_json["path"], "/terminal/")
        self.assertEqual(t_json["service"], "terminal-broker")
        self.assertEqual(t_json["roles"], ["developer"])
        self.assertIs(t_json["allowNativeAttach"], True)

        # When allowNativeAttach: false (terminal-only fixture), --skip-auth-route is omitted while WS proxy and header guards stay enabled.
        idx_only = by_id(self.terminal_only)
        args_only = idx_only[("Deployment", "stream-probe", "apps-login")]["spec"]["template"]["spec"]["containers"][0]["args"]
        for required_flag in (
            "--proxy-websockets=true",
            "--upstream=http://app-terminal-broker.stream-probe.svc.cluster.local.:7681/terminal/",
            "--skip-auth-strip-headers=true",
            "--reverse-proxy=true",
            "--cookie-expire=15m",
            "--pass-authorization-header=false",
        ):
            self.assertIn(required_flag, args_only)
        self.assertEqual([a for a in args_only if a.startswith("--skip-auth")], ["--skip-auth-strip-headers=true"])
        rules_only = idx_only[("HTTPRoute", "stream-probe", "apps-login")]["spec"]["rules"]
        route_only_paths = [r["matches"][0]["path"]["value"] for r in rules_only]
        self.assertEqual(route_only_paths, ["/oauth2/", "/terminal/", "/"])
        self.assertEqual(rules_only[-1]["matches"][0]["path"], {"type": "Exact", "value": "/"})
        self.assertEqual(rules_only[-1]["filters"][0]["type"], "RequestRedirect")

    def test_terminal_cross_namespace_hops_admitted_for_combined_and_terminal_only_streams(self):
        for label, layer_docs in (("combined", self.combined), ("terminal-only", self.terminal_only)):
            with self.subTest(fixture=label):
                docs, namespaces, pods = self._world(layer_docs, applications=True)
                checked, dead = dead_hops(docs, namespaces, pods, [("stream-probe", "apps-login"), ("agentgateway-system", "entry")])
                self.assertEqual(dead, [], f"{label}: unexpected dead hops {dead}")
                self.assertIn((("stream-probe", "apps-login"), ("zentrale", "keycloak"), 8443), checked)
                self.assertIn((("agentgateway-system", "entry"), ("stream-probe", "apps-login"), 4180), checked)

                # Without applicationsEnabled on zentrale, apps-login -> keycloak:8443 must fail closed.
                docs_off, ns_off, pods_off = self._world(layer_docs, applications=False)
                _, dead_off = dead_hops(docs_off, ns_off, pods_off, [("stream-probe", "apps-login")])
                self.assertEqual(len(dead_off), 1, dead_off)
                self.assertIn("-> zentrale/keycloak:8443", dead_off[0])

    def test_terminal_networkpolicy_isolation_between_broker_sessions_workloads_and_control_plane(self):
        docs, namespaces, pods = self._world(self.combined, applications=True)
        idx = by_id(self.combined)

        # Verify broad Stream policies exclude terminal.namespace via NotIn.
        for pol_name in (
            "allow-workload-intra-stream",
            "allow-workload-to-control-plane",
            "allow-workload-from-control-plane",
        ):
            exprs = idx[(POLICY, "stream-probe", pol_name)]["spec"]["podSelector"].get("matchExpressions") or []
            self.assertTrue(
                any(e["key"] == "vcluster.loft.sh/namespace" and e["operator"] == "NotIn" and "terminal-workbench" in e["values"] for e in exprs),
                f"{pol_name} must exclude terminal-workbench: {exprs}",
            )
        cp_from = idx[(POLICY, "stream-probe", "allow-control-plane-ingress")]["spec"]["ingress"][0]["from"]
        self.assertTrue(
            any(
                "podSelector" in peer and (peer["podSelector"].get("matchLabels") or {}).get("vcluster.loft.sh/managed-by") == "vc-probe"
                and any(e["key"] == "vcluster.loft.sh/namespace" and e["operator"] == "NotIn" and "terminal-workbench" in e["values"]
                        for e in (peer["podSelector"].get("matchExpressions") or []))
                for peer in cp_from
            ),
            f"allow-control-plane-ingress must exclude terminal-workbench from broad workload rule: {cp_from}",
        )

        # Evaluate full egress + ingress NetworkPolicy semantics across all in-Stream pod classes.
        pods = {
            **pods,
            ("stream-probe", "vcluster"): {"app": "vcluster", "release": "vc-probe"},
            ("stream-probe", "broker"): {"vcluster.loft.sh/managed-by": "vc-probe", "vcluster.loft.sh/namespace": "terminal-workbench", "component": "terminal-broker"},
            ("stream-probe", "session-a"): {"vcluster.loft.sh/managed-by": "vc-probe", "vcluster.loft.sh/namespace": "terminal-workbench", "component": "terminal-session"},
            ("stream-probe", "session-b"): {"vcluster.loft.sh/managed-by": "vc-probe", "vcluster.loft.sh/namespace": "terminal-workbench", "component": "terminal-session"},
            ("stream-probe", "sibling-app"): {"vcluster.loft.sh/managed-by": "vc-probe", "vcluster.loft.sh/namespace": "web"},
            ("stream-probe", "spoof-apps-login"): {**pods[("stream-probe", "apps-login")], "vcluster.loft.sh/managed-by": "vc-probe", "vcluster.loft.sh/namespace": "web"},
        }

        # Explicitly admitted hops.
        for src, dst, port in (
            (("stream-probe", "apps-login"), ("stream-probe", "broker"), 7681),
            (("stream-probe", "broker"), ("stream-probe", "session-a"), 7682),
            (("stream-probe", "broker"), ("stream-probe", "vcluster"), 8443),
            (("stream-probe", "sibling-app"), ("stream-probe", "vcluster"), 8443),
        ):
            with self.subTest(allowed=f"{src[1]}->{dst[1]}:{port}"):
                self.assertTrue(hop_allowed(docs, namespaces, pods, src, dst, port))

        # Strictly denied hops: zero cross-session lateral ingress, zero session->K8s/apps-login/keycloak,
        # zero broker->keycloak, zero sibling bypass, zero vCluster-synced apps-login impersonation, exact ports only.
        for src, dst, port in (
            (("stream-probe", "session-a"), ("stream-probe", "session-b"), 7682),
            (("stream-probe", "session-a"), ("stream-probe", "broker"), 7681),
            (("stream-probe", "session-a"), ("stream-probe", "vcluster"), 8443),
            (("stream-probe", "session-a"), ("stream-probe", "apps-login"), 4180),
            (("stream-probe", "session-a"), ("zentrale", "keycloak"), 8443),
            (("stream-probe", "broker"), ("zentrale", "keycloak"), 8443),
            (("stream-probe", "sibling-app"), ("stream-probe", "broker"), 7681),
            (("stream-probe", "sibling-app"), ("stream-probe", "session-a"), 7682),
            (("stream-probe", "apps-login"), ("stream-probe", "session-a"), 7682),
            (("stream-probe", "broker"), ("stream-probe", "session-a"), 8080),
            (("stream-probe", "spoof-apps-login"), ("zentrale", "keycloak"), 8443),
        ):
            with self.subTest(denied=f"{src[1]}->{dst[1]}:{port}"):
                self.assertFalse(hop_allowed(docs, namespaces, pods, src, dst, port))

        # Directly exercise NetworkPolicy/zentrale-keycloak Ingress independently of source egress policies
        # (proving vcluster.loft.sh/managed-by: DoesNotExist and apps-login podSelector on both peers).
        self.assertTrue(ingress_admits(docs, namespaces, pods, ("stream-probe", "apps-login"), ("zentrale", "keycloak"), 8443))
        for src in (
            ("stream-probe", "spoof-apps-login"),
            ("stream-probe", "session-a"),
            ("stream-probe", "broker"),
        ):
            with self.subTest(keycloak_ingress_denied=src[1]):
                self.assertFalse(ingress_admits(docs, namespaces, pods, src, ("zentrale", "keycloak"), 8443))

        # Verify positive control + vCluster-synced apps-login spoof pod rejection on terminal-only Stream namespaces.
        docs_only, ns_only, pods_only = self._world(self.terminal_only, applications=True)
        pods_only = {
            **pods_only,
            ("stream-probe", "spoof-apps-login"): {**pods_only[("stream-probe", "apps-login")], "vcluster.loft.sh/managed-by": "vc-probe", "vcluster.loft.sh/namespace": "terminal-workbench"},
        }
        self.assertTrue(ingress_admits(docs_only, ns_only, pods_only, ("stream-probe", "apps-login"), ("zentrale", "keycloak"), 8443))
        self.assertFalse(ingress_admits(docs_only, ns_only, pods_only, ("stream-probe", "spoof-apps-login"), ("zentrale", "keycloak"), 8443))
        self.assertFalse(hop_allowed(docs_only, ns_only, pods_only, ("stream-probe", "spoof-apps-login"), ("zentrale", "keycloak"), 8443))

    def test_networkpolicy_evaluator_k8s_semantics(self):
        namespaces = {"ns": {"kubernetes.io/metadata.name": "ns"}}
        pods = {("ns", "a"): {"app": "a"}, ("ns", "b"): {"app": "b"}}
        # Omitted `from` matches all peers (a regression dropping `from:` must never falsely look blocked).
        open_from = [{"kind": POLICY, "metadata": {"namespace": "ns", "name": "p"},
                      "spec": {"podSelector": {"matchLabels": {"app": "b"}}, "policyTypes": ["Ingress"],
                               "ingress": [{"ports": [{"port": 7682}]}]}}]
        self.assertTrue(hop_allowed(open_from, namespaces, pods, ("ns", "a"), ("ns", "b"), 7682))
        self.assertFalse(hop_allowed(open_from, namespaces, pods, ("ns", "a"), ("ns", "b"), 7681))
        # endPort ranges, protocol-only / null-protocol entries, and fail-loud named ports + unknown operators.
        self.assertTrue(ports_cover([{"port": 7680, "endPort": 7685}], 7682))
        self.assertFalse(ports_cover([{"port": 7680, "endPort": 7685}], 7686))
        self.assertTrue(ports_cover([{"protocol": "TCP"}], 9999))
        self.assertTrue(ports_cover([{"protocol": None, "port": 7682}], 7682))
        self.assertFalse(ports_cover([{"protocol": "UDP"}], 9999))
        with self.assertRaises(AssertionError):
            ports_cover([{"port": "http"}], 80)
        with self.assertRaises(AssertionError):
            matches({"matchExpressions": [{"key": "a", "operator": "Gt", "values": ["1"]}]}, {"a": "2"})
        # Omitted policyTypes infers Egress only when egress is non-empty.
        empty_egress = [{"kind": POLICY, "metadata": {"namespace": "ns", "name": "p"},
                         "spec": {"podSelector": {"matchLabels": {"app": "a"}}, "egress": []}}]
        self.assertEqual(policies_selecting(empty_egress, "Egress", "ns", pods[("ns", "a")]), [])
        nonempty_egress = [{"kind": POLICY, "metadata": {"namespace": "ns", "name": "p"},
                            "spec": {"podSelector": {"matchLabels": {"app": "a"}}, "egress": [{}]}}]
        self.assertEqual(len(policies_selecting(nonempty_egress, "Egress", "ns", pods[("ns", "a")])), 1)

    def test_terminal_mutually_exclusive_with_isolated_confirmation_origin_and_push_broker(self):
        with tempfile.TemporaryDirectory() as tmp:
            iso_stream = {**TERMINAL_STREAM, "isolatedConfirmationOrigin": True}
            proc = layer_render_result(tmp, iso_stream)
            self.assertNotEqual(proc.returncode, 0, "stream.terminal + isolatedConfirmationOrigin: true must fail closed (W5)")
            self.assertIn("stream.terminal is forbidden when stream.isolatedConfirmationOrigin is true", proc.stderr)

            pb_stream = {
                "name": "probe",
                "ring": 0,
                "size": "small",
                "pool": "shared",
                "runtime": "sandboxed",
                "access": "admin",
                "usesKernel": False,
                "modelTokensPerDay": 0,
                "offers": [],
                "reaches": [],
                "pushBroker": {
                    "zeroEgress": True,
                    "ingressPort": 8443,
                    "allowedCallerNamespace": "broker-ns",
                    "allowedCallerPodSelector": {"app.kubernetes.io/name": "push-broker"},
                    "allowedCallerSpiffeIds": ["spiffe://nordwind.example.org/broker/push"],
                },
                "terminal": {
                    "namespace": "terminal",
                    "service": "terminal-broker",
                    "port": 7681,
                    "path": "/terminal/",
                    "roles": ["admin"],
                },
            }
            proc_pb = layer_render_result(tmp, pb_stream)
            self.assertNotEqual(proc_pb.returncode, 0, "stream.terminal + pushBroker must fail closed")
            self.assertIn("forbids stream.terminal", proc_pb.stderr)


class TerminalDesktopAndConnectPortalContract(unittest.TestCase):
    """Cross-repo layer contract for opt-in stream.terminal.desktop and workspace-first Connect Portal (SPEC 4.4)."""

    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            cls.pin, cls.desktop_default = layer_render(tmp, TERMINAL_DESKTOP_STREAM)
        with tempfile.TemporaryDirectory() as tmp:
            _, cls.desktop_custom_core = layer_render(tmp, TERMINAL_DESKTOP_CUSTOM_STREAM, with_core=True)
        with tempfile.TemporaryDirectory() as tmp:
            _, cls.terminal_no_desktop = layer_render(tmp, TERMINAL_STREAM)
        cls.base_apps = base_render(applications=True)
        cls.base_no_apps = base_render(applications=False)

    def _world(self, layer_docs, *, applications=True):
        base = self.base_apps if applications else self.base_no_apps
        docs = base + layer_docs
        idx = by_id(layer_docs)
        stream_ns = idx[("Namespace", None, "stream-probe")]
        namespaces = {n: {"kubernetes.io/metadata.name": n} for n in ("zentrale", "agentgateway-system", "kube-system", "argocd", "ws-ctrl")}
        namespaces["stream-probe"] = {**stream_ns["metadata"]["labels"], "kubernetes.io/metadata.name": "stream-probe"}
        keycloak = [d for d in docs if d["kind"] in ("Deployment", "StatefulSet") and d["metadata"]["namespace"] == "zentrale"
                    and d["spec"]["template"]["metadata"]["labels"].get("app.kubernetes.io/name") == "keycloak"]
        self.assertEqual(len(keycloak), 1)
        pods = {
            ("stream-probe", "apps-login"): idx[("Deployment", "stream-probe", "apps-login")]["spec"]["template"]["metadata"]["labels"],
            ("zentrale", "keycloak"): keycloak[0]["spec"]["template"]["metadata"]["labels"],
            ("agentgateway-system", "entry"): {"gateway.networking.k8s.io/gateway-name": "entry"},
        }
        return docs, namespaces, pods

    def test_stream_schema_pin_integrity_and_desktop_schema_contract(self):
        schema_path = verify_pinned_stream_schema(self.pin)
        # Validate the pinned stream.schema.json itself as a Draft 2020-12 schema and prove tampered SHA fails closed.
        meta = subprocess.run([tool_bin("jv"), str(schema_path)], check=False, capture_output=True, text=True)
        self.assertEqual(meta.returncode, 0, meta.stdout + meta.stderr)
        tampered_pin = copy.deepcopy(self.pin)
        tampered_pin["schemas"]["stream.schema.json"]["sha256"] = "0" * 64
        with self.assertRaises(AssertionError):
            verify_pinned_stream_schema(tampered_pin)

        # Verify the core-enabled installation fixture itself conforms to pinned installation.schema.json.
        core_vals = _layer_values(TERMINAL_DESKTOP_CUSTOM_STREAM, with_core=True)
        rc_inst, out_inst = jv_validate(INSTALLATION_SCHEMA, {"schema": "workspaces/v1", "installation": core_vals["installation"]})
        self.assertEqual(rc_inst, 0, out_inst)

        # Positive schema controls: baseline streams, default/full desktop, disabled desktop with subfields, and size bounds.
        valid_cases = [
            ("plain-stream", {**STREAM_SCHEMA_DEFAULTS, **STREAM}),
            ("terminal-stream", {**STREAM_SCHEMA_DEFAULTS, **TERMINAL_STREAM}),
            ("terminal-only-stream", {**STREAM_SCHEMA_DEFAULTS, **TERMINAL_ONLY_STREAM}),
            ("desktop-default", copy.deepcopy(TERMINAL_DESKTOP_STREAM)),
            ("desktop-custom-full", copy.deepcopy(TERMINAL_DESKTOP_CUSTOM_STREAM)),
            (
                "desktop-disabled-subfields",
                {
                    **STREAM_SCHEMA_DEFAULTS,
                    **TERMINAL_STREAM,
                    "terminal": {
                        **TERMINAL_STREAM["terminal"],
                        "desktop": {
                            "enabled": False,
                            "path": "/desk/",
                            "codexMode": "tab",
                            "storageMode": "ephemeral",
                            "routingJudge": "table-only",
                            "workVolume": {"mode": "ephemeral"},
                        },
                    },
                },
            ),
        ]
        for valid_size in ("1Gi", "1024Mi", "2G", "100Gi", "102400Mi", "107G"):
            sized = copy.deepcopy(TERMINAL_DESKTOP_STREAM)
            sized["terminal"]["desktop"]["workVolume"] = {"mode": "persistent-per-user", "size": valid_size}
            valid_cases.append((f"size-{valid_size}", sized))
        for label, stream_obj in valid_cases:
            with self.subTest(valid_stream=label):
                rc, out = jv_validate(schema_path, {"schema": "workspaces/v1", "stream": stream_obj})
                self.assertEqual(rc, 0, f"{label}: {out}")

        # Negative fail-closed schema guards on stream.terminal.desktop.
        base_desktop = copy.deepcopy(TERMINAL_DESKTOP_STREAM)
        invalid_cases = (
            ("non-bool-enabled", lambda s: s["terminal"]["desktop"].__setitem__("enabled", "true")),
            ("root-desktop-path", lambda s: s["terminal"]["desktop"].__setitem__("path", "/")),
            ("oauth2-desktop-path", lambda s: s["terminal"]["desktop"].__setitem__("path", "/oauth2/desk/")),
            ("no-trailing-slash", lambda s: s["terminal"]["desktop"].__setitem__("path", "/desktop")),
            ("dot-segment-path", lambda s: s["terminal"]["desktop"].__setitem__("path", "/.well-known/")),
            ("terminal-root-with-desktop", lambda s: s["terminal"].__setitem__("path", "/")),
            ("bad-codex-mode", lambda s: s["terminal"]["desktop"].__setitem__("codexMode", "host")),
            ("bad-storage-mode", lambda s: s["terminal"]["desktop"].__setitem__("storageMode", "local")),
            ("bad-routing-judge", lambda s: s["terminal"]["desktop"].__setitem__("routingJudge", "custom")),
            ("work-volume-empty", lambda s: s["terminal"]["desktop"].__setitem__("workVolume", {})),
            ("work-volume-bad-mode", lambda s: s["terminal"]["desktop"].__setitem__("workVolume", {"mode": "shared"})),
            ("persistent-missing-size", lambda s: s["terminal"]["desktop"].__setitem__("workVolume", {"mode": "persistent-per-user"})),
            ("ephemeral-with-size", lambda s: s["terminal"]["desktop"].__setitem__("workVolume", {"mode": "ephemeral", "size": "10Gi"})),
            ("size-512Mi", lambda s: s["terminal"]["desktop"].__setitem__("workVolume", {"mode": "persistent-per-user", "size": "512Mi"})),
            ("size-1023Mi", lambda s: s["terminal"]["desktop"].__setitem__("workVolume", {"mode": "persistent-per-user", "size": "1023Mi"})),
            ("size-1G", lambda s: s["terminal"]["desktop"].__setitem__("workVolume", {"mode": "persistent-per-user", "size": "1G"})),
            ("size-0Gi", lambda s: s["terminal"]["desktop"].__setitem__("workVolume", {"mode": "persistent-per-user", "size": "0Gi"})),
            ("size-101Gi", lambda s: s["terminal"]["desktop"].__setitem__("workVolume", {"mode": "persistent-per-user", "size": "101Gi"})),
            ("size-102401Mi", lambda s: s["terminal"]["desktop"].__setitem__("workVolume", {"mode": "persistent-per-user", "size": "102401Mi"})),
            ("size-108G", lambda s: s["terminal"]["desktop"].__setitem__("workVolume", {"mode": "persistent-per-user", "size": "108G"})),
            ("size-1Ti", lambda s: s["terminal"]["desktop"].__setitem__("workVolume", {"mode": "persistent-per-user", "size": "1Ti"})),
            ("size-10GB", lambda s: s["terminal"]["desktop"].__setitem__("workVolume", {"mode": "persistent-per-user", "size": "10GB"})),
            ("desktop-unknown-key", lambda s: s["terminal"]["desktop"].__setitem__("extra", True)),
            ("work-volume-unknown-key", lambda s: s["terminal"]["desktop"].__setitem__("workVolume", {"mode": "ephemeral", "extra": True})),
        )
        for label, mutate in invalid_cases:
            with self.subTest(invalid_stream=label):
                bad = copy.deepcopy(base_desktop)
                mutate(bad)
                rc, _ = jv_validate(schema_path, {"schema": "workspaces/v1", "stream": bad})
                self.assertNotEqual(rc, 0, f"expected stream.schema.json to reject {label}")

    def test_disabled_desktop_renders_bit_identical_to_terminal_without_desktop(self):
        with tempfile.TemporaryDirectory() as tmp:
            baseline_proc = layer_render_result(tmp, TERMINAL_STREAM)
        self.assertEqual(baseline_proc.returncode, 0, baseline_proc.stderr)
        for label, desktop_cfg in (
            ("empty-desktop-map", {}),
            ("disabled-minimal", {"enabled": False}),
            (
                "disabled-with-subfields",
                {
                    "enabled": False,
                    "path": "/desk/",
                    "codexMode": "tab",
                    "storageMode": "ephemeral",
                    "routingJudge": "table-only",
                    "workVolume": {"mode": "ephemeral"},
                },
            ),
        ):
            with self.subTest(case=label):
                disabled_stream = copy.deepcopy(TERMINAL_STREAM)
                disabled_stream["terminal"]["desktop"] = desktop_cfg
                with tempfile.TemporaryDirectory() as tmp:
                    proc = layer_render_result(tmp, disabled_stream)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stdout, baseline_proc.stdout)

    def test_desktop_route_apps_login_upstreams_spoof_stripping_and_cross_namespace_hops(self):
        # Combined Stream with default /desktop/ and allowNativeAttach: true.
        idx = by_id(self.desktop_default)
        args = idx[("Deployment", "stream-probe", "apps-login")]["spec"]["template"]["spec"]["containers"][0]["args"]
        for required_flag in (
            "--proxy-websockets=true",
            "--flush-interval=100ms",
            "--upstream-timeout=60s",
            "--upstream=http://app-terminal-broker.stream-probe.svc.cluster.local.:7681/terminal/",
            "--upstream=http://app-terminal-broker.stream-probe.svc.cluster.local.:7681/desktop/",
            "--skip-auth-strip-headers=true",
            "--reverse-proxy=true",
            "--cookie-expire=15m",
            "--pass-authorization-header=false",
        ):
            self.assertIn(required_flag, args)
        # /desktop/ must never bypass oauth2-proxy authentication via --skip-auth-route.
        self.assertEqual(
            [a for a in args if a.startswith("--skip-auth")],
            [
                "--skip-auth-strip-headers=true",
                "--skip-auth-route=GET=^/terminal/ws/attach/[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$",
            ],
        )

        route = idx[("HTTPRoute", "stream-probe", "apps-login")]
        rules = route["spec"]["rules"]
        self.assertEqual([r["matches"][0]["path"]["value"] for r in rules], ["/oauth2/", "/", "/terminal/", "/desktop/"])
        for rule in rules:
            self.assertEqual(rule["backendRefs"], [{"name": "apps-login", "port": 4180}])
            removed = [
                h for f in (rule.get("filters") or [])
                if f.get("type") == "RequestHeaderModifier"
                for h in (f.get("requestHeaderModifier", {}).get("remove") or [])
            ]
            self.assertIn("X-Forwarded-Uri", removed)
            self.assertIn("X-Original-URL", removed)

        # Terminal-only Stream with custom /ide-desktop/ and allowNativeAttach: false.
        idx_custom = by_id(self.desktop_custom_core)
        args_custom = idx_custom[("Deployment", "stream-probe", "apps-login")]["spec"]["template"]["spec"]["containers"][0]["args"]
        self.assertIn("--upstream=http://app-terminal-broker.stream-probe.svc.cluster.local.:7681/terminal/", args_custom)
        self.assertIn("--upstream=http://app-terminal-broker.stream-probe.svc.cluster.local.:7681/ide-desktop/", args_custom)
        self.assertEqual([a for a in args_custom if a.startswith("--skip-auth")], ["--skip-auth-strip-headers=true"])
        rules_custom = idx_custom[("HTTPRoute", "stream-probe", "apps-login")]["spec"]["rules"]
        self.assertEqual([r["matches"][0]["path"]["value"] for r in rules_custom], ["/oauth2/", "/terminal/", "/ide-desktop/", "/"])
        for rule in rules_custom[:-1]:
            self.assertEqual(rule["backendRefs"], [{"name": "apps-login", "port": 4180}])
        self.assertEqual(rules_custom[-1]["matches"][0]["path"], {"type": "Exact", "value": "/"})
        self.assertEqual(rules_custom[-1]["filters"][0]["type"], "RequestRedirect")

        # Both combined and terminal-only desktop Streams have zero dead cross-namespace hops and fail closed without applicationsEnabled.
        for label, layer_docs in (("desktop-combined", self.desktop_default), ("desktop-terminal-only", self.desktop_custom_core)):
            with self.subTest(fixture=label):
                docs, namespaces, pods = self._world(layer_docs, applications=True)
                checked, dead = dead_hops(docs, namespaces, pods, [("stream-probe", "apps-login"), ("agentgateway-system", "entry")])
                self.assertEqual(dead, [], f"{label}: unexpected dead hops {dead}")
                self.assertIn((("stream-probe", "apps-login"), ("zentrale", "keycloak"), 8443), checked)
                self.assertIn((("agentgateway-system", "entry"), ("stream-probe", "apps-login"), 4180), checked)

                docs_off, ns_off, pods_off = self._world(layer_docs, applications=False)
                _, dead_off = dead_hops(docs_off, ns_off, pods_off, [("stream-probe", "apps-login")])
                self.assertEqual(len(dead_off), 1, dead_off)
                self.assertIn("-> zentrale/keycloak:8443", dead_off[0])

    def test_desktop_gateway_bridge_port_18081_networkpolicy_isolation(self):
        # Verify apps-login -> broker:7681 and independent ingress/egress TCP 18081 isolation on desktop Streams.
        extra_pods = {
            ("stream-probe", "vcluster"): {"app": "vcluster", "release": "vc-probe"},
            ("stream-probe", "broker"): {"vcluster.loft.sh/managed-by": "vc-probe", "vcluster.loft.sh/namespace": "terminal-workbench", "component": "terminal-broker"},
            ("stream-probe", "spoof-broker"): {"vcluster.loft.sh/managed-by": "vc-probe", "vcluster.loft.sh/namespace": "web", "component": "terminal-broker"},
            ("stream-probe", "session-a"): {"vcluster.loft.sh/managed-by": "vc-probe", "vcluster.loft.sh/namespace": "terminal-workbench", "component": "terminal-session"},
            ("stream-probe", "session-b"): {"vcluster.loft.sh/managed-by": "vc-probe", "vcluster.loft.sh/namespace": "terminal-workbench", "component": "terminal-session"},
            ("stream-probe", "sibling-app"): {"vcluster.loft.sh/managed-by": "vc-probe", "vcluster.loft.sh/namespace": "web"},
        }
        for label, layer_docs in (("desktop-combined", self.desktop_default), ("desktop-terminal-only", self.desktop_custom_core)):
            with self.subTest(fixture=label):
                docs, namespaces, pods = self._world(layer_docs, applications=True)
                all_pods = {**pods, **extra_pods}
                self.assertTrue(hop_allowed(docs, namespaces, all_pods, ("stream-probe", "apps-login"), ("stream-probe", "broker"), 7681))
                self.assertTrue(hop_allowed(docs, namespaces, all_pods, ("stream-probe", "broker"), ("stream-probe", "session-a"), 7682))
                self.assertTrue(hop_allowed(docs, namespaces, all_pods, ("stream-probe", "broker"), ("stream-probe", "session-a"), 18081))

                # Exercise allow-terminal-session-ingress independently of source egress policies (non-tautological).
                self.assertTrue(ingress_admits(docs, namespaces, all_pods, ("stream-probe", "broker"), ("stream-probe", "session-a"), 18081))
                for denied_src in (
                    ("stream-probe", "session-b"),
                    ("stream-probe", "sibling-app"),
                    ("stream-probe", "spoof-broker"),
                    ("stream-probe", "apps-login"),
                    ("stream-probe", "vcluster"),
                ):
                    with self.subTest(session_ingress_18081_denied=f"{label}:{denied_src[1]}"):
                        self.assertFalse(ingress_admits(docs, namespaces, all_pods, denied_src, ("stream-probe", "session-a"), 18081))
                # Exercise allow-terminal-broker-to-sessions egress selector independently of destination ingress policies.
                for denied_dst in (
                    ("stream-probe", "sibling-app"),
                    ("stream-probe", "apps-login"),
                    ("zentrale", "keycloak"),
                ):
                    with self.subTest(broker_egress_18081_denied=f"{label}:{denied_dst[1]}"):
                        self.assertFalse(egress_admits(docs, namespaces, all_pods, ("stream-probe", "broker"), denied_dst, 18081))
                # Port 8080 must stay closed on both egress and ingress independently.
                self.assertFalse(egress_admits(docs, namespaces, all_pods, ("stream-probe", "broker"), ("stream-probe", "session-a"), 8080))
                self.assertFalse(ingress_admits(docs, namespaces, all_pods, ("stream-probe", "broker"), ("stream-probe", "session-a"), 8080))

                for src, dst, port in (
                    (("stream-probe", "session-a"), ("stream-probe", "session-b"), 18081),
                    (("stream-probe", "session-a"), ("stream-probe", "broker"), 18081),
                    (("stream-probe", "sibling-app"), ("stream-probe", "session-a"), 18081),
                    (("stream-probe", "apps-login"), ("stream-probe", "session-a"), 18081),
                    (("stream-probe", "broker"), ("stream-probe", "session-a"), 8080),
                ):
                    with self.subTest(denied_desktop=f"{label}:{src[1]}->{dst[1]}:{port}"):
                        self.assertFalse(hop_allowed(docs, namespaces, all_pods, src, dst, port))

        # Without desktop enabled, TCP 18081 must stay closed independently on BOTH session ingress and broker egress.
        docs_no_desk, ns_no_desk, pods_no_desk = self._world(self.terminal_no_desktop, applications=True)
        all_pods_no_desk = {**pods_no_desk, **extra_pods}
        self.assertTrue(hop_allowed(docs_no_desk, ns_no_desk, all_pods_no_desk, ("stream-probe", "broker"), ("stream-probe", "session-a"), 7682))
        self.assertFalse(ingress_admits(docs_no_desk, ns_no_desk, all_pods_no_desk, ("stream-probe", "broker"), ("stream-probe", "session-a"), 18081))
        self.assertFalse(egress_admits(docs_no_desk, ns_no_desk, all_pods_no_desk, ("stream-probe", "broker"), ("stream-probe", "session-a"), 18081))
        self.assertFalse(hop_allowed(docs_no_desk, ns_no_desk, all_pods_no_desk, ("stream-probe", "broker"), ("stream-probe", "session-a"), 18081))

    def test_workspace_first_connect_portal_namespace_annotation_and_gateway_contract(self):
        # Connect Portal parser requires exact 9 keys on terminal-json without desktop and exact 10 keys (with exact 6-key desktop object) when enabled.
        no_desk_ns = by_id(self.terminal_no_desktop)[("Namespace", None, "stream-probe")]["metadata"]
        no_desk_json = json.loads(no_desk_ns["annotations"]["ws.nordwind.example.org/terminal-json"])
        self.assertEqual(len(no_desk_json), 9)
        self.assertNotIn("desktop", no_desk_json)

        default_ns = by_id(self.desktop_default)[("Namespace", None, "stream-probe")]["metadata"]
        self.assertEqual(default_ns["labels"]["ws.nordwind.example.org/stream"], "probe")
        self.assertEqual(default_ns["labels"]["ws.nordwind.example.org/installation"], "nordwind")
        self.assertEqual(default_ns["labels"]["ws.nordwind.example.org/lifecycle"], "active")
        self.assertEqual(default_ns["labels"]["ws.nordwind.example.org/access"], "admin")
        self.assertEqual(default_ns["labels"]["ws.nordwind.example.org/runtime"], "default")
        self.assertEqual(default_ns["labels"]["ws.nordwind.example.org/uses-kernel"], "false")
        self.assertEqual(default_ns["labels"]["ws.nordwind.example.org/terminal"], "true")
        default_json = json.loads(default_ns["annotations"]["ws.nordwind.example.org/terminal-json"])
        self.assertEqual(
            set(default_json.keys()),
            {
                "allowNativeAttach", "cockpitSplitPane", "desktop", "idleTimeoutMinutes",
                "maxSessionsPerUser", "maxTotalSessions", "path", "roles", "service", "warmPoolSize",
            },
        )
        self.assertEqual(
            default_json["desktop"],
            {
                "codexMode": "pod",
                "enabled": True,
                "path": "/desktop/",
                "routingJudge": "table-only",
                "storageMode": "ephemeral",
                "workVolume": {"mode": "ephemeral"},
            },
        )

        custom_ns = by_id(self.desktop_custom_core)[("Namespace", None, "stream-probe")]["metadata"]
        self.assertEqual(custom_ns["labels"]["ws.nordwind.example.org/runtime"], "sandboxed")
        custom_json = json.loads(custom_ns["annotations"]["ws.nordwind.example.org/terminal-json"])
        self.assertEqual(len(custom_json), 10)
        self.assertEqual(
            custom_json["desktop"],
            {
                "codexMode": "tab",
                "enabled": True,
                "path": "/ide-desktop/",
                "routingJudge": "gateway-systemone",
                "storageMode": "browser-cache",
                "workVolume": {"mode": "persistent-per-user", "size": "20Gi"},
            },
        )

        # Gateway/entry keeps connect and apps listeners strictly disjoint while admitting workspace-connect and stream apps-login.
        base_idx = by_id(self.base_apps)
        gw = base_idx[("Gateway", "agentgateway-system", "entry")]
        stream_ns_labels = {**default_ns["labels"], "kubernetes.io/metadata.name": "stream-probe"}
        ctrl_ns_labels = {"kubernetes.io/metadata.name": "ws-ctrl"}
        self.assertEqual(admitting_listeners(gw, "ws-ctrl", ctrl_ns_labels, "connect.streams.nordwind.internal"), ["connect"])
        self.assertEqual(admitting_listeners(gw, "stream-probe", stream_ns_labels, f"probe.{APP_DOMAIN}"), ["apps"])
        self.assertEqual(admitting_listeners(gw, "ws-ctrl", ctrl_ns_labels, f"probe.{APP_DOMAIN}"), [])
        self.assertEqual(admitting_listeners(gw, "stream-probe", stream_ns_labels, "connect.streams.nordwind.internal"), [])
        self.assertEqual(
            by_id(self.desktop_default)[("HTTPRoute", "stream-probe", "apps-login")]["spec"]["hostnames"],
            [f"probe.{APP_DOMAIN}"],
        )
        # NetworkPolicy/entry-proxy permits TCP 4180 egress both to workspace-controller (Connect Portal) and to apps-login (/desktop/ + /terminal/).
        entry_np = base_idx[("NetworkPolicy", "agentgateway-system", "entry-proxy")]
        egress_4180 = [r for r in entry_np["spec"]["egress"] if {"protocol": "TCP", "port": 4180} in (r.get("ports") or [])]
        self.assertEqual(len(egress_4180), 2)
        self.assertTrue(any(
            (r["to"][0].get("namespaceSelector") or {}).get("matchLabels") == {"kubernetes.io/metadata.name": "ws-ctrl"}
            and (r["to"][0].get("podSelector") or {}).get("matchLabels") == {"app.kubernetes.io/name": "workspace-controller"}
            for r in egress_4180
        ))
        self.assertTrue(any(
            {"key": "ws.nordwind.example.org/stream", "operator": "Exists"}
            in ((r["to"][0].get("namespaceSelector") or {}).get("matchExpressions") or [])
            and (r["to"][0].get("podSelector") or {}).get("matchLabels") == {"app.kubernetes.io/name": "apps-login"}
            for r in egress_4180
        ))

        # Detached Stream omits apps-login and terminal-json so Connect Portal renders zero stale desktop/terminal launch links.
        detached = copy.deepcopy(TERMINAL_DESKTOP_STREAM)
        detached["lifecycle"] = "detached"
        with tempfile.TemporaryDirectory() as tmp:
            _, det_docs = layer_render(tmp, detached)
        det_idx = by_id(det_docs)
        self.assertNotIn(("HTTPRoute", "stream-probe", "apps-login"), det_idx)
        self.assertNotIn(("Deployment", "stream-probe", "apps-login"), det_idx)
        self.assertNotIn(
            "ws.nordwind.example.org/terminal-json",
            det_idx[("Namespace", None, "stream-probe")]["metadata"].get("annotations") or {},
        )

    def test_desktop_boundary_chart_fail_closed_validation_guards(self):
        # Positive controls: browser-cache at/below hostedModelClearance succeeds; gateway-systemone with installation.core succeeds.
        ok_cache = copy.deepcopy(TERMINAL_DESKTOP_STREAM)
        ok_cache["dataClass"] = "normal"
        ok_cache["terminal"]["desktop"]["storageMode"] = "browser-cache"
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(layer_render_result(tmp, ok_cache).returncode, 0)
            self.assertEqual(layer_render_result(tmp, TERMINAL_DESKTOP_CUSTOM_STREAM, with_core=True).returncode, 0)

        def _with_api_app(stream):
            stream["applications"] = [{"namespace": "web", "service": "api", "port": 8080, "path": "/api/"}]

        def _terminal_only_root_path(stream):
            # Removing applications exercises the desktop-vs-terminal root-path overlap refusal without app "/" masking.
            stream.pop("applications", None)
            stream.pop("applicationRoles", None)
            stream["terminal"]["path"] = "/"

        fail_cases = (
            ("non-map-desktop", lambda s: s["terminal"].__setitem__("desktop", "yes"), "must be a mapping"),
            ("non-bool-enabled", lambda s: s["terminal"]["desktop"].__setitem__("enabled", "true"), "must be a boolean"),
            ("root-desktop-path", lambda s: s["terminal"]["desktop"].__setitem__("path", "/"), "non-root"),
            ("oauth2-desktop-path", lambda s: s["terminal"]["desktop"].__setitem__("path", "/oauth2/desk/"), "must not be under /oauth2/"),
            ("collide-terminal-path", lambda s: s["terminal"]["desktop"].__setitem__("path", "/terminal/"), "collides or overlaps"),
            ("overlap-terminal-subpath", lambda s: s["terminal"]["desktop"].__setitem__("path", "/terminal/desk/"), "collides or overlaps"),
            ("terminal-root-path", _terminal_only_root_path, "collides or overlaps"),
            ("collide-app-path", lambda s: (_with_api_app(s), s["terminal"]["desktop"].__setitem__("path", "/api/")), "collides or overlaps"),
            ("overlap-app-subpath", lambda s: (_with_api_app(s), s["terminal"]["desktop"].__setitem__("path", "/api/desk/")), "collides or overlaps"),
            ("bad-storage-mode", lambda s: s["terminal"]["desktop"].__setitem__("storageMode", "local"), "ephemeral or browser-cache"),
            ("browser-cache-above-clearance", lambda s: (s.__setitem__("dataClass", "confidential"), s["terminal"]["desktop"].__setitem__("storageMode", "browser-cache")), "hostedModelClearance"),
            ("bad-routing-judge", lambda s: s["terminal"]["desktop"].__setitem__("routingJudge", "custom"), "table-only or gateway-systemone"),
            ("gateway-systemone-without-core", lambda s: s["terminal"]["desktop"].__setitem__("routingJudge", "gateway-systemone"), "installation.core"),
            ("non-map-work-volume", lambda s: s["terminal"]["desktop"].__setitem__("workVolume", "ephemeral"), "must be a mapping"),
            ("unknown-work-volume-key", lambda s: s["terminal"]["desktop"].__setitem__("workVolume", {"mode": "ephemeral", "extra": True}), "unexpected property"),
            ("persistent-missing-size", lambda s: s["terminal"]["desktop"].__setitem__("workVolume", {"mode": "persistent-per-user"}), "size is required"),
            ("ephemeral-with-size", lambda s: s["terminal"]["desktop"].__setitem__("workVolume", {"mode": "ephemeral", "size": "10Gi"}), "must be omitted"),
            ("size-too-small", lambda s: s["terminal"]["desktop"].__setitem__("workVolume", {"mode": "persistent-per-user", "size": "512Mi"}), "1Gi and 100Gi"),
            ("size-too-large", lambda s: s["terminal"]["desktop"].__setitem__("workVolume", {"mode": "persistent-per-user", "size": "101Gi"}), "1Gi and 100Gi"),
            ("unknown-desktop-key", lambda s: s["terminal"]["desktop"].__setitem__("extra", True), "unexpected property"),
            ("bad-codex-mode", lambda s: s["terminal"]["desktop"].__setitem__("codexMode", "host"), "pod or tab"),
        )
        for label, mutate, needle in fail_cases:
            with self.subTest(boundary_fail=label):
                bad = copy.deepcopy(TERMINAL_DESKTOP_STREAM)
                mutate(bad)
                with tempfile.TemporaryDirectory() as tmp:
                    proc = layer_render_result(tmp, bad)
                self.assertNotEqual(proc.returncode, 0, f"{label}: expected helm template refusal")
                self.assertIn(needle, proc.stderr, f"{label}: missing {needle!r} in {proc.stderr}")

    def test_apps_login_mounts_custom_error_template_and_15m_csrf(self):
        # Pin b7dbe6f (since 029273d) mounts the zero-JS dark Nexus error.html template at /etc/oauth2-proxy/templates,
        # bumps --cookie-csrf-expire to 15m (never 5m), sets --approval-prompt=auto, and adds a loop-free
        # Exact / RequestRedirect on non-root Streams (sub-path app or non-root terminal) so Keycloak baseUrl
        # and error.html href="/" never 404 or redirect off-origin.
        subpath_stream = copy.deepcopy(STREAM)
        subpath_stream["applications"] = [{"namespace": "web", "service": "api", "port": 8080, "path": "/api/"}]
        with tempfile.TemporaryDirectory() as tmp:
            _, docs = layer_render(tmp, STREAM)
            _, term_docs = layer_render(tmp, TERMINAL_ONLY_STREAM)
            _, subpath_docs = layer_render(tmp, subpath_stream)
        idx = by_id(docs)
        cm = idx[("ConfigMap", "stream-probe", "apps-login-templates")]
        self.assertIn("error.html", cm.get("data") or {})
        self.assertNotIn("<script", cm["data"]["error.html"].lower())
        dep = idx[("Deployment", "stream-probe", "apps-login")]
        pod_spec = dep["spec"]["template"]["spec"]
        container = next(c for c in pod_spec["containers"] if c["name"] == "oauth2-proxy")
        args = container.get("args") or []
        self.assertIn("--custom-templates-dir=/etc/oauth2-proxy/templates", args)
        self.assertIn("--cookie-csrf-expire=15m", args)
        self.assertNotIn("--cookie-csrf-expire=5m", args)
        self.assertIn("--approval-prompt=auto", args)
        mounts = {m["name"]: m for m in container.get("volumeMounts") or []}
        self.assertEqual(mounts["oauth2-templates"]["mountPath"], "/etc/oauth2-proxy/templates")
        self.assertIs(mounts["oauth2-templates"].get("readOnly"), True)
        vols = {v["name"]: v for v in pod_spec.get("volumes") or []}
        self.assertEqual(vols["oauth2-templates"]["configMap"]["name"], "apps-login-templates")
        self.assertEqual(vols["oauth2-templates"]["configMap"]["defaultMode"], 0o444)

        # Root Stream serves "/" directly and must emit zero Exact / RequestRedirect rules.
        root_route = idx[("HTTPRoute", "stream-probe", "apps-login")]
        self.assertFalse(any(
            any(f.get("type") == "RequestRedirect" for f in r.get("filters") or [])
            for r in root_route["spec"]["rules"]
        ))

        # Non-root Streams emit one loop-free same-origin Exact / 302 redirect targeting their first path.
        for label, rendered, want_target in (
            ("terminal-only", term_docs, "/terminal/"),
            ("subpath-app", subpath_docs, "/api/"),
        ):
            with self.subTest(non_root=label):
                r_idx = by_id(rendered)
                route = r_idx[("HTTPRoute", "stream-probe", "apps-login")]
                root_redirects = [
                    r for r in route["spec"]["rules"]
                    if any((m.get("path") or {}) == {"type": "Exact", "value": "/"} for m in r.get("matches") or [])
                    and any(f.get("type") == "RequestRedirect" for f in r.get("filters") or [])
                ]
                self.assertEqual(len(root_redirects), 1)
                self.assertNotIn("backendRefs", root_redirects[0])
                redir = next(f["requestRedirect"] for f in root_redirects[0]["filters"] if f.get("type") == "RequestRedirect")
                self.assertEqual(redir.get("statusCode"), 302)
                self.assertEqual(redir.get("path"), {"type": "ReplaceFullPath", "replaceFullPath": want_target})
                for forbidden_key in ("hostname", "scheme", "port"):
                    self.assertNotIn(forbidden_key, redir)


if __name__ == "__main__":
    unittest.main()
