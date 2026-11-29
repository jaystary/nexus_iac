#!/usr/bin/env python3
"""Enforce the exact approved E-39 release before any mirror credentials exist."""
import datetime
import pathlib
import re
import sys

# Metrics stack source indices carried over from the starting material (Grafana, Loki and Tempo were removed).
OBSERVABILITY_PINS = (
    'docker.io/otel/opentelemetry-collector-contrib:0.164.0@sha256:340c9ca6a36617084c6661bdc4f0fe92b7cda5a805d61673ec8db375fddc522b',
    'docker.io/grafana/mimir:3.2.4@sha256:e4ff85d922c7c0a5131576d2659a1b98b3abfd73c92448dccf8ad3a6049a7ed8',
)

# Helm charts are OCI artifacts in the catalog. Each exact pin carries its release instant (GitHub release);
# the mirror stays closed until the minimum age has passed: 7 days, the rule of AGENTS.md.
CHART_MIN_AGE = datetime.timedelta(days=7)
CHART_RELEASES = {
    "ghcr.io/argoproj/argo-helm/argo-cd:10.18.0@sha256:b9e529e96ae02d215dd4a3d354a40f7f393f4a3379337114de5926f99b7ac52e":
        datetime.datetime(2026, 11, 11, 15, 5, 40, tzinfo=datetime.timezone.utc),
    "charts.loft.sh/vcluster:0.38.0@sha256:4edcf81eae4f5c47a7c6c0f2ff5ee8649fe6eeba447c602fb02fd1a4ff70ce65":
        datetime.datetime(2026, 11, 17, 14, 55, 13, tzinfo=datetime.timezone.utc),
    "ghcr.io/external-secrets/charts/external-secrets:2.15.0@sha256:839666a0c7dd395b4c6bdc616e31b3a839407afbedf33620696578ab6f2268cb":
        datetime.datetime(2026, 11, 10, 11, 18, 9, tzinfo=datetime.timezone.utc),
    # Cilium 1.20.5: the GitHub release instant; the chart reached quay.io at 2026-11-17T09:47:59Z.
    "quay.io/cilium/charts/cilium:1.20.5@sha256:873a782bf1064b08fbb05f64c4ed50fcb66d6f05f981f817bddd91f038b69935":
        datetime.datetime(2026, 11, 17, 9, 53, 42, tzinfo=datetime.timezone.utc),
}
CHART_REPOSITORIES = ("ghcr.io/argoproj/argo-helm/", "charts.loft.sh/", "ghcr.io/external-secrets/charts/", "quay.io/cilium/charts/")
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
    # Multi-arch index (amd64+arm64), linux/arm64 creation instant read on 2026-11-29.
    "docker.io/library/python:3.15.2-alpine3.24@sha256:0f9552bb28711333da16915ec146f5e6bb44a7fdac9ced15dc17c2e0206346dd": "2026-11-05T19:23:34.674028413Z",
    "docker.io/library/python:3.14.10-alpine3.24@sha256:5862d971d1f0ae26b258cefa4e893556b1d3aba81bd2ff30888704ad378bab67": "2026-11-05T19:24:34Z",
    "docker.io/library/python:3.13.18-alpine3.24@sha256:9ef1a599f863231c3d91e941389bfdc4a2d6070557243d54df1a4e57015b960e": "2026-11-05T19:30:11Z",
    # Read from the registries on 2026-11-25 the same way (each an index with linux/arm64).
    "mirror.gcr.io/library/alpine:3.24.2@sha256:294b683cb724975bec92580e1e685676bd4b50bda910ddb8c51d4cabeaec77e6": "2026-09-17T20:37:05Z",
    # Without its tag, whose build time of twelve digits the guard would read as an account number.
    "ghcr.io/cloudnative-pg/postgresql@sha256:5efb66993894055f0aa50bd94337c6c4ff2e2129f4d433c527151aebbf283fb0": "2026-10-12T08:36:05Z",
    "quay.io/cilium/cilium:v1.20.5@sha256:aa72499f075ad729947ea91b026218aceba24f1a8e4534bf36b8368c7c561526": "2026-11-17T09:29:36Z",
    "quay.io/cilium/operator-generic:v1.20.5@sha256:c6e7de6665aa9701db86c4fe46828a75a0d167afe084a9ffb5bce34b2c4fa8c4": "2026-11-17T09:29:41Z",
    "quay.io/cilium/cilium-envoy:v1.39.6-1794557904-dee711ff0e84b106edd0abcdd71961af1b870359@sha256:bdef13043ebaa7b9dcd8e3a86be41080bb5369e017cd759a12daf89e2b8fafe7": "2026-11-13T15:50:07Z",
    "codeberg.org/forgejo/forgejo:15.0.11-rootless@sha256:3cd6bc2b74c87cbde0a0fd527c9665cb416f5a0540dee54fe5afb3fa2df9f40c": "2026-10-26T15:56:39Z",
    # The GitHub release keycloak/keycloak 26.8.2 (published_at): the project rebuilt the image index on 2026-11-19 (its
    # arm64 created), which is the pinned digest; the release, not the rebuild, is what the 7 days measure here.
    "quay.io/keycloak/keycloak:26.8.2@sha256:7e66a96e4739239070aeaf72e4c5decf0f7f682cfc725b9f7ea2b336eaba38b3": "2026-11-05T16:00:19Z",
    # The GitHub release kubernetes/kube-state-metrics v2.20.0 (published_at; multi-arch index with linux/arm64).
    "registry.k8s.io/kube-state-metrics/kube-state-metrics:v2.20.0@sha256:42cfe3723a5f058171c627537fb57a3ea0f26e4380fa18555a95cb1a1b4cfc5b": "2026-08-18T08:46:24Z",
    # Issue #13 (B6), core gateway and kernel: multi-arch indexes (amd64+arm64), linux/arm64 creation instants read on 2026-11-25.
    "docker.io/envoyproxy/ratelimit:3dfe2f9a@sha256:c695e3a40d6047621ed05346147f23c919beb50a7943b1e32a241b549362a93f": "2026-11-13T17:22:36.980849143Z",
    "docker.io/valkey/valkey:8.1.11-alpine@sha256:2602ace2be6569bc2bbb06f873776516ab9089821525be34f4305c67eb9db02a": "2026-10-27T01:54:05.772490483Z",
    "ghcr.io/spiffe/spiffe-helper:0.12.3@sha256:58f28329f6be32ab5a80248931845157d858f0aebdf7e462217a43f019e3452f": "2026-10-28T03:54:12.688825456Z",
    # Issue #59, connect page oauth2-proxy sidecar: multi-arch index (amd64+arm64), linux/arm64 creation instant read on 2026-11-25.
    "quay.io/oauth2-proxy/oauth2-proxy:v7.15.6@sha256:c3415e8660af553f5e18f5d90db050614c02493c0ac6260ac59442f6d9b12048": "2026-11-05T15:20:02.381672788Z",
    # Issue #137, PgBouncer 1.26.0 connection pooler: multi-arch index (amd64+arm64), linux/arm64 creation instant read on 2026-11-28.
    "ghcr.io/cloudnative-pg/pgbouncer:1.26.0@sha256:5487ee7b54a5cf4a9ca3cef21654ac1c9f0b3964f8e6023e82744803cda4079d": "2026-10-19T07:55:44.794742471Z",
}


