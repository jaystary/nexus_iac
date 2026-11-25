#!/usr/bin/env python3
"""Enforce the exact approved E-39 release before any mirror credentials exist."""
import datetime
import json
import pathlib
import re
import sys

# Metrics stack source indices carried over from the starting material (Grafana, Loki and Tempo were removed).
OBSERVABILITY_PINS = (
    'docker.io/otel/opentelemetry-collector-contrib:0.164.0@sha256:340c9ca6a36617084c6661bdc4f0fe92b7cda5a805d61673ec8db375fddc522b',
    'docker.io/grafana/mimir:3.2.4@sha256:e4ff85d922c7c0a5131576d2659a1b98b3abfd73c92448dccf8ad3a6049a7ed8',
)

# E14.10: Helm charts are OCI artifacts in the catalog. Each exact pin carries its release instant (GitHub release);
# the mirror stays closed until the minimum age has passed. shortcut: 7 days until the Blaupause v1 acceptance (E-76 point 10), 14 days afterwards.
CHART_MIN_AGE = datetime.timedelta(days=7)
CHART_RELEASES = {
    "ghcr.io/argoproj/argo-helm/argo-cd:10.18.0@sha256:b9e529e96ae02d215dd4a3d354a40f7f393f4a3379337114de5926f99b7ac52e":
        datetime.datetime(2026, 11, 11, 15, 5, 40, tzinfo=datetime.timezone.utc),
    "go.temporal.io/helm-charts/temporal:1.7.0@sha256:b8e8cdbed004ff49390abe59eb64f463e372f68e6547fe3d92f213e987e53ac6":
        datetime.datetime(2026, 9, 12, 1, 21, 5, tzinfo=datetime.timezone.utc),
    "registry.k8s.io/kueue/charts/kueue:0.20.4@sha256:f583edffec554671dba5c0d4df0676b35984b7c678b0f722298a53db562bfd8b":
        datetime.datetime(2026, 10, 29, 13, 20, 20, tzinfo=datetime.timezone.utc),
    "charts.loft.sh/vcluster:0.38.0@sha256:4edcf81eae4f5c47a7c6c0f2ff5ee8649fe6eeba447c602fb02fd1a4ff70ce65":
        datetime.datetime(2026, 11, 17, 14, 55, 13, tzinfo=datetime.timezone.utc),
    "ghcr.io/external-secrets/charts/external-secrets:2.15.0@sha256:839666a0c7dd395b4c6bdc616e31b3a839407afbedf33620696578ab6f2268cb":
        datetime.datetime(2026, 11, 10, 11, 18, 9, tzinfo=datetime.timezone.utc),
    "quay.io/jetstack/charts/cert-manager:v1.21.2@sha256:634dce9c13b56677a2c05e2ab76c312d0be2664022d5dd05815da67e1fd5f610":
        datetime.datetime(2026, 9, 11, 6, 54, 32, tzinfo=datetime.timezone.utc),
    # Spec 60 (E23.82): both charts of the GitHub release gha-runner-scale-set-0.15.1.
    "ghcr.io/actions/actions-runner-controller-charts/gha-runner-scale-set-controller:0.15.1@sha256:c2497a6dedaaa723322abfe9ea2f5a81b9b8fbb90b38e45d7835b6c7629a3aae":
        datetime.datetime(2026, 10, 23, 15, 27, 31, tzinfo=datetime.timezone.utc),
    "ghcr.io/actions/actions-runner-controller-charts/gha-runner-scale-set:0.15.1@sha256:2ae7e43db61047aa3c4182e73c8f58ace35e796fa07d41b64fb3c39e81e1f365":
        datetime.datetime(2026, 10, 23, 15, 27, 31, tzinfo=datetime.timezone.utc),
    # Cilium 1.20.5: the GitHub release instant; the chart reached quay.io at 2026-11-17T09:47:59Z.
    "quay.io/cilium/charts/cilium:1.20.5@sha256:873a782bf1064b08fbb05f64c4ed50fcb66d6f05f981f817bddd91f038b69935":
        datetime.datetime(2026, 11, 17, 9, 53, 42, tzinfo=datetime.timezone.utc),
}
CHART_REPOSITORIES = ("ghcr.io/argoproj/argo-helm/", "go.temporal.io/helm-charts/", "charts.loft.sh/", "registry.k8s.io/kueue/charts/", "ghcr.io/external-secrets/charts/", "quay.io/jetstack/charts/",
                      "ghcr.io/actions/actions-runner-controller-charts/", "quay.io/cilium/charts/")
