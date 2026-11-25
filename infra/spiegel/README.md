# Privater Image-Spiegel

**Current state (this repository).** `make spiegel INSTALLATION=<name>` runs `chart-oci.sh <registry> <chart>` for
`vcluster`, `spire` (release archives, SHA-256 checked, packed to the catalog digest) and for `host` and
`observability` (this checkout's charts, pushed to `paket/host-chart` and `paket/observability`; each prints
`mirrored <ref>@<digest>`, the value of `spec.host.chart.digest` and `spec.host.observability.digest`; the tags are immutable,
so a change under `infra/host/chart` or `infra/host/observability` raises that chart's `version`), then
`infra/spiegel.sh` for every line of `images.txt`. `chart-oci.sh --archive=<dir> <chart>` only writes the checked archive
(used by `make pre-ci` to render the SPIRE chart). The versions in force are the lines of `images.txt` (Argo CD chart
10.18.0, External Secrets 2.15.0); `age.py` holds charts to `CHART_RELEASES` and the host's images to `IMAGE_RELEASES`.
A line stays only while something runs it: `consumers.py` (in `make pre-ci`) fails on a line whose source or digest no file
of this repository names, outside `docs/`, this directory and READMEs, and that is not one of the workspace layer's images
in its list `LAYER` (each with its reason), and on a mirror reference in the tree or the renders that is not a line here.
Removing a line removes its ECR repository with the next apply of `infra/cell` (`tools/ausrollen/ausserhalb-iac.md`, issue #4).
The sections below describe the starting material.

`images.txt` ist der gemeinsame Source-Katalog. Das vorhandene permanente Cell-Modul erzeugt pro Repository genau ein ECR-Repository mit unveränderlichen Tags und Scan-on-push; Cell99 erzeugt keines. `make spiegel` kopiert mit dem vorhandenen Root-Werkzeug digesttreu in den eigenen Account. Es gibt keinen Modellaufruf und keine zusätzliche IAM-Rolle.

Kata4.3.1 ist durch die am02.11.2026 ausdrücklich genehmigte E-39-Altersausnahme freigegeben, ausschließlich für die exakte Chart-/Index-/AMD64-Child-/Config-Tuple in `infra/kata/upstream.json`. `age.py` enthält den festen Source-Entscheid `E-39` und prüft den unveränderten einzelnen Imageindex vor AWS-/Registryzugriff. Kein CLI-/Env-Skip, keine vom Aufrufer gewählte Uhrzeit. Veränderte/mehrfache Kata-Pins oder unbekannte Entscheidungen werden abgelehnt. Ohne Source-Entscheid gilt weiter04.11.2026 21:47:55UTC. E39 ersetzt keine Signature-/SBOM-/Scan-/Mirror-/Runtime-Abnahme und erweitert keine Rolle oder Image-Pushberechtigung.

Der Gate liest den begrenzten Katalog einmal; der Spiegel verwendet anschließend genau diese geprüften Bytes. Credentials bleiben im bestehenden temporären Auth-Verzeichnis und werden danach entfernt. Die übrigen Katalog-Pins und deren bereits dokumentierte Lieferketten-/Ausnahmeverfahren werden nicht neu bewertet oder gelockert.

`spiegel/age_test.py` prüft reine Datumsgrenzen einschließlich einer Mikrosekunde vor Reife, Pin-/Duplikat-/Clock-Verweigerung, den echten28-Einträge-Katalog und Übereinstimmung mit `infra/kata/upstream.json` sowie den exakten eindeutigen OpenShell0.1.4-Sandbox- und Gatewaypin; die vorhandenen nativen CLI-Fixtures behalten Copy/AlreadyPresent/Mismatch/AuthCleanup und prüfen Ablehnung vor jedem AWS-Aufruf. `infra/cell/shared_ownership.tftest.hcl` prüft28 permanente Spiegel mit exaktem Kata-/Sandbox-/Gatewaynamen,Immutable/Scan und weiterhin0 für Cell99. Keine lokalen Tests oder produktiven Accounttests.


E-36 ergänzt ausschließlich die fünf bereits angenommenen Observability-Indizes
(Mimir3.2.4, Tempo3.0.5, Loki3.7.9, Grafana13.2.5, Collector0.164.0).
`age.py` verweigert abweichende oder doppelte Pins dieser fünf Repositories vor
AWS-/Registryzugriff. Der normale AMD64-Image-Lieferpfad liegt in
`infra/observability/mirror.py`; genau fünf weitere unveränderliche Scan-on-Push-
Repositories gehören dem bestehenden Cell01-Owner, weiterhin keine Cell99.
Der allgemeine Spiegel-Caller bleibt ein Root-Betriebsweg und wird für diesen
Slice nicht zusätzlich gestartet. E-36 ersetzt keine Herkunfts-/Advisory-/
Runtime-Abnahme. Der bestehende Image-Worker erhält nur die fünf festen
zusätzlichen Pushziele, keine neuen Actions oder Rollen.
## Helm-Charts als OCI-Artefakte (E14.10)

Die Charts von Argo CD (`argo-cd` 10.11.6) und vCluster (`vcluster` 0.37.3, für E0.5b) stehen im Katalog wie Images, mit Tag und Manifest-Digest, und liegen im Spiegel unter `spiegel/<Quelle>`: `ghcr.io/argoproj/argo-helm/argo-cd`, `charts.loft.sh/vcluster`. Die Wurzeln ziehen sie nur von dort, per Digest (`oci://<registry>/spiegel/<Quelle>@sha256:…`), nie von GitHub oder einem Chart-Index: [`infra/cell-addons`](../cell-addons/README.md) und [`infra/zentrale/wurzel`](../zentrale/README.md).

- **Alter:** `age.py` kennt die Pins samt Release-Zeitpunkt (GitHub-Release) und verweigert vor jedem AWS-Zugriff einen geänderten oder doppelten Pin und ein Chart jünger als 7 Tage (E-76 Punkt 10; nach Abnahme der Blaupause v1 14 Tage). Argo CD 10.11.6 vom 26.10.2026, vCluster 0.37.3 vom 05.10.2026; Argo CD 10.11.7 (03.11.) wäre zu jung.
- **Kopie:** Argo CD und CNPG veröffentlichen das Chart selbst als OCI-Artefakt; `make spiegel` kopiert es digesttreu wie ein Image. Der Layer-Digest (`sha256:d8f096d8…` und `sha256:b53d3991…`) ist der SHA-256 des bisher geladenen Archivs. vCluster veröffentlicht nur Archiv und Index (`https://charts.loft.sh`); `chart-oci.sh <registry> vcluster` lädt das Archiv (`charts.loft.sh/charts/`), prüft SHA-256 (`96ac5c5f…`), verpackt es mit `helm push` (TZ UTC, mtime auf den Release-Zeitpunkt) in einer lokalen Wegwerf-Registry, vergleicht den Manifest-Digest mit dem Katalog und kopiert erst dann nach ECR (Tags dort sind unveränderlich). `make spiegel` kann diese Zeile nicht kopieren, weil es keine Quelle gibt: Root führt zuerst `chart-oci.sh` je Chart aus, danach meldet `make spiegel` sie als vorhanden. Der Digest hängt von Helm 4.0.4 ab; weicht er ab, stoppt das Skript vor ECR und der Pin wird neu belegt.
- **Repositories:** weitere unveränderliche Scan-on-Push-Repositories des Cell-01-Owners, Cell 99 bleibt bei 0.

## External Secrets Operator (E14.14e)

Chart `external-secrets` 2.14.0 (OCI vom Projekt selbst, `ghcr.io/external-secrets/charts/external-secrets`, Release 23.10.2026 16:22:37 UTC, in `age.py`) und Image `ghcr.io/external-secrets/external-secrets:v2.14.0` als Index für amd64, arm64, ppc64le und s390x (Release 23.10.2026 15:06:48 UTC); beide älter als 14 Tage. Zwei weitere Repositories des Cell-01-Owners (`shared_ownership.tftest.hcl` erwartet 50). Reihenfolge: Cell-Plan und -Apply (Repositories), dann `make spiegel INSTALLATION=<installation>` oder je Zeile `infra/build/mirror-one.sh` auf dem Worker. Verbraucher: `blaupause/cells/<installation>/addons/external-secrets/README.md`.
