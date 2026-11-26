#!/usr/bin/env python3
"""Placement of the base (docs/SPEC.md 4.1, "Placement of the base"; issue #102).

Every base workload that is not a DaemonSet selects the managed node group system-ondemand by the label EKS writes on its
nodes, and a Stream's pod cannot select that node group. Checked on the renders: the host chart (standalone and spec.core
goldens), the zentrale chart, the charts the host chart's Applications install (paths given as arguments, written by
tools/ausrollen/children.py and make pre-ci), and the layer's boundary chart at its pin (layer-contract/) with the
installation.yaml this base generates. The writers OpenTofu renders at plan are read as text: every aws_eks_addon of
infra/cell and every helm_release of infra/cell-addons is classified below (WRITERS), a new one fails until it is.

Usage: basis_test.py [CHILD_RENDER...]
"""

import json
import pathlib
import re
import sys
import tempfile
import unittest

import yaml

from apps_login_contract_test import INSTALLATION_GOLDEN, helm_template, layer_render
from connect_test import ROOT, extract_tf_block
from core_test import kernel_values, materialize_pinned_kernel_chart, render_helm

HERE = pathlib.Path(__file__).resolve().parent
KEY, VALUE = "eks.amazonaws.com/nodegroup", "system-ondemand"
BASIS = {KEY: VALUE}
WORKLOADS = ("Deployment", "StatefulSet", "Job", "CronJob", "Pod")
# Two-replica services: one replica per system node while there are two (topology spread over hostnames, DoNotSchedule).
SPREAD = {("zentrale", "keycloak")}
CHILDREN = []
# Every add-on of infra/cell and Helm release of infra/cell-addons: ("selector", n) names n nodeSelector fields set to
# local.basis in its own block or in the locals the block reads; ("daemonset", reason) and ("no pod", reason) set none.
WRITERS = {
    ("infra/cell", "aws_eks_addon", "coredns"): ("selector", 1),
    ("infra/cell", "aws_eks_addon", "ebs"): ("selector", 1),  # the controller; the node plugin is a DaemonSet
    ("infra/cell", "aws_eks_addon", "snapshot_controller"): ("selector", 1),
    ("infra/cell", "aws_eks_addon", "cert_manager"): ("selector", 3),  # controller, cainjector, webhook
    ("infra/cell", "aws_eks_addon", "vpc_cni"): ("daemonset", "aws-node runs on every node"),
    ("infra/cell", "aws_eks_addon", "kube_proxy"): ("daemonset", "kube-proxy runs on every node"),
    ("infra/cell", "aws_eks_addon", "pod_identity"): ("daemonset", "the Pod Identity agent runs on every node"),
    ("infra/cell-addons", "helm_release", "argocd"): ("selector", 1),  # global.nodeSelector, every pod
    ("infra/cell-addons", "helm_release", "external_secrets"): ("selector", 3),  # controller, webhook, cert controller
    ("infra/cell-addons", "helm_release", "cilium"): ("selector", 1),  # the operator; agent and Envoy are DaemonSets
    ("infra/cell-addons", "helm_release", "installation"): ("selector", 1),  # controller.nodeSelector
    ("infra/cell-addons", "helm_release", "host"): ("no pod", "the Application host; its chart's pods are checked on the goldens"),
    ("infra/cell-addons", "helm_release", "argocd_registry"): ("no pod", "Argo CD's registry access: ServiceAccount, Role, ExternalSecret"),
    ("infra/cell-addons", "helm_release", "project"): ("no pod", "the AppProject default"),
}
SELECTS = re.compile(r"\bnodeSelector\s*=\s*(?:local\.basis\b|merge\([^\n]*local\.basis\))")


def docs_of(path):
    return [d for d in yaml.safe_load_all(pathlib.Path(path).read_text(encoding="utf-8")) if isinstance(d, dict) and d.get("kind")]


