#!/usr/bin/env python3
"""rechte.json holds exactly the kinds Argo CD must write: those of the host chart, of the charts its Applications install,
and of the workspace layer, each in the whitelist of its scope, and exactly the charts those Applications pull.

Usage: rechte_test.py CHILD_RENDER...   (from anywhere; reads rechte.json beside it, the committed render of the host chart
and the renders tools/ausrollen/children.py writes for its Applications)
Exit 0 when rechte.json grants what is needed and nothing more, else 1 with one line per finding.
"""

import json
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
GOLDEN = HERE.parent / "host" / "chart" / "ci" / "nordwind-golden.yaml"
CORE_GOLDEN = HERE.parent / "host" / "chart" / "ci" / "core-golden.yaml"
# Unpublished local-build OCI charts (not in infra/spiegel/images.txt; authorized separately in AppProject sourceRepos).
UNPUBLISHED_CHARTS = {"nexus-v2/charts/nexus-kernel", "nexus-normen/charts/normen"}

# The kinds the workspace layer applies through Argo CD and prunes when a Stream goes (docs/SPEC.md 4.6; the layer's own
# list is the ClusterRole in its deploy/throwaway-host/templates/argocd.yaml, charts/installation/templates/host-appproject.yaml,
# and charts/boundary/templates/delivery.yaml for Application stream-<name>-root pruned on sleeping/detached):
# (group, resource, kind, cluster-scoped).
LAYER = [
    ("", "limitranges", "LimitRange", False),
    ("", "resourcequotas", "ResourceQuota", False),
    ("", "secrets", "Secret", False),
    ("", "serviceaccounts", "ServiceAccount", False),
    ("", "pods", "Pod", False),
    ("batch", "cronjobs", "CronJob", False),
    ("batch", "jobs", "Job", False),
    ("networking.k8s.io", "networkpolicies", "NetworkPolicy", False),
    ("rbac.authorization.k8s.io", "clusterroles", "ClusterRole", True),
    ("rbac.authorization.k8s.io", "clusterrolebindings", "ClusterRoleBinding", True),
    ("rbac.authorization.k8s.io", "roles", "Role", False),
    ("rbac.authorization.k8s.io", "rolebindings", "RoleBinding", False),
    ("scheduling.k8s.io", "priorityclasses", "PriorityClass", True),
    ("flowcontrol.apiserver.k8s.io", "flowschemas", "FlowSchema", True),
    ("flowcontrol.apiserver.k8s.io", "prioritylevelconfigurations", "PriorityLevelConfiguration", True),
    ("admissionregistration.k8s.io", "validatingadmissionpolicies", "ValidatingAdmissionPolicy", True),
    ("admissionregistration.k8s.io", "validatingadmissionpolicybindings", "ValidatingAdmissionPolicyBinding", True),
    ("karpenter.sh", "nodepools", "NodePool", True),
    ("spire.spiffe.io", "clusterspiffeids", "ClusterSPIFFEID", True),
    ("agentgateway.dev", "agentgatewaypolicies", "AgentgatewayPolicy", False),
    ("gateway.networking.k8s.io", "httproutes", "HTTPRoute", False),
    ("gateway.networking.k8s.io", "referencegrants", "ReferenceGrant", False),
    ("gateway.networking.k8s.io", "tlsroutes", "TLSRoute", False),
    ("snapshot.storage.k8s.io", "volumesnapshots", "VolumeSnapshot", False),
    ("cilium.io", "ciliumnetworkpolicies", "CiliumNetworkPolicy", False),
    ("argoproj.io", "applications", "Application", False),
    ("argoproj.io", "appprojects", "AppProject", False),
    ("argoproj.io", "applicationsets", "ApplicationSet", False),
    ("monitoring.coreos.com", "prometheusrules", "PrometheusRule", False),
]
# Retired host-chart kinds kept for the transition release (host chart 0.1.30–0.1.47) with delete permission so Argo CD declaratively
# prunes MutatingAdmissionPolicy/basis-platz-core (Prune=true) on standing installations upgraded from <= 0.1.29
# after nexus-kernel 0.2.2+ native placement replaced vorlagen/core/platz.yaml.
RETIRED_PRUNE = [
    ("admissionregistration.k8s.io", "mutatingadmissionpolicies", "MutatingAdmissionPolicy", True),
    ("admissionregistration.k8s.io", "mutatingadmissionpolicybindings", "MutatingAdmissionPolicyBinding", True),
]
# Built-in kinds without a namespace; a CRD in a render tells its own scope.
CLUSTER = {
    ("", "Namespace"), ("", "PersistentVolume"), ("apiextensions.k8s.io", "CustomResourceDefinition"),
    ("rbac.authorization.k8s.io", "ClusterRole"), ("rbac.authorization.k8s.io", "ClusterRoleBinding"),
    ("storage.k8s.io", "StorageClass"), ("storage.k8s.io", "CSIDriver"), ("scheduling.k8s.io", "PriorityClass"),
    ("node.k8s.io", "RuntimeClass"), ("snapshot.storage.k8s.io", "VolumeSnapshotClass"),
    ("flowcontrol.apiserver.k8s.io", "FlowSchema"), ("flowcontrol.apiserver.k8s.io", "PriorityLevelConfiguration"),
    ("networking.k8s.io", "IngressClass"),
} | {("admissionregistration.k8s.io", k) for k in ("ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding",
     "MutatingAdmissionPolicy", "MutatingAdmissionPolicyBinding", "ValidatingWebhookConfiguration", "MutatingWebhookConfiguration")}