# The hardened SPIRE chart of the host chart's Application spire; chart-oci.sh packs its release archive.
CHART_REPOSITORIES += ("spiffe.github.io/helm-charts-hardened/",)
CHART_RELEASES["spiffe.github.io/helm-charts-hardened/spire:0.31.0@sha256:a3e4ac4762c53200e4aa24d94bf5caf6a6c64aff930578147e3be3b5af3d11e9"] = \
    datetime.datetime(2026, 11, 16, 13, 59, 49, tzinfo=datetime.timezone.utc)
# The entry controller's chart of the release agentgateway v1.7.0.
CHART_REPOSITORIES += ("cr.agentgateway.dev/charts/",)
CHART_RELEASES["cr.agentgateway.dev/charts/agentgateway:v1.7.0@sha256:40340d639e35206317c934e9af3e29575cf7c5377b2940679732baac6e108c15"] = \
    datetime.datetime(2026, 10, 27, 17, 18, 28, tzinfo=datetime.timezone.utc)

# The images the host's own releases and the host chart start: each exact pin with the creation instant of its arm64 image
# (crane config --platform linux/arm64, read 2026-11-24), held to the chart rule. A line of these repositories without its
# entry is refused (fail closed). shortcut: the creation instant stands in for a release date; a project's release page
# replaces it where one exists.
IMAGE_RELEASES = {
    "quay.io/argoproj/argocd:v3.6.1@sha256:296e3d74f449b2ce45265613fcb68c18ed7366488360c8ea32f5f2a93d2e5c54": "2026-11-04T13:48:52Z",
    "docker.io/library/redis:8.2.10-alpine@sha256:0f16771e42330c740f93cc57e2ebd1d60c75569b6e4e2aa90ff4bc8f65618078": "2026-09-21T17:41:21Z",
    "ghcr.io/external-secrets/external-secrets:v2.15.0@sha256:6888f243e5f8f7592c6d7fae2a5547c9e33531441b47b53807b9093b25a00e31": "2026-11-09T16:01:55Z",
    "public.ecr.aws/karpenter/controller:1.15.0@sha256:ab0f953e1460c61566d48209b517734ba79fe2105f335af1ff85faa8b6baf157": "2026-10-10T05:53:22Z",
    "ghcr.io/spiffe/spire-server:1.16.0@sha256:ff546f4c62dafc479a0cd79eae9a7b6df2975754d75efd31706098e0d7548837": "2026-11-05T18:27:27Z",
    "ghcr.io/spiffe/spire-agent:1.16.0@sha256:ab3a8ce70435374cc5d84c81eabf0278dc046ddbc0a736d59694ba9e5975b1b6": "2026-11-05T18:27:34Z",
    "ghcr.io/spiffe/spiffe-csi-driver:0.3.0@sha256:53bfb07bdde667f7f20f0d46cadca17043064c48d7603902fd090f03f38a40a1": "2026-10-23T12:05:31Z",
    "ghcr.io/spiffe/spire-controller-manager:0.8.1@sha256:4d2e7d0f46535190a0fb6b276db44b8b3fd9376b9f42e58c643ba407a3e5e15e": "2026-10-31T13:40:18Z",
    "registry.k8s.io/sig-storage/csi-node-driver-registrar:v2.18.0@sha256:b7fefd08651f00ac4df1a196ed4c621c2451fbb899297fe9fad9e36c667af0c0": "2026-09-04T11:30:40Z",
    "cr.agentgateway.dev/controller:v1.7.0@sha256:87c1363bf0cbc7fdb375866e592294114c8763097d2d0c9fc45fcb1fe00a4ab8": "2026-10-27T16:37:36Z",
    "cr.agentgateway.dev/agentgateway:v1.7.0@sha256:60216aafb03d37f94e952ff3d51d2f630a65b10ecaebdc0a864882f92610c45b": "2026-10-27T17:03:51Z",
    "docker.io/grafana/alloy:v1.22.0@sha256:9acc2529bc1edb7f5b2bd801dd8334ebc80c158e3a9e5526ecd7c9a273d43189": "2026-11-13T15:09:01Z",
    "ghcr.io/loft-sh/vcluster-oss:0.38.0@sha256:d8214360f7c1c62eabce0f15ca39d5a701b95bfb82b4a4bc0e9233f591e7f3d4": "2026-11-17T14:49:32Z",
    "ghcr.io/loft-sh/kubernetes:v1.36.6@sha256:967b956bd407adcacc5e6323bb20346c58e190d8a292cc63dea7cef60b5e9cbc": "2026-10-28T19:11:14Z",
    "ghcr.io/loft-sh/kubernetes:v1.35.10@sha256:6113017f3f3508497063a82c3b3b553f5b9475c4383dbbe2a4d5479a47141286": "2026-10-28T19:07:57Z",
    "docker.io/coredns/coredns:1.15.0@sha256:0a9d8c8ddf34347eb59aad9a8784f0710de88d6d112726d11d271f9bc6daca26": "2026-10-21T03:28:00Z",
    "docker.io/library/python:3.14.10-alpine3.24@sha256:5862d971d1f0ae26b258cefa4e893556b1d3aba81bd2ff30888704ad378bab67": "2026-11-05T19:24:34Z",
    "docker.io/library/python:3.15.2-slim-trixie@sha256:3053ea19f29305df68292b41291d621e0cbc9c1c826822c631713891ea0b64e9": "2026-10-28T01:59:54Z",
}
IMAGE_REPOSITORIES = tuple(sorted({pin.split(":", 1)[0] + ":" for pin in IMAGE_RELEASES}))

