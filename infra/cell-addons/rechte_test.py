#!/usr/bin/env python3
"""rechte.json holds every kind Argo CD must write: those of the host chart and those of the workspace layer.

Usage: rechte_test.py   (from anywhere; reads rechte.json beside it and the committed render of the host chart)
Exit 0 when nothing is missing, else 1 with one line per missing kind.
"""

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
GOLDEN = HERE.parent / "host" / "chart" / "ci" / "nordwind-golden.yaml"

# The kinds the workspace layer applies through Argo CD and prunes when a Stream goes (docs/SPEC.md 4.6; the layer's own
# list is the ClusterRole in its deploy/throwaway-host/templates/argocd.yaml): (group, resource, kind, cluster-scoped).
LAYER = [
    ("", "secrets", "Secret", False),
    ("", "pods", "Pod", False),
    ("scheduling.k8s.io", "priorityclasses", "PriorityClass", True),
    ("flowcontrol.apiserver.k8s.io", "flowschemas", "FlowSchema", True),
    ("flowcontrol.apiserver.k8s.io", "prioritylevelconfigurations", "PriorityLevelConfiguration", True),
    ("admissionregistration.k8s.io", "validatingadmissionpolicies", "ValidatingAdmissionPolicy", True),
    ("admissionregistration.k8s.io", "validatingadmissionpolicybindings", "ValidatingAdmissionPolicyBinding", True),
    ("karpenter.sh", "nodepools", "NodePool", True),
    ("spire.spiffe.io", "clusterspiffeids", "ClusterSPIFFEID", True),
    ("gateway.networking.k8s.io", "tlsroutes", "TLSRoute", False),
    ("snapshot.storage.k8s.io", "volumesnapshots", "VolumeSnapshot", False),
    ("cilium.io", "ciliumnetworkpolicies", "CiliumNetworkPolicy", False),
    ("argoproj.io", "appprojects", "AppProject", False),
    ("argoproj.io", "applicationsets", "ApplicationSet", False),
    ("monitoring.coreos.com", "prometheusrules", "PrometheusRule", False),
]
# What the Applications of the host chart render beyond the chart's own kinds (spire, observability).
APPLICATIONS = [
    ("apps", "statefulsets", "StatefulSet", False),
    ("storage.k8s.io", "csidrivers", "CSIDriver", True),
    ("admissionregistration.k8s.io", "validatingwebhookconfigurations", "ValidatingWebhookConfiguration", True),
    ("", "persistentvolumeclaims", "PersistentVolumeClaim", False),
]
WRITE = {"get", "list", "watch", "create", "update", "patch"}


def plural(kind):
    name = kind.lower()
    if name.endswith("y"):
        return name[:-1] + "ies"
    return name + ("es" if name.endswith("s") else "s")


def rendered(text):
    """(group, resource, kind, None) of every object in a helm template output; a render does not tell the scope."""
    out = set()
    for doc in re.split(r"(?m)^---[ \t]*$", text):
        api = re.search(r"(?m)^apiVersion:[ \t]*(\S+)", doc)
        kind = re.search(r"(?m)^kind:[ \t]*(\S+)", doc)
        if not (api and kind):
            continue
        group = api.group(1).rpartition("/")[0]
        out.add((group, plural(kind.group(1)), kind.group(1), None))
    return out


def findings(rights, needed, verbs):
    out = []
    for group, resource, kind, cluster in sorted(needed):
        granted = set()
        for rule in rights["clusterRules"]:
            if group in rule["apiGroups"] and resource in rule["resources"]:
                granted |= set(rule["verbs"])
        if not verbs <= granted:
            out.append(f"rechte.json clusterRules: {group or 'core'}/{resource} lacks {sorted(verbs - granted)}")
        lists = ["clusterResourceWhitelist", "namespaceResourceWhitelist"] if cluster is None else ["clusterResourceWhitelist" if cluster else "namespaceResourceWhitelist"]
        if not any({"group": group, "kind": kind} in rights[name] for name in lists):
            out.append(f"rechte.json {' or '.join(lists)}: {group or 'core'}/{kind} missing")
    return out


def main():
    rights = json.loads((HERE / "rechte.json").read_text(encoding="utf-8"))
    host = rendered(GOLDEN.read_text(encoding="utf-8"))
    assert host, f"{GOLDEN} holds no object"
    out = findings(rights, host, WRITE) + findings(rights, set(APPLICATIONS), WRITE) + findings(rights, set(LAYER), WRITE | {"delete"})
    for line in out:
        print(line)
    print(f"rechte: {len(host)} kinds of the host chart, {len(LAYER)} of the layer, {len(out)} finding(s)")
    return 1 if out else 0


if __name__ == "__main__":
    sys.exit(main())
