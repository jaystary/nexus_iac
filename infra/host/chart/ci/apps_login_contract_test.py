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
POLICY = "NetworkPolicy"


def helm_template(chart, namespace, values):
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as f:
        yaml.safe_dump(values, f)
        f.flush()
        out = subprocess.run([tool_bin("helm"), "template", "t", str(chart), "--namespace", namespace, "-f", f.name],
                             check=True, capture_output=True, text=True).stdout
    return [d for d in yaml.safe_load_all(out) if isinstance(d, dict) and d.get("kind")]


def layer_render(tmp):
    pin = json.loads((CONTRACT / "PIN.json").read_text(encoding="utf-8"))
    chart = pathlib.Path(tmp) / "boundary"
    (chart / "templates").mkdir(parents=True)
    for rel, sha in pin["files"].items():
        raw = (CONTRACT / rel).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == sha, f"layer-contract {rel}: sha256 differs from PIN.json"
        (chart / ("Chart.yaml" if rel == "Chart.yaml.pinned" else rel)).write_bytes(raw)
    installation = yaml.safe_load(INSTALLATION_GOLDEN.read_text(encoding="utf-8"))["installation"]
    installation["entry"]["appDomain"] = APP_DOMAIN
    return pin, helm_template(chart, "argocd", {
        "schema": "workspaces/v1", "installation": installation, "stream": STREAM,
        "loginProxyImage": "999988887777.dkr.ecr.eu-central-1.amazonaws.com/nordwind/spiegel/quay.io/oauth2-proxy/oauth2-proxy@sha256:" + "a" * 64,
    })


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
        if (op == "Exists" and not has) or (op == "DoesNotExist" and has) or (op == "In" and value not in e["values"]) \
                or (op == "NotIn" and has and value in e["values"]):
            return False
    return True


def ports_cover(ports, port):
    return not ports or any(p.get("port") == port and p.get("protocol", "TCP") == "TCP" for p in ports)


def peers(peer_list, policy_ns, namespaces, pods):
    """The (namespace, pod name) pairs a list of from/to peers selects among the rendered pods; ipBlocks select none."""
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
        return spec.get("policyTypes") or ["Ingress"] + (["Egress"] if "egress" in spec else [])
    return [d for d in docs if d["kind"] == POLICY and d["metadata"].get("namespace") == ns
            and kind_type in types(d["spec"]) and matches(d["spec"]["podSelector"], labels)]


def dead_hops(docs, namespaces, pods, sources):
    """Each cross-namespace egress (source, target, port) that no ingress policy on the target's side admits."""
    checked, dead = set(), []
    for src in sources:
        src_ns, _ = src
        for pol in policies_selecting(docs, "Egress", src_ns, pods[src]):
            for rule in pol["spec"].get("egress") or []:
                for dst in peers(rule.get("to") or [], src_ns, namespaces, pods):
                    if dst[0] == src_ns:
                        continue
                    for port in [p["port"] for p in rule.get("ports") or []]:
                        checked.add((src, dst, port))
                        ingress = policies_selecting(docs, "Ingress", dst[0], pods[dst])
                        if ingress and not any(src in peers(r.get("from") or [], dst[0], namespaces, pods) and ports_cover(r.get("ports"), port)
                                               for p in ingress for r in p["spec"].get("ingress") or []):
                            dead.append(f"{src[0]}/{src[1]} -> {dst[0]}/{dst[1]}:{port} ({pol['metadata']['name']}) is admitted by no ingress policy")
    return checked, dead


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


if __name__ == "__main__":
    unittest.main()