WRITE = {"get", "list", "watch", "create", "update", "patch"}
# Writing a role that grants more than the writer holds needs these two.
ROLES = {("rbac.authorization.k8s.io", "clusterroles"), ("rbac.authorization.k8s.io", "roles")}


def plural(kind):
    name = kind.lower()
    if name.endswith("y") and name[-2:-1] not in "aeiou":
        return name[:-1] + "ies"
    if name.endswith("s"):
        return name + "es" if name.endswith("ss") else name
    return name + "s"


def docs(path):
    return [d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if isinstance(d, dict) and d.get("kind")]


def needed(objects):
    """{(group, resource, kind): cluster-scoped} of every object; the plural and scope of a CRD in the renders win."""
    crds = {(d["spec"]["group"], d["spec"]["names"]["kind"]): (d["spec"]["names"]["plural"], d["spec"]["scope"] == "Cluster")
            for d in objects if d["kind"] == "CustomResourceDefinition"}
    out = {}
    for d in objects:
        group, kind = d["apiVersion"].rpartition("/")[0], d["kind"]
        resource, cluster = crds.get((group, kind), (plural(kind), (group, kind) in CLUSTER))
        out[(group, resource, kind)] = cluster
    return out


def app_sources(app):
    spec = app.get("spec") or {}
    if "sources" in spec:
        return [s for s in (spec["sources"] or []) if isinstance(s, dict)]
    return [spec["source"]] if isinstance(spec.get("source"), dict) else []


def main(children):
    rights = json.loads((HERE / "rechte.json").read_text(encoding="utf-8"))
    host = docs(GOLDEN)
    assert host, f"{GOLDEN} holds no object"
    core_host = docs(CORE_GOLDEN)
    assert core_host, f"{CORE_GOLDEN} holds no object"
    all_docs = host + core_host + [d for c in children for d in docs(Path(c))]
    rendered = needed(all_docs)
    # Force=true deletes and recreates immutable objects (e.g. StorageClass), Prune=true lets a sync delete an object that
    # left the render (NodePool shared asleep), and hook-delete-policy deletes hook objects after execution, so Argo CD
    # needs delete on those kinds even on permanent hosts.
    crds = {(d["spec"]["group"], d["spec"]["names"]["kind"]): d["spec"]["names"]["plural"]
            for d in all_docs if d["kind"] == "CustomResourceDefinition"}
    force_delete = set()
    for d in all_docs:
        anns = (d.get("metadata") or {}).get("annotations") or {}
        opts = anns.get("argocd.argoproj.io/sync-options", "")
        hook_del = (anns.get("argocd.argoproj.io/hook-delete-policy") or "").strip()
        if {"Force=true", "Prune=true"} & {o.strip() for o in opts.split(",")} or hook_del:
            g, k = d["apiVersion"].rpartition("/")[0], d["kind"]
            force_delete.add((g, crds.get((g, k), plural(k))))
    want = {(g, r): WRITE | ({"bind", "escalate"} if (g, r) in ROLES else set()) | ({"delete"} if (g, r) in force_delete else set())
            for g, r, _ in rendered}
    scope = {(g, k): c for (g, _, k), c in rendered.items()}
    for g, r, k, c in LAYER + RETIRED_PRUNE:
        want[(g, r)] = want.get((g, r), WRITE) | {"delete"}
        scope[(g, k)] = c

    out = []
    granted = {}
    for rule in rights["clusterRules"]:
        for g in rule["apiGroups"]:
            for r in rule["resources"]:
                if (g, r) in granted:
                    out.append(f"rechte.json clusterRules: {g or 'core'}/{r} in two rules")
                granted[(g, r)] = set(rule["verbs"])
    for key in sorted(set(want) | set(granted)):
        if want.get(key) != granted.get(key):
            out.append(f"rechte.json clusterRules: {key[0] or 'core'}/{key[1]} grants {sorted(granted.get(key, []))}, needs {sorted(want.get(key, []))}")
    for name, cluster in (("clusterResourceWhitelist", True), ("namespaceResourceWhitelist", False)):
        have = {(e["group"], e["kind"]) for e in rights[name]}
        need = {gk for gk, c in scope.items() if c == cluster}
        out += [f"rechte.json {name}: {g or 'core'}/{k} missing" for g, k in sorted(need - have)]
        out += [f"rechte.json {name}: {g or 'core'}/{k} not needed" for g, k in sorted(have - need)]

    charts = {s["repoURL"].split("/spiegel/", 1)[1] for a in host + core_host
              if a["kind"] == "Application"
              for s in app_sources(a)
              if "/spiegel/" in s.get("repoURL", "")} - UNPUBLISHED_CHARTS
    if set(rights["ociCharts"]) != charts:
        out.append(f"rechte.json ociCharts: {sorted(rights['ociCharts'])}, the Applications pull {sorted(charts)}")

    for line in out:
        print(line)
    print(f"rechte: {len(rendered)} kinds rendered, {len(LAYER)} of the layer, {len(out)} finding(s)")
    return 1 if out else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
