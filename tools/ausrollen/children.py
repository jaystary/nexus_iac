#!/usr/bin/env python3
"""Render every chart an Application of the host chart installs, with the values that Application passes it.

Usage: children.py RENDER OUT_DIR MANIFEST     (from the repository root; needs helm and crane on PATH)
RENDER is a render of infra/host/chart for the installation manifest MANIFEST, whose spec.kubernetes.minor is the version
each chart renders for. For each Application whose source is the installation's registry it writes
OUT_DIR/<Application>.yaml (its values in OUT_DIR/values/): a chart under paket/ is this checkout's (infra/host/<name>), a chart under spiegel/ is the
catalog pin of infra/spiegel/images.txt at the Application's digest, fetched once into $CHART_CACHE (default OUT_DIR/cache).
So the access rules and the image rule are checked against what Argo CD will apply, not against the values.
"""
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
SOURCE = re.compile(r"^oci://(?P<registry>.+?)/(?P<art>spiegel|paket)/(?P<name>.+)$")
# This checkout's charts by the name in their Chart.yaml.
OWN = {"observability": ROOT / "infra/host/observability"}
HELM_LAYER = "application/vnd.cncf.helm.chart.content.v1.tar+gzip"


def run(*argv):
    return subprocess.run(argv, check=True, capture_output=True, text=True).stdout


def archive(source, digest, cache):
    """The chart archive of a catalog pin, checked against its digest before use."""
    pins = [l.strip() for l in (ROOT / "infra/spiegel/images.txt").read_text().splitlines() if l.strip().startswith(source + ":")]
    if not any(p.endswith("@" + digest) for p in pins):
        raise SystemExit(f"children: no catalog line {source}:<tag>@{digest} in infra/spiegel/images.txt")
    path = cache / (digest.replace(":", "-") + ".tgz")
    if path.exists():
        return path
    cache.mkdir(parents=True, exist_ok=True)
    script = ROOT / "infra/spiegel/chart-oci.sh"
    if f"source={source}\n" in script.read_text():
        # No OCI upstream: chart-oci.sh fetches the release archive and checks its SHA-256.
        out = run(str(script), f"--archive={cache}/tmp", source.rsplit("/", 1)[1]).strip()
        os.replace(out, path)
        return path
    raw = subprocess.run(["crane", "manifest", f"{source}@{digest}"], check=True, capture_output=True).stdout
    if "sha256:" + hashlib.sha256(raw).hexdigest() != digest:
        raise SystemExit(f"children: the manifest of {source} is not {digest}")
    manifest = json.loads(raw)
    layer = one([l["digest"] for l in manifest["layers"] if l["mediaType"] == HELM_LAYER], source)
    data = subprocess.run(["crane", "blob", f"{source}@{layer}"], check=True, capture_output=True).stdout
    if "sha256:" + hashlib.sha256(data).hexdigest() != layer:
        raise SystemExit(f"children: the chart layer of {source} is not {layer}")
    path.write_bytes(data)
    return path


def one(items, what):
    if len(items) != 1:
        raise SystemExit(f"children: {what}: expected one, found {len(items)}")
    return items[0]


def main(argv):
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    render, out = pathlib.Path(argv[0]), pathlib.Path(argv[1])
    kube = yaml.safe_load(pathlib.Path(argv[2]).read_text())["spec"]["kubernetes"]["minor"] + ".0"
    cache = pathlib.Path(os.environ.get("CHART_CACHE") or out / "cache")
    out.mkdir(parents=True, exist_ok=True)
    count = 0
    for doc in yaml.safe_load_all(render.read_text()):
        if not (isinstance(doc, dict) and doc.get("kind") == "Application"):
            continue
        name, spec = doc["metadata"]["name"], doc["spec"]
        src = SOURCE.match(spec["source"]["repoURL"])
        if not src:
            raise SystemExit(f"children: Application {name} names a source outside the installation's registry")
        if src["art"] == "paket":
            chart = OWN[src["name"]]
        else:
            chart = archive(src["name"], spec["source"]["targetRevision"], cache)
        helm = spec["source"].get("helm", {})
        values = out / "values" / f"{name}.yaml"
        values.parent.mkdir(exist_ok=True)
        values.write_text(yaml.safe_dump(helm.get("valuesObject", {})))
        flags = ["--skip-tests"] if helm.get("skipTests") else []
        text = run("helm", "template", helm.get("releaseName", name), str(chart), "--namespace", spec["destination"]["namespace"],
                   "--kube-version", kube, "-f", str(values), *flags)
        (out / f"{name}.yaml").write_text(text)
        count += 1
    print(f"children: rendered {count} Application(s) into {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
