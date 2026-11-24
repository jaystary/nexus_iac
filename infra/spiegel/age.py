#!/usr/bin/env python3
"""Enforce the exact approved E-39 release before any mirror credentials exist."""
import datetime
import json
import pathlib
import re
import sys

# E-36 grants only the age exception for these exact, unchanged source indices.
OBSERVABILITY_PINS = ('docker.io/otel/opentelemetry-collector-contrib:0.164.0@sha256:340c9ca6a36617084c6661bdc4f0fe92b7cda5a805d61673ec8db375fddc522b', 'docker.io/grafana/grafana:13.2.5@sha256:9f7aa1e1e3246aade5792d35a738049f7f32f89cd51d1956cf426a4e86268a84', 'docker.io/grafana/loki:3.7.9@sha256:0db216b630ae1f348a1584c67f3cead8b4c1fc839169a39501db664744158e28', 'docker.io/grafana/mimir:3.2.4@sha256:e4ff85d922c7c0a5131576d2659a1b98b3abfd73c92448dccf8ad3a6049a7ed8', 'docker.io/grafana/tempo:3.0.5@sha256:54bfbf8713813b5eb56e0ddf580553f48f9d55d7d8b15159159c91ecfdb5b949')

# E14.10: Helm charts are OCI artifacts in the catalog. Each exact pin carries its release instant (GitHub release);
# the mirror stays closed until the minimum age has passed. shortcut: 7 days until the Blaupause v1 acceptance (E-76 point 10), 14 days afterwards.
CHART_MIN_AGE = datetime.timedelta(days=7)
CHART_RELEASES = {
    "ghcr.io/argoproj/argo-helm/argo-cd:10.11.6@sha256:90f462a0695121f65a71cd053619f80023b4efef6bc211f750ffcaaa1628b5b6":
        datetime.datetime(2026, 10, 26, 10, 28, 2, tzinfo=datetime.timezone.utc),
    "ghcr.io/cloudnative-pg/charts/cloudnative-pg:0.29.1@sha256:3245fa051bb21d0dd9246272f57a2760b4234817a164a3167d2a1e7fb9f63fd9":
        datetime.datetime(2026, 9, 23, 16, 56, 39, tzinfo=datetime.timezone.utc),
    "go.temporal.io/helm-charts/temporal:1.7.0@sha256:b8e8cdbed004ff49390abe59eb64f463e372f68e6547fe3d92f213e987e53ac6":
        datetime.datetime(2026, 9, 12, 1, 21, 5, tzinfo=datetime.timezone.utc),
    "registry.k8s.io/kueue/charts/kueue:0.20.4@sha256:f583edffec554671dba5c0d4df0676b35984b7c678b0f722298a53db562bfd8b":
        datetime.datetime(2026, 10, 29, 13, 20, 20, tzinfo=datetime.timezone.utc),
    "charts.loft.sh/vcluster:0.37.3@sha256:62349eb715ea7bda388ba15edb8ace880f44dad68e885ee254f50de29adfd6ad":
        datetime.datetime(2026, 10, 5, 18, 51, 2, tzinfo=datetime.timezone.utc),
    "ghcr.io/external-secrets/charts/external-secrets:2.14.0@sha256:0e3d45f11522f2730ff55deef57bc43e0ff4aadc00bdab5557fa4d354b0c3ab7":
        datetime.datetime(2026, 10, 23, 16, 22, 37, tzinfo=datetime.timezone.utc),
    "quay.io/jetstack/charts/cert-manager:v1.21.2@sha256:634dce9c13b56677a2c05e2ab76c312d0be2664022d5dd05815da67e1fd5f610":
        datetime.datetime(2026, 9, 11, 6, 54, 32, tzinfo=datetime.timezone.utc),
    # Spec 60 (E23.82): both charts of the GitHub release gha-runner-scale-set-0.15.1.
    "ghcr.io/actions/actions-runner-controller-charts/gha-runner-scale-set-controller:0.15.1@sha256:c2497a6dedaaa723322abfe9ea2f5a81b9b8fbb90b38e45d7835b6c7629a3aae":
        datetime.datetime(2026, 10, 23, 15, 27, 31, tzinfo=datetime.timezone.utc),
    "ghcr.io/actions/actions-runner-controller-charts/gha-runner-scale-set:0.15.1@sha256:2ae7e43db61047aa3c4182e73c8f58ace35e796fa07d41b64fb3c39e81e1f365":
        datetime.datetime(2026, 10, 23, 15, 27, 31, tzinfo=datetime.timezone.utc),
}
CHART_REPOSITORIES = ("ghcr.io/argoproj/argo-helm/", "ghcr.io/cloudnative-pg/charts/", "go.temporal.io/helm-charts/", "charts.loft.sh/", "registry.k8s.io/kueue/charts/", "ghcr.io/external-secrets/charts/", "quay.io/jetstack/charts/",
                      "ghcr.io/actions/actions-runner-controller-charts/")
# The hardened SPIRE chart of the host chart's Application spire; chart-oci.sh packs its release archive.
CHART_REPOSITORIES += ("spiffe.github.io/helm-charts-hardened/",)
CHART_RELEASES["spiffe.github.io/helm-charts-hardened/spire:0.31.0@sha256:a3e4ac4762c53200e4aa24d94bf5caf6a6c64aff930578147e3be3b5af3d11e9"] = \
    datetime.datetime(2026, 11, 16, 13, 59, 49, tzinfo=datetime.timezone.utc)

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
