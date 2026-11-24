# SPIRE im privaten Einzelaccount

Native SPIRE-Grundlage für `bau.fabrik`, gemäß [Spec10](../../docs/specs/10-zentrale.md#spire-grundlage-im-einzelaccount), [Spec05](../../docs/specs/05-profil-einzelaccount.md) und [E-22](../../docs/specs/02-festlegungen.md#e-22-spire-root-in-secrets-manager-und-native-plugin-rollen). Ein Server mit SQLite/`disk` KeyManager und nativem `awssecret` Upstream, ein Agent je vorhandenem ARM64-Knoten und der native SPIFFE-CSI-Treiber. Alle Pods gehören zu `pilot/t-1101-spire`. Kein Modell im Betriebspfad, keine weitere Node Group, keine Private CA.

**Stand:** Run 08 bestätigt Image-/Binary-Prüfungen, native HCL, AWS-TLS und Bibliothekstests; neue Phasentrennung und Live-Abnahme sind offen. Weder `Ready` noch ein gemounteter Socket beweisen eine Task-Identität. Die Installation erzeugt keine Workload-Entry, keinen Broker-Binding-Store und keine menschliche Delegation. Bis zur bestätigten Sandbox-/Pod-Inkarnation aus [Spec24](../../docs/specs/24-identitaet-token-broker.md) bleibt Ausstellung für Workloads geschlossen.

## Zwei Arten je Cell (`spec.spireSchluessel`)

- **`disk`** (Default, jede neue Cell; Entscheidung des Inhabers 19.11.2026): Der Server hält CA- und JWT-Schlüssel mit dem KeyManager `disk` von SPIRE in `/opt/spire/data/server/keys.json` auf seinem verschlüsselten Volume, ohne `UpstreamAuthority`. `aws/` legt nichts an (Ausgabe `spire_server` mit `schluessel = "disk"`, `rolle = null`); Server, Agent und CSI-Treiber rendert der Chart `blaupause/cell-host` (`vorlagen/addons/spire/`), Argo CD synct sie in einem Durchgang; kein Seeder, kein Render von Hand. Verliert der Server sein Volume, entsteht eine neue Wurzel.
- **`seeder`** (nur Cell 01): Root in Secrets Manager, einmal von `bootstrap/seed.sh` erzeugt, Server von Hand mit `render.sh` gerendert. `seed.sh`, `render.sh`, ihre Tests und dieses übrige Dokument bleiben nur dafür.

## Pins und Auswahl

Alle drei Projekte: Apache-2.0, unveränderte upstream Binaries, ARM64 im verifizierten OCI-Index. Geprüft am 01.11.2026 anhand GitHub-Releases und Registry-Manifesten; kein Image-Layer wurde für diese Metadatenprüfung lokal heruntergeladen. Die angegebenen Digests sind die Multi-Arch-Indizes; ausschließlich der ECR-Spiegel wird ausgeführt.

| Artefakt | Release UTC | Index-Digest |
|---|---|---|
| [SPIRE server 1.15.4](https://github.com/spiffe/spire/releases/tag/v1.15.4) | 15.10.2026 21:20:04 | `sha256:a728418a76e5054e977680a7c70a291f93389294e4bef00e2aaad65324f39357` |
| SPIRE agent 1.15.4 | 15.10.2026 21:20:04 | `sha256:adc9e89e171af5764b29f9ffc9d3296b8033ba8c6ca11bcadbb56099170d526e` |
| [SPIFFE CSI 0.2.13](https://github.com/spiffe/spiffe-csi/releases/tag/v0.2.13) | 10.07.2026 13:32:43 | `sha256:6f1ba5d635ba9bf55ae69ba11d71bf169c8fa3e0139a5063738cbc227c8b5546` |
| [node-driver-registrar 2.18.0](https://github.com/kubernetes-csi/node-driver-registrar/releases/tag/v2.18.0) | 04.09.2026 11:20:32 | `sha256:b7fefd08651f00ac4df1a196ed4c621c2451fbb899297fe9fad9e36c667af0c0` |

Diese Versionen erfüllen die 14-Tage-Regel. Das bereits verwendete Alpine 3.24.2 führt ausschließlich `chmod` in zwei Init-Containern aus. Registry-/Digest-Wechsel werden zuerst in `infra/spiegel/images.txt` aufgenommen und im Prüfbericht belegt. Die Vorlagen tragen die Werte der Cell 01; `render.sh` setzt die Werte jeder Cell aus ihrer Bindung ein (Abschnitt „Root-Bindung je Cell“).

SPIFFE CSI bezeichnet sich upstream noch als [Pre-Production](https://github.com/spiffe/spiffe-csi/blob/v0.2.13/README.md). Das ist eine bekannte Reifegrenze für diesen Einzelaccount-Test; kein Produktionsnachweis. Ausweg: den nativen, kompatiblen CSI-Treiber aktualisieren, sobald der gereifte Patch und dessen Gegenproben verfügbar sind. Kein eigener CSI-/Identity-Controller.

Der einmalige Root-Bootstrap verwendet AWS SDK for Go v2 (Apache-2.0) statt eigener AWS-Signaturen oder Secret-Protokolle. Die vier direkten Module entsprechen SPIRE 1.15.4: `aws-sdk-go-v2 v1.43.3` (31.07.2026 20:13:11 UTC), `config v1.32.25` und `credentials v1.19.24` (beide 10.06.2026 18:23:40 UTC), `service/secretsmanager v1.44.0` (21.07.2026 18:15:52 UTC). Der AWS-Abhängigkeitsprobe vom 01.11.2026 zufolge sind alle 15 neu aufgelösten AWS-/Smithy-Module zwischen 04.06. und 31.07.2026 veröffentlicht, damit über 14 Tage alt; kein bestehendes Modul wurde verändert. Nachweis: SSM-Lauf vom 01.11.2026, `go list -m`-Metadaten und Go-Summen. [SDK-Lizenz](https://github.com/aws/aws-sdk-go-v2/blob/v1.43.3/LICENSE.txt), [SPIRE-Abhängigkeiten](https://github.com/spiffe/spire/blob/v1.15.4/go.mod). Ausweg: SDK aktualisieren oder den nativen Upstream wechseln; keine eigene Kryptografie-/AWS-Authentisierungsimplementierung.

## Sicherheitsgrenzen vor dem Ausrollen

SPIRE 1.15.4 deklariert Go 1.26.9; der SPIFFE-CSI-Dockerfile 0.2.13 Go 1.26.5. Die Quellen belegen den Build-Eingang, nicht die ausgelesene Compiler-Provenienz der konkreten Binary. Beide liegen vor dem Go-Fix für [CVE-2026-111943](https://pkg.go.dev/vuln/GO-2026-6809), der kompromittierte öffentliche emSign-Intermediate-Keys betrifft. SPIRE 1.15.5 wird erst am 03.11.2026 um 18:35 UTC alterszulässig. Keine Ausnahme ist erteilt.

Die Eingrenzung ist ein **expliziter, endlicher Trust-Pool je Pfad**: SPIRE-Verbindungen verwenden das eigene PEM-Bundle, Kubernetes/Kubelet die explizite Cluster-CA. `SSL_CERT_FILE` und `SSL_CERT_DIR` ersetzen den Go-Systempool; die öffentliche CA-Datei unter `/etc/ssl/certs` ist durch ein leeres, schreibgeschütztes Volume verdeckt. Ausschließlich der AWS-Client verwendet separat `AWS_CA_BUNDLE`: [Amazon Root CA 1](https://www.amazontrust.com/repository/AmazonRootCA1.pem), DER-SHA256 `8ecde6884f3d87b1125ba31ac3fcb13d7016de7f57cc904fe1cb97c6ae98196e`, PEM-Datei-SHA256 `2c43952ee9e000ff2acc4e2ed0897c0a72ad5fa72c3d934e81741cbd54f05bd1`. Der [native SDK-Pfad](https://github.com/aws/aws-sdk-go-v2/blob/config/v1.32.25/config/resolve.go) erzeugt dafür einen neuen CA-Pool, ohne den Systempool anzuhängen. Kein emSign-Root, keine Federation und kein URL-Bootstrap. `TestPrivateProcessTrust` prüft eigene/fremde/fehlende CA in einem frischen Linux-Prozess; `TestAWSClientUsesOnlyPinnedAmazonRoot` prüft exakt den getrennten AWS-SDK-Pool und Certificate-Fingerprint. **Das sind Konfigurations-/Bibliotheksnachweise, noch keine Prüfung der tatsächlichen Images und laufenden TLS-Verbindungen.** Vor Freigabe native Images/Binaries sowie eigene Kubelet/API/SPIRE-Kette und den regionalen Secrets-Manager-Handshake erfolgreich prüfen; fremde/fehlende CA muss scheitern. Scheitert die Eingrenzung, bleibt Ausrollen bis zu einem alterszulässigen Fix gesperrt.

CSI 0.2.13 verwendet gRPC 1.82.0. Der [Server](https://github.com/spiffe/spiffe-csi/blob/v0.2.13/pkg/server/server.go) bindet ausschließlich einen Unix-Socket mit `grpc.NewServer`, kein xDS-Pfad. Damit ist [CVE-2026-84445](https://github.com/grpc/grpc-go/security/advisories/GHSA-2v4p-qf9q-27wj) für diesen aktivierten Serverpfad nicht erreichbar. [CVE-2026-84304](https://github.com/grpc/grpc-go/security/advisories/GHSA-vp52-pcj8-j9qc) erfordert dagegen eine wirksame Zugriffsgrenze: `/var/lib/kubelet/plugins/csi.spiffe.io` wird vor Serverstart auf `0700` gesetzt, nur Node/Kubelet/CSI-Root dürfen zugreifen. Gewöhnliche Workloads dürfen weder `hostPath`, Host-PIDs, Privilegien noch Pod-Erstellung/Exec als Ausweg erhalten. Diese Isolation ist vor Freigabe mit der Runtime-Admission/RBAC zu prüfen; ein Root-only-Verzeichnis allein beweist sie nicht. CSI 0.3.0 mit Fix wird erst am 06.11.2026 um 12:10 UTC alterszulässig. Der Registrar 2.18.0 nutzt bereits gRPC 1.83.2.

## Konfiguration und Start

`server.conf` und `agent.conf` sind native SPIRE-HCL-Dateien. Kustomize erzeugt gehashte ConfigMaps für kontrollierte Rollouts. Zwischen-/JWT-Signierschlüssel und SQLite liegen auf dem verschlüsselten 1-GiB-PVC; das Server-Admin-Socket ausschließlich in einem `emptyDir` dieses Pods. Der Root-Key und sein Zertifikat liegen in zwei getrennten Secrets-Manager-Secrets und werden vom nativen [awssecret Upstream](https://github.com/spiffe/spire/blob/v1.15.4/doc/plugin_server_upstreamauthority_awssecret.md) nur beim Serverstart geladen. `Retain` schützt das EBS-Volume, ersetzt kein Backup von Datenbank und lokalen Keys. Der Agent hält Node-Keys auf dem verschlüsselten Host-Volume; dessen Verlust erfordert erneute PSAT-Attestierung.

`aws/` enthält ausschließlich geschützte AWS-Metadaten: zwei leere Secret-Container, eigener Secrets-KMS-Key und zwei Rollen mit eigenen Boundaries und exakten Pod-Identity-Trusts. Kein `aws_secretsmanager_secret_version`, kein privates Material im Tofu-State. Das Bootstrap-ECR-Repository liegt getrennt in `infra/cell/eigenbau.tf` und wird zusammen mit den vier Spiegel-Repositories im normalen Cell-Plan vorbereitet; Image-Build und Prüfung benötigen keine vorherige Anlage der Root-Secrets/Rollen. Der bestehende NAT-Pfad reicht; keine weitere Instanz oder PrivateLink-Schnittstelle. Vor Apply sind Plan, eigener State-Standort, Gesamtkosten und freie Kapazität zu prüfen. Preisstand 01.11.2026: [Secrets Manager](https://aws.amazon.com/secrets-manager/pricing/) $0,40 je Secret/Monat und [KMS](https://aws.amazon.com/kms/pricing/) $1 je Key/Monat ergeben zunächst **$1,80/Monat** für zwei Secrets und einen Key, zuzüglich Aufrufen und Storage. Die ersten beiden KMS-Rotationen erhöhen jeweils die Key-Grundgebühr um $1/Monat. Umrechnung und weitere Cell-Kosten bleiben innerhalb des Gesamtdeckels von €150 vor Steuern zu prüfen. Den geschützten State/Keys/Secrets nicht als wegwerfbaren Test behandeln.

`bootstrap/` ist ein kurzlebiger, vertrauenswürdiger Go-Job mit Standardbibliothek-Kryptografie und nativem AWS SDK. Nur `--initialize` erlaubt Initialisierung zweier erwarteter leerer Secret-Container; Standardmodus ist reine Prüfung und wird vor jedem Serverstart als Init-Container verwendet. Beide Secrets tragen dieselbe feste Generation-ID; beide Versionen verwenden diese als idempotenten `ClientRequestToken`. Der Job prüft auch veraltete Versionen ohne Stage-Label. Ein vorhandenes vollständiges Paar wird nur geprüft, Teilzustand oder Metadatenabweichung stoppen ohne erneute Erzeugung. Cert-/Key-Verifikation erfolgt ausschließlich im vertrauenswürdigen Pod, ohne private Ausgabe. Ein fehlgeschlagener zweiter Schreibvorgang braucht ausdrückliche Wiederherstellung; der nächste Lauf repariert ihn nicht heimlich. Root-Gültigkeit 365 Tage ist ein Test-Startwert *(Vorschlag)*. Keine automatische Secret-Rotation.

Der Bootstrap bindet den nativen `endpointcreds`-Provider ausdrücklich an `http://169.254.170.23/v1/credentials` und die feste projizierte Token-Datei. Der lokale HTTP-Client erlaubt weder Proxy noch Redirect und hat ein Fünf-Sekunden-Timeout; Shared-Config-/Credential-Dateilisten sind leer. Legacy-Key-Aliase und Shared-Profile können den Provider nicht ersetzen (Regressionstest). Der separate Secrets-Manager-Client behält den endlichen Amazon-CA-Pool. **Native Grenze:** SPIREs unveränderter `awssecret`-Plugin benutzt upstream die SDK-Default-Chain. Vor Ausrollen muss deshalb am konkreten SPIRE-Image und Pod geprüft sein, dass keine alternativen AWS-Key-/Profil-Umgebungsvariablen oder Default-Home-Credential-Dateien vorhanden sind und ausschließlich die erwartete Pod Identity injiziert wurde. Die gegebene Bootstrap-Provider-Prüfung ersetzt diesen Image-Nachweis nicht.

Der Server veröffentlicht nur öffentliche Authorities über den nativen [BundlePublisher](https://github.com/spiffe/spire/blob/v1.15.4/doc/plugin_server_bundlepublisher_k8s_configmap.md): `spire-bundle`/`bundle.crt` als PEM und `spire-jwt-bundle`/`bundle.json` als JWKS, das JWKS ein zweites Mal nach `stellwerk/spire-jwt-bundle`, wo der Token-Broker es mountet ([Spec 10](../../docs/specs/10-zentrale.md#spire-grundlage-im-einzelaccount), E13.56). Der Broker liest das native JWKS über `jwtbundle.Parse`, ohne eigene Konvertierung. RBAC erlaubt dem Publisher nur `get,patch` auf diese bereits vorhandenen ConfigMaps, in `stellwerk` über die Role `spire-bundle-publisher`. Der Agent erhält nur `get nodes/pods`; die feinere Kubelet-Autorisierung ist seit Kubernetes 1.36 [GA und immer aktiviert](https://kubernetes.io/docs/reference/access-authn-authz/kubelet-authn-authz/). Keine `nodes/proxy`-, Secret- oder Exec-Rechte.

Voraussetzungen: Die obigen Sicherheitsnachweise liegen vor, vier neue Images sind bereits gespiegelt, `gp3` ist verschlüsselt mit eigenem Key/`Retain`/`WaitForFirstConsumer`, die bestehende Runtime-Isolation verhindert privilegierte Workloads. Das private API-Netz liegt wie das Cell-Manifest in `10.40.0.0/16`; NetworkPolicy-Erreichbarkeit ist live zu prüfen. Es gibt keinen öffentlichen Ingress. Die Tests und native Konfigurationsvalidierung laufen auf dem AWS-Builder, nicht auf dem Laptop:

```sh
SPIRE_SERVER_BINARY=/path/to/pinned/spire-server \
SPIRE_AGENT_BINARY=/path/to/pinned/spire-agent \
  go test ./infra/spire/... -count=1
```

Ohne diese Binary-Pfade überspringt der Test die native HCL-Validierung ausdrücklich. Den Bootstrap ausschließlich auf AWS wie `infra/zentrale/bootstrap` mit gepinntem `ko`, dem vorhandenen Alpine-ECR-Base und `linux/arm64` bauen; SBOM erzeugen, mit dem bestehenden Artefakt-KMS-Key signieren und Signatur verifizieren. Das Ergebnis ist ein eigener ECR-Digest. `__SPIRE_BOOTSTRAP_IMAGE__` ist eine absichtlich nicht ausführbare Quellvorlage; das Startskript ersetzt sie nur durch einen validierten eigenen Digest.

Die zusätzliche Integration `TestNativeAWSTLS` läuft ausschließlich mit `SFA_NATIVE_AWS_TLS=1` auf dem AWS-Worker und dem geprüften `SPIRE_SERVER_BINARY`. Sie benötigt weder Root-Secret-Container noch echte Credentials: Das unveränderte Binary startet dreimal mit isolierten temporären Dateien, synthetisch ungültigen Zugangsdaten und niemals angelegten Secret-ARNs unter einem frischen Zufallspräfix des eigenen Accounts. Mit `AWS_CA_BUNDLE=aws-ca.pem` muss die echte regionale AWS-Antwort HTTP 400, Request-ID und `UnrecognizedClientException` enthalten; mit einer fremden synthetischen CA muss die TLS-Prüfung scheitern; eine fehlende CA-Datei muss die Client-Konfiguration stoppen. Jeder Prozess erhält ein neues Environment ohne Worker-Credentials, IMDS, Proxy oder Endpoint-Override und eine 30-Sekunden-Frist. Rohlogs bleiben begrenzt im Testprozess und werden nicht ausgegeben oder archiviert. Kein `validate`-Ersatz, kein laufender Server, keine Registrierung. Aufruf ausschließlich nach dem Image-/Binary-Nachweis:

```sh
SFA_NATIVE_AWS_TLS=1 SPIRE_SERVER_BINARY=/path/to/verified/spire-server \
  go test ./infra/spire -run '^TestNativeAWSTLS$' -count=1
```

Ohne explizite Aktivierung wird dieser Integrationstest übersprungen; der Cloud-Abnahmeweg muss seinen Erfolg ausdrücklich verlangen. Timeouts, generische Netzwerkfehler und beliebige AWS-Ablehnungen zählen nicht. Die fehlende Datei belegt geschlossenes Konfigurationsverhalten, keinen TLS-Handshake. Die Probe hat in Cloud-Run 08 auf Source `40a9014` bestanden und belegt ausschließlich den nativen AWS-TLS-Pfad gemäß [Spec10](../../docs/specs/10-zentrale.md#root-bootstrap-und-wiederherstellung); echte Berechtigungen, Pod Identity, gemountete Trust-Daten sowie Kubernetes-/Kubelet-/SPIRE-TLS bleiben gesondert zu prüfen.

`infra/spire/aws` ist eine Wurzel je Cell: Der Workspace ist die Cell, Konto, Region, Factory und Trust Domain (`spec.trustDomain`, eine Wegwerfprobe die ihres Eigentümers) kommen aus `infra/installationen/<installation>.yaml`; der State liegt im S3-Bucket der Cell unter `installations/<installation>/spire-aws.tfstate` (nur der Bucket per `-backend-config`). Eine dauerhafte Cell benennt ihre Secrets nach der Regel `spireWurzel` (`fabrik/<praefix>/<trust>/root-*`, Cell 01 behält damit Namen und Generation); eine wegwerfbare Cell im selben Konto benennt sie nach sich selbst (`fabrik/<factory>/<installation>/<trust>/root-*`). KMS-Key und Secrets stehen unter `prevent_destroy` und überleben einen Cluster-Neubau; nur die Pod-Identity-Zuordnungen verschwinden mit dem Cluster und plant der nächste Lauf neu *(Vorschlag)*. Prüfen ohne AWS: `bash infra/spire/aws/verify-tofu.sh`.

Nach genehmigter Infrastruktur-Anwendung liefert `TF_WORKSPACE=<installation> tofu -chdir=infra/spire/aws output -json runtime_config` ausschließlich vier öffentliche ARNs/Generation-Werte als JSON-Datei. Niemals Secret-Werte abrufen oder in die Datei übernehmen. Die Objekte der Phasen `prepare`, `server`, `agent` und `csi` schreibt Argo CD: `render.sh` erzeugt sie je Cell, das Ergebnis liegt in `blaupause/installations/<installation>/addons/spire/` (Cell 01: `blaupause/installations/<installation>/addons/spire/README.md`, [Spec 51](../../docs/specs/51-revision-1-zustand.md#plattform-add-ons-der-cell-01-e1414h), E14.14h). Nach bestandener Cloud-Prüfung startet die vertrauenswürdige Plattformrolle mit dem Seeder (Spec 51 Grundsatz 6) nur noch die Root-Jobs:

```sh
bash infra/spire/bootstrap/seed.sh canary "$CONTEXT" "$EBS_KMS_KEY_ARN" "$BOOTSTRAP_IMAGE" "$ROOT_CONFIG_JSON"
```

`EBS_KMS_KEY_ARN` ist der öffentliche ARN des bestehenden Cell-EBS-Keys, ausdrücklich verschieden vom Root-Secrets-Key. Jede Seeder-Phase prüft StorageClass und öffentliche Metadaten; die von Argo CD geschriebene unveränderliche ConfigMap muss exakt übereinstimmen. Der Seeder wendet aus dem Phasen-Render nur den Job an, die gehashten ConfigMaps bleiben bei Argo CD. Vor der ersten Anwendung Account, privaten Kontext, Besitz des Namespace `spire`, eigene Rollen und freien Knotenspeicher/EBS-Attach-Kapazität prüfen. Vorhandene fremde Ressourcen nicht übernehmen.

Es gibt sieben ausdrückliche Einzelschritte: vier Render-Phasen, deren Ergebnis die Cell deklariert (`prepare`, `server`, `agent`, `csi`), und drei Seeder-Phasen (`canary`, `initialize`, `validate`). Kein Default, kein `all`, kein automatisches Weitergehen und kein automatisches Job-Löschen. Jede temporäre Kustomization enthält nur die jeweilige Stufe und ihre benötigten öffentlichen ConfigMaps; native Hash-Namen bleiben erhalten. Native Render-Tests laufen ausschließlich im AWS-Worker mit dem gepinnten `kubectl`.

`render.sh` ist der gemeinsame reine Renderer, auch für `bootstrap/seed.sh`. Er verlangt
Linux ARM64 und das bestehende Worker-Binary `/opt/fabrik-build/bin/kubectl`
(`1.37.1`, SHA-256 `ff749f4b78d9c4f1ec87307df9b50119ed819e2094aa9810cb9acffc3286c8c7`,
derselbe Pin wie `infra/build/tools.sh`). Er erhält genau vier öffentliche Eingänge:

```sh
# Ausschließlich im AWS-Worker ausführen; der Laptop lädt nur das fertige YAML.
bash infra/spire/render.sh prepare "$EBS_KMS_KEY_ARN" "$BOOTSTRAP_IMAGE" "$ROOT_CONFIG_JSON" >prepare.yaml
```

Er liest keine AWS-/Kubernetes-API oder Credentials. Der native Kustomize-Prozess
läuft mit leerem Credential-Environment ohne Home-Variable und `KUBECONFIG=/dev/null`; stdout
enthält ausschließlich das öffentliche Phasen-YAML. Alle Root-Metadaten-,
Generator- und Patch-Regeln stammen aus diesem einen Renderer. Ungültige Metadaten
erzeugen kein YAML. `bootstrap/seed.sh` läuft dadurch ebenfalls ausschließlich auf Linux
ARM64; es prüft weiterhin alle Live-Gates seiner Phasen und wendet genau einen Job
an. Ein heruntergeladenes Cloud-Manifest ist ein überprüfbares Artefakt, keine
Live-Freigabe und kein Ersatz für die dokumentierten Prüfungen.

Die Phasen bleiben:

| Phase | Wirkung und zusätzliche manuelle Freigabebedingung |
|---|---|
| `prepare` | Nur Namespace/SAs/RBAC/Policies/Service, öffentliche Bundle-Platzhalter, generierte Konfiguration und unveränderliche Root-Metadaten. Keine Jobs oder laufenden SPIRE-/CSI-Komponenten. Existierende spätere Komponenten stoppen den Erstinstallationspfad. Bundle-Daten werden nicht geleert. |
| `canary` | Neuer einmaliger Job `spire-root-canary`, dieselbe Vorlage/Image/SA, aber ausdrücklich `args: []`, keine Initialisierung. Die Plattform muss jede parallele Initialisierung oder sonstigen Writer ausschließen. Das Skript verlangt unmittelbar davor und danach beide leeren Container einschließlich deprecated Versionen, richtigen Key/Generation/Tags und keine Rotation/Löschung. Es fordert normalen Exit 1 des einzigen Bootstrap-Containers; OOM/Deadline oder alte Job-Namen zählen nicht. Der Canary-Job trägt `ttlSecondsAfterFinished: 86400` *(Vorschlag)*, damit das Prüffenster bis `initialize` reicht und er danach von selbst verschwindet; der Bootstrap-Job trägt keine TTL, weil sein Bestand die späteren Phasen sperrt. **Danach ist das CloudTrail-Gate weiterhin offen.** |
| `initialize` | Erst nach geprüftem Canary-Nachweis unten. Erneute Leerprüfung, eigener neuer Job `spire-root-bootstrap` mit `--initialize`, dann vollständiger Job und genau eine `AWSCURRENT`-Version je Secret in der erwarteten Generation. Teilzustand benötigt getrennte Wiederherstellung, keine automatische Reparatur. |
| `server` | Nur Server-StatefulSet mit seinen gehashten Konfigurationen; verlangt abgeschlossenen Root-Job und vollständige Metadaten. Tatsächliche Images/Mounts/Pod Identity/CA-Pools prüfen. Readiness und öffentliche PEM-/JWKS-Bundles ersetzen keine TLS-/Rollen-Gegenproben. Keine Entry. |
| `agent` | Nur Agent-DaemonSet nach bereitem Server/öffentlichem Bundle. Tatsächliche API-/Kubelet-/SPIRE-TLS und positive/negative PSAT-Attestierung dokumentieren. Noch kein CSI oder Workload-Binding. |
| `csi` | Erst nach wirksamen HostPath-/HostPID-/Privilege-/Exec-/SA-/Namespace-Label-Gegenproben und Unix-Verzeichniszugriff. Agent-Readiness ist nur eine Vorbedingung. Startet allein CSIDriver und CSI-DaemonSet; danach Socket-/Mount-/Restart-/Unmount-Abnahme. |

Nur nach der jeweiligen vollständigen Abnahme die nächste Phase freigeben. In Cell 01 sind alle Phasen abgenommen und Argo CD übernimmt den Bestand. Eine neue Cell bekommt `agent.yaml` und `csi.yaml` erst im zweiten Durchgang ihres Verzeichnisses, wenn der Server des gesäten Root sein Bundle veröffentlicht hat, und `server.yaml` erst nach `initialize` (Wartepunkte `spire-seed`, `spire-server`, E23.342); die getrennten Abnahmen von Agent und CSI vor ihrem Start sind dort nicht abgebildet (E23.348). Die manuellen CloudTrail-/Isolationsnachweise sind bewusst keine durch `Failed`, `Complete` oder `Ready` ersetzte Freigabe. Ein bestehender Canary-/Bootstrap-Job wird nicht als neuer Versuch wiederverwendet. Imagewechsel oder fehlgeschlagene Versuche brauchen eine getrennte, eigentumsgeprüfte Entscheidung; das Skript löscht nichts.

### Einmaliges Canary-Gate vor Root-Initialisierung

Default-Modus des Bootstrap ist **nur bei beiden leeren Secret-Containern metadata-only**. Bei einem vollständigen Paar liest er private Werte zur Prüfung; deshalb nach Initialisierung nicht als Metadata-Canary aufrufen. Das Skript liest auf dem Operatorpfad ausschließlich `DescribeSecret` und `ListSecretVersionIds --include-deprecated --max-results 100 --no-paginate`; fremde/halbe/historische Versionen und `NextToken` stoppen. API-Antworten und Fehler bleiben im begrenzten privaten Prozess, keine Secret-Werte werden angefordert. Das beweist noch nicht, dass der Pod seine eigene erwartete Identität verwendet.

Vor `initialize` im Prüfbericht festhalten: Source-/Image-Digest, Task, tatsächlich erzeugte Job-/Pod-UID, ServiceAccount, injizierte Pod Identity, Containerstart/-ende, Exit 1 und unveränderte leere Container unmittelbar vor/nach dem Lauf. Mit CloudTrail im festen UTC-Fenster und im Account der Cell **vier erfolgreiche** Secrets-Manager-Metadatenaufrufe prüfen: `DescribeSecret` und `ListSecretVersionIds` mit `includeDeprecated=true` für beide exakten ARNs. Sie müssen zur tatsächlich festgestellten Canary-AssumedRole-Session der Rolle `<installation>-spire-bootstrap` gehören; Operator-Aufrufe separat halten. Pod Identity-/Session-Zuordnung mit den tatsächlichen technischen Pod-Metadaten belegen, nicht aus dem Rollennamen raten. Keine `GetSecretValue`-/`PutSecretValue`-/Mutationsaufrufe durch diesen Canary zulassen.

`audit-canary.py` liest `LookupEvents` nur in der Region der Cell aus der Bindung der Root-Metadaten in zwei `EventSource`-gefilterten Streams (`sts.amazonaws.com` und `secretsmanager.amazonaws.com`), im expliziten UTC-Fenster bis 15 Minuten, zusammen maximal zehn Seiten à 50 und höchstens zwei Aufrufe/Sekunde. STS-Session-Tags müssen alle sechs tatsächlichen Pod-/Cluster-Felder binden; Ausgabe-Session und die vier SM-Aufrufe müssen exakt übereinstimmen. Fehlende STS-Felder und nicht verarbeitbare SM-Identitätsdaten bleiben offen. Andere SM-Aufrufe derselben Session einschließlich verweigerter Versuche sperren die Prüfung; andere AWS-Dienste werden damit nicht geprüft. Rohes `CloudTrailEvent` nur im Prüfprozess halten; Evidenz ausschließlich Event-ID/Zeit/Aktion, feste Secret-Slot-Bezeichnung, Rollen-ARN und Match-Ergebnisse, keine Access-Key-ID, Request-/Response-/Error-Texte. Unvollständige Pagination, fehlende oder verzögerte Ereignisse lassen den Nachweis offen. CloudTrail-Leseresponses sind gewöhnlich leer; sie ersetzen die unabhängige Leerprüfung nicht. Ein generisches Exit 1 ohne diese erfolgreichen Aufrufe ist kein Credential-/CA-Nachweis. Diese Probe gilt nur für die Bootstrap-SA; die Server-Zuordnung benötigt ihre eigene anschließende Live-Abnahme. Quellen: [LookupEvents](https://docs.aws.amazon.com/awscloudtrail/latest/APIReference/API_LookupEvents.html), [Secrets-Manager-Ereignisse](https://docs.aws.amazon.com/secretsmanager/latest/userguide/cloudtrail_log_entries.html).

Aufruf nach geprüftem tatsächlichem Job-/Pod-/Image-Nachweis und geschlossenem Laufzeitfenster:

```sh
python3 infra/spire/audit-canary.py --start "$CANARY_START_UTC" --end "$CANARY_END_UTC" \
  --pod-uid "$CANARY_POD_UID" --pod-name "$CANARY_POD_NAME" --root-config "$ROOT_CONFIG_JSON"
```

Exit 0 bedeutet ausschließlich korrelierte CloudTrail-Metadaten, Exit 2 `pending`, Exit 1 einen fehlgeschlagenen SM-Vertrag. Das Skript initialisiert nichts und ersetzt weder den normalen Container-Exit 1 noch die frische Leerprüfung vor/nach dem Canary. Quellen für den Join: [EKS-STS-Session-Tags](https://aws.amazon.com/blogs/containers/amazon-eks-pod-identity-a-new-way-for-applications-on-eks-to-obtain-iam-credentials/), [CloudTrail-Identität/AssumedRole](https://docs.aws.amazon.com/awscloudtrail/latest/userguide/cloudtrail-event-reference-user-identity.html).

Memory-Requests zusammen 272 MiB und Limits 800 MiB für die vier dauerhaften Container sind ein Startwert *(Vorschlag)*; Bootstrap/Init brauchen vorübergehend zusätzlich 64 MiB Request/128 MiB Limit. Vor Ausrollen freie Kapazität prüfen, danach Nutzung messen. Kein Autoscaling wird hinzugefügt.

## Manuelle Cloud-Abnahme

Diese Prüfungen sind offen und werden mit Task, Datum und Ergebnis im Prüfbericht erfasst; keine Tokens, privaten Schlüssel oder Subject-Werte ausgeben:

1. Eigene TLS-Roots, endlicher AWS-Pool und negative fremde-/fehlende-CA-Prüfung wie oben. Native Konfiguration mit den genauen Binaries validieren. Gemountete ConfigMaps und tatsächliche `imageID`-Digests entsprechen dem Quellstand; kein öffentlicher System-CA-Bundle ist lesbar. Fehlende/falsche Root-Generation und halbe Secret-Paare verhindern den Serverstart, Rollen verweigern fremde Secrets/Keys und der Server kann keine Root-Version schreiben.
2. Kubelet `/pods` funktioniert mit `nodes/pods`; `nodes/proxy`, Pod-Exec, Secret-Lesen und Änderungen fremder ConfigMaps werden verweigert. PSAT mit falscher Audience oder anderer ServiceAccount wird verweigert. Keine weiteren Node-Attestor-Plugins aktiviert.
3. Öffentliche PEM-/JWKS-Bundles enthalten keine privaten Schlüssel. Native Broker-SDK akzeptiert genau diese Trust Domain/JWKS; anderes Bundle und falsche Audience werden verweigert. Erneuerung wird auch vom laufenden Broker gesehen.
4. Unprivilegierter Prozess kann nicht zum CSI-Verwaltungssocket verbinden; Agent-Rollen können keine HostPath-/privilegierten Pods oder Exec in SPIRE-Pods erzeugen. Native CSI-Socket-Verzeichnisse und getrennte Workload-API-Mounts prüfen.
   Die bereits vorhandenen Host-PSS-Profile `fab-pilot=baseline/v1.36` und
   `fabrik-system=restricted/v1.36` samt Namespace-Guard aus
   [`infra/factory/access.yaml`](../factory/access.yaml) zuvor als Plattform
   installieren und deren wirksamen Bestand prüfen. Die Policy schützt nur diese
   beiden Namen, nicht `spire` oder `kube-system`. Normales Operator-Update muss
   gelingen; Entfernung/Abschwächung jedes PSS- oder geschützten Ownership-Labels
   muss durch diese Policy scheitern, auch wenn RBAC das Namespace-Update erlaubt.
   Live-SARs verwenden die tatsächlichen Accounts einschließlich
   `system:authenticated`, `system:serviceaccounts` und der Namespace-Gruppe:
   `fabrik-system/factory-operator`, `fab-pilot/vc-fab-pilot`,
   `fab-pilot/vc-workload-fab-pilot`, dortiger Default-Account sowie die tatsächlichen
   Agent-/Controller-Accounts und `spire`-Accounts. Workloads bleiben ohne
   Pod-Erzeugung, Exec/Attach/Ephemeral-, SA-/Token-/Namespace-/RBAC-/Admission-
   Schreibrechte und `nodes/proxy`; Controller müssen dieselben Auswege außerhalb
   ihres ausdrücklich eigenen Namespace, besonders in `spire`/`kube-system`,
   verweigern. Benannte SPIRE-Pods und ServiceAccounts mitprüfen, damit
   `resourceNames`-Grants nicht übersehen werden. Legitime vCluster-Rechte in
   `fab-pilot` sind kein Fehler: dort positive native Pod-Dry-Runs und negative
   HostPath-/HostPID/-IPC/-Netz-/Privilege-/Init-/Ephemeral-Proben ausführen.
   Fehlende Bindings allein und bestandene envtest-Proben ersetzen diese
   Live-Matrix nicht. Erst separat mit unprivilegierter UID die tatsächlichen
   `0700`-Verzeichnisse und den Socketzugriff prüfen; kein privates Material lesen.
5. Server-Pod neu starten: öffentliche Root-Fingerprints und eine erst für die Prüfung angelegte exakte Entry bleiben erhalten. Keine privaten Schlüssel kopieren/anzeigen. Agent-Pod neu starten: bereits gemountete Workload-API bleibt erreichbar. CSI-Unmount, Sandbox-Löschung und `/stop` funktionieren; Infrastruktur nicht entfernen, solange Mounts bestehen.
6. Erst nach bestätigter Runtime-Bindung eine einzelne Entry mit allen Selektoren `k8s:ns`, `k8s:sa`, `k8s:container-name:supervisor`, `k8s:pod-uid` und `k8s:pod-owner-uid:Service:<UID>` unter dem attestierten Node-Elternteil erstellen; der native k8s-Attestor schreibt Owner-Selektoren als `<Kind>:<UID>`. Diese Selektoren beziehen sich auf den physischen Pod; unter vCluster ist dessen Owner-UID nicht automatisch die Tenant-Sandbox-UID. Die aktuelle physisch-zu-Tenant-Zuordnung muss zuvor separat bewiesen sein. SPIFFE-ID enthält die Tenant-Sandbox-UID und physische Pod-UID gemäß Spec03/24. Nur der echte Supervisor erhält ein SVID. Falscher Container/Pod/Sandbox/Task und Neuauflage unter gleichem Namen erhalten weder altes SVID noch Broker-Token. Keine Catch-all-ServiceAccount-Entry.

## Betrieb und Mode C

Server-/Agent-Readiness verwendet die native Health-API über Unix-Sockets. Keine öffentlichen Health-/Metrics-Ports. Bei Serverausfall stoppt neue Ausstellung, bereits ausgegebene SVIDs laufen ab; Broker/Task-Prüfung bleibt zusätzlich erforderlich. **Native Grenze:** Ein vollständig leerer lokaler Datenpfad erzeugt neue Zwischen-/JWT-Schlüssel und eine leere Registrierung unter der vorhandenen Secrets-Manager-Root. `Retain` verhindert diese Initialisierung nicht. `rebootstrap_mode = "never"` verhindert automatischen Rebootstrap; das Deploy-Skript legt keine Workload-Entry an. Nach Storageverlust muss die zusammengehörige Datenbank-/KeyManager-Sicherung wiederhergestellt und gegen die bisherigen öffentlichen Roots geprüft werden. Fehlendes oder unvollständiges Root-Paar sperrt den Init-Check, kein Bootstrap im Prüfmodus. Workload-Ausstellung bleibt bis zur bestätigten Wiederherstellung und Runtime-Bindung geschlossen; keine automatische Rebootstrap-/Registrierungsreparatur. Kein `insecure_bootstrap`, kein Fallback auf öffentliche CAs. CSI und Agent vor vorhandenen Workloads nicht entfernen: aktive Bind-Mounts müssen zuerst durch die native Runtime beendet werden. Wiederherstellung und Patch-Aktualisierung bleiben getrennte, zu belegende Betriebsprüfungen.

Der M1-Pilot, PSAT, Agentplacement, CSI und die Validierung des Roots in Cell 01 stehen in [BETRIEB-cell-01.md](BETRIEB-cell-01.md); die Datei liegt nicht im Paket `factory-iac`.

## Root-Bindung je Cell (E23.321)

Jede Cell hat ihre eigene Wurzel, auch eine Wegwerf-Cell in der Trust Domain der Cell 01 (keine Federation, kein Bundle nach dem Namen gewählt): zwei Secrets `<spireWurzel>/<trustDomain>/root-{cert,key}` nach der Regel in `infra/installationen/namen.json`, einen eigenen KMS-Key, eigene Rollen und die Trust Domain aus `spec.trustDomain` ([Spec 10](../../docs/specs/10-zentrale.md#root-bindung-je-cell-e23321)). Kein Seeder nimmt einen Wert aus einem Literal; die eine Quelle ist

```sh
python3 infra/spire/cell-binding.py root "$ROOT_CONFIG_JSON"   # die eine Cell dieser vier Werte, sonst Abbruch ohne Ausgabe
```

**Start** für eine Cell. Auf dem Laptop die Root-Metadaten aus den Ausgaben, die der Lauf bei `spire-aws` schrieb (ohne `tofu`, also ohne `init` und `TF_DATA_DIR` auf dem Worker):

```sh
(umask 077 && jq -e .ausgaben.runtime_config.value .artifacts/ausrollen/<installation>/ausgaben/spire-aws.json >.artifacts/ausrollen/<installation>/root-<installation>.json)
```

`seed.sh` rendert mit `render.sh` (nur Linux ARM64 mit dem gepinnten kubectl) und wendet in der Cell an. Es läuft also auf einer Linux-ARM64-Maschine, deren AWS-Identität in `spec.zugang.admins` der Cell steht; der gehaltene Verify-Worker hat keinen Zugangseintrag (`infra/cell/eks.tf`). Den Commit bringt ein Bündel dorthin (`git bundle create .artifacts/ausrollen/<installation>/commit.bundle HEAD` am ausgerollten Commit), zusammen mit der Root-Datei an dieselben Pfade; einen erklärten Kanal zu einer solchen Maschine gibt es nicht (E23.348). Dort: `git fetch .artifacts/ausrollen/<installation>/commit.bundle HEAD && git checkout --detach <commit>`, eigener Tunnel und Kontext der Cell in einer zweiten Shell (`AWS_PROFILE=fabrik-admin bash infra/tunnel.sh <installation>`, offen halten):

```sh
ROOT_CONFIG_JSON=.artifacts/ausrollen/<installation>/root-<installation>.json
EBS_KMS_KEY_ARN=$(kubectl --context <installation> get storageclass gp3 -o 'jsonpath={.parameters.kmsKeyId}')
bash infra/spire/bootstrap/seed.sh canary <installation> "$EBS_KMS_KEY_ARN" "<registry>/eigenbau/spire-bootstrap@sha256:<digest>" "$ROOT_CONFIG_JSON"
# CloudTrail-Prüfung mit audit-canary.py (oben), dann dieselbe Zeile mit initialize; eine Cell mit Wurzel: validate.
```

`tools/ausrollen/ausserhalb-iac.md` nennt diese Zeilen im Schritt `spire-seed` für die Cell, nach dem ersten Sync und vor dem zweiten Durchgang; das Image steht einmal in `blaupause/cell-host/values.yaml` (`spireBootstrapAbbild`). Die vier Werte für `audit-canary.py` liest eine Zeile aus dem Canary-Pod (`kubectl get pods -l job-name=spire-root-canary`: UID, Name, `status.startTime`, `finishedAt` des Containers; ganze Zeile in `fehlt`). Den Server einer neuen Cell rendert danach `bash infra/spire/render.sh server …` als reiner Render auf dem gehaltenen Verify-Worker über `infra/build/ssm-render.sh`: Eingabe inline, Ausgabe über S3 mit geprüftem Digest zurück auf den Laptop, der Commit des Workers steht in der Quittung und muss der ausgerollte sein. Auf dem Laptop entsteht daraus `blaupause/installations/<installation>/addons/spire/server.yaml` (Wartepunkt `spire-server`, die ganze Zeile in `fehlt`). Ungeprüft: der Lauf über `ssm-render.sh` für eine weitere Cell (Durchsicht von E23.350, C5). Der Runner startet weder Seeder noch Render.

**Konfiguration.** Nur die Eingabe der Cell (`spec.account`, `spec.region`, `spec.factory`, `spec.trustDomain`, `spec.namen.praefix`, `spec.registry`, `spec.netz.cidr`, bei einer Wegwerfprobe Trust Domain und Registry ihres Eigentümers) und `runtime_config` von `infra/spire/aws`. Der Seeder bricht ab, bevor er `aws` oder `kubectl` aufruft, wenn die vier Werte zu keiner oder mehr als einer Cell passen, eine Cell-Datei einen Befund von `infra/installationen/check.py` hat, der Kontext eine andere Cell nennt, ein `CELL_IDENTITY_JSON` eine andere Cell, der EBS-Key nicht in Account und Region der Cell liegt oder der Root-KMS-Key ist, oder das Image nicht aus `<registry>/eigenbau/spire-bootstrap@sha256:` der Cell kommt. Vor dem ersten Schreiben muss der Kontext auf den privaten EKS-Endpunkt der Cell zeigen, direkt oder über den Tunnel von `infra/tunnel.sh` (`https://127.0.0.1:<Port>` mit `tls-server-name` gleich dem Host des Endpunkts), und die Tags `cell`, `factory` und `trust-domain` beider Secrets müssen die der Cell sein. Das Image prüft im Pod, dass die vier Werte zueinander passen; welche Cell es ist, weiß nur der Seeder. Das Label der Factory liest `render.sh` aus dem Label der Vorlagen selbst und setzt `spec.factory`; `probe-attestation.yaml` und `csi_probe_job.yaml` rendert es für eine neue Cell nicht, sie tragen noch das Label der ersten Factory (E23.348).

**Image.** Geändert ist nur `bootstrap/main.go`; die nächste Image-Runde baut `eigenbau/spire-bootstrap` (`infra/zentrale/build.sh … spire`) und legt `spire-image-digest.txt` neben ihr Ergebnis. Eine weitere Cell nimmt das Image aus `spireBootstrapAbbild` in `blaupause/cell-host/values.yaml`, das der Koordinator aus dieser Datei setzt (`pin.py` noch nicht, E23.348). Cell 01 bleibt auf ihrem von Hand gepinnten Digest im Init-Container `root-check` des laufenden StatefulSets `spire-server`: ein Wechsel dort startet `spire-server-0` neu. Ihren abgeschlossenen Job `spire-root-bootstrap` schreibt der Seeder, nicht Argo CD, er läuft nicht neu.

**Betrieb in Mode C.** Bindung, Renderer und Seeder sind deterministische Prüfungen ohne Modell. Hat eine Cell-Datei einen Befund oder fehlt die Eingabe, seedet keine Cell (fail closed); laufende Server, Agents und ihre SVIDs berührt das nicht.
