# Sicherung der Forgejo und der CNPG-Datenbanken der Zentrale

Sicherung und Restore-Probe nach [Spec 48 Abschnitt 7](../../docs/specs/48-bauen-ueber-forgejo.md#7-sicherung-und-restore) (AK-48-26 bis AK-48-29) und für den CNPG-Cluster `zentrale/postgres` nach [Spec 51, Phase 0](../../docs/specs/51-revision-1-zustand.md#wiederherstellung-auf-t) (AK-51-06, Teil). Forgejo hält Repositories und Anhänge auf dem PVC `zentrale/forgejo-data`; der CNPG-Cluster hält die Datenbanken `keycloak`, `forgejo` und `factory_pilot_context` (Event Log, E-55) auf dem PVC `zentrale/postgres-<n>`.

| Teil | Was |
|---|---|
| `main.tf` | DLM-Policies (stündlich, 48 Snapshots) je für `forgejo-data` und das CNPG-Volume, je eigene Rolle; Bucket mit Versionierung, eigenem KMS-Key, Lifecycle; je Job eine Pod-Identity-Rolle mit Boundary |
| `probe/main.tf` | Restore-Probe der Forgejo, einziger Schreiber von `zentrale-probe` (AK-48-41): Volume aus dem letzten Snapshot (`quelle=snapshot`) oder leer für die S3-Kopie (`quelle=s3`), Namespace, Netz, PostgreSQL, Jobs, Keycloak und Forgejo aus dem Chart `infra/zentrale`; mit `bruecke_ca_pem` dazu `ci-bridge` im Probenmodus in `bau-ci` |
| `probe/skripte/` | Shell der Probe-Jobs: PostgreSQL, Wiederherstellung, `git fsck` |
| `sicherung.py` | `zentrale`: rendert CronJobs, ServiceAccounts, NetworkPolicies und die ConfigMap mit `daten.py` als YAML; `probe-beleg` (liest die Probe, schreibt `restore-probe.json`); `postgres-probe`, `probe-ende` |
| `blaupause/installations/<installation>/workloads/forgejo-sicherung/zentrale.yaml` | die Ausgabe von `sicherung.py zentrale`; einziger Schreiber der Objekte ist die Bootstrap-Application der Cell (Spec 51, E14.14j). `sicherung_test.py` scheitert, sobald Code und Datei auseinanderlaufen |
| `daten.py` | Schritte im Pod: Export, Upload, Download, Secrets der Probe, Prüfung, Dumps aller Datenbanken und ihre Prüfung |

`probe/`, `sicherung.py`, `daten.py`, ihre Tests und das gerenderte `zentrale.yaml` liegen im Factory-Repository, nicht im Paket `factory-iac`: Eine Cell aus dem Paket bekommt Bucket, DLM-Policies und Rollen, aber noch keine CronJobs.

Jobs in `zentrale` (Image `postgresql` aus dem Spiegel, schon für CNPG gepinnt):

- `forgejo-dump` alle 15 min: `pg_dump` nach `forgejo-data/sicherung/forgejo.dump` mit `stand.json` (Zeit, SHA-256). So enthält jeder Snapshot Repositories und eine höchstens 15 min alte Datenbank.
- `forgejo-sicherung` 02:00 UTC: frischer Dump, Suche nach den Werten aus `forgejo-security` auf dem Volume (Treffer bricht ab), `tar` nach `s3://…/forgejo/aktuell.tar.gz`.
- `forgejo-export` 02:30 UTC: Issues, Kommentare, Labels, Milestones, Abhängigkeiten, Timeline, PRs und Reviews als JSON nach `s3://…/export/aktuell.json`; Nutzer nur mit `login`. Token aus Secret `bau-leser` (Task E7.3); fehlt es, endet der Job mit Exit 2 und sagt das. Das Dokument entsteht Eintrag für Eintrag in einer Datei auf `/tmp` (emptyDir) und wird erst vollständig hochgeladen; im Speicher liegt nur eine Seite der API (50 Einträge), die Größe der Forgejo ändert den Bedarf nicht (E7.2c: Der Lauf vom 11.11.2026 hielt alle Listen roh und gekürzt zugleich und endete am Limit von 512Mi mit `OOMKilled`).

CNPG der Zentrale (Task `t-1107-postgres-sicherung`):

- DLM-Policy `CNPG Zentrale hourly latest 48 own snapshots` auf dem Volume, das OpenTofu über die Tags des Claims `zentrale/postgres-*` findet und mit `fabrik:postgres-sicherung=<volume-id>` markiert; nie über eine fest eingetragene Volume-ID. Daten und WAL liegen auf einem Volume, ein Snapshot ist also absturzkonsistent, PostgreSQL spielt beim Start das WAL nach. Ersetzt CNPG die Instanz, trägt das neue Volume die Marke erst nach dem nächsten `tofu apply`.
- `postgres-sicherung` 01:30 UTC: listet die Datenbanken aus `pg_database`, `pg_dump` je Datenbank unkomprimiert mit dem Login aus deren CNPG-Secret (`keycloak-db`, `forgejo-db`, für Event Log und Systeme `sicherung-db`), zählt die Zeilen je Tabelle aus dem Dump in `stand.json` (Zeit, SHA-256, Tabellen), sucht die Passwörter der eingehängten Logins und die Werte aus `forgejo-security` in den Dumps (Treffer bricht ab) und lädt `tar.gz` nach `s3://…/postgres/aktuell.tar.gz`. Fehlt eine Anmeldung oder die Datenbank der Systeme, lädt der Job die übrigen hoch, nennt die fehlende und endet mit Exit 1.
- **Datenbank der Systeme (E13.171).** Die Leserolle `sicherung` braucht `BYPASSRLS`, um unter `FORCE ROW LEVEL SECURITY` alle Zeilen zu lesen. Die Zählung in PostgreSQL und `pg_dump` verwenden denselben Snapshot. Eine Abweichung bei Tabellen oder Zeilen stoppt den Job vor dem Upload.
- **Event Log wartet auf E14.8:** Der Eigentümer `context_owner` kann sich nicht anmelden, `context_reader` und `context_writer` dürfen die Identity-Sequenz nicht lesen; `pg_dump` scheitert mit beiden (offline geprüft mit dem gepinnten Image). Nötig ist eine Rolle `sicherung` mit `pg_read_all_data` und `CONNECT` auf `factory_pilot_context`, Passwort im Secret `sicherung-db`, über die Chart-Values (E14.8) *(Vorschlag)*. Bis dahin endet der Job jede Nacht mit „no login for factory_pilot_context“, nachdem Keycloak und Forgejo hochgeladen sind.

Ältere Fassungen bleiben als S3-Versionen: Kopie und Dumps 30 Tage, Export 90 Tage *(Vorschlag)*. Löschen und Lockern des Buckets darf nur der Cell-Admin aus dem Manifest.

## Start

Root, Go des Inhabers. Zuerst OpenTofu, dann die Objekte (die Rollen müssen vor dem ersten Lauf bestehen). Die Objekte in `zentrale` legt die Bootstrap-Application aus `workloads/forgejo-sicherung/zentrale.yaml` an; nach einer Änderung an `sicherung.py` oder `daten.py` die Datei neu rendern (Befehl in ihrer ersten Zeile) und mit committen:

```sh
cd infra/forgejo-sicherung
AWS_PROFILE=fabrik-admin tofu init -lockfile=readonly -backend-config=bucket="<installation>-$(aws --profile fabrik-admin sts get-caller-identity --query Account --output text)-rebuild-state"
AWS_PROFILE=fabrik-admin tofu plan -var installation=<installation> -out=sicherung.tfplan
AWS_PROFILE=fabrik-admin tofu apply sicherung.tfplan
cd ../..
# nach dem Sync der Bootstrap-Application
kubectl --context <installation> -n zentrale create job --from=cronjob/forgejo-sicherung forgejo-sicherung-erst
kubectl --context <installation> -n zentrale create job --from=cronjob/postgres-sicherung postgres-sicherung-erst
```

Der Plan legt für CNPG neu an: Tag `fabrik:postgres-sicherung` am Volume, Rolle `…-postgres-dlm` mit Boundary, DLM-Policy, die Pod-Identity-Rollen `…-postgres-sicherung` und `…-postgres-probe` mit Zuordnung; geändert werden nur die Lifecycle-Regeln des Buckets (Regel `postgres/` dazu). Die Forgejo-Rollen behalten ihre Namen; ersetzt wird nichts.

Letzten Export auf den Laptop holen (AK-48-28):

```sh
bucket=$(tofu -chdir=infra/forgejo-sicherung output -json sicherung | python3 -c 'import json, sys; print(json.load(sys.stdin)["bucket"])')
aws --profile fabrik-admin s3 cp "s3://$bucket/export/aktuell.json" .artifacts/forgejo-export/aktuell.json
```

Tests ohne AWS: `bash infra/forgejo-sicherung/verify-tofu.sh` (Mock-Provider) und `go test ./infra/forgejo-sicherung/` (Python-Unit-Tests).

## Restore-Probe

In einer ruhigen Stunde: zwischen Quelle der Probe und Export keine Änderung an Issues, PRs, Labels oder Milestones, sonst meldet die Probe Abweichungen, die keine Verluste sind. Für `quelle=s3` vorher `forgejo-sicherung` und danach `forgejo-export` per `kubectl create job --from=cronjob/…` laufen lassen; für `quelle=snapshot` nur `forgejo-export`.

Voraussetzungen: `infra/tunnel.sh <installation>` läuft (die Wurzel spricht die API über `127.0.0.1:<tunnelPort>` an, wie `infra/bau-ci/plattform`), cert-manager in der Cell, `zentrale-probe` besteht nicht.

```sh
P=infra/forgejo-sicherung/probe
export AWS_PROFILE=fabrik-admin
tofu -chdir=$P init -lockfile=readonly -backend-config=bucket="<installation>-$(aws sts get-caller-identity --query Account --output text)-rebuild-state"
tofu -chdir=$P apply -var quelle=snapshot          # baut die Probe auf, wartet auf jeden Schritt bis pruefen und fsck
# Probenmodus: öffentliche CA der Probe frisch lesen, zweiter Apply derselben Wurzel
ca=$(kubectl --context <installation> -n zentrale-probe get secret forgejo-tls -o 'jsonpath={.data.ca\.crt}' | base64 -d)
tofu -chdir=$P apply -var quelle=snapshot -var bruecke_ca_pem="$ca"
python3 infra/forgejo-sicherung/sicherung.py probe-beleg --aus .artifacts/e7-2b/snapshot/restore-probe.json
tofu -chdir=$P destroy -var quelle=snapshot -var bruecke_ca_pem="$ca"
```

Die Wurzel legt `zentrale-probe` an (Pod Security `restricted`, Eingang nur aus der Probe, alle Pods auf dem Pool `ci`), erzeugt die Server-Secrets im Cluster neu wie nach einem Totalverlust (Job `geheimnisse`), startet ein einfaches PostgreSQL mit TLS, stellt Volume und Datenbank wieder her (Job `wiederherstellen`, `pg_restore` nach SHA-256-Prüfung), startet Keycloak und Forgejo aus dem Chart `infra/zentrale` und prüft mit `pruefen` TLS 1.3 über die CA der Probe, die Login-Weiterleitung an den Keycloak der Probe und Issues, PRs, Labels und Milestones je Repository gegen den Export, mit `fsck` jedes Repository. `pruefen` liest den Export als Stream aus S3, Eintrag für Eintrag: im Speicher liegen ein Block von 64 KiB und der Eintrag in Arbeit, die Größe des Exports ändert den Bedarf nicht (E7.2d); ein Eintrag über 16 MiB oder ein Dokument in anderer Form beendet den Job ohne Urteil. Beide Jobs enden mit Exit 0, sobald ihr Urteil in der Marker-Zeile steht. `probe-beleg` liest nur (Ausgabe der Wurzel, Jobs, Logs), druckt die Tabelle der Zahlen und schreibt `restore-probe.json` mit RPO (Erstellzeit des Probe-Volumes minus Dump-Zeit; Grenze 2¼ h Snapshot, weil DLM einen Lauf bis zu eine Stunde später startet, 25 h S3) und RTO (Erstellzeit des Volumes bis zur letzten `completionTime` von `pruefen` und `fsck`, Grenze 30 min) *(Vorschlag)*; Felder in [Spec 48 Abschnitt 7](../../docs/specs/48-bauen-ueber-forgejo.md#7-sicherung-und-restore). Exit 0 nur bei `ok`.

`ci-bridge-probe` braucht ein Image der Bridge mit dem Unterbefehl `probe` (ab `cmd/ci-bridge` mit E7.2b); der Digest kommt aus `infra/bau-ci/plattform/eingabe.json`. `destroy` entfernt alles, auch das Volume; die Readbacks danach stehen in der Befehlsfolge des Prüfberichts.

### CNPG-Probe

Nach einem Lauf von `postgres-sicherung` (nächtlich oder per `kubectl create job --from=cronjob/postgres-sicherung …`), und nur, wenn `zentrale-probe` nicht besteht:

```sh
python3 infra/forgejo-sicherung/sicherung.py postgres-probe
python3 infra/forgejo-sicherung/sicherung.py probe-ende
```

`postgres-probe` legt `zentrale-probe` an (wie oben isoliert, Pool `ci`) und startet im Job einen leeren PostgreSQL-Server auf einem Unix-Socket. Der Job liest `postgres/aktuell.tar.gz` mit der Rolle `…-postgres-probe`, prüft je Datenbank die SHA-256 aus `stand.json`, spielt den Dump mit `pg_restore --exit-on-error` ein, vergleicht die Zeilenzahlen und löscht die Wegwerf-Datenbank. Für `factory_pilot_systeme` legt die Probe zuerst `systeme_owner`, `systeme_schema` und `systeme_api` ohne Passwörter an, spielt Eigentümer und Rechte mit ein und prüft die Rollen, RLS und `FORCE` mit der Katalogdatei des Schema-Jobs. Für die übrigen Datenbanken gelten weiter `--no-owner --no-privileges`. Die Probe besteht nur bei vollständigem Archiv, übereinstimmenden Zeilenzahlen, grünem Katalogbefund, RPO ≤ 25 h und RTO ≤ 30 min *(Vorschlag)*. Der Beleg steht unter `.artifacts/postgres-probe/s3-<zeit>.json`. Das stündliche RPO kommt aus den DLM-Snapshots.

## Konfiguration

`INSTALLATION` (im Repository mit Standard Cell 01, `sicherung.py` liegt nicht im Paket) wählt Manifest und kubectl-Kontext; die OpenTofu-Roots nehmen `-var installation=…`. Bucket, Region, Registry und das Label der Factory an jedem Objekt kommen aus `infra/installationen/<installation>.yaml`, das Image aus `infra/zentrale/values.yaml`. Zeitpläne und Grenzen stehen in `sicherung.py`.

## Betrieb in Mode C

Kein Schritt braucht ein Modell: DLM, CronJobs, Dumps, Export und Proben sind deterministisch. Fällt ein Job aus, zeigt die CronJob-Historie ihn als fehlgeschlagen; der letzte Snapshot und die letzte S3-Fassung bleiben gültig, weil die aktuelle Version nie abläuft. Der nächtliche Dump-Job liest aus PostgreSQL, und die Anwendungen laufen bei einem Fehler weiter.

Kosten *(Vorschlag)*: KMS-Key etwa 1 USD, S3 und Snapshots zusammen unter 0,50 USD im Monat; eine Probe etwa 0,05 USD für eine Spot-Stunde.