def pod_spec(doc):
    spec = doc.get("spec") or {}
    if doc["kind"] == "CronJob":
        return spec["jobTemplate"]["spec"]["template"]["spec"]
    if doc["kind"] == "Pod":
        return spec
    return spec["template"]["spec"]


def pod_template_labels(doc):
    spec = doc.get("spec") or {}
    template = spec["jobTemplate"]["spec"]["template"] if doc["kind"] == "CronJob" else spec.get("template", doc)
    return (template.get("metadata") or {}).get("labels") or {}


def hostname_spread(spec):
    # One replica per system node, counted per ReplicaSet so a rollout cannot leave both on one node (docs/SPEC.md 4.1).
    return any(c.get("topologyKey") == "kubernetes.io/hostname" and c.get("whenUnsatisfiable") == "DoNotSchedule"
               and c.get("maxSkew") == 1 and c.get("nodeTaintsPolicy") == "Honor" and c.get("minDomains") == 2
               and c.get("matchLabelKeys") == ["pod-template-hash"]
               for c in spec.get("topologySpreadConstraints") or [])


def tf_locals(root):
    """{name: text} of every local of an OpenTofu root, from its locals blocks (two-space indented assignments)."""
    out = {}
    for path in sorted((ROOT / root).glob("*.tf")):
        text = path.read_text(encoding="utf-8")
        for m in re.finditer(r"(?m)^locals \{", text):
            block = extract_tf_block(text[m.start():], r"^locals \{")
            for d in re.finditer(r"(?ms)^  (\w+)\s*=(.*?)(?=^  \w+\s*=|^\}\Z|\Z)", block):
                out[d.group(1)] = d.group(2)
    return out


def tf_writers():
    """{(root, type, name): block text plus the locals it reads} of every aws_eks_addon and helm_release."""
    out = {}
    for root in ("infra/cell", "infra/cell-addons"):
        defined = tf_locals(root)
        for path in sorted((ROOT / root).glob("*.tf")):
            text = path.read_text(encoding="utf-8")
            for m in re.finditer(r'(?m)^resource "(aws_eks_addon|helm_release)" "(\w+)" \{', text):
                block = extract_tf_block(text, rf'^resource "{m.group(1)}" "{m.group(2)}" \{{')
                read = sorted(set(re.findall(r"\blocal\.(\w+)", block)) - {"basis"})
                out[(root, m.group(1), m.group(2))] = block + "".join(defined.get(n, "") for n in read)
    return out


def zentrale_render():
    values = yaml.safe_load((ROOT / "infra/zentrale/ci/nordwind-values.yaml").read_text(encoding="utf-8"))
    values.update(coreEnabled=True, forgejoAdmin={"enabled": True, "netzCIDR": "10.0.0.0/16"})
    values["datenbank"].update(kernRollenSQL=(ROOT / "infra/datenbank/bootstrap-kern.sql").read_text(encoding="utf-8"),
                               kernSecretPraefix="fabrik/werk/nordwind/core")
    out = helm_template(ROOT / "infra/zentrale", "zentrale", values)
    for d in out:
        d["metadata"].setdefault("namespace", "zentrale")
    return out