KATA_REPOSITORY = "quay.io/kata-containers/kata-deploy"
KATA_PIN = KATA_REPOSITORY + ":4.3.1@sha256:7399058e3e6378a766770345abcf9b20b53611a419b1b56e71162c6ac1bf625a"
KATA_AGE_DECISION = "E-39"
KATA_ELIGIBLE = datetime.datetime(2026, 11, 4, 21, 47, 55, tzinfo=datetime.timezone.utc)


def release_time_ceiling(value):
    """Earliest representable microsecond at or after the actual release instant."""
    match = re.fullmatch(
        r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})"
        r"(?:\.([0-9]{1,9}))?(Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])",
        value,
    )
    if not match or match[3] == "-00:00":
        raise ValueError("A release timestamp with known RFC3339 offset is required")
    fraction = (match[2] or "").ljust(9, "0")
    zone = "+00:00" if match[3] == "Z" else match[3]
    instant = datetime.datetime.fromisoformat(match[1] + "." + fraction[:6] + zone)
    if fraction[6:] != "000":
        instant += datetime.timedelta(microseconds=1)
    return instant


def check(catalog, now):
    """Pure clock seam for fixtures; the CLI always supplies its actual UTC clock."""
    if now.tzinfo is None:
        raise ValueError("An aware native clock is required")
    approved = {pin.split(":", 1)[0]: pin for pin in OBSERVABILITY_PINS}
    seen = set()
    for raw in catalog.splitlines():
        line = raw.strip()
        for repository, pin in approved.items():
            if line.startswith(repository + ":") or line.startswith(repository + "@"):
                if line != pin or repository in seen:
                    raise ValueError("The exact single E-36 mirror pin is required")
                seen.add(repository)
    found = False
    charts = set()
    for raw in catalog.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(CHART_REPOSITORIES):
            if line in charts or line not in CHART_RELEASES:
                raise ValueError("Only the exact single approved chart pins are allowed")
            if now < CHART_RELEASES[line] + CHART_MIN_AGE:
                raise ValueError("Chart mirror closed: the minimum release age is not reached")
            charts.add(line)
        if line.startswith(IMAGE_REPOSITORIES):
            if line not in IMAGE_RELEASES:
                raise ValueError("An image of the host without its creation instant in age.py IMAGE_RELEASES")
            if now < release_time_ceiling(IMAGE_RELEASES[line]) + CHART_MIN_AGE:
                raise ValueError("Image mirror closed: the minimum age is not reached")
        if line.startswith(KATA_REPOSITORY):
            if found or line != KATA_PIN:
                raise ValueError("The exact single Kata4.3.1 mirror pin is required")
            found = True
    if found:
        if KATA_AGE_DECISION not in (None, "E-39"):
            raise ValueError("Unknown Kata age decision")
        if KATA_AGE_DECISION != "E-39" and now < KATA_ELIGIBLE:
            raise ValueError("Kata4.3.1 mirror closed: age decision missing and 14-day minimum not reached")


