#!/usr/bin/env python3
"""Contract of a Stream's application path between the layer and this base (docs/SPEC.md 4.4, issue #103).

Renders the layer's boundary chart at the pin (layer-contract/, files of nexus-workspaces charts/boundary at the commit of
PIN.json, checked by sha256) for a Stream with one application, with the installation.yaml this base generates
(infra/installation/golden), beside the host chart and the zentrale chart. Every cross-namespace egress peer of the
login proxy and of the entry proxy must be admitted by an ingress policy on the other side, or the hop is dead on an
installation although each repository's own render looks right.
"""

import hashlib
import json
import pathlib
import subprocess
import tempfile
import unittest

import yaml

from connect_test import HOST_VALUES, MANIFEST, ROOT, by_id, render_helm, tool_bin

HERE = pathlib.Path(__file__).resolve().parent
CONTRACT = HERE / "layer-contract"
INSTALLATION_GOLDEN = ROOT / "infra/installation/golden/nordwind.installation.yaml"
APP_DOMAIN = "apps.nordwind.example"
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
    "applications": [],
    "terminal": {
        "namespace": "terminal-workbench",
        "service": "terminal-broker",
        "port": 7681,
        "path": "/terminal/",
        "roles": ["developer"],
        "allowNativeAttach": False,
    },
}
POLICY = "NetworkPolicy"


def _materialize_layer_chart(tmp):
    pin = json.loads((CONTRACT / "PIN.json").read_text(encoding="utf-8"))
    chart = pathlib.Path(tmp) / "boundary"
    (chart / "templates").mkdir(parents=True, exist_ok=True)
    for rel, sha in pin["files"].items():
        raw = (CONTRACT / rel).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == sha, f"layer-contract {rel}: sha256 differs from PIN.json"
        (chart / ("Chart.yaml" if rel == "Chart.yaml.pinned" else rel)).write_bytes(raw)
    return pin, chart


def _layer_values(stream):
    installation = yaml.safe_load(INSTALLATION_GOLDEN.read_text(encoding="utf-8"))["installation"]
    installation["entry"]["appDomain"] = APP_DOMAIN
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


def layer_render(tmp, stream=STREAM):
    pin, chart = _materialize_layer_chart(tmp)
    return pin, helm_template(chart, "argocd", _layer_values(stream))


def layer_render_result(tmp, stream):
    _, chart = _materialize_layer_chart(tmp)
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
        yaml.safe_dump(_layer_values(stream), f)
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


def hop_allowed(docs, namespaces, pods, src, dst, port):
    """Evaluate Kubernetes NetworkPolicy semantics on both egress (src) and ingress (dst) for a single TCP hop."""
    src_ns = src[0]
    egress = policies_selecting(docs, "Egress", src_ns, pods[src])
    egress_ok = (not egress) or any(
        dst in peers(r.get("to"), src_ns, namespaces, pods) and ports_cover(r.get("ports"), port)
        for p in egress for r in p["spec"].get("egress") or []
    )
    return egress_ok and ingress_admits(docs, namespaces, pods, src, dst, port)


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
        """Pinned aeb9beb0 boundary chart renders isolated-confirmation-origin label, allow-app-mcp-ingress,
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
        route_only_paths = [r["matches"][0]["path"]["value"] for r in idx_only[("HTTPRoute", "stream-probe", "apps-login")]["spec"]["rules"]]
        self.assertEqual(route_only_paths, ["/oauth2/", "/terminal/"])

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


if __name__ == "__main__":
    unittest.main()
