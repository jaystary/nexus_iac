#!/usr/bin/env python3
"""Hold the mirror list to what runs it.

Usage: consumers.py LIST [RENDER...]     (from any directory; exit 1 with one line per finding)
- every line of LIST has a consumer: its source (the reference without tag and digest) or its digest is named in a file
  Git tracks outside docs/, infra/spiegel/ and README.md files, or in a RENDER, or it stands in LAYER with its reason (a
  chart's default may supply the repository, so a values file may name only the digest);
- every mirror reference in those files and RENDERs, spiegel/<source> or ${...registry}/<source> of a root, names a
  source of LIST.
A line without a consumer is copied by make spiegel and gets an ECR repository for nothing.
"""
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
# Consumers outside this repository: the workspace layer runs these on the host (docs/SPEC.md 4.9; L = nexus-workspaces).
LAYER = {
    "registry.k8s.io/pause": "the pause image of the layer's admission probes (L harness/probes/boundary)",
    "ghcr.io/loft-sh/vcluster-oss": "the control plane of every Stream's virtual cluster (L charts/pins/vcluster-ring-defaults.yaml)",
    "ghcr.io/loft-sh/kubernetes": "the Kubernetes of every virtual cluster (L charts/pins/vcluster-ring-defaults.yaml)",
    "docker.io/coredns/coredns": "the CoreDNS of every virtual cluster (L charts/pins/vcluster-ring-defaults.yaml)",
    "charts.loft.sh/vcluster": "the vCluster chart the layer installs for every Stream",
}
# A reference with at least <host>/<name>; a bare host is a split registry value whose repository stands in another field.
REFERENCE = re.compile(r"(?:(?<![\w.-])spiegel/|registry\}/)([a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/[a-z0-9._-]+)+)")


def source(line):
    return line.split("@", 1)[0].rsplit(":", 1)[0]


def findings(listing, files):
    """listing: the text of LIST; files: name => text of every consumer candidate."""
    pins = [l.strip() for l in listing.splitlines() if l.strip() and not l.startswith("#")]
    sources = [source(p) for p in pins]
    out = []
    # shortcut: per source, so a second tag of a used source passes; check each digest once a consumer names every one.
    for s, pin in zip(sources, pins):
        named = re.compile(r"(?<![\w.-])" + re.escape(s) + r"(?![\w./-])|" + pin.rsplit(":", 1)[1])
        if s not in LAYER and not any(named.search(text) for text in files.values()):
            out.append(f"{s}: no consumer; delete the line or name what runs it")
    out += [f"LAYER names {s}, which is not a line of the list" for s in sorted(set(LAYER) - set(sources))]
    for name, text in files.items():
        out += [f"{name}: {r} is not a source of the list" for r in sorted(set(REFERENCE.findall(text)) - set(sources))]
    return out


def tracked():
    names = subprocess.run(["git", "-C", str(ROOT), "ls-files", "--cached", "--others", "--exclude-standard"],
                           check=True, capture_output=True, text=True).stdout.splitlines()
    keep = [n for n in names if not n.startswith(("docs/", "infra/spiegel/")) and pathlib.PurePath(n).name != "README.md"]
    return {n: (ROOT / n).read_text(encoding="utf-8", errors="replace") for n in keep if (ROOT / n).is_file()}


def main(argv):
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    files = tracked()
    files.update({r: pathlib.Path(r).read_text(encoding="utf-8") for r in argv[1:]})
    out = findings(pathlib.Path(argv[0]).read_text(encoding="utf-8"), files)
    for line in out:
        print(line)
    print(f"consumers: {len(files)} files, {len(out)} finding(s)")
    return 1 if out else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