CRATES_IO = ("registry+https://github.com/rust-lang/crates.io-index", "sparse+https://index.crates.io/")


def lock_pins(name, text):
    """Pin keys of one artefact list: image/chart lines as written, 'go:<module>@<version>', 'npm:<name>@<version>',
    'crate:<name>@<version>'."""
    if name == "images.txt":
        exempt = set(OBSERVABILITY_PINS) | {KATA_PIN}  # E-36 and E-39 age exceptions, checked by check()
        return {l.strip() for l in text.splitlines() if l.strip() and not l.startswith("#")} - exempt
    if name == "go.sum":  # '<module> <version>/go.mod' lines only prove the module graph, not a downloaded artefact
        rows = [l.split() for l in text.splitlines() if l.strip()]
        return {"go:%s@%s" % (r[0], r[1]) for r in rows if not r[1].endswith("/go.mod")}
    if name == "package-lock.json":
        pins = set()
        for path, meta in json.loads(text).get("packages", {}).items():
            if path and not meta.get("link"):
                if "version" not in meta:
                    raise ValueError("A lockfile entry without version cannot be aged: " + path)
                pins.add("npm:%s@%s" % (path.rsplit("node_modules/", 1)[1], meta["version"]))
        return pins
    if name == "pnpm-lock.yaml":
        section, pins = False, set()
        for line in text.splitlines():
            if line and not line[0].isspace():
                section = line == "packages:"
            match = section and re.fullmatch(r"  '?((?:@[^/@\s']+/)?[^@/\s']+)@([^'\s:(]+)'?:", line)
            if match:
                pins.add("npm:%s@%s" % match.groups())
        return pins
    if name == "crates.lock":  # Cargo.lock format, the crates of eigenbau/bau-container (Spec 48 section 5.4)
        pins = set()
        for block in text.split("[[package]]")[1:]:
            fields = dict(re.findall(r'^(name|version|source) = "([^"]*)"$', block, re.M))
            if fields.get("source") not in CRATES_IO or not fields.get("name") or not fields.get("version"):
                raise ValueError("A crates.lock entry without crates.io source, name or version cannot be aged: " + block.strip())
            pins.add("crate:%s@%s" % (fields["name"], fields["version"]))
        return pins
    raise ValueError("Unknown artefact list: " + name)


def too_young(pins, released, now, min_age=CHART_MIN_AGE):
    """Pins younger than min_age or without a known release date (fail closed); the date source is the CI cell's."""
    if now.tzinfo is None:
        raise ValueError("An aware native clock is required")
    return [(pin, "no release date" if pin not in released else "younger than %s" % min_age)
            for pin in sorted(pins) if pin not in released or now < released[pin] + min_age]


def lock_main(argv, now):
    """age.py --released <pin-to-RFC3339.json> <images.txt|go.sum|package-lock.json|pnpm-lock.yaml|crates.lock>...; exit 1 lists the pins."""
    released = dict(CHART_RELEASES)
    released.update({k: release_time_ceiling(v) for k, v in json.loads(pathlib.Path(argv[0]).read_text()).items()})
    bad = []
    for name in argv[1:]:
        path = pathlib.Path(name)
        bad += [(path.name + " " + pin, why) for pin, why in
                too_young(lock_pins(path.name, path.read_text(encoding="utf-8")), released, now)]
    for pin, why in bad:
        print("%s: %s" % (pin, why), file=sys.stderr)
    return 1 if bad else 0


def main():
    if len(sys.argv) > 3 and sys.argv[1] == "--released":
        raise SystemExit(lock_main(sys.argv[2:], datetime.datetime.now(datetime.timezone.utc)))
    if len(sys.argv) != 2:
        raise ValueError("One mirror catalog path is required")
    path = pathlib.Path(sys.argv[1])
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
        raise ValueError("A bounded regular mirror catalog is required")
    catalog = path.read_text(encoding="utf-8")
    check(catalog, datetime.datetime.now(datetime.timezone.utc))
    print(catalog, end="" if catalog.endswith("\n") else "\n")


if __name__ == "__main__":
    try:
        main()
    except (OSError, UnicodeError, ValueError):
        raise SystemExit("Mirror age/pin gate refused; no AWS or registry action authorized") from None