class BaseWorkloads(unittest.TestCase):
    def assert_placed(self, docs, source):
        found = 0
        for d in docs:
            if d["kind"] not in WORKLOADS:
                continue
            found += 1
            spec = pod_spec(d)
            ident = (d["metadata"].get("namespace"), d["metadata"]["name"])
            self.assertEqual((spec.get("nodeSelector") or {}).get(KEY), VALUE, f"{source}: {d['kind']} {ident} does not select {BASIS}")
            if ident in SPREAD:
                self.assertTrue(hostname_spread(spec), f"{source}: {ident} spreads its replicas over no hostnames")
        return found

    def test_host_chart_workloads(self):
        for golden in ("nordwind-golden.yaml", "core-golden.yaml"):
            self.assertGreater(self.assert_placed(docs_of(HERE / golden), golden), 0)

    def test_zentrale_workloads(self):
        docs = zentrale_render()
        names = {d["metadata"]["name"] for d in docs if d["kind"] in WORKLOADS}
        self.assertLessEqual({"keycloak", "forgejo", "forgejo-admin"}, names)
        self.assertTrue(any(n.startswith("datenbank-rollen-") for n in names), names)
        self.assert_placed(docs, "infra/zentrale")

    def test_children_workloads(self):
        if not CHILDREN:
            self.skipTest("no child renders given (make pre-ci passes them)")
        for path in CHILDREN:
            self.assert_placed(docs_of(path), pathlib.Path(path).name)

    def test_gateway_proxies_and_applications(self):
        core = docs_of(HERE / "core-golden.yaml")
        params = {d["metadata"]["name"]: d for d in core if d["kind"] == "AgentgatewayParameters"}
        self.assertEqual(set(params), {"entry", "model-gateway-params"})
        for name, p in params.items():
            spec = p["spec"]["deployment"]["spec"]["template"]["spec"]
            self.assertEqual(spec["nodeSelector"].get(KEY), VALUE, f"proxy of {name}")
        self.assertTrue(hostname_spread(params["entry"]["spec"]["deployment"]["spec"]["template"]["spec"]))
        apps = {d["metadata"]["name"]: d for d in core if d["kind"] == "Application"}
        self.assertEqual(apps["agentgateway"]["spec"]["source"]["helm"]["valuesObject"]["nodeSelector"], BASIS)
        self.assertEqual(apps["spire"]["spec"]["source"]["helm"]["valuesObject"]["spire-server"]["nodeSelector"], BASIS)

    def test_kernel_is_placed_natively_by_chart_without_mutating_policy(self):
        # nexus-kernel 0.2.2 (#248) renders native nodeSelector and topologySpreadConstraints directly on Deployment
        # and migration Job; MutatingAdmissionPolicy/basis-platz-core is retired from the host chart (docs/SPEC.md 4.1).
        for golden in ("nordwind-golden.yaml", "core-golden.yaml"):
            self.assertFalse(
                [d for d in docs_of(HERE / golden) if d["kind"].startswith("MutatingAdmissionPolicy")],
                f"{golden}: retired MutatingAdmissionPolicy still rendered",
            )
        core = docs_of(HERE / "core-golden.yaml")
        app = next(d for d in core if d["kind"] == "Application" and d["metadata"]["name"] == "kernel")
        vals = kernel_values(app)
        self.assertEqual(vals["nodeSelector"], BASIS)
        self.assertEqual(vals["tolerations"], [])
        self.assertEqual(vals["affinity"], {})
        with tempfile.TemporaryDirectory() as tmp:
            chart, _ = materialize_pinned_kernel_chart(tmp)
            values = pathlib.Path(tmp) / "kernel-values.yaml"
            values.write_text(yaml.safe_dump(vals), encoding="utf-8")
            rendered = render_helm(chart, "core", values)
        workloads = [d for d in rendered if d["kind"] in WORKLOADS]
        self.assertEqual(sorted(d["kind"] for d in workloads), ["Deployment", "Job"])
        self.assert_placed(workloads, "nexus-kernel 0.2.2")
        node_doc = next(d for d in workloads if d["kind"] == "Deployment")
        node_spec = pod_spec(node_doc)
        self.assertTrue(hostname_spread(node_spec), "kernel node Deployment lacks hostname spread")
        spread_labels = node_spec["topologySpreadConstraints"][0]["labelSelector"]["matchLabels"]
        self.assertLessEqual(spread_labels.items(), pod_template_labels(node_doc).items())

    def test_every_writer_rendered_at_plan_is_classified(self):
        for root in ("infra/cell/eks.tf", "infra/cell-addons/main.tf"):
            self.assertRegex((ROOT / root).read_text(encoding="utf-8"), r"\bbasis\s+=\s+\{ \"" + re.escape(KEY) + r"\" = \"" + VALUE + r"\" \}", root)
        found = tf_writers()
        self.assertEqual(sorted(found), sorted(WRITERS), "an add-on or Helm release without its class in WRITERS")
        for key, (kind, want) in WRITERS.items():
            count = len(SELECTS.findall(found[key]))
            self.assertEqual(count, want if kind == "selector" else 0, f"{key}: {count} nodeSelector = local.basis ({kind})")
        # Cilium operator runs 2 replicas on the two system nodes with the chart's required hostname podAntiAffinity (issue #109).
        cilium_tf = (ROOT / "infra/cell-addons/cilium.tf").read_text(encoding="utf-8")
        self.assertRegex(cilium_tf, r"(?m)^\s*replicas\s*=\s*2\b")
        # steuerung-ondemand registers with node.cilium.io/agent-not-ready to prevent vCluster wake races (issue #89).
        steuerung_tf = (ROOT / "infra/cell/steuerung.tf").read_text(encoding="utf-8")
        self.assertIn("node.cilium.io/agent-not-ready", steuerung_tf)
        # workspace-controller (charts/installation >= 0.1.6, nexus-workspaces#139) spreads across the two system nodes.
        inst_tf = (ROOT / "infra/cell-addons/installation.tf").read_text(encoding="utf-8")
        self.assertIn("topologySpreadConstraints", inst_tf)
        self.assertIn('topologyKey       = "kubernetes.io/hostname"', inst_tf)
        self.assertIn('whenUnsatisfiable = "DoNotSchedule"', inst_tf)
        self.assertIn("minDomains        = 2", inst_tf)
        self.assertIn('nodeTaintsPolicy  = "Honor"', inst_tf)
        self.assertIn('matchLabelKeys    = ["pod-template-hash"]', inst_tf)


