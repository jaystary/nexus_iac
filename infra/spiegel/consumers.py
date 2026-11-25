#!/usr/bin/env python3
"""Hold the mirror list to what runs it.

Usage: consumers.py LIST RENDER...     (from any directory; exit 1 with one line per finding)
- every line of LIST has a consumer: its source (the reference without tag and digest) or its digest is named in a file
  Git tracks outside docs/, infra/spiegel/ and README.md files, or in a RENDER, or it stands in LAYER with its reason (a
  chart's default may supply the repository, so a values file may name only the digest);
- every mirror reference in those files and RENDERs, spiegel/<source>[:<tag>][@<digest>] or ${...registry}/<source> of a
  root, names a source of LIST, and a digest it carries is that source's digest in LIST or one of CHILDREN;
- every RENDER holds at least one object. An AgentgatewayParameters in a RENDER counts with its proxy image joined from
  spec.image registry, repository and digest.
Known limit: text counts, so a comment, a drill or a test naming a source keeps its line (the drills' images on purpose).
A line without a consumer is copied by make spiegel and gets an ECR repository for nothing.
"""
import json
import pathlib
import re
import subprocess
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
# Consumers outside this repository: the workspace layer runs these on the host (docs/SPEC.md 4.9; L = nexus-workspaces).
LAYER = {
    "ghcr.io/loft-sh/vcluster-oss": "the control plane of every Stream's virtual cluster (L charts/pins/vcluster-ring-defaults.yaml)",
    "ghcr.io/loft-sh/kubernetes": "the Kubernetes of every virtual cluster (L charts/pins/vcluster-ring-defaults.yaml)",
    "docker.io/coredns/coredns": "the CoreDNS of every virtual cluster (L charts/pins/vcluster-ring-defaults.yaml)",
    "charts.loft.sh/vcluster": "the vCluster chart the layer installs for every Stream",
}
# Per-architecture images of an index in LIST, which a template pins instead of the index.
CHILDREN = {
    "sha256:799c17dcbd6f2c93f2c84f69667aa74b250ce91986096cc990a12abfc8871799":
        "the amd64 image of the kata-deploy 4.3.1 index (host chart vorlagen/kata/kata.yaml; sandboxed nodes are x86)",
}
# The observability chart runs the arm64 image of each index, as its pins file records it.
CHILDREN.update({c["arm64_digest"]: f"the arm64 image of {c['source']} (infra/host/observability/upstream.json)"
                 for c in json.loads((ROOT / "infra/host/observability/upstream.json").read_text())["components"].values()})
# A reference with at least <host>/<name>; a bare host is a split registry value whose repository stands in another field.
REFERENCE = re.compile(r"(?:(?<![\w.-])spiegel/|registry\}/)([a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/[a-z0-9._-]+)+)"
                       r"(?::[\w.-]+)?(?:@(sha256:[0-9a-f]{64}))?")


def source(line):
    return line.split("@", 1)[0].rsplit(":", 1)[0]


def findings(listing, files):
    """listing: the text of LIST; files: name => text of every consumer candidate."""
    pins = [l.strip() for l in listing.splitlines() if l.strip() and not l.startswith("#")]
    digests = {}
    for p in pins:
        digests.setdefault(source(p), set()).add(p.rsplit("@", 1)[-1])
    out = []
    # shortcut: per source, so a second tag of a used source passes; check each digest once a consumer names every one.
    for p in pins:
        s = source(p)
        # The digest's hex alone: a chart may take it as a tag after "<repository>@sha256".
        named = re.compile(r"(?<![\w.-])" + re.escape(s) + r"(?![\w./-])|" + re.escape(p.rsplit("sha256:", 1)[-1]))
        if s not in LAYER and not any(named.search(text) for text in files.values()):
            out.append(f"{s}: no consumer; delete the line or name what runs it")
    out += [f"LAYER names {s}, which is not a line of the list" for s in sorted(set(LAYER) - set(digests))]
    for name, text in files.items():
        for s, d in sorted(set(REFERENCE.findall(text))):
            if s not in digests:
                out.append(f"{name}: {s} is not a source of the list")
            elif d and d not in digests[s] and d not in CHILDREN:
                out.append(f"{name}: {s}@{d} is not the digest of its line")
    return out


def render(path):
    """The text of a render with the joined proxy images, and how many objects it holds."""
    text = pathlib.Path(path).read_text(encoding="utf-8")
    docs = [d for d in yaml.safe_load_all(text) if isinstance(d, dict) and d.get("kind")]
    proxies = [(d.get("spec") or {}).get("image") or {} for d in docs if d["kind"] == "AgentgatewayParameters"]
    return text + "".join(f"\n{i.get('registry')}/{i.get('repository')}@{i.get('digest')}" for i in proxies), len(docs)


def tracked():
    names = subprocess.run(["git", "-C", str(ROOT), "ls-files"], check=True, capture_output=True, text=True).stdout.splitlines()
    keep = [n for n in names if not n.startswith(("docs/", "infra/spiegel/")) and pathlib.PurePath(n).name != "README.md"]
    return {n: (ROOT / n).read_text(encoding="utf-8", errors="replace") for n in keep if (ROOT / n).is_file()}


def main(argv):
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 1
    files, out = tracked(), []
    for r in argv[1:]:
        files[r], count = render(r)
        if not count:
            out.append(f"{r}: the render holds no object")
    out += findings(pathlib.Path(argv[0]).read_text(encoding="utf-8"), files)
    for line in out:
        print(line)
    print(f"consumers: {len(files)} files, {len(argv) - 1} renders, {len(out)} finding(s)")
    return 1 if out else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
