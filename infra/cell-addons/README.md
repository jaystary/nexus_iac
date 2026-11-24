# Cluster-Add-ons einer wegwerfbaren Cell und Argo CD Core der Cell 01

Eigene OpenTofu-Wurzel für die Kubernetes-seitigen Add-ons einer Cell mit privatem EKS-Endpunkt ([E-82](../../docs/specs/02-festlegungen.md#e-82-offene-fragen-des-e4-pakets-nach-den-empfehlungen) Punkt 6, [Spec 11](../../docs/specs/11-cell-template.md#cluster-add-ons-über-den-ssm-tunnel-e51f)). Einziges Add-on: Argo CD Core 3.5.6 (Application Controller, Repo Server, ApplicationSet Controller, Redis) über das Helm-Chart `argo-cd` 10.11.6 aus dem ECR-Spiegel der Cell (OCI, per Digest, [`infra/spiegel`](../spiegel/README.md)), mit den Runtime-Images und Werten der Cell 01 aus [`infra/argocd`](../argocd/README.md). Kein API-Server, kein Dex, keine Notifications, keine ClusterRoles, kein Admin-Konto, kein Kustomize/Jsonnet; Helm im Repo Server ist an, damit Applications Charts als OCI-Artefakt per Digest aus dem Spiegel rendern. Die NetworkPolicy `argocd-egress` (im Release) erlaubt Repo Server und Redis-Init-Job DNS, 443, Forgejo 8444 und Redis. Keine Application, kein AppProject, kein Repository.

Dazu die SCAD-Probe aus [Spec 25](../../docs/specs/25-cost-ledger.md) M0 (`scad_probe.tf`, AK-25-02): Namespace `ledger-scad-probe` (restricted, deny-all, Quota, tokenloser ServiceAccount, PriorityClass ohne Verdrängung) und ein Job, der zwei Stunden 250m/64Mi mit dem Alpine-Digest aus dem Spiegel reserviert, beschriftet mit Factory, Cell, Stream, Task und Agent dieser Cell. Der Apply wartet nicht auf den Job. Nach der TTL (24 h nach Ende) plant der nächste Lauf den Job neu, also eine weitere Messung ([Spec 11](../../docs/specs/11-cell-template.md#weitere-add-ons-e51c-scad-probe-spire-aws-wurzel-je-cell-kubernetes-add-ons-mit-e1414)). Readback: `kubectl --context <installation> -n ledger-scad-probe get pods -L fabrik.example.org/installation,fabrik.example.org/task`.

Für Cells, deren Manifest `wiederaufbauVon` nennt, und für jede dauerhafte Cell, den Piloten; das Manifest entscheidet, nicht der Name ([Spec 11](../../docs/specs/11-cell-template.md#cell-als-eingabe-e23321); [Spec 51](../../docs/specs/51-revision-1-zustand.md#argo-cd-core-der-cell-01-aus-infracell-addons-e1414a), E-119 Punkt 1, E14.14a). Der Pilot bekommt Argo CD Core und den External Secrets Operator, keine SCAD-Probe; Seinen Abbau hält `prevent_destroy` an Namespaces und Releases auf; die Unit hebt es nur für eine Cell mit Ende oder eine Wiederaufbauprobe. Apply nur durch Root. Dazu im Piloten die [Bootstrap-Application](../../docs/specs/51-revision-1-zustand.md#bootstrap-application-der-cell-01-e1414c) mit AppProject `default` und der ClusterRole des Application Controllers; deren Regeln, Whitelists und Chart-Quellen stehen in `rechte.json`, das `cell_content_test.py` aus `blaupause/installations/<installation>/` ableitet (E14.14l). Für jede erklärte Factory der Cell (`keycloak.factories` in `infra/zentrale/eingabe/<installation>.yaml`, soweit unter `blaupause/installations/<installation>/factories/` vorhanden, gelesen von [`infra/fabriken`](../fabriken/main.tf); keine Liste von Hand) nennt das AppProject zusätzlich ihren vCluster als Ziel und `oci://<ECR der Cell>/eigenbau/blaupause` als Quelle, für das `ApplicationSet` des Factory Operators ([Spec 51](../../docs/specs/51-revision-1-zustand.md#rollout-des-agent-controllers-in-cell-01-e1414w), E14.14w).

Eine Cell mit `spec.cellHost: chart` (Default; Cell 01 setzt `verzeichnis`) hat kein Verzeichnis `blaupause/installations/<installation>/`: `cell_host.tf` legt `bootstrap` als eigene Ressource an (Finalizer `resources-finalizer.argocd.argoproj.io`, Delete-Timeout 20 Minuten, nach den Releases von Argo CD und ESO), mit dem Chart `blaupause/cell-host` als Helm-Quelle und seinen Werten aus dem Manifest, dem State von `infra/cell`, `infra/spire/aws` und `infra/context/memory` und den öffentlichen Objekten der Cell; dazu die Cell-Werte des Factory-Charts in jedem Element von `factory-host` ([Spec 11, Cell als Terragrunt-Unit](../../docs/specs/11-cell-template.md#cell-als-terragrunt-unit-e23321)). Ein fehlender Wert lässt die Datei des Charts bis zum nächsten Apply aus.

External Secrets Operator 2.14.0 nur im Piloten ([Spec 51](../../docs/specs/51-revision-1-zustand.md#secrets-aus-secrets-manager-e1414e), E14.14e, E-124 Punkt 2): Namespace `external-secrets` (Pod Security `restricted`) und Release `external-secrets`, Chart und Image per Digest aus dem Spiegel-Katalog, Pods auf `m1-pilot` mit Task `t-1109-external-secrets`; clusterweite Stores, `ClusterPushSecret` und `ClusterGenerator` aus, `PushSecret` nur für die Übernahme aus E14.14k ([Spec 51](../../docs/specs/51-revision-1-zustand.md#übernahme-mit-pushsecret-e1414k)), kein freies Token-Recht, keine AWS-Rolle am Controller. Stores, Generator und `ExternalSecret`s der Namespaces synct die Bootstrap-Application aus `addons/external-secrets/`, die Rollen hält [`infra/external-secrets`](../external-secrets/README.md). Readback: `kubectl --context <installation> -n external-secrets get deploy,pods -o wide`, `kubectl get crd | grep external-secrets.io` (keine `cluster*`-CRDs, `pushsecrets` bis zum Abbau nach Schritt 7 der Übernahme).

## Start

Nach dem Cell-Apply (`make apply INSTALLATION=<installation>`), mit dem Admin-Profil aus `zugang.admins`; die Unit [`terragrunt.hcl`](terragrunt.hcl) setzt Backend, Workspace, Datenverzeichnis und Variablen der Cell und hängt an `infra/cell` (Terragrunt wendet die Add-ons danach an und baut sie davor ab):

```sh
export AWS_PROFILE=fabrik-admin
infra/tunnel.sh <installation>            # Terminal 1, läuft weiter (Port 8499 aus dem Manifest, neben Cell 01 auf 8443)
cd infra/cell-addons
INSTALLATION=<installation> terragrunt plan -out=addons.tfplan
INSTALLATION=<installation> terragrunt apply addons.tfplan
```

Der Output `cluster` hält ARN und Endpunkt des Clusters, zu dem der State gehört. Im Piloten liest der Plan jedes Chart aus `ociCharts` in `rechte.json` mit dem Digest des Katalogs aus dem Spiegel (`data.aws_ecr_image.chart`); fehlt eins, bricht der Plan ab (`make spiegel INSTALLATION=<installation>`), denn sonst bliebe dessen Application in Argo CD bei `ComparisonError` (cert-manager am 09.11.2026).

Den Chart zieht der Helm-Provider selbst aus dem Spiegel; die Unit schreibt `.terraform/installations/<installation>/registry.json`, die den ECR-Host der Cell an den Credential Helper `docker-credential-ecr-login` (amazon-ecr-credential-helper) gibt, kein Token auf der Platte. Die CA der Zentrale für den Piloten liest die Unit frisch aus `zentrale/forgejo-tls` (nur `ca.crt`). `apply` wendet genau den gespeicherten Plan an; kein Neuplanen, kein `-target`. Readback danach: `kubectl --context <installation> -n argocd get pods -L fabrik.example.org/task` (vier Pods `Running`, Task `t-1031-cell-bootstrap`) und die Image-Digests der Pods.

## Konfiguration

- Cell: Workspace und Variable `cell` sind gleich; Konto, Region und Factory kommen aus `infra/installationen/<installation>.yaml`, die Image-Digests aus `infra/argocd/runtime.json`. Keine IP-, Instanz- oder Konto-Literale.
- Argo-CD-Abgleich (`E13.161`): `argocd_reconciliation_timeout` (Default `"60s"`, 10s–300s) und `argocd_reconciliation_jitter` (Default `""`, optional 0s–120s, höchstens gleich dem Timeout; optional auch über `spec.argocd` im Cell-Manifest) steuern `timeout.reconciliation` und `timeout.reconciliation.jitter` in `argocd-cm` deklarativ ohne manuelle Refresh-Annotation; mit den Defaults bleibt `argocd-cm` bestehender Cells unverändert, mit `"30s"`/`"15s"` liegt die maximale Sync-Latenz bei höchstens 45 s *(Vorschlag)*.
- Cluster-Zugang: `data.aws_eks_cluster` liest Endpunkt und CA frisch. Kubernetes- und Helm-Provider sprechen `https://127.0.0.1:<spec.zugang.tunnelPort>` an (derselbe Port wie `infra/tunnel.sh`, aus dem Manifest) und prüfen Zertifikat und Namen des EKS-Hosts; das Token kommt von `aws eks get-token`. Ein öffentlicher Endpunkt bricht den Plan ab.
- State: der Bucket des Accounts aus `spec.stateBucket.name` seiner Account-Datei `infra/konten/<account>.yaml`, mit deren Region per `-backend-config`, Key `installations/<installation>/addons.tfstate` neben `cell.tfstate`, `use_lockfile`.
- Pins: Helm-Provider 3.3.0, Kubernetes-Provider 3.4.0, AWS-Provider 6.69.1 (Lockfile mit Hashes für darwin_arm64, linux_arm64, linux_amd64); Chart `oci://<account>.dkr.ecr.<region>.amazonaws.com/spiegel/ghcr.io/argoproj/argo-helm/argo-cd@sha256:…`, der Digest steht nur im Spiegel-Katalog `infra/spiegel/images.txt` (Provider-Pull per Digest gegen `ghcr.io` am 07.11.2026 geprüft; Helm 3.20.2 im Provider).
- Prüfungen: das Chart am Release (und im Render) ist genau die Referenz aus Konto, Region und Katalog-Digest, ohne `repository`; aus `main.tf` gebaut, ohne andere Quelle. Feste Adressen `kubernetes_namespace_v1.argocd`, `helm_release.argocd` und, außer beim Piloten, die sechs Objekte der SCAD-Probe, nur Create/Update/No-op; importiert wird nur beim Piloten und nur der Namespace `argocd`, kein `moved`; Ersetzen nur für den Probe-Job, dessen Pod-Template unveränderlich ist. An der Probe verlangt er die fünf Labels mit dieser Cell, den eigenen Namespace, Priorität 0 ohne Verdrängung, keinen Token, deny-all, die Quota aus Spec 25, genau einen Container mit dem Alpine-Digest des Katalogs aus dem ECR der Cell, `sleep 7200`, Requests gleich Limits 250m/64Mi und `run_as_non_root = true` an Pod und Container (der Provider sendet ein fehlendes Container-Feld als `false`, Pod Security weist das ab). Das Release hat `take_ownership`, `argocd-cm` genau die Core-Werte mit `helm.enable: "true"`. Den Render liefert `data.helm_template.argocd` im Plan: derselbe Name, Namespace, dasselbe Chart und dieselben Values wie am Release, ohne `validate` (der Install-Dry-Run dahinter weist die Objekte ab, die das Release übernimmt), mit `kube_version` gleich der Version des Clusters. Der Guard verlangt diese Gleichheit und liest den Render samt Hooks aus `prior_state`. Er verlangt an jedem Pod, auch am Redis-Init-Job, die vier Task-Labels und als Image nur die beiden Digests aus dem eigenen ECR-Spiegel; dazu nur die drei Argo-CRDs, nur Namespace `argocd`, nur ClusterIP. Im Piloten prüft er ebenso `helm_release.external_secrets[0]` und seinen Render `data.helm_template.external_secrets[0]`: Chart und Image aus dem Katalog, die abgeschalteten Arten weder als Wert noch als CRD, keine Rolle mit `serviceaccounts/token`, genau drei Deployments mit Task-Labels, Objekte nur in `external-secrets`, das Webhook-Secret ohne Wert.
- `experiments.manifest` bleibt aus: Seit Provider 3.1.0 vergleicht das Experiment auch Live-Objekte (`resources`) und konvergiert nie (Befund vom 07.11.2026, [Spec 11](../../docs/specs/11-cell-template.md#cluster-add-ons-über-den-ssm-tunnel-e51f), E5.1g).

## Übernahme in Cell 01 (einmalig, E14.14a)

Die Objekte der früheren Skript-Installation (`infra/build/argocd.sh`, gelöscht) übernimmt der erste Plan ohne Skript-Schreiber: Ein `import`-Block holt den Namespace `argocd` in den State, `take_ownership` setzt die Helm-Labels an alles, was das Chart unter derselben Art und demselben Namen rendert. Drei Workloads haben einen unveränderlichen Selector, den das Chart um `app.kubernetes.io/instance` ergänzt; sie stehen auf 0 Replikas und werden vor dem Apply einmal entfernt (Server-Dry-Run und Ablauf im [Prüfbericht](../../docs/specs/00-pruefbericht.md#e1414a-argo-cd-core-aus-infracell-addons-09112026)):

```sh
export AWS_PROFILE=fabrik-admin
infra/tunnel.sh <installation>            # Terminal 1, läuft weiter (Port 8443)
cd infra/cell-addons
INSTALLATION=<installation> terragrunt plan -out=addons.tfplan    # erwartet: 1 to import, 1 to add, 1 to change, 0 to destroy
kubectl --context <installation> -n argocd delete statefulset/argocd-application-controller \
  deployment/argocd-repo-server deployment/argocd-applicationset-controller
INSTALLATION=<installation> terragrunt apply addons.tfplan
INSTALLATION=<installation> terragrunt plan                      # zweiter Plan: "No changes."
```

## Host-Objekte je Factory: ApplicationSet `factory-host` (E23.316)

Im Piloten rendert das Release neben `bootstrap` das ApplicationSet `argocd/factory-host`: ein List-Generator mit einem Element je erklärter Factory, deren Host-Objekte aus dem Chart kommen, und je Element eine Application `factory-host-<factory>`. Sie ist der einzige Schreiber dieser Objekte (Invariante 9). Quelle: das Chart `blaupause/factory-host/` aus demselben Repository und derselben Revision `main` wie `bootstrap`, Werte-Datei `installationen/<installation>.yaml` des Charts, dazu die Werte der Factory aus `local.host_values` in `main.tf` (die eine Stelle): `factory`, `streams` (Reihenfolge der Eingabe der Zentrale), `bestand` und `memoryId`. Die Memory-ID liest die Wurzel aus dem State von [`infra/context/memory`](../context/memory/README.md) (`terraform_remote_state`, nur wenn die Liste nicht leer ist), also läuft jene Wurzel vorher. Sync-Policy wie `bootstrap`: `automated` mit `prune` und `selfHeal`, `syncOptions: [ServerSideApply=true, Prune=false]`, also löscht keine Application ein Objekt, dessen Datei verschwindet, außer es wählt `Prune=true` per Annotation; dazu `preserveResourcesOnDeletion: true` am ApplicationSet, damit eine Factory, die die Liste verlässt, nur ihre Application verliert, nie ihre Objekte. Kein Finalizer.

Eingabe `factory-host.json` (Schema daneben) je Cell und Factory: `bestand` (alte Namen ohne `-<factory>`; nur die eigene Factory der Cell, `spec.factory` des Cell-Manifests, heute `pilot`: Precondition in `main.tf` und das Chart verweigern jede andere, denn sie würde die Objekte von `pilot` rendern und schreiben) und `hostAusChart` *(Vorschlag)*. `hostAusChart` ist ein Schalter nur für die Übergabe einer laufenden Factory, Default `true` für jede neue; heute steht `pilot` auf `false`, seine Host-Objekte bleiben bei `bootstrap` und seinen Dateien, bis der Koordinator die Übergabe unten ausführt. Danach entfällt das Feld. Mit `pilot` allein ist die Liste leer: der Plan ändert `helm_release.argocd` an Ort und Stelle, sein Render (`data.helm_template.argocd`, von seinen Nachbedingungen geprüft) bekommt genau ein Objekt mehr, das ApplicationSet; keine Application entsteht, kein fremder State wird gelesen.

## Übergabe von pilot an das Chart

Ein Schritt des Koordinators, geprobt vor dem Lauf. Voraussetzung: `python3 tools/factory_host/render.py --cell <installation> --check` ist grün, das Chart rendert also jede Datei von `pilot` unter `blaupause/installations/<installation>/` byteweise gleich, und `infra/context/memory` ist mit dem Output je Factory angewandt. Argo CD verfolgt Objekte per Annotation `argocd.argoproj.io/tracking-id` (Default von Argo CD 3, `argocd-cm` setzt nichts anderes).

1. Prüfen, dass keine der Dateien, die das Chart übernimmt, `argocd.argoproj.io/sync-options: Prune=true` trägt: das ist der einzige Weg, auf dem `bootstrap` löscht. *Schreiber: `bootstrap`.*
2. Ein Commit: die Dateien, die das Chart rendert, aus `blaupause/installations/<installation>/` löschen (`render.py` nennt sie) und in `factory-host.json` `hostAusChart` von `pilot` auf `true` setzen; Root-Push. `bootstrap` synct: die Objekte bleiben stehen, denn seine `syncOptions` enthalten `Prune=false` als Default jedes Objekts (`automated.prune` greift nur bei der Opt-in-Annotation); er zeigt sie als OutOfSync „requires pruning“. *Schreiber: keiner; die Objekte bleiben unverändert, nur `selfHeal` fehlt bis Schritt 3.*
3. Erst wenn `bootstrap` den Commit synct hat (seine Revision ist der Commit, die Objekte stehen als „requires pruning“), `terragrunt plan` der Unit (erwartet: `helm_release.argocd` update in place, im Render das Element `pilot` mit `bestand: true`, 0 to destroy) und `apply`. Das ApplicationSet legt `factory-host-pilot` an; sie synct mit Server-Side Apply dieselben Felder und setzt ihre Tracking-ID. *Schreiber: `factory-host-pilot`.* `bootstrap` sieht die Objekte nicht mehr als seine und ist wieder Synced.
4. Readback: `kubectl --context <installation> -n argocd get application factory-host-pilot bootstrap` (beide Synced und Healthy); `factory-host-pilot` zeigt keine Abweichung, also hat sich kein Feld geändert.
5. Danach `hostAusChart` aus `factory-host.json`, Schema, `main.tf` entfernen.

Zurück in zwei Commits: erst `hostAusChart: false`, `terragrunt plan`/`apply` (die Application geht, `preserveResourcesOnDeletion` lässt die Objekte stehen; Schreiber: keiner), dann die Dateien wieder einchecken und pushen, `bootstrap` synct sie (Schreiber: `bootstrap`). Umgekehrt schrieben beide eine Weile dasselbe Objekt.

## Tainted Release wiederherstellen

Scheitert ein Apply nach dem Install, bleibt `helm_release.argocd` als `tainted` im State, so in Cell 99 am 07.11.2026. Der nächste Plan wäre ein Ersatz (Uninstall, dann Install); `prevent_destroy` weist ihn ab. Sicher ist `tofu untaint`: Es ändert nur die Markierung im State, nichts im Cluster. Den Rest gleicht der nächste Plan in place ab. Läuft das Release, ist der Plan No-op; ist es `failed`, plant er ein Upgrade; fehlt es, plant er Create. Den Namespace fasst keiner dieser Schritte an. Mit dem Admin-Profil, aus dem Repo-Wurzelverzeichnis:

```sh
export AWS_PROFILE=fabrik-admin
infra/tunnel.sh <installation>            # Terminal 1, läuft weiter (Port aus dem Manifest)
cd infra/cell-addons
INSTALLATION=<installation> terragrunt untaint helm_release.argocd
INSTALLATION=<installation> terragrunt plan -out=addons.tfplan    # Namespace und Release nur No-op oder Update
INSTALLATION=<installation> terragrunt apply addons.tfplan
INSTALLATION=<installation> terragrunt plan                      # zweiter Plan: "No changes."
```

Erwartet: Der erste Plan zeigt kein `must be replaced`; der zweite endet mit `No changes.` Danach derselbe Readback wie unter Start.

## Bau-Passage des Gate Service (`bau_passage.py`, E23.148)

`bau-passage.json` (Schema `bau-passage.schema.json`) nennt je Deployment des Gate Service den Block `-bau-*` ([Spec 27](../../docs/specs/27-gate-service.md#passage-des-pin-pr-und-des-freigabe-pr-eines-streams-vorschlag-des-koordinators-e21175)): Stream, Repository, dessen ID und die des Besitzers, die Konten des Gate, des Pins und der Freigabe mit ihren IDs. `python3 infra/cell-addons/bau_passage.py` schreibt ihn nach `--forgejo-token-file` in `blaupause/installations/<installation>/plattform/stellwerk/<deployment>.yaml`; solange eine ID `null` ist, schreibt er keinen, und `serve` startet ohne Passage. `cell_content_test.py` (Klasse `BauPassageTests`) hält Datei und Render gleich. Die IDs kommen aus der Rücklesung, nie von Hand geschätzt:

```sh
python3 infra/forgejo-bau/bootstrap.py --dry-run | grep -E '^account (gate-status|bau-pin|task-ci)-unternehmen id='   # Port-Forward 8444 wie dort
ca="$(mktemp)"; kubectl --context <installation> -n zentrale get secret forgejo-tls -o jsonpath='{.data.ca\.crt}' | base64 -d > "$ca"
printf 'Authorization: token %s\n' "$(security find-generic-password -s forgejo-ergebnis-leser-unternehmen -w)" \
  | curl -sS --fail-with-body --cacert "$ca" --connect-to forgejo.zentrale.svc.cluster.local:8444:127.0.0.1:8444 -H @- \
    https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/pilot/unternehmen | python3 -c 'import json,sys; r=json.load(sys.stdin); print(r["id"], r["owner"]["id"])'
rm "$ca"
```

Mode C: kein Modell; die Passage gleicht nach dem Sync ohne Modell ab, und ohne Block läuft `serve` wie bisher.

## Mode C und Ausfall

Argo CD, Helm und die Wurzel brauchen kein Modell. Fällt der Tunnel aus, scheitert Plan oder Apply geschlossen; was läuft, läuft weiter.

## Abbau

Die Add-ons legen keine AWS-Ressource an (kein Load Balancer, kein Volume). Die Unit hängt an `infra/cell` (`dependencies`): `terragrunt run --all destroy` baut sie vor der Cell ab, solange ihr Cluster antwortet und der Tunnel läuft. Eine dauerhafte Cell behält sie (`prevent_destroy`); für eine Cell mit Ende oder eine Wiederaufbauprobe hebt die Unit es mit der erzeugten Datei `abbau_override.tf` auf ([Spec 11](../../docs/specs/11-cell-template.md), „Cell als Terragrunt-Unit“).

## Prüfen

```sh
bash infra/cell-addons/verify-tofu.sh   # tofu test mit Mock-Providern, cell_content_test.py
```

`pilot.tftest.hcl` läuft im Workspace des Piloten und plant nur Render und Probe: OpenTofu 1.11.7 kann einen `import`-Block unter `tofu test` nicht ausführen. Den Übernahme-Plan belegt der Plan gegen Cell 01 im Prüfbericht.

Grenzen: siehe Spec 11 und Spec 51. Die CPU-Requests *(Vorschlag)* passen auf den ARM-Systemknoten der Cell 01, solange die Runtime-Pins nur ARM64 sind. Der Redis-Init-Job des Charts läuft ohne `DISABLE_HTTP2`, kein striktes TLS zwischen Controller und Repo Server, die Runtime-Gates aus `infra/argocd/runtime.json` bleiben offen.
