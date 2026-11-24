#!/usr/bin/env python3
"""Hold rendered manifests to the host's access and image rules.

Usage: render_check.py VALUES FILE...     exit 1 with one line per finding; REGISTRY is derived.registry of VALUES
- every container, init and ephemeral container of a workload, and the proxy image of an AgentgatewayParameters, is
  <REGISTRY>/spiegel/<source>@sha256:<64 hex>, also where a chart's default chooses it, or an own build of the
  installation's registry, <REGISTRY>/eigenbau/<name>@sha256:<64 hex> (the Zentrale's bootstrap image);
- no Service of type LoadBalancer or NodePort;
- no NetworkPolicy or CiliumNetworkPolicy in kube-system selects CoreDNS (k8s-app: kube-dns) for ingress: CoreDNS serves
  every pod of the cluster, and one such policy turns its ingress into an allow-list that drops every client not named.
"""
import re
import sys

import yaml

POD = {"Pod": ["spec"], "CronJob": ["spec", "jobTemplate", "spec", "template", "spec"]}
TEMPLATE = {"Deployment", "DaemonSet", "StatefulSet", "ReplicaSet", "Job", "ReplicationController"}


def dig(obj, path):
    for key in path:
        obj = (obj or {}).get(key)
    return obj or {}


def findings(doc, where, image):
    kind, meta = doc.get("kind"), doc.get("metadata") or {}
    name = f"{where}: {kind} {meta.get('namespace', '')}/{meta.get('name')}"
    path = POD.get(kind) or (["spec", "template", "spec"] if kind in TEMPLATE else None)
    if path:
        pod = dig(doc, path)
        for c in (pod.get("containers") or []) + (pod.get("initContainers") or []) + (pod.get("ephemeralContainers") or []):
            if not image.match(str(c.get("image"))):
                yield f"{name}: container {c.get('name')} runs {c.get('image')}"
    if kind == "AgentgatewayParameters":
        i = dig(doc, ["spec", "image"])
        ref = f"{i.get('registry')}/{i.get('repository')}@{i.get('digest')}"
        if not image.match(ref):
            yield f"{name}: proxy image {ref}"
    if kind == "Service" and dig(doc, ["spec"]).get("type") in ("LoadBalancer", "NodePort"):
        yield f"{name}: Service of type {doc['spec']['type']}"
    if kind in ("NetworkPolicy", "CiliumNetworkPolicy") and meta.get("namespace") == "kube-system":
        spec = doc.get("spec") or {}
        labels = dig(spec, ["podSelector", "matchLabels"]) if kind == "NetworkPolicy" else dig(spec, ["endpointSelector", "matchLabels"])
        dns = any(k.split(":")[-1] == "k8s-app" and v == "kube-dns" for k, v in labels.items())
        ingress = spec.get("ingress") or spec.get("ingressDeny") or "Ingress" in (spec.get("policyTypes") or [])
        if dns and ingress:
            yield f"{name}: selects CoreDNS for ingress"


def main(argv):
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    with open(argv[0], encoding="utf-8") as f:
        registry = yaml.safe_load(f)["derived"]["registry"]
    image = re.compile(re.escape(registry) + r"/(spiegel/[^@\s]+|eigenbau/[a-z0-9-]+)@sha256:[0-9a-f]{64}$")
    out, count = [], 0
    for where in argv[1:]:
        with open(where, encoding="utf-8") as f:
            for doc in yaml.safe_load_all(f):
                if isinstance(doc, dict) and doc.get("kind"):
                    count += 1
                    out += list(findings(doc, where, image))
    for line in out:
        print(line)
    print(f"render_check: {count} objects, {len(out)} finding(s)")
    return 1 if out else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
