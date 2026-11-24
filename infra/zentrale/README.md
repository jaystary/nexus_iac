# Zentrale: private Identity-Grundlage

Setzt [Spec 24](../../docs/specs/24-identitaet-token-broker.md) im [Einzelaccount](../../docs/specs/05-profil-einzelaccount.md) um: CloudNativePG → Keycloak → Forgejo, jeweils eine Instanz. Der Bootstrap-Task ist `pilot/t-1031-zentrale`, Stream `plattform`, Agent `bootstrap`. Agent-Delegation, Claims-Mapper und Token-Broker gehören zum folgenden M1-Baustein.

## Start

Voraussetzungen: privater EKS-Zugang über `infra/tunnel.sh`, `tofu` 1.11, `helm` (nur für den Registry-Login), `kubectl`, `aws`, `python3`; EBS CSI und StorageClass `gp3`, cert-manager; die vier fremden Images aus `values.yaml`/`cnpg-values.yaml` im eigenen ECR-Spiegel. Der Operator läuft nur für Namespace `zentrale`. Kubernetes 1.37 ist in der [CNPG-1.30-Supportmatrix](https://cloudnative-pg.io/docs/1.30/supported_releases/) noch nicht aufgeführt; deshalb ist die echte Cluster-Abnahme erforderlich, ein Helm-Render belegt keine Laufzeitkompatibilität.

Das kleine Go-Programm in `bootstrap/` braucht keine externen Dienste außer der Kubernetes API. Der eigene Image-Build verwendet einen fest angegebenen, vorher geprüften Git-Commit. Voraussetzungen: ko 0.19.1, Cosign 3.1.3 und Syft 1.54.1 aus [Prüfbericht](../../docs/specs/00-pruefbericht.md), Go 1.27.3, AWS CLI, Git, Python 3; ECR-Repository und eigener Artefakt-KMS-Key aus `infra/cell/eigenbau.tf` müssen bereits angewendet sein. Der Installationsaufruf bekommt nur öffentliche Image-/Kontextdaten:

```sh
SOURCE_COMMIT=$(git rev-parse HEAD)
ARTIFACT_KMS_KEY_ARN=$(bash infra/cell.sh output <installation> artifact_key_arn)
BOOTSTRAP_IMAGE_BY_DIGEST=$(infra/zentrale/build.sh \
  999988887777.dkr.ecr.eu-central-1.amazonaws.com \
  "$SOURCE_COMMIT" "$ARTIFACT_KMS_KEY_ARN")
# Digest ohne Registry als bootstrapImage in infra/zentrale/eingabe/<installation>.yaml, dann:
INSTALLATION=<installation> terragrunt plan in infra/zentrale/wurzel && INSTALLATION=<installation> terragrunt apply in infra/zentrale/wurzel
```

`BOOTSTRAP_IMAGE_BY_DIGEST` ist die tatsächliche Ausgabe des vorherigen Image-Builds, keine Zugangsinformation. Installiert und übernommen wird die Zentrale nur über ihre OpenTofu-Wurzel ([`wurzel/`](wurzel/README.md), [Spec 51](../../docs/specs/51-revision-1-zustand.md#wurzel-der-zentrale-e1413)): CNPG-Operator aus dem Spiegel per Digest, dann das Release `zentrale`, dessen `pre-install`-Hook die Secrets einmal anlegt (Job und RBAC verschwinden nach Erfolg), dann PostgreSQL, TLS, Keycloak und Forgejo; der Helm-Provider wartet. Der Hook läuft bei keinem Upgrade; bestehende Credentials und Daten bleiben.

`build.sh` baut einen temporären `git archive`-Snapshot mit ko für `linux/arm64`; ungespeicherte oder nicht eingecheckte Änderungen bleiben draußen. Basis ist ausschließlich das bereits gespiegelte Alpine 3.24.2 per Digest. Commit und Bootstrap-Task-Labels stehen im Image. Tag `git-<vollständiger Commit>` ist unveränderlich; Zeitstempel leitet sich vom Commit ab. Fremde ko-/Go-Konfigurationen werden überschrieben. [ko erzeugt SPDX](https://ko.build/features/sboms/); Syft ergänzt die vollständige Image-SBOM. Cosign signiert Image und SBOM mit dem separaten KMS-Artefakt-Key, prüft anschließend beide Nachweise und gibt erst dann den Deployment-Digest auf stdout aus. ECR-Credentials landen ausschließlich im temporären `DOCKER_CONFIG`, das auch bei Fehlern entfernt wird. Der bestehende Docker-Login bleibt unverändert.

Das optionale vierte Argument wählt ausschließlich feste Build-Ziele: `zentrale` (Standard), `spire`, `factory`, `observer`, `agent-api`, `agent-controller`, `token-broker`, `hookd`, `risk-classifier` oder `gate-service`. Die fünf M1-Dienstnamen binden jeweils exakt `cmd/<Ziel>` an `eigenbau/<Ziel>`, Task `t-1031-cloud-build`, Agent `<Ziel>`; Archiv-, SBOM-, Signatur- und Cleanup-Grenzen bleiben gleich. Unbekannte Ziele werden vor AWS-Aufrufen verweigert.

Signaturen und Attestations liegen ausschließlich im privaten ECR. `--tlog-upload=false`/`--use-signing-config=false` vermeiden öffentliche Sigstore-Dienste; Verifikation verwendet ausschließlich den öffentlichen KMS-Schlüssel und fordert deshalb keinen Rekor-Eintrag. `--insecure-ignore-tlog` schaltet nur diese nicht verwendete Transparenzlog-Prüfung aus, niemals TLS oder Signaturprüfung. Die Artefaktsignatur ersetzt weder die menschliche Charter-Signatur noch eine unabhängig geprüfte Source-to-Binary-Provenance. Der native Syft-SBOM-Generator ist Apache-2.0, Version 1.54.1 vom 06.10.2026; Ausweg ist ein anderer SPDX-Generator, nicht das Weglassen der SBOM. Vulnerability-Scanner werden dadurch nicht eingeführt.

Die Quellen enthalten keine Secret-Werte. In Cell 01 schreibt ESO die sechs Secrets unten aus Secrets Manager (`ExternalSecret`s in `blaupause/installations/<installation>/addons/external-secrets/namensraeume/zentrale.yaml`, übernommen per `PushSecret`, [Spec 51 E14.14k](../../docs/specs/51-revision-1-zustand.md#übernahme-mit-pushsecret-e1414k)); ihre Eingabe nennt kein `bootstrapImage`, deshalb rendert der Hook dort nicht. Er bleibt der Schreiber einer neuen Zentrale ohne ESO, bis Folgeticket A′ ihn ersetzt. Der Bootstrap-Job hat ausschließlich `create` auf Secrets in `zentrale`, kein `get`, `list`, `update` oder `patch`. Alle sechs Secrets entstehen im Speicher dieses Jobs: `keycloak-db`, `forgejo-db`, `sicherung-db`, `keycloak-bootstrap`, `forgejo-oidc`, `forgejo-security`. Bestehende Namen werden nicht überschrieben. Bereits vorhandene, aber unvollständige Secrets sind ein Betriebsfehler, keine Einladung zur stillen Rotation. Job-Logs enthalten ausschließlich Ergebnis und Task-Labels, nie Fehlerkörper oder Werte. Keycloak bezieht Secret-Referenzen über Kubernetes; Forgejo liest Datenbank- und Server-Schlüssel über seine unterstützten `*_URI`-Dateireferenzen. Nur der vertrauenswürdige Forgejo-Init-Container liest das OIDC-Secret für die offizielle Admin-CLI; dessen Ausgabe wird unterdrückt. Kein Secret wird durch den aufrufenden Agenten gelesen.

## Rollen und Upgrade

Die Factory des Release ist der Value `factory`, den die Wurzel aus `spec.factory` des Cell-Manifests setzt (E23.342). Aus ihm bildet das Chart die Datenbanken `factory_<factory>_context` und `factory_<factory>_systeme`, ihre `pg_hba`-Zeilen und pgpass, den Client `agent-controller-native-<factory>` mit seinem Tenant `fab-<factory>` und die Gruppen `/fabrik/<factory>/…` der Forgejo-Teamzuordnung; Cell 01 erklärt `pilot` und rendert dieselben Bytes wie zuvor. `job.sh` des Systeme-Verzeichnisses nimmt die Datenbank aus dem `dbname=` seines Ziels, `ruecksetzen.sh` als viertes Argument aus dem Chart. Noch gebunden: das SQL des Event Log (Schema `pilot`, `rechte.sql`), der Name der Wegwerf-Datenbank der Probe ohne Ziel und die Streams der Teamzuordnung.

Die Rollen des CNPG-Clusters `postgres` stehen in `postgresRoles` der Values; das Chart ist ihr einziger Schreiber (Invariante 9, [Spec 51](../../docs/specs/51-revision-1-zustand.md), E14.8). Kein Skript patcht `/spec/managed/roles`; `infra/context/database/root.py database` prüft die drei `context_*`-Rollen nur. Die Passwörter von `context_reader` und `context_writer` schreibt ESO aus Secrets Manager (`context-reader-db`, `context-writer-db`, [Spec 51 E14.14k](../../docs/specs/51-revision-1-zustand.md#übernahme-mit-pushsecret-e1414k)); fehlen die Secrets, meldet CNPG beide unter `cannotReconcile`. `sicherung` (Login, Mitglied von `pg_read_all_data`, `CONNECT` auf `factory_pilot_context` aus `schema.sql`) ist der Login des nächtlichen Dumps aus [`infra/forgejo-sicherung`](../forgejo-sicherung/README.md) (AK-51-06). Der Eintrag `coder` mit `ensure: absent` lässt CNPG die Rolle beim Upgrade von E14.8 löschen (E-88); danach wird er gelöscht. Eine aus der Liste genommene Rolle löscht CNPG nicht, es verwaltet sie nur nicht mehr.

Die Wurzel wendet das Chart über den Helm-Provider an. Die Drift des Renders gegen die Cell von Hand lesen, nur lesend, ohne Plugin; Secrets rendert das Chart nicht:

```sh
# Helm setzt beim Apply Label und Annotationen des Release; ohne sie zeigte der Diff deren Entfernen.
helm template zentrale infra/zentrale -n zentrale --set phase=applications \
  --set-string registry=999988887777.dkr.ecr.eu-central-1.amazonaws.com \
  --set-string saat.bucket=<installation>-999988887777-saat \
  --set-string saat.stateBucket=<installation>-999988887777-rebuild-state \
  --set-string saat.sicherungBucket=<installation>-999988887777-forgejo-sicherung | python3 -c '
import sys, yaml
docs = [d for d in yaml.safe_load_all(sys.stdin) if d]
for d in docs:
    m = d["metadata"]; m.setdefault("labels", {})["app.kubernetes.io/managed-by"] = "Helm"
    m.setdefault("annotations", {}).update({"meta.helm.sh/release-name": "zentrale", "meta.helm.sh/release-namespace": "zentrale"})
yaml.safe_dump_all(docs, sys.stdout)' > /tmp/zentrale.yaml
kubectl --context <installation> -n zentrale diff --server-side --field-manager=helm --force-conflicts -f /tmp/zentrale.yaml
```

Die Wurzel liefert seit E20.10 den gemeinsamen Login-/Delegation-Provider selbst. Bestehende Keycloak-KSA und Trust-ConfigMaps werden nur referenziert; sie bleiben bis E14.18 außerhalb des Releases. Die Annotation `forgejo-tls-sha256` am Pod-Template von Forgejo bleibt bei ihrem bisherigen Schreiber.

## Saat

Mit `saat.*` in den Values rendert das Chart das Deployment `saat-upload` und den CronJob `stand-writer` ([Spec 51, Saat](../../docs/specs/51-revision-1-zustand.md#saat-bundle-je-push)); die Wurzel setzt die drei Bucket-Namen mit `saat: true` in der Eingabe aus Cell und Konto. Vorher muss die Wurzel [`infra/saat`](../saat/README.md) angewendet sein, sonst fehlen Bucket und Pod-Identity-Rollen und beide Pods scheitern sichtbar. Die Skripte unter `stand/` sind Symlinks auf `tools/stand/`; Helm folgt ihnen (Meldung `found symbolic link` auf stderr) und rendert sie in die ConfigMap `stand-skripte`.

## Systeme-Datenbank als Eingabe

Die Datenbank `factory_<factory>_systeme` entsteht nur für eine Factory mit Eintrag unter `systeme` der Eingabe ([Spec 59](../../docs/specs/59-simuliertes-unternehmen.md) Abschnitt 6.1 „Systeme-Verzeichnis als Eingabe“, E23.340): `{factory, stream, sql}`, `sql` ist das Systeme-Verzeichnis im Repository, für Stream `unternehmen` `streams/unternehmen/systeme/`. Die Wurzel gibt seine Dateien als `systeme.sql` an das Chart; ohne Eintrag rendert das Chart keine Rolle, keine Datenbank, kein Geheimnis und keinen Job der Systeme. Die Zentrale behält Server, Rollen und Geheimnisse, das SQL gehört dem Stream.

## Bestand der Systeme zurücksetzen

`factory_pilot_systeme` geht aus der Vorlage `factory_pilot_systeme_vorlage` zurück auf den Stand des Schema-Jobs ([Spec 59](../../docs/specs/59-simuliertes-unternehmen.md) Abschnitt 6.1 „Vorlage und Zurücksetzen“, E23.322). Auslöser ist allein `systemeRuecksetzen` in der Eingabe; der Job `systeme-ruecksetzen-<revision>-<hash>` (`ruecksetzen.sh` des Systeme-Verzeichnisses) verweigert ohne `datenklasse: synthetisch`, ohne geschlossene Vorlage aus denselben Dateien (Kommentar `systeme-vorlage <SHA-256>`), mit einem Client am Bestand und bei abweichendem Abdruck (`abdruck.sql`). Reihenfolge: Factory API auf null, Revision über die setzen, die der Bestand trägt (Kommentar `systeme-ruecksetzen <m>` an der Datenbank), Plan (nur `helm_release.zentrale`), Apply, Factory API zurück, `systemeRuecksetzen` wieder entfernen und anwenden; solange der Schlüssel steht, verweigert `plan_guard.py` jede andere Änderung am Release. Mode C: kein Schritt braucht ein Modell.

## Ressourcen und Pins

| Dienst | Requests CPU / RAM | RAM-Limit | Persistenz |
|---|---|---|---|
| CNPG-Operator | 100m / 128 MiB | 512 MiB | keine |
| PostgreSQL | 250m / 512 MiB | 1 GiB | 10 GiB gp3 |
| Keycloak | 250m / 1 GiB | 1536 MiB | PostgreSQL |
| Forgejo | 100m / 256 MiB | 768 MiB | PostgreSQL + 5 GiB gp3 |
| Bootstrap, kurzlebig | 25m / 64 MiB | 128 MiB | Secrets |
| saat-upload | 10m / 64 MiB | 256 MiB | Spool auf `forgejo-data` |
| stand-writer, alle 10 min | 10m / 64 MiB | 256 MiB | keine |
| management-plane (BFF), nur mit `managementPlane.image` | 25m / 64 MiB | 128 MiB | keine (Sitzung im Cookie) |

Die Grundlast beträgt 710m CPU / 1984 MiB angeforderten RAM; daneben müssen EKS-Add-ons, cert-manager, vCluster und eigene Controller Platz haben. Werte sind *(Vorschlag)* für synthetischen Einzelaccountbetrieb; bei gemessenem Bedarf neu prüfen. Keine zusätzliche Node Group, kein Load Balancer, keine öffentliche DNS-Zone. Regulärer Host-Knoten ohne Taint; keine besondere Toleration. Ein Replica ist absichtlich keine HA. PVCs sind keine Sicherung: automatisierte EBS-Snapshots und Wiederherstellungstest sind im übergeordneten M0-Plan noch nachzuweisen.

Geprüft am 31.10.2026: alle vier Image-Indices enthalten `linux/arm64`; exakte Digests stehen in den Values. Primärquellen und Auswege:

| Abhängigkeit | Alter / Lizenz | Ausweg |
|---|---|---|
| [CloudNativePG 1.30.1](https://cloudnative-pg.io/docs/1.30/release_notes/v1.30/), Chart 0.29.1 | 23.09.2026; Apache-2.0 | PostgreSQL-Dump in anderen PostgreSQL-Betrieb |
| PostgreSQL `18.6-202610120828-system-trixie` | Image gebaut 12.10.2026; PostgreSQL License, CNPG-Verpackung Apache-2.0 | `pg_dump`/`pg_restore`, keine proprietäre Erweiterung |
| [Keycloak 26.8.1](https://www.keycloak.org/2026/10/keycloak-2681-released) | 13.10.2026; Apache-2.0 | Realm-Export plus DB-Sicherung, standardisiertes OIDC |
| [Forgejo 15.0.10 LTS rootless](https://forgejo.org/releases/15.x/) | 12.10.2026; GPL-3.0-or-later | Git-Repositories plus PostgreSQL-Dump |

Der [offizielle Helm-Index](https://cloudnative-pg.github.io/charts/index.yaml) nennt für Chart 0.29.1 `2026-09-23` und SHA-256 `b53d3991fe84bcf38767e7702cae78666265427a127a26fff168ab4207d2b1df`; dieselben Bytes sind der Layer des OCI-Artefakts `ghcr.io/cloudnative-pg/charts/cloudnative-pg:0.29.1` (Manifest-Digest `sha256:3245fa05…`). Die Wurzel installiert das Chart nicht von GitHub, sondern aus dem eigenen ECR-Spiegel per Digest (`oci://<registry>/spiegel/ghcr.io/cloudnative-pg/charts/cloudnative-pg@sha256:…`, Pin und 7-Tage-Prüfung aus [`infra/spiegel`](../spiegel/README.md)); die Anmeldung am ECR lebt nur im temporären Verzeichnis des Laufs. Chart-Archiv und gerenderte Manifeste werden nicht eingecheckt. Eigene Bootstrap-Software verwendet nur vorhandene Go-/Kubernetes-Abhängigkeiten.

Auch das konkrete Image-Artefakt muss alt genug sein: Die aktuellen Tags `18.6-system-trixie` und `26.8.1` waren am Prüftag auf Builds vom 26.10. bzw. 31.10. verschoben und wurden verworfen. PostgreSQL ist deshalb auf den datierten Build vom 12.10. gepinnt. Keycloak verwendet den ursprünglichen Digest aus der [öffentlichen Quay-Taghistorie](https://quay.io/api/v1/repository/keycloak/keycloak/tag/?specificTag=26.8.1&onlyActiveTags=false&limit=100). `crane config --platform linux/arm64` am jeweiligen Digest ergab: CNPG 23.09.2026 13:40 UTC, PostgreSQL 12.10.2026 08:36 UTC, Keycloak 13.10.2026 09:01 UTC, Forgejo 12.10.2026 09:47 UTC. Alle lagen am 31.10. mindestens 14 Tage zurück. Tag-Alter allein genügt nicht.

## Private Browser-Verbindung

Die Service-Namen sind zugleich kanonische Browser-Namen *(Vorschlag)*. Damit enthält Discovery denselben Issuer, den Forgejo und der Browser erreichen:

```sh
# Nach Start von infra/tunnel.sh (Cell 01 auf 8441, nie 8443 oder 8444), jeweils in einem eigenen Terminal:
kubectl --context <installation> -n zentrale port-forward --address 127.0.0.1 service/keycloak 8443:8443
kubectl --context <installation> -n zentrale port-forward --address 127.0.0.1 service/forgejo 8444:8444
# Management Plane (BFF, Spec 47 „Ausrollen in der Zentrale“), Origin http://127.0.0.1:8445:
kubectl --context <installation> -n zentrale port-forward --address 127.0.0.1 service/management-plane 8445:8080
```

Der Mensch ordnet lokal `keycloak.zentrale.svc.cluster.local` und `forgejo.zentrale.svc.cluster.local` der Adresse `127.0.0.1` zu. Der Agent ändert weder `/etc/hosts` noch einen globalen Vertrauensspeicher. Nur das **öffentliche CA-Zertifikat** darf für Prüfung/Browser-Vertrauen exportiert werden, nie `tls.key`:

```sh
kubectl --context <installation> -n zentrale get secret keycloak-tls \
  -o 'jsonpath={.data.ca\.crt}' | base64 --decode > /tmp/fabrik-zentrale-ca.crt
curl --fail --cacert /tmp/fabrik-zentrale-ca.crt \
  --resolve keycloak.zentrale.svc.cluster.local:8443:127.0.0.1 \
  https://keycloak.zentrale.svc.cluster.local:8443/realms/fabrik/.well-known/openid-configuration
curl --fail --cacert /tmp/fabrik-zentrale-ca.crt \
  --resolve forgejo.zentrale.svc.cluster.local:8444:127.0.0.1 \
  https://forgejo.zentrale.svc.cluster.local:8444/api/healthz
```

Ein eigener Browser-Testkontext kann gezielt dieser CA vertrauen. Ohne Hosts-Eintrag und ohne globales Vertrauen geht es mit einem eigenen Chrome-Profil: `--user-data-dir=<leeres Verzeichnis>`, `--host-resolver-rules="MAP keycloak.zentrale.svc.cluster.local 127.0.0.1"` und `--ignore-certificate-errors-spki-list=<SPKI-SHA-256 des Server-Zertifikats>`, frisch gelesen aus dem öffentlichen `tls.crt` von `keycloak-tls` (es rotiert nach 90 Tagen *(Vorschlag des Charts)*); dasselbe gilt für Playwright als `launchOptions.args`. Kein `curl -k`, kein `insecure-skip-tls-verify`, kein globales Abschalten der Zertifikatsprüfung. Nach Ende beide lokalen Portweiterleitungen schließen. Die Kubernetes-HTTPS-Probe misst lediglich lokale Prozessgesundheit; sie ersetzt diese TLS-Prüfung nicht.

## Erste Anmeldung durch den Account-Inhaber

Der Client `forgejo` ist aktiviert; das neue Realm enthält keine Nutzer. Dienste und Discovery können vollständig laufen, bevor ein Mensch angemeldet wird. Der Agent legt keine realen Konten und kein synthetisches erstes Admin-Konto an.

Freigegeben in [E-19](../../docs/specs/02-festlegungen.md#e-19-forgejo-zugang-und-erste-admin-verantwortung-im-testbetrieb): `engineer` erlaubt die Anmeldung an Forgejo; zusätzliches `platform-engineer` erlaubt Forgejo-Administration. Andere Rollen allein erlauben keinen Zugang. Der Account-Inhaber hält beide Rollen und führt den ersten Login selbst aus. Die offizielle Forgejo-CLI setzt beide Gruppenprüfungen; es gibt keine implizite Rollenvererbung.

Grund für die Reihenfolge: Forgejo 15.0.10 macht in [`handleUserCreated`](https://codeberg.org/forgejo/forgejo/src/tag/v15.0.10/routers/web/auth/auth.go#L584) den einzigen registrierten Nutzer automatisch zum Admin. Auch OIDC-Autoregistrierung erreicht diesen Codepfad. Ein beliebiges Testkonto darf darum nicht das erste Konto werden. Mit `forgejoAdmin: true` in der Eingabe legt der Job `forgejo-admin` (Hook `post-install`, `templates/forgejo-admin.yaml`) `bau-admin` schon im ersten Lauf an; dann ist nicht der Inhaber das erste Konto, er wird Admin über die Gruppe `/platform-engineer` (`--admin-group` in `templates/forgejo.yaml`). Anmelden darf sich nur, wer in `/forgejo` ist (`--required-claim-value /forgejo`).

Reihenfolge nach E-19:

1. Der zuständige Mensch meldet sich an der privaten Keycloak-Admin-Konsole mit der serverseitig erzeugten Bootstrap-Identität an. Er übernimmt die Zugangsdaten direkt aus der Kubernetes-Secret-Verwaltung in seine eigene sichere Sitzung, nie in diesen Chat, Logs oder Agent-Memory.
2. Der Inhaber richtet seine lokale Admin-Identität selbst ein und weist seinem Realm-Konto ausdrücklich die Gruppen `/engineer`, `/platform-engineer` und `/forgejo` zu. Den temporären Keycloak-Bootstrap-Admin behält er: Der Keycloak-Provider der Wurzel und die Jobs `fleet-client`, `native-client` und `forgejo-sso` melden sich mit ihm an, ob E-19 Punkt 2 ihn löscht, ist offen ([Spec 51](../../docs/specs/51-revision-1-zustand.md), Handschritte der Zentrale); frühestens nach `zentrale-laufzeit`, und nur nach einer Entscheidung. Im Testprofil nur pseudonyme Kennung und synthetische Adresse unter `fabrik.invalid`, keine echten Namen oder weiteren Profilfelder. Keine Profildaten ins Repository, keine Default-Gruppe. Zusätzliche Prüfdaten bleiben synthetisch.
3. Der Inhaber meldet sich als erster Mensch über Forgejo an. Anschließend tatsächliche Forgejo-Adminrechte prüfen, erst dann weitere Konten zulassen. Falls vor Freigabe von E-19 bereits ein Realm mit deaktiviertem Client importiert wurde, den bestehenden Client bewusst in der Keycloak-Konsole aktivieren; ein Helm-Upgrade allein tut das nicht.
4. Mit einem zweiten synthetischen Konto ohne freigegebene Gruppe muss die Anmeldung scheitern. Ein normales zugelassenes Konto darf keine Adminrechte erhalten. Nur das Ergebnis festhalten, keine Tokens/Passwörter oder identifizierenden Profildaten.

### Erster Login in einer weiteren Cell

Hält eine andere Cell 8443 und 8444 unter denselben Namen, erreicht der Browser mit dem Hosts-Eintrag jene Cell. Für die neue Cell öffnet der Operator zwei eigene Port-Forwards auf freien Ports und ein eigenes Chrome-Profil, das nur die zwei Service-Namen samt Port dorthin schickt; `/etc/hosts`, die Forwards der anderen Cell und deren Profil bleiben unberührt (Durchsicht 18.11., C6; Wartepunkt `erster-login`):

```sh
# Operator, ein Terminal, offen halten: die zwei Forwards laufen als seine Jobs, K und F sind ihre Ports.
mkdir -p .artifacts/ausrollen/<installation>
kubectl --context <installation> -n zentrale port-forward --address 127.0.0.1 service/keycloak :8443 >.artifacts/ausrollen/<installation>/forward-keycloak.log &
kubectl --context <installation> -n zentrale port-forward --address 127.0.0.1 service/forgejo :8444 >.artifacts/ausrollen/<installation>/forward-forgejo.log &
sleep 5
K=$(sed -n 's/^Forwarding from 127[.]0[.]0[.]1:\([0-9]*\) -> 8443$/\1/p' .artifacts/ausrollen/<installation>/forward-keycloak.log)
F=$(sed -n 's/^Forwarding from 127[.]0[.]0[.]1:\([0-9]*\) -> 8444$/\1/p' .artifacts/ausrollen/<installation>/forward-forgejo.log)
# SPKI-Pin des Zertifikats, das der Service über den eigenen Forward zeigt; kein Befehl liest ein Secret (tls.key bliebe sonst
# auf dem Laptop). Der Forward geht über die API der Cell, die Gegenstelle ist also der Service dieser Cell.
spki() { openssl s_client -connect "127.0.0.1:$1" -servername "$2.zentrale.svc.cluster.local" </dev/null 2>/dev/null | openssl x509 -pubkey -noout | openssl pkey -pubin -outform DER | openssl dgst -sha256 -binary | openssl base64 -A; }
open -na 'Google Chrome' --args --user-data-dir="$HOME/.local/share/factory/chrome-<installation>" \
  --host-resolver-rules="MAP keycloak.zentrale.svc.cluster.local:8443 127.0.0.1:$K, MAP forgejo.zentrale.svc.cluster.local:8444 127.0.0.1:$F" \
  --ignore-certificate-errors-spki-list="$(spki "$K" keycloak),$(spki "$F" forgejo)"
```

Die Zeile in `fehlt` des Wartepunkts schreibt dieselben Aufrufe aus (`openssl s_client -connect 127.0.0.1:$K -servername keycloak.zentrale.svc.cluster.local …`).

Der Inhaber liest die Bootstrap-Identität in seinem eigenen Terminal (`kubectl --context <installation> -n zentrale get secret keycloak-bootstrap -o 'jsonpath={.data.username}' | base64 -d`, das Passwort ebenso mit `| pbcopy`, die Zwischenablage danach leeren), nie im Chat, und arbeitet in diesem Fenster in dieser Reihenfolge: (1) `https://keycloak.zentrale.svc.cluster.local:8443/admin/master/console/` mit der Bootstrap-Identität; (2) Realm `fabrik`, Users, Create user: pseudonymer Name, Adresse unter `fabrik.invalid`, E-Mail bestätigt, Passwort ohne Temporary, Gruppen `/engineer`, `/platform-engineer` und `/forgejo`, die ID des Kontos für `factory-leitung` notieren, abmelden; (3) `https://forgejo.zentrale.svc.cluster.local:8444/user/login`, Sign in with keycloak, danach muss `https://forgejo.zentrale.svc.cluster.local:8444/-/admin` öffnen; (4) nach E-19 Punkt 4 ein zweites synthetisches Konto ohne diese Gruppen, das Forgejo abweisen muss. Den Bootstrap-Admin behält er (oben). Der Wartepunkt schließt, sobald `blaupause/factories/<factory>.yaml` die Subjekte dieses Realms nennt: Der Koordinator trägt die ID aus (2) ein, wie der Schritt `factory-leitung` in `tools/ausrollen/ausserhalb-iac.md` es sagt, und committet. Die Anmeldung selbst hinterlässt kein Objekt, das die feste Menge der Prüfungen lesen kann, das Konto des Inhabers schon. Ungeprüft: die Port-Angabe in `MAP` und der SPKI-Pin im eigenen Profil wurden noch in keiner zweiten Cell gezeigt.

Keycloaks [Startup-Import](https://www.keycloak.org/server/importExport) überspringt bestehende Realms. Eine Änderung der JSON-Datei allein aktiviert keinen vorhandenen Client und rotiert kein Secret. Änderungen erfolgen bewusst über die Keycloak-Admin-Schnittstelle; für spätere vollautomatische Anpassungen ist ein eigener idempotenter Abgleich erforderlich, kein Realm-Löschen/Neuimport.

## Login-Theme `fabrik` ausrollen

Root allein, nach einem grünen AWS-Lauf desselben Commits ([Spec 24](../../docs/specs/24-identitaet-token-broker.md#login-theme-fabrik)). Schritt 2 startet Keycloak neu (`Recreate`) und unterbricht neue Anmeldungen kurz; keinen Device-Flow-Versuch parallel laufen lassen. Kein Schritt braucht ein Modell.

1. **Image-Lauf und Eingabe.** Der normale Image-Job aus `infra/build` baut am Commit das gemeinsame JAR samt Theme und Delegation-Mapper. Root bestätigt `result.json` mit Job `image`, Architektur `aarch64`, Exit-Code 0 sowie Commit und JAR-Digest unabhängig. Danach `keycloakProvider` in `eingabe/<installation>.yaml` setzen: `ergebnis` ist die S3-Adresse dieser Ergebnisdatei, `commit` die Git-Revision, `sha256` der JAR-Digest. Das [Schema](eingabe/zentrale.schema.json) erklärt Form und Wirkung. Keine Produktionswerte oder Platzhalter-Digests aus diesem README übernehmen.

2. **Plan und Apply der Wurzel.** Der [Wrapper](wurzel/README.md) liest die drei öffentlichen Build-Artefakte und die vorhandenen öffentlichen Issuer-/Resolver-ConfigMaps. Er verwendet dieselbe Paketprüfung wie `extensions/keycloak/package.sh`; kein gehaltener Worker und kein eigener Render-/Schreibaufruf. Plan und Guard müssen genau die neue ConfigMap `keycloak-provider-<sha256>` sowie den JAR-Verweis des Keycloak-Pod-Templates zeigen. KSA, Trust-Mounts und Mapper-Bindung bleiben unverändert; bestehende KSA und Trust-ConfigMaps werden weder gerendert noch übernommen. Erst den geprüften Plan anwenden:

   ```sh
   INSTALLATION=<installation> terragrunt plan in infra/zentrale/wurzel
   INSTALLATION=<installation> terragrunt apply in infra/zentrale/wurzel
   ```

   Das Realm-Attribut `login_theme = "fabrik"` und die deutsche Locale hält bereits das Keycloak-Modul dieser Wurzel; kein zusätzlicher Bootstrap-Job. Rücknahme durch den früheren bestätigten Provider-Pin in der Eingabe und erneuten Plan/Apply. Die Namen der alten Provider-ConfigMap sowie vorhandenen KSA/Trust-ConfigMaps gibt der Wrapper als `resteE14_18` aus; Root trägt sie als unveränderte Reste in den Prüfbericht ein.

3. **Prüfung ohne Anmeldung.** Portweiterleitung und CA wie unter [Private Browser-Verbindung](#private-browser-verbindung). Die Device-Seite braucht weder Client noch Konto:

   ```sh
   KC=https://keycloak.zentrale.svc.cluster.local:8443
   TLS=(--fail --silent --show-error --cacert /tmp/fabrik-zentrale-ca.crt --resolve keycloak.zentrale.svc.cluster.local:8443:127.0.0.1)
   curl "${TLS[@]}" "$KC/realms/fabrik/device" > /tmp/fabrik-device.html
   CSS=$(grep -o '/resources/[^"]*/login/fabrik/css/fabrik.css' /tmp/fabrik-device.html | head -n 1)
   test -n "$CSS" && grep -q 'class="fabrik-schwelle"' /tmp/fabrik-device.html
   curl "${TLS[@]}" "$KC$CSS" | grep -q 'fabrik-schwelle'
   kubectl -n zentrale logs deploy/keycloak | grep -c 'Failed to find login theme'
   ```

   Die Anmeldeseite des BFF ([Spec 47](../../docs/specs/47-management-plane.md#anmeldeseite-e207), AK-47-46) braucht ebenfalls kein Konto; `ORIGIN` ist die erste Origin aus `keycloak.managementPlane.origins` der Eingabe. Die Wortmarke lautet genau „Nexus“ (Spec 47 „Anmeldeseite“, Inhaber 22.11.2026):

   ```sh
   ORIGIN=http://127.0.0.1:8445
   CH=$(openssl rand -hex 32 | openssl dgst -sha256 -binary | openssl base64 -A | tr '+/' '-_' | tr -d '=')
   curl "${TLS[@]}" -H 'Accept-Language: en' -G "$KC/realms/fabrik/protocol/openid-connect/auth" \
     --data-urlencode client_id=management-plane --data-urlencode response_type=code --data-urlencode scope=openid \
     --data-urlencode "redirect_uri=$ORIGIN/auth/callback" --data-urlencode "code_challenge=$CH" \
     --data-urlencode code_challenge_method=S256 > /tmp/fabrik-login.html
   python3 infra/zentrale/keycloak/anmeldeseite.py /tmp/fabrik-login.html
   ```

   Erwartet: alle Prüfungen mit Exit 0, Zähler `0`, `AK-47-46: passed`; öffentliche Factory-Auswahl wie vor dem Rollout. Danach erneut `INSTALLATION=<installation> terragrunt plan`: keine Änderung. Ergebnisse und konkrete Restnamen in den Prüfbericht, dann Portweiterleitung schließen. Anmeldung, Device-Code-Eingabe und Consent prüft der Owner bei seiner nächsten Anmeldung.

## Betrieb in Mode C und Abnahme

### fleet-Device-Client vorbereiten

Der optionale Chart-Eingang `fleetClientSetup: true` rendert nur in Phase
`applications` die neue tokenlose ServiceAccount, enge NetworkPolicy und den Job
`fleet-client-setup`, einen Hook `post-install,post-upgrade`, den jedes Update des Release
ersetzt und neu fährt (E23.309); gesetzt wird der Eingang über `fleetClientSetup` der Eingabe der
Wurzel ([`wurzel/README.md`](wurzel/README.md) Schritt 16). `bootstrapImage` muss das unabhängig verifizierte eigene
`eigenbau/zentrale-bootstrap` am Digest mit dem neuen `fleet-client`-Modus sein.
Der vorhandene Realm-Startup-Import verändert ein bestehendes Realm nicht und
ersetzt diesen Abgleich nicht. Default ist `false`; normale Installation und
Forgejo-/Nutzer-/Gruppen-Konfiguration bleiben davon unberührt.

Der vertrauenswürdige Job erhält ausschließlich die vorhandene technische
Bootstrap-Identität aus `keycloak-bootstrap` als schreibgeschützte Dateien und
nur `ca.crt` aus `keycloak-tls`. Agent-Werkzeuge lesen diese Werte nicht. Es gibt
keinen API-Token, keine RBAC-/AWS-Bindung, keine Credential-Argumente oder
-Environment-Werte und keine rohe Fehler-/Tokenausgabe. Ein bereits entfernter
Bootstrap-Admin wird nicht neu angelegt und nicht durch einen Menschen ersetzt.

Die eigene Policy erlaubt ausschließlich Keycloak im selben Namespace auf 8443
und kube-system/kube-dns auf UDP/TCP 53, keinen Ingress. Keycloaks separate
Ingress-Policy muss den exakt gelabelten Setup-Pod zulassen. Ein gerendertes
Policy-Objekt beweist keine tatsächliche Netzisolation.

Die feste Definition erstellt den öffentlichen Client `fleet` zunächst
deaktiviert: Device Flow, RS256, 900 Sekunden, ausschließlich lokale Subject-
und Audience-Mapper für `agent-api`, leere Default-/Optional-Scopes. Nur nach
geprüftem Herkunftsmarker, Sicherheitsfeldern, Mappern, tatsächlichen leeren
Scope-Zuordnungen und gebundener Client-ID wird `enabled` gesetzt und nochmals
gelesen. Passender aktiver Bestand benötigt keinen Schreibaufruf; fremder oder
abweichender Bestand wird nicht überschrieben. Keine Rolle, Gruppenzuordnung,
Delegation oder Inference wird erteilt. Admin-Konfiguration erfolgt in einem
exklusiven Plattformfenster ohne parallelen Client-Writer; Keycloaks API bietet
hier keine atomare Transaktion mit einem späteren Tokenaufruf.

Vor Anwendung frischen eigenen Job-Namen/SA-Besitz, aktuelle private CA,
unabhängig verifiziertes Image und erlaubten privaten Keycloak-Netzpfad prüfen.
Deadline 120 Sekunden, `backoffLimit: 0`; verlorene Create-/Enable-Antwort zuerst
read-only aufklären, kein automatischer Ersatzjob. Alle vollständigen
Readbacks müssen passen; danach benötigte Server-Credentials wieder aus dem
kurzlebigen Job entfernen. Schlüssel-/Secret-Werte nicht exportieren.
AWS-Go-/Chart-Gegenproben ersetzen weder natives Keycloak-Interop noch den
echten Workspace-Device-Flow und die Tenant-TokenReview-/Team-RBAC-Abnahme aus
[Spec24](../../docs/specs/24-identitaet-token-broker.md#technischer-workspace-client-für-fleet).
Mode C sperrt weiterhin Modelle und benötigt für diesen Ablauf keines.

Die native Katalog-Vorbereitung mit `nativeClientSetup` bindet Discovery und JWKS
zusätzlich an dieselben frischen öffentlichen IPv4-/Port-Nachweise wie ihre
NetworkPolicy. Ihr eigener TLS1.3-Transport wählt je Port ausschließlich den
ersten gebundenen Endpunkt direkt; Host-DNS oder später rotierende Antworten
erzeugen keinen Fallback. URL, HTTP-Host und Zertifikatsnamensprüfung bleiben
unverändert, die CA stammt ausschließlich aus dem gehashten Issuer-Proof.
Falsche CA/Namen, ungebundene Hosts/Ports, Redirects oder ein ausgefallener
Endpunkt sperren den Ablauf. Keine dauerhaften IPs, HostAliases, Proxies,
zusätzlichen Egressrechte oder Credentialheader an Discovery/JWKS. Der private
Keycloak-Admintransport bleibt getrennt. Fixtures für Pin-/TLS-Bindung,
Fehlziele und fehlenden DNS-Fallback laufen ausschließlich in der gemeinsamen
AWS-Suite; ein öffentlicher Config-/Render-Nachweis ersetzt keinen erfolgreichen
nativen Prepare-/Activate-Receipt.

Das Activate von `agent-api-native-pilot` und `agent-controller-native-pilot`
nennt unter `nativeClientSetup.config.streams` die erklärten Streams aus
`spec.streams` von `blaupause/factories/pilot.yaml`; der Beleg trägt genau einen
Workspace `stream-<Stream>` je Stream (Spec 13, Runde 49 B9). Ein älteres
Bootstrap-Image kennt das Feld nicht und verweigert die Konfiguration, also erst
das Image, dann ein Activate mit `streams`.

Fehlgeschlagene native Client-Setups melden zusätzlich `stage`, `http_status`
und `error_class` aus geschlossenen Diagnosewerten. Status0 heißt: kein gültiger
HTTP-Status beobachtet. Lokale Config-/Trust-/Bootstrapprüfung, Issuer-Discovery
und JWKS, Keycloak-Token sowie feste Provider-/Client-/Scope-/Accountschritte
werden unterschieden. Keine URL, Rohfehler, Bodies, Header, Credentials, JWTs
oder Subjects erscheinen in dieser Fehlerdiagnose. Bestehende generische
Fehlerstrings und `errors.Is` bleiben erhalten; Erfolgspublicreceipts, feste
Aufrufreihenfolge, Grenzen, Deadlines und die Verweigerung automatischer Retries
bleiben unverändert. Eine Phase ist ein begrenzter Fehlerort, kein Erfolg oder
Beleg für eine bislang nur vermutete Ursache. Diagnose-/Leakage-Fixtures werden
mit der normalen AWS-Suite geprüft.

Installation, Neustart, TLS-Erneuerung, Datenbank und Anmeldung brauchen kein Modell. Keycloak-Ausfall sperrt neue Anmeldungen; lokale Passwortanmeldung bleibt aus. Auf einen fehlenden Secret-Wert nicht durch Neugenerieren über einen bestehenden Namen reagieren. CA-/Datenbank-Secrets und PVCs bleiben beim wiederholten Ausrollen erhalten. `helm uninstall zentrale` ist kein geplanter Rollback: Datenbank und Secrets erst sichern, keine Datenlöschung ohne eigene Freigabe.

Lokal: `go test ./infra/zentrale/...`, `go vet ./infra/zentrale/...`, `shellcheck infra/zentrale/*.sh`, `helm lint infra/zentrale --set registry=123456789012.dkr.ecr.eu-central-1.amazonaws.com`. Tests prüfen reale Helm-Ausgabe für alle drei Phasen, Secret-Referenzen, private Ports, Login-/Admin-Gruppen nach E-19, deaktivierte Passwortpfade, Task-Labels, ECR-Digests sowie die Wiederholung des Secret-Bootstraps. Der Build-Test nutzt echte Git-Snapshots und simulierte externe Werkzeuge; er prüft zwölf Erfolgs-/Fehlerpfade, unveränderte vorhandene Credentials, Cleanup und keine Digest-Ausgabe nach Fehlern.

Live-Abnahme, noch offen:

- Derselbe Commit ergibt bei wiederholtem Build denselben Image-Digest; vollständige Syft-SBOM enthält Alpine- und Go-Pakete. Cosign-Signatur und SBOM-Attestation bestehen mit dem Artefakt-Key, scheitern mit einem anderen Key.
- CNPG `Ready`, Database `forgejo` `status.applied=true`, beide TLS-Certificates `Ready`, beide Deployments verfügbar; alle Pods einschließlich DB-Init und Operator mit Task-Labels und ECR-Digests.
- Bootstrap-Job/ServiceAccount/Role/RoleBinding nach Erfolg entfernt; keine Credential-Werte im Installationsprotokoll. Zweiter Installationslauf ohne Credential-Rotation und ohne Datenverlust.
- Private Discovery meldet exakt `https://keycloak.zentrale.svc.cluster.local:8443/realms/fabrik`; TLS und Forgejo-Health ohne Bypass geprüft, kein öffentlicher Service.
- Erlaubter und verweigerter Browser-Login sowie Admin-Gegenprobe wie oben; erster Login ausschließlich durch den Account-Inhaber.
- Nach kontrolliertem Pod-Neustart bleiben Realm, OIDC-Quelle und synthetisches Test-Repository vorhanden. Wiederherstellung aus gesicherter Datenbank und Repository-Volume separat belegen.

Erst die jeweiligen Ergebnisse in Spec/ZIEL abhaken. Pod-Readiness ersetzt keinen menschlichen OIDC-Login und keinen Restore-Test.


Target `agent-api` verwendet denselben Git-Archiv-Snapshot und dieselbe Build-/Signaturgrenze, baut jedoch nativ auf dem AWS-Linux/ARM64-Worker mit dem gepinnten Go statt mit ko. Ein deterministischer relativer USTAR-Layer enthält ausschließlich `.`, `ko-app` und `ko-app/agent-api`, UID/GID 0 und sichere Modi. Der vorhandene crane-Mutate-Pfad hängt ihn direkt an den bereits gespiegelten Forgejo-15.0.10-rootless-Digest mit vorhandenem SSH-Client; UID 1000:1000, leerer Cmd, `/tmp`, Entrypoint und Task-/Commit-Labels bleiben fest. Dadurch entstehen keine absoluten ko-/kodata-Header oder `/var`-/`var`-Aliase. Rootfs-/SSH-/musl-/Go-Provenance-Inspector, vollständiger Syft-SBOM, KMS-/Cosign-Nachweise und Inspector-Attestation bleiben Pflicht. Der Inspector akzeptiert weiterhin weder absolute noch doppelte kanonische Archive-Namen. Native Fehler liefern ausschließlich feste Build-Stages und exakt erlaubte Inspector-Reasons; keine rohen Tool-Diagnosen. Alle anderen Targets bleiben bei ko.


Nur die lesenden Cosign-Attestation-Prüfungen erhalten höchstens drei identische Versuche mit jeweils hartem 30-Sekunden-Timeout und zwei Sekunden Abstand. Image-Digest, öffentlicher Key, Predicate und Offline-Optionen bleiben gleich; Signieren und Upload laufen einmal. Nach drei Fehlern bleibt die Digest-Ausgabe gesperrt und der letzte Exitcode erhalten. Dies begrenzt mögliche vorübergehende Lesefehler; deren Ursache ist damit nicht bewiesen.


Die fünf M1-Go-Images enthalten keine eingebauten Runtime-Credentials oder Freigaben. Agent Controller enthält für seinen regulären Session-/Admission-Modus zusätzlich den unten beschriebenen nativen OpenShell-CLI; `register-runtime` bleibt ebenfalls verfügbar. Geschützte Profile, Policies, Kontext-/CEL-Regeln, TLS, Charter-Vertrauen und native Store-Bindungen werden wie bisher explizit bereitgestellt. Ein erfolgreicher Build belegt keine Betriebsfreigabe. Der normale AWS-Image-Job baut die fünf Targets in einem gemeinsamen Zehn-Minuten-Schritt und behält ausschließlich vollständig geprüfte Digest-Dateien als Teilnachweise.

Gate benötigt beim Start und beim Signieren den bereits gepinnten Cosign-3.1.3-Binary. Nur dieses Target ergänzt ihn aus dem verifizierten Worker-Artefakt unter `/var/run/ko/bin/cosign`; der Gate-Pod setzt `PATH=/var/run/ko/bin:/ko-app:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin`. Exakter SHA-256, statisches ELF64/AArch64 ohne Interpreter/dynamische Segmente, finale Base-/ko-Layer-Kette, unveränderter Cosign-Inhalt und sichere Tar-Metadaten werden vor SBOM und Signatur geprüft. Der native Layer-Blob wird anhand seines Manifest-Digests gelesen, ohne flache Rootfs-Aliase umzudeuten. Fixture-Gegenproben verweigern falschen Hash, ELF/Interpreter, Konfiguration, Base-Kette, Blob-Hash, Eltern-Symlink und veränderte Binärbytes. Die nächste AWS-Abnahme muss diesen neuen Packaging-Pfad tatsächlich ausführen.

Das Controller-Target übernimmt ausschließlich den offiziellen OpenShell-0.1.4-ARM64-musl-CLI vom13.10.2026 (Archiv-SHA `1cd6e63597e1947c44a753bf5352f949e8d8d02e344af92ab899b7c111112d95`) unter `/var/run/ko/bin/openshell`. Hash, sichere bounded Archivstruktur, ausführbares ARM64-ELF ohne Interpreter/DT_NEEDED und tatsächliches `openshell 0.1.4` in leerer Umgebung werden ausschließlich im AWS-Build geprüft. Statisches PIE mit begrenzter terminierter Dynamic-Tabelle ist für diesen CLI erlaubt; Cosigns strengere Regel bleibt bestehen. Finaler ko-Layer-/Byte-Nachweis, vollständige SBOM und Signatur umfassen auch den CLI. Controller-Deployments setzen `--openshell-binary=/var/run/ko/bin/openshell` und denselben festen kodata-PATH. Private CA, Gateway-/Workspace-Anmeldung und tatsächliche Session-Operationen bleiben Live-Gates; weder Versionsprüfung noch Hash behaupten eine Vendor-Signatur oder aktivieren Sessions.


Der feste Target `referenz-api` baut ausschließlich `./streams/referenz/cmd/order-service` nach `eigenbau/referenz-api`. Er nutzt den vorhandenen statischen Linux-ARM64-ko-Pfad mit UID 65532, gepinntem Alpine-Basisimage, Task `t-1031-cloud-build`, Agent `referenz-api` und unveränderten SBOM-/KMS-/Cosign-Prüfungen. Charter-Verifikation erfolgt im Go-Dienst; keine zusätzliche Runtime-CLI wird eingebaut. Der normale Image-Job veröffentlicht erst danach `reference-image.txt`. Runtime-TLS, aktuelle Delegation, MCP-Anbindung und andere Architekturen bleiben separate Prüfungen.

## Forgejo-Bootstrap für pilot/kontext

Aus per Default; `forgejoKontext.enabled` mit `config` aktiviert in Phase `applications` einen einmaligen Job, der Organisation, Repository, zwei technische Konten, Teams, Regeln und zwei Token-Secrets anlegt und die Abweisungen beweist ([29](../../docs/specs/29-hold-queue-judge.md#forgejo-bootstrap-für-pilotkontext)). Root startet ihn mit `infra/lease/root.py forgejo-values` und `forgejo-start`; `forgejo-values` liest die ClusterIP von `default/kubernetes` frisch nach `forgejoKontext.apiServiceIP` (API-Egress /32, keine Konstante). Mode C: kein Modell.

Die synthetische Forgejo-SSO-Abnahme der Cell 01 und die Diagnosen ihrer Probe stehen in [BETRIEB-cell-01.md](BETRIEB-cell-01.md); die Datei liegt nicht im Paket `factory-iac`.
