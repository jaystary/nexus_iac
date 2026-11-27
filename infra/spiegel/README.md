# Privater Image-Spiegel

**Current state (this repository).** `make spiegel INSTALLATION=<name>` runs `chart-oci.sh <registry> <chart>` for
`vcluster`, `spire` (release archives, SHA-256 checked, packed to the catalog digest) and for `host` and
`observability` (this checkout's charts, pushed to `paket/host-chart` and `paket/observability`; each prints
`mirrored <ref>@<digest>`, the value of `spec.host.chart.digest` and `spec.host.observability.digest`; the tags are immutable,
so a change under `infra/host/chart` or `infra/host/observability` raises that chart's `version`; `chart-oci.sh` derives the ECR region from `<registry>` and fails closed on digest conflicts or non-`MANIFEST_UNKNOWN` lookup errors), then starts the
CodeBuild project `<installation>-spiegel` of `infra/cell`, which copies every line of `images.txt` inside AWS
(`buildspec.yml`: fails closed on hash drift, empty/malformed entries, duplicate targets/digests, digest conflicts, or non-`MANIFEST_UNKNOWN` lookup errors, isolates ECR login in a temporary `DOCKER_CONFIG`, runs one `bash -euo pipefail` worker per line via NUL-delimited `xargs`, skips any line whose digest the registry already holds, prints one log line `copied  <ref>`
or `present <ref>` per image) and prints its log; the bytes no longer pass the operator's machine (`docs/SPEC.md` 4.9). `chart-oci.sh --archive=<dir> <chart>` only writes the checked archive
(used by `make pre-ci` to render the SPIRE chart). The versions in force are the lines of `images.txt` (Argo CD chart
10.18.0, External Secrets 2.15.0); `age.py` holds charts to `CHART_RELEASES` and the host's images to `IMAGE_RELEASES`, and refuses duplicate lines, duplicate `<repository>:<tag>` targets and duplicate `<repository>@<digest>` entries across the whole catalog.
A line stays only while something runs it: `consumers.py` (in `make pre-ci`) fails on a line whose source or digest no file
Git tracks names, outside `docs/`, this directory and READMEs, and that is not one of the workspace layer's images in its
list `LAYER` (each with its reason); on a mirror reference in the tree or the renders that is not a line here, or whose
digest is not its line's (per-architecture images in `CHILDREN` excepted); and on a render without an object. `age.py`
fails closed: a line without its release entry is refused. Removing a line removes its ECR repository with the next apply
of `infra/cell` (`tools/ausrollen/ausserhalb-iac.md`, A1 step 8).
The sections below describe the starting material.

`images.txt` ist der gemeinsame Source-Katalog. Das vorhandene permanente Cell-Modul erzeugt pro Repository genau ein ECR-Repository mit unveränderlichen Tags und Scan-on-push; Cell99 erzeugt keines. `make spiegel` kopiert mit dem vorhandenen Root-Werkzeug digesttreu in den eigenen Account. Es gibt keinen Modellaufruf und keine zusätzliche IAM-Rolle.

Kata4.3.1 ist durch die am02.11.2026 ausdrücklich genehmigte Altersausnahme `E-39` freigegeben, ausschließlich für den exakten Index in `age.py` (`KATA_PIN`). `age.py` enthält den festen Source-Entscheid `E-39` und prüft den unveränderten einzelnen Imageindex vor AWS-/Registryzugriff. Kein CLI-/Env-Skip, keine vom Aufrufer gewählte Uhrzeit. Veränderte/mehrfache Kata-Pins oder unbekannte Entscheidungen werden abgelehnt. Ohne Source-Entscheid gilt weiter04.11.2026 21:47:55UTC. Die Ausnahme ersetzt keine Signature-/SBOM-/Scan-/Mirror-/Runtime-Abnahme und erweitert keine Rolle oder Image-Pushberechtigung.

Der Gate liest den begrenzten Katalog einmal; der Spiegel verwendet anschließend genau diese geprüften Bytes. Credentials bleiben im bestehenden temporären Auth-Verzeichnis und werden danach entfernt. Die übrigen Katalog-Pins und deren bereits dokumentierte Lieferketten-/Ausnahmeverfahren werden nicht neu bewertet oder gelockert.

Die Entscheidung `E-36` (in `age.py`) nahm die Observability-Indizes Mimir 3.2.4 und Collector 0.164.0 an; `age.py` verweigert abweichende oder
doppelte Pins dieser zwei Repositories vor AWS-/Registryzugriff. Sie ersetzt keine Herkunfts-/Advisory-/Runtime-Abnahme.

## Helm-Charts als OCI-Artefakte

Die Charts von Argo CD (`argo-cd` 10.11.6) und vCluster (`vcluster` 0.37.3) stehen im Katalog wie Images, mit Tag und Manifest-Digest, und liegen im Spiegel unter `spiegel/<Quelle>`: `ghcr.io/argoproj/argo-helm/argo-cd`, `charts.loft.sh/vcluster`. Die Wurzeln ziehen sie nur von dort, per Digest (`oci://<registry>/spiegel/<Quelle>@sha256:…`), nie von GitHub oder einem Chart-Index: [`infra/cell-addons`](../cell-addons/README.md) und [`infra/zentrale/wurzel`](../zentrale/README.md).

- **Alter:** `age.py` kennt die Pins samt Release-Zeitpunkt (GitHub-Release) und verweigert vor jedem AWS-Zugriff einen geänderten oder doppelten Pin und ein Chart jünger als 7 Tage (`AGENTS.md`). Argo CD 10.11.6 vom 26.10.2026, vCluster 0.37.3 vom 05.10.2026; Argo CD 10.11.7 (03.11.) wäre zu jung.
- **Kopie:** Argo CD und CNPG veröffentlichen das Chart selbst als OCI-Artefakt; `make spiegel` kopiert es digesttreu wie ein Image. Der Layer-Digest (`sha256:d8f096d8…` und `sha256:b53d3991…`) ist der SHA-256 des bisher geladenen Archivs. vCluster veröffentlicht nur Archiv und Index (`https://charts.loft.sh`); `chart-oci.sh <registry> vcluster` lädt das Archiv (`charts.loft.sh/charts/`), prüft SHA-256 (`96ac5c5f…`), verpackt es mit `helm push` (TZ UTC, mtime auf den Release-Zeitpunkt) in einer lokalen Wegwerf-Registry, vergleicht den Manifest-Digest mit dem Katalog und kopiert erst dann nach ECR (Tags dort sind unveränderlich). `make spiegel` kann diese Zeile nicht kopieren, weil es keine Quelle gibt: Root führt zuerst `chart-oci.sh` je Chart aus, danach meldet `make spiegel` sie als vorhanden. Der Digest hängt von Helm 4.0.4 ab; weicht er ab, stoppt das Skript vor ECR und der Pin wird neu belegt.
- **Repositories:** weitere unveränderliche Scan-on-Push-Repositories in `infra/cell`.

## External Secrets Operator

Chart `external-secrets` 2.14.0 (OCI vom Projekt selbst, `ghcr.io/external-secrets/charts/external-secrets`, Release 23.10.2026 16:22:37 UTC, in `age.py`) und Image `ghcr.io/external-secrets/external-secrets:v2.14.0` als Index für amd64, arm64, ppc64le und s390x (Release 23.10.2026 15:06:48 UTC); beide älter als 14 Tage. Zwei weitere Repositories des Cell-01-Owners (`shared_ownership.tftest.hcl` erwartet 50). Order: plan and apply of `infra/cell` (repositories), then `make spiegel INSTALLATION=<installation>`. Consumer: `infra/cell-addons`.