def untagged(pin):
    """<source>@<digest>: the digest names the image, the tag adds nothing."""
    return pin.split("@")[0].rsplit(":", 1)[0] + "@" + pin.rsplit("@", 1)[-1]


IMAGE_RELEASES = {untagged(pin): instant for pin, instant in IMAGE_RELEASES.items()}
IMAGE_REPOSITORIES = tuple(sorted({pin.split("@")[0] + ":" for pin in IMAGE_RELEASES}))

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


PIN_RE = re.compile(
    r"^([a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+"
    r"(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)+)"
    r":([A-Za-z0-9_][A-Za-z0-9_.-]{0,127})@sha256:[0-9a-f]{64}$"
)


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
    seen_targets = set()
    seen_digests = set()
    known = set(CHART_RELEASES) | set(OBSERVABILITY_PINS) | {KATA_PIN}
    for raw in catalog.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if not PIN_RE.fullmatch(line):
            raise ValueError("Every mirror line must be <repository>:<tag>@sha256:<64-lower-hex>")
        target = line.split("@", 1)[0]
        canonical = untagged(line)
        if target in seen_targets:
            raise ValueError("Duplicate mirror target (<repository>:<tag>) in catalog")
        if canonical in seen_digests:
            raise ValueError("Duplicate mirror digest (<repository>@<digest>) in catalog")
        seen_targets.add(target)
        seen_digests.add(canonical)
        if line not in known and canonical not in IMAGE_RELEASES:
            raise ValueError("A mirror line without its release entry in age.py (fail closed)")
        if line.startswith(CHART_REPOSITORIES):
            if line in charts or line not in CHART_RELEASES:
                raise ValueError("Only the exact single approved chart pins are allowed")
            if now < CHART_RELEASES[line] + CHART_MIN_AGE:
                raise ValueError("Chart mirror closed: the minimum release age is not reached")
            charts.add(line)
        if line.startswith(IMAGE_REPOSITORIES):
            if canonical not in IMAGE_RELEASES:
                raise ValueError("An image of the host without its creation instant in age.py IMAGE_RELEASES")
            if now < release_time_ceiling(IMAGE_RELEASES[canonical]) + CHART_MIN_AGE:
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


def main():
    if len(sys.argv) != 2:
        raise ValueError("One mirror catalog path is required")
    path = pathlib.Path(sys.argv[1])
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
        raise ValueError("A bounded regular mirror catalog is required")
    catalog = path.read_text(encoding="utf-8")
    check(catalog, datetime.datetime.now(datetime.timezone.utc))
    normalized = "\n".join(line.strip() for line in catalog.splitlines()) + "\n"
    print(normalized, end="")


if __name__ == "__main__":
    try:
        main()
    except (OSError, UnicodeError, ValueError):
        raise SystemExit("Mirror age/pin gate refused; no AWS or registry action authorized") from None
