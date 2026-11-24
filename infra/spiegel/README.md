# Privater Image-Spiegel

**Current state (this repository).** `make spiegel INSTALLATION=<name>` runs `chart-oci.sh <registry> <chart>` for
`temporal`, `vcluster`, `spire` (release archives, SHA-256 checked, packed to the catalog digest) and for `host` and
`observability` (this checkout's charts, pushed to `paket/host-chart` and `paket/observability`; each prints
`mirrored <ref>@<digest>`, the value of `spec.host.chart.digest` and `spec.host.observability.digest`; the tags are immutable,
so a change under `infra/host/chart` or `infra/host/observability` raises that chart's `version`), then
`infra/spiegel.sh` for every line of `images.txt`. `chart-oci.sh --archive=<dir> <chart>` only writes the checked archive
(used by `make pre-ci` to render the SPIRE chart). The versions in force are the lines of `images.txt` (Argo CD chart
10.18.0, External Secrets 2.15.0); `age.py` holds charts to `CHART_RELEASES` and the host's images to `IMAGE_RELEASES`.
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
## M2: zwei reife native Mockwerkzeuge

Der feste Katalog enthält jetzt30 Indices. Dazu kommen Microcks1.15.0 und
mitmproxy12.2.3 mit ihren exakten quellgebundenen Digests; Release-/Primärbelege
stehen beim Komponentenbuilder `infra/mock-factory/mirror.py` und seinem README.
Die bestehende Cell01-Spiegelschleife erzeugt genau diese zwei weiteren
immutable/scanOnPush-Repositories; Cell99 bleibt bei0. Der vorhandene
`force_delete=true`-Lifecycle gemeinsamer Spiegel wird dabei nicht geändert.
Der normale ARM-Imagecaller erzeugt die signierten/SPDX-Mockbelege. Ein
Katalogeintrag oder eine kopierte Referenz ist keine Laufzeitfreigabe.

## Helm-Charts als OCI-Artefakte (E14.10)

Die Charts von Argo CD (`argo-cd` 10.11.6), Temporal (`temporal` 1.7.0) und vCluster (`vcluster` 0.37.3, für E0.5b) stehen im Katalog wie Images, mit Tag und Manifest-Digest, und liegen im Spiegel unter `spiegel/<Quelle>`: `ghcr.io/argoproj/argo-helm/argo-cd`, `go.temporal.io/helm-charts/temporal`, `charts.loft.sh/vcluster`. Die Wurzeln ziehen sie nur von dort, per Digest (`oci://<registry>/spiegel/<Quelle>@sha256:…`), nie von GitHub oder einem Chart-Index: [`infra/cell-addons`](../cell-addons/README.md), [`infra/zentrale/wurzel`](../zentrale/README.md) und die Temporal-Probe ([`infra/temporal`](../temporal/README.md)).

- **Alter:** `age.py` kennt die drei Pins samt Release-Zeitpunkt (GitHub-Release) und verweigert vor jedem AWS-Zugriff einen geänderten oder doppelten Pin und ein Chart jünger als 7 Tage (E-76 Punkt 10; nach Abnahme der Blaupause v1 14 Tage). Argo CD 10.11.6 vom 26.10.2026, Temporal 1.7.0 vom 12.09.2026, vCluster 0.37.3 vom 05.10.2026; Argo CD 10.11.7 (03.11.) und Temporal 1.8.0 (03.11.) wären zu jung.
- **Kopie:** Argo CD und CNPG veröffentlichen das Chart selbst als OCI-Artefakt; `make spiegel` kopiert es digesttreu wie ein Image. Der Layer-Digest (`sha256:d8f096d8…` und `sha256:b53d3991…`) ist der SHA-256 des bisher geladenen Archivs. Temporal und vCluster veröffentlichen nur Archiv und Index (`https://go.temporal.io/helm-charts`, `https://charts.loft.sh`); `chart-oci.sh <registry> temporal|vcluster` lädt das Archiv (GitHub-Release bzw. `charts.loft.sh/charts/`), prüft SHA-256 (`f7b443f6…`, `96ac5c5f…`), verpackt es mit `helm push` (TZ UTC, mtime auf den Release-Zeitpunkt) in einer lokalen Wegwerf-Registry, vergleicht den Manifest-Digest mit dem Katalog und kopiert erst dann nach ECR (Tags dort sind unveränderlich). `make spiegel` kann diese zwei Zeilen nicht kopieren, weil es keine Quelle gibt: Root führt zuerst `chart-oci.sh` je Chart aus, danach meldet `make spiegel` sie als vorhanden. Der Digest hängt von Helm 4.0.4 ab; weicht er ab, stoppt das Skript vor ECR und der Pin wird neu belegt.
- **Repositories:** vier weitere unveränderliche Scan-on-Push-Repositories des Cell-01-Owners, Cell 99 bleibt bei 0.

## External Secrets Operator (E14.14e)

Chart `external-secrets` 2.14.0 (OCI vom Projekt selbst, `ghcr.io/external-secrets/charts/external-secrets`, Release 23.10.2026 16:22:37 UTC, in `age.py`) und Image `ghcr.io/external-secrets/external-secrets:v2.14.0` als Index für amd64, arm64, ppc64le und s390x (Release 23.10.2026 15:06:48 UTC); beide älter als 14 Tage. Zwei weitere Repositories des Cell-01-Owners (`shared_ownership.tftest.hcl` erwartet 50). Reihenfolge: Cell-Plan und -Apply (Repositories), dann `make spiegel INSTALLATION=<installation>` oder je Zeile `infra/build/mirror-one.sh` auf dem Worker. Verbraucher: `blaupause/cells/<installation>/addons/external-secrets/README.md`.

## cert-manager-Chart (E14.14h)

Chart `cert-manager` v1.21.2 als OCI-Artefakt des Projekts (`quay.io/jetstack/charts/cert-manager`, Manifest `sha256:634dce9c…`); sein Archiv ist byte-gleich mit dem bisher von `charts.jetstack.io` geladenen (SHA-256 `73a56e17…`, geprüft am 09.11.2026), Chart-Zeit 11.09.2026 06:54:32 UTC in `age.py`. Die fünf Images standen schon im Katalog. Ein weiteres Repository des Cell-01-Owners (`shared_ownership.tftest.hcl` erwartet 51). Reihenfolge wie oben: Cell-Plan und -Apply, dann `make spiegel`. Verbraucher: `blaupause/cells/<installation>/addons/cert-manager/README.md`.

## Werkstatt-Runner (E23.82)

Charts `gha-runner-scale-set-controller` und `gha-runner-scale-set` 0.15.1 als OCI-Artefakte des Projekts (`ghcr.io/actions/actions-runner-controller-charts/`, GitHub-Release 23.10.2026 15:27:31 UTC, in `age.py`), Images `ghcr.io/actions/gha-runner-scale-set-controller:0.15.1` und `ghcr.io/actions/actions-runner:2.338.0`, je Index für amd64 und arm64 (`created` in `images-created.json`); die Datenbank ist der vorhandene Pin von `postgres:16.14-trixie`. Vier weitere Repositories des Cell-01-Owners (`shared_ownership.tftest.hcl` erwartet 56). Reihenfolge wie oben: Cell-Plan und -Apply, dann `make spiegel`. Verbraucher: `blaupause/cells/<installation>/workloads/werkstatt-runner/README.md`, [Spec 60](../../docs/specs/60-werkstatt-runner.md).

## Pin-Alter als Prüfung (E11.7a, AK-46-52)

`age.py --released <datei.json> images.txt go.sum package-lock.json pnpm-lock.yaml…` verweigert jeden Pin jünger als 7 Tage und jeden ohne Datum. `dates.py <datei.json> <dieselben Listen>` im Factory-Repository erzeugt die Datei: je Pin ein RFC3339-Zeitpunkt, gelesen aus dem Go-Proxy (`GOPROXY`, `<Modul>/@v/<Version>.info`), der npm-Registry (`npm_config_registry`, Feld `time`) und, für Images, aus der eingecheckten Datei `images-created.json` neben `images.txt`. Die Parser sind die von `age.py`. Ein Pin, dessen Datum sich nicht lesen lässt, fehlt in der Datei, und `age.py` bleibt dafür rot; geraten wird nie. Die Charts stehen mit ihrem Datum in `age.py` und werden nicht abgefragt. Es gehen nur öffentliche Paketnamen und Versionen hinaus.

**Image-Daten (E11.7c, AK-11-25, [Spec 11](../../docs/specs/11-cell-template.md#release-daten-der-spiegel-images-e117c)).** `images-created.json` (wie `dates.py` und `crates-released.json` nur im Factory-Repository, nicht im Paket `factory-iac`) bildet jeden gepinnten Image-Digest auf das Feld `created` seiner Konfiguration im ECR-Spiegel ab (Index: `linux/arm64`, sonst `linux/amd64`). Nur die Rolle `image` liest den Spiegel: der ARM-Image-Job ruft `dates.py --image-dates infra/spiegel/images.txt` auf, ist rot, wenn ein Eintrag vom Spiegel abweicht, dort nicht lesbar ist oder die Datei kaputt oder veraltet ist, und schreibt bei jeder Abweichung die frische Datei ins `build.log`; der Koordinator checkt sie ein. `verify` und `ledger` brauchen dafür keine ECR-Aktion. `dates.py` verweigert eine fehlende oder kaputte Datei und einen Digest, den `images.txt` nicht pinnt; ein Digest ohne Eintrag bleibt ohne Datum und damit rot. Die Datei startet leer; bis die erste Runde mit `--image` sie liefert, hat kein Image ein Datum.

**Crate-Daten (E21.114, AK-48-116).** `crates-released.json` bildet jede Crate aus `infra/bau-ci/container/crates.lock` (`crate:<name>@<version>`) auf `created_at` ihrer Version in der API von crates.io ab (`/api/v1/crates/<name>/<version>`, eine Anfrage je Sekunde, ein allgemeiner User-Agent). Neu schreiben nach jeder Änderung der Liste: `python3 -B infra/spiegel/dates.py infra/spiegel/crates-released.json infra/bau-ci/container/crates.lock`. `age_test.py` prüft ohne Netz, dass die Datei genau die Crates der Liste datiert und `age.py --released` über die Liste grün ist; eine Crate ohne Datum, mit Datum in der Zukunft oder jünger als 7 Tage ist rot. Eine zu junge Version wartet nicht: die Liste nimmt die nächstältere Version, die alt genug ist.

Grenze des Go-Datums: `Time` im `.info` des Proxys ist die Commit-Zeit, die der Autor des Moduls gesetzt hat; ein zurückdatierter Tag sieht alt aus *(Vorschlag: hinnehmen, bis der Proxy eine eigene Veröffentlichungszeit liefert)*. Grenze des Image-Datums: `created` setzt der Bauende; ein reproduzierbarer Build mit festem Datum sieht alt aus, ein Image ohne `created` hat kein Datum und ist rot *(Vorschlag: hinnehmen, bis der Zeitpunkt der Quellregistry lesbar ist)*.
