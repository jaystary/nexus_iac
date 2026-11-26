#!/usr/bin/env python3
"""Placement of the base (docs/SPEC.md 4.1, "Placement of the base"; issue #102).

Every base workload that is not a DaemonSet selects the managed node group system-ondemand by the label EKS writes on its
nodes, and a Stream's pod cannot select that node group. Checked on the renders: the host chart (standalone and spec.core
goldens), the zentrale chart, the charts the host chart's Applications install (paths given as arguments, written by
tools/ausrollen/children.py and make pre-ci), and the layer's boundary chart at its pin (layer-contract/) with the
installation.yaml this base generates. The writers OpenTofu renders at plan (Argo CD, ESO, Cilium, the EKS add-ons, the
workspace controller's Application) are read as text: their values must name the same selector.

Usage: basis_test.py [CHILD_RENDER...]
"""

import pathlib
import re
import sys
import tempfile
import unittest

import yaml

from apps_login_contract_test import INSTALLATION_GOLDEN, helm_template, layer_render
from connect_test import ROOT, extract_tf_block

HERE = pathlib.Path(__file__).resolve().parent
KEY, VALUE = "eks.amazonaws.com/nodegroup", "system-ondemand"
BASIS = {KEY: VALUE}
WORKLOADS = ("Deployment", "StatefulSet", "Job", "CronJob", "Pod")
# Two-replica services: one replica per system node while there are two (topology spread over hostnames, DoNotSchedule).
SPREAD = {("zentrale", "keycloak")}
CHILDREN = []


def docs_of(path):
    return [d for d in yaml.safe_load_all(pathlib.Path(path).read_text(encoding="utf-8")) if isinstance(d, dict) and d.get("kind")]


def pod_spec(doc):
    spec = doc.get("spec") or {}
    if doc["kind"] == "CronJob":
        return spec["jobTemplate"]["spec"]["template"]["spec"]
    if doc["kind"] == "Pod":
        return spec
    return spec["template"]["spec"]


def hostname_spread(spec):
    return any(c.get("topologyKey") == "kubernetes.io/hostname" and c.get("whenUnsatisfiable") == "DoNotSchedule"
               and c.get("maxSkew") == 1 and c.get("nodeTaintsPolicy") == "Honor"
               for c in spec.get("topologySpreadConstraints") or [])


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

    def test_kernel_is_placed_by_policy(self):
        # nexus-kernel 0.2.0 renders no scheduling field: the policy is its placement (docs/SPEC.md 4.1).
        core = docs_of(HERE / "core-golden.yaml")
        policies = [d for d in core if d["kind"] == "MutatingAdmissionPolicy"]
        self.assertEqual([p["metadata"]["name"] for p in policies], ["basis-platz-core"])
        p = policies[0]["spec"]
        self.assertEqual(p["failurePolicy"], "Fail")
        self.assertEqual(p["matchConstraints"]["namespaceSelector"], {"matchLabels": {"kubernetes.io/metadata.name": "core"}})
        self.assertEqual(p["matchConstraints"]["resourceRules"][0]["resources"], ["pods"])
        expr = p["mutations"][0]["applyConfiguration"]["expression"]
        self.assertEqual(expr.count(f'nodeSelector: {{"{KEY}": "{VALUE}"}}'), 2, "both branches place the pod")
        self.assertIn('whenUnsatisfiable: "DoNotSchedule"', expr)
        bindings = [d for d in core if d["kind"] == "MutatingAdmissionPolicyBinding"]
        self.assertEqual([b["spec"]["policyName"] for b in bindings], ["basis-platz-core"])
        self.assertFalse([d for d in docs_of(HERE / "nordwind-golden.yaml") if d["kind"].startswith("MutatingAdmissionPolicy")])

    def test_writers_rendered_at_plan_name_the_selector(self):
        for root in ("infra/cell/eks.tf", "infra/cell-addons/main.tf"):
            self.assertRegex((ROOT / root).read_text(encoding="utf-8"), r"\bbasis\s+=\s+\{ \"" + re.escape(KEY) + r"\" = \"" + VALUE + r"\" \}", root)
        cell = (ROOT / "infra/cell/eks.tf").read_text(encoding="utf-8")
        self.assertIn("nodeSelector = local.basis", extract_tf_block(cell, r'^resource "aws_eks_addon" "coredns" \{'))
        speicher = (ROOT / "infra/cell/speicher.tf").read_text(encoding="utf-8")
        self.assertIn("nodeSelector    = local.basis", extract_tf_block(speicher, r'^resource "aws_eks_addon" "ebs" \{'))
        self.assertIn("nodeSelector = local.basis", extract_tf_block(speicher, r'^resource "aws_eks_addon" "snapshot_controller" \{'))
        cert = extract_tf_block((ROOT / "infra/cell/cert-manager.tf").read_text(encoding="utf-8"), r'^resource "aws_eks_addon" "cert_manager" \{')
        self.assertEqual(cert.count("nodeSelector"), 3)
        addons = (ROOT / "infra/cell-addons/main.tf").read_text(encoding="utf-8")
        self.assertIn('nodeSelector    = merge({ "kubernetes.io/os" = "linux", "kubernetes.io/arch" = "arm64" }, local.basis)', addons)
        eso = addons[addons.index("eso_values = ["):]
        self.assertEqual(eso[:eso.index("processClusterStore")].count("nodeSelector = local.basis"), 3, "ESO controller, webhook, cert controller")
        self.assertIn("nodeSelector = local.basis", (ROOT / "infra/cell-addons/cilium.tf").read_text(encoding="utf-8"))
        self.assertIn("nodeSelector = local.basis", (ROOT / "infra/cell-addons/installation.tf").read_text(encoding="utf-8"))
        # The kernel's placement needs the policy API, served from 1.36.
        self.assertIn('spec.core needs spec.kubernetes.minor 1.36', (ROOT / "infra/installationen/check.py").read_text(encoding="utf-8"))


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