class StreamsCannotSelectTheBase(unittest.TestCase):
    def test_system_nodes_carry_no_pool_label(self):
        # The node group's labels come from EKS only, so its nodes match no selector of pools.shared or pools.controlPlane.
        block = extract_tf_block((ROOT / "infra/cell/eks.tf").read_text(encoding="utf-8"), r'^resource "aws_eks_node_group" "system" \{')
        self.assertIn('node_group_name = "system-ondemand"', block)
        self.assertNotRegex(block, r"(?m)^\s*(labels|taint)\b")

    def test_layer_selectors_require_a_pool_label(self):
        # The layer's rule A1 admits a synced pod only with pools.shared's selector (or its own pool's, <prefix>/pool:
        # <stream>), a layer-owned pod only with pools.controlPlane's; a pod with any of them cannot reach a system node.
        inst = yaml.safe_load(INSTALLATION_GOLDEN.read_text(encoding="utf-8"))["installation"]
        pool = f"{inst['labelPrefix']}/pool"
        for name in ("shared", "controlPlane"):
            selector = inst["pools"][name]["nodeSelector"]
            self.assertIn(pool, selector, name)
            self.assertNotIn(KEY, selector, name)

    def test_a_stream_pod_of_the_pinned_layer_cannot_select_the_base(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, docs = layer_render(tmp)
        pods = [d for d in docs if d["kind"] in WORKLOADS]
        self.assertTrue(pods)
        inst = yaml.safe_load(INSTALLATION_GOLDEN.read_text(encoding="utf-8"))["installation"]
        pool = f"{inst['labelPrefix']}/pool"
        for d in pods:
            selector = pod_spec(d).get("nodeSelector") or {}
            self.assertIn(pool, selector, d["metadata"]["name"])
            self.assertNotEqual(selector.get(KEY), VALUE, d["metadata"]["name"])


if __name__ == "__main__":
    CHILDREN.extend(sys.argv[1:])
    unittest.main(argv=sys.argv[:1])
