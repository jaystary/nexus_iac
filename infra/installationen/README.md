# infra/installationen: Cell-Manifeste

Eine Datei je Cell, `<installation>.yaml`; der Dateiname ist der Name der Cell und der Tofu-Workspace von `infra/cell`. Das Manifest ist die einzige Stelle mit account-spezifischen Werten ([Spec 04](../../docs/specs/04-ressourcen.md#cell-manifest-kein-controller)); ein anderer Account ist ein neues Manifest, kein geänderter Code. Das Schema daneben, [`installation.schema.json`](installation.schema.json) (JSON Schema 2020-12), beschreibt jedes Feld: `description`, erlaubte Werte, `default` oder `required` (optionale Felder ohne Default tragen `x-optional`) und `x-wirkung` mit `kosten`, `riskClass` (0–3 oder `null`) und `aenderbar` (`jederzeit`, `mit-neuaufbau`, `nie`) nach [Spec 55](../../docs/specs/55-bootstrap-admin.md) §4 Punkt 2. Ein Agent liest Optionen und Wirkung dort, nicht im Code.

## Felder

| Feld | Bedeutung | Erlaubt | Änderbar |
|---|---|---|---|
| `metadata.name` | Name `<typ>-<region>-<nn>`, gleich Dateiname | Muster, ≤ 63 Zeichen | nie |
| `spec.typ` | Art der Cell | `bau`, `exp`, `prod` | nie |
| `spec.groesse` | Größenklasse; XS = `t4g.large` On-Demand als Systemknoten, je Knoten rund 56 USD im Monat | nur `XS` (S, M, L sind nicht gebaut) | mit Neuaufbau |
| `spec.systemKnoten` | Zahl der Knoten des Systempools `system-ondemand` (Dienste der Zentrale, Add-ons); je Knoten rund 56 USD im Monat | optional, 1–3; Default 1; eine Wegwerfprobe verlangt 1 | jederzeit, ohne Neuaufbau |
| `spec.natTyp` | Instanztyp der NAT-Instanz (Egress aller privaten Subnetze): 0,0048 USD/h (`t4g.nano`) bis 0,0768 USD/h (`t4g.large`), Basis-Bandbreite 0,032 bis 0,512 Gbit/s | optional, `t4g.nano` bis `t4g.large`; Default `t4g.nano` | jederzeit, ohne Neuaufbau, aber Stop und Start der Instanz |
| `spec.datenKnoten` | Zahl der Knoten des Pools `zentrale-daten` für Forgejo und seine Datenbank: ein `m7g.xlarge` On-Demand, 4,69 USD am Tag | optional, 0 oder 1; Default 0; eine Wegwerfprobe hat das Feld nicht | jederzeit, ohne Neuaufbau |
| `spec.betrieb` | Betrieb der Cell: `wach`, oder `schlaf` außerhalb der Arbeitssitzungen; schlafend laufen keine Knoten von `infra/cell`, die NAT-Instanz ist gestoppt, Control Plane, Volumes und State bleiben | optional, `wach` oder `schlaf`; Default `wach`; eine Wegwerfprobe bleibt wach | jederzeit, ohne Neuaufbau, auf dem Weg in „Schlaf und Aufwachen“ |
| `spec.factoryKnoten` | Knoten des Factory-Pools `m1-pilot` (Karpenter, EFS); 0 heißt kein Pool und kein Owner-Memory-Volume ([Spec 11](../../docs/specs/11-cell-template.md#cell-als-eingabe-e23321)) | optional, 0–2; Default 0; eine Wegwerfprobe verlangt 0 | jederzeit, ohne Neuaufbau |
| `spec.namen.praefix` | Präfix der kontoweiten Namen dieser Cell nach `namen.json` (Lease-Tabelle, Memory, Owner-Memory); Cell 01 trägt `pilot`, ihre Namen bleiben | Pflicht für eine dauerhafte Cell, 2–16 Kleinbuchstaben und Ziffern, je Account verschieden; eine Wegwerfprobe hat kein `namen` | nie |
| `spec.namen.stateOhneWorkspace` | die States der Wurzeln mit `workspace: default` liegen ohne Workspace (vor E23.321 so angelegt) | optional, `true` höchstens einmal je Account (Cell 01) | nie |
| `spec.namen.eingabeOhneCell` | die Wurzeln lesen für diese Cell `<wurzel>/eingabe.json` statt `<wurzel>/eingabe/<installation>.json` | optional, `true` höchstens einmal im Repository (Cell 01) | nie |
| `spec.trustDomain` | Trust Domain der SPIRE-Wurzel dieser Cell; Secret-Namen, Tags und Generation in `infra/spire/aws` und jeder SPIRE-Seeder nehmen sie von hier ([Spec 10](../../docs/specs/10-zentrale.md#root-bindung-je-cell-e23321)); Cell 01 trägt `bau.fabrik` | Pflicht für jede Cell ohne `wiederaufbauVon`, `[<name>.]<typ>.fabrik`, unter dauerhaften Cells im Repository verschieden; eine Wegwerf-Cell (Datum in `lebensdauer`, E-479) trägt die einer dauerhaften Cell ihres Kontos mit eigener Wurzel; eine Wegwerfprobe hat keine und nutzt die ihres Eigentümers | nie |
| `spec.registry` | Image-Registry: `account`, `region`, `pfad`, `art` (`eigen` legt `eigenbau/*`, `spiegel/*`, `mocks/*` an, `vorhanden` nutzt die der Cell mit `eigen`) ([Spec 11](../../docs/specs/11-cell-template.md#kontoweite-namen-e23321)) | Pflicht für eine dauerhafte Cell; Account und Region der Cell; `pfad` heute nur leer; je Account und Region genau eine Cell mit `eigen`; eine Wegwerfprobe hat keine | mit Neuaufbau |
| `spec.registry.bauRepositories` | Repositories der Bauumgebung unter `<pfad>eigenbau/`, je ein Name ohne Schrägstrich ([Spec 11](../../docs/specs/11-cell-template.md#kontoweite-namen-e23321), E23.340) | Pflicht für `art: eigen`, ohne Default; bei `vorhanden` ohne Wirkung | jederzeit (ein Name, der wegfällt, löscht sein Repository) |
| `spec.registry.extraServiceRepositories` | zusätzliche Dienst-Repositories unter `<pfad>eigenbau/` neben den festen Repositories der Cell | optional, Blockliste von Namen ohne Schrägstrich; nur bei `art: eigen` wirksam | jederzeit |
| `spec.cellRds` | optionale zellweite RDS-PostgreSQL-Instanz (`infra/cell/rds.tf`) | optional, Objekt (Felder im Schema) | je Feld (Schema) |
| `spec.eksSecretsEncryption` | optionale KMS-Umschlagverschlüsselung für Kubernetes Secrets im EKS-Cluster mit dem Cell-KMS-Schlüssel (`infra/cell/eks.tf`, E13.147): `{ aktiv: true }` | optional, `{ aktiv: boolean }`; Default `false`; mit `wiederaufbauVon` unzulässig | mit Neuaufbau (EKS erlaubt kein nachträgliches Entfernen oder Umhängen) |
| `spec.vclusterSicherung` | optionale S3-Lifecycle-Regel und EKS Pod Identity (`fab-<factory>/vcluster-sicherung`) für vCluster-Sicherungen (`infra/forgejo-sicherung`, E14.36): `{ aktiv: true }` | optional, `{ aktiv: boolean }`; Default `false`; mit `wiederaufbauVon` unzulässig | jederzeit |
| `spec.ecrHistorie` | Zahl der neuesten Bauten, die jedes `eigenbau/`-, `spiegel/`- und `mocks/`-Repository behält ([Spec 11](../../docs/specs/11-cell-template.md#ecr-historie-lifecycle-regeln-je-repository)) | optional, 1–1000; Default 10 | jederzeit, ohne Neuaufbau |
| `spec.account` | AWS-Account, als Text | zwölf Ziffern | nie |
| `spec.region` | AWS-Region | wie im Namen | nie |
| `spec.netz.cidr` | VPC-CIDR | IPv4, /16 bis /28 | mit Neuaufbau |
| `spec.netz.serviceCidr` | Service-CIDR des EKS | IPv4; Default `172.20.0.0/16` | mit Neuaufbau |
| `spec.zugang.admins` | Clusteradmins | IAM-User- oder -Rollen-ARNs des Accounts, mindestens einer | jederzeit |
| `spec.zugang.tunnelPort` | lokaler Port von `infra/tunnel.sh` | 1024–65535, je Cell verschieden | jederzeit |
| `spec.datenklasse` | erlaubte Datenklasse (Invariante 6) | Form `a-b`; bekannt `synthetisch`, `betrieblich`, `personenbezogen-maskiert` | mit Neuaufbau |
| `spec.connectivity` | Außenverbindung; Änderung ist Risk Class 2 | 0–3 | jederzeit |
| `spec.budgetDeckel.euroProMonat` | Monatsdeckel vor Steuern | Zahl > 0 | jederzeit |
| `spec.lebensdauer` | `dauerhaft` oder Datum, ab dem nur noch der Abbau gilt | `dauerhaft` oder `YYYY-MM-DD` | jederzeit |
| `spec.factory` | Factory der Cell | DNS-Label | nie |
| `spec.twins` | Twin-Factories der Cell; `infra/cell` legt je Name die Rolle `<installation>-twin-<t>` an, die nur `stellwerk/gate-service-<t>` und `fab-<t>/twin-erzeugen` annehmen und die genau die Tabelle aus [Spec 46](../../docs/specs/46-universelle-factory-blaupause.md) 3.8.2 darf: mit der Prüfwurzel signieren, unter `evidenz/<t>/` schreiben, die eigenen Anträge, die Belege von `spec.factory` und die CI-Nachweise lesen ([Spec 11](../../docs/specs/11-cell-template.md#prüfwurzel-der-cell-vorschlag-e23324)) | optional, Blockliste von Namen nach `^[a-z][a-z0-9]{0,17}$`, je einmal, nie `spec.factory`; steht `blaupause/factories/<t>.yaml`, nennt sein `spec.pruefung.twinVon` `spec.factory`; Default leer; eine Wegwerfprobe hat keine; erst erklären, wenn Cluster und Prüfwurzel bestehen | jederzeit |
| `spec.argocd` | Deklarative Abgleichszeiten für Argo CD (`infra/cell-addons`, `argocd-cm`, E13.161): `reconciliationTimeout` und optional `reconciliationJitter` | optional; `reconciliationTimeout` `10s`–`300s` (oder `1m`–`5m`, Default `60s`), `reconciliationJitter` `0s`–`120s` (oder `1m`–`2m`, höchstens `reconciliationTimeout`, weggelassen ohne Schlüssel) | jederzeit |
| `spec.wiederaufbauVon` | macht die Cell zur Wegwerfprobe dieser dauerhaften Build Cell | optional, Name einer Build Cell | nie |
| `spec.template` | Pin des Cell Template ([Spec 53](../../docs/specs/53-versionen-und-entwicklung.md), E16.2) | optional, nur die Form Objekt ist geprüft | jederzeit |

Kosten und Risk Class je Feld stehen im Schema. Nicht im Manifest, weil Pins und feste Entscheidungen: Kubernetes-Version, Knoten-AMI, Add-on-Versionen, NAT-Instanz außer ihrem Typ (`spec.natTyp`) und ihrem Laufzustand (`spec.betrieb`), EFS, Evidence-Aufbewahrung, KMS-Fenster (Spec 55 §4 Punkt 3).

## Reihenfolge

1. Ein vorhandenes Manifest kopieren und anpassen; die Admin-Identität aus dem Account-Bootstrap muss vorher bestehen.
2. `make lint` (oder `python3 infra/installationen/check.py`) prüft jedes Manifest gegen das Schema, den Dateinamen gegen `metadata.name` und die `tunnelPort`-Werte auf Eindeutigkeit.
3. `make preflight`, `make plan`, `make apply` mit `INSTALLATION=<installation>` (über `infra/cell.sh`); die Preconditions in `infra/cell/identity.tf` sind die zweite Sperre und prüfen zusätzlich, was ein Schema nicht kann: Admin-ARNs im eigenen Account, Name gleich `<typ>-<region>`, Netz der Probe disjunkt zur Quelle, Quelle dauerhaft.
4. Weiter mit Tunnel, Spiegel und Basis wie im [README der Wurzel](../../README.md).

### Eine weitere Factory in einer laufenden Cell (E23.316)

Die Liste der Factories einer Cell hat genau eine Quelle: `keycloak.factories` in `infra/zentrale/eingabe/<installation>.yaml`, soweit `blaupause/installations/<installation>/factories/<factory>.yaml` besteht ([`infra/fabriken`](../fabriken/main.tf)). Jede Wurzel unten folgt ihr; keine nennt eine Factory von Hand. Mit Tunnel (`infra/tunnel.sh <installation>`) und `AWS_PROFILE=fabrik-admin`, im Hauptcheckout nach dem Merge, jeder Schritt Plan, Prüfung, Apply des geprüften Plans:

1. **Eingabe.** Die Factory in `keycloak.factories` der Eingabe der Zentrale (Streams, Gruppen) und ihr Manifest unter `blaupause/installations/<installation>/factories/`; Merge und Root-Push. `bootstrap` synct das Manifest, der Factory Operator legt ihren vCluster `fab-<factory>` an.
2. **Zentrale.** `INSTALLATION=<installation> terragrunt plan` in `infra/zentrale/wurzel`, dann `apply <installation>`: Gruppen und Clients in Keycloak, Temporal-Namespaces, Secrets-Container der Factory. Wartet auf 1.
3. **Secrets-Rollen.** `infra/external-secrets` wie in [seinem README](../external-secrets/README.md) (`tofu plan -var eingabe=… -out`, `tofu apply`): die Rollen der Namespaces der Factory. Wartet auf 2, denn die Rollen nennen die Container.
4. **Lease und Memory**, unabhängig voneinander: `infra/lease` und `infra/context/memory`, je `tofu -chdir=<wurzel> init -backend-config=bucket=<installation>-<account>-rebuild-state`, `plan -out`, `apply` ([Memory](../context/memory/README.md#start)); legen `leases-<factory>` mit Rolle und Pod Identity für `stellwerk/lease-service-<factory>` und `mem_<factory>` mit Key und Rolle für `kontext-<factory>/context-memory` an. Wartet auf 1.
5. **Host-Objekte.** `infra/cell-addons/addons.sh plan <installation>`, dann `apply <installation>`: das AppProject nimmt `fab-<factory>` auf, das ApplicationSet `factory-host` bekommt das Element der Factory mit ihrer Memory-ID aus dem State von 4, die Application `factory-host-<factory>` synct ihre Host-Objekte ([README](../cell-addons/README.md#host-objekte-je-factory-applicationset-factory-host-e23316)). Wartet auf 2 bis 4, denn ihre Pods brauchen Clients, Secrets und Pod Identity.

Fünf Applies in vier Wurzeln und der Zentrale, weil jede einen eigenen State, Guard und Schreiber hat; eine Wurzel für alle hätte einen State über Keycloak-, Tabellen- und Argo-CD-Objekte. Einen Wrapper, der sie in dieser Reihenfolge plant und anwendet, gibt es nicht *(Lücke)*: `infra/cell.sh` treibt nur die Cell-Wurzel, Lease und Memory laufen ohne Wrapper und ohne Plan-Guard. Die Lauf-Wurzeln `infra/tasks/gate`, `infra/tasks/aktion`, `infra/openshell-gateway/workspace` und `infra/gateways/aws` gehören nicht zum Aufbau; sie nehmen die Factory aus der Eingabe ihres Laufs. Noch an `pilot` gebunden und deshalb Handarbeit für eine weitere Factory: `infra/tasks/fenster.py` wählt für `infra/gateways/aws` keinen Workspace der Factory, `infra/gateways/e42-aws-input.py` und `infra/openshell-gateway/workspace_bootstrap.py` rendern nur `pilot`, und `infra/tasks/gate/eingabe.json` bindet nur die Gates von `pilot`.

## Systemknoten ändern

`spec.systemKnoten` ändert nur die Zahl der Knoten des Systempools ([Spec 11](../../docs/specs/11-cell-template.md#systemknoten-je-cell-e1118)); der vorhandene Knoten und seine Pods bleiben stehen. Die Schritte für Cell 01, im Hauptcheckout nach dem Merge, mit laufendem Tunnel (`infra/tunnel.sh <installation>`):

1. **Vorher.** Keine Wegwerfprobe hält State: Plan und Abbau einer Probe sind an den Hash des Manifests ihrer Quelle gebunden, sie wird also vorher abgebaut. Den Stand der laufenden Pods festhalten:

   ```sh
   export AWS_PROFILE=fabrik-admin INSTALLATION=<installation>
   stand=$(mktemp -d)
   pods() { kubectl --context "$INSTALLATION" get pods -A --field-selector status.phase=Running \
     -o jsonpath='{range .items[*]}{.metadata.namespace}/{.metadata.name} {.metadata.uid} {.spec.nodeName}{"\n"}{end}' | sort; }
   pods >"$stand/vorher"
   ```

2. **Plan.** `make plan` prüft Manifest und Identität, speichert den Plan und lässt die Kapazitätsregel aus E-89 über Plan und frische Inventur laufen; der zweite Befehl nennt jede Ressource und jeden Output, die der gespeicherte Plan ändert:

   ```sh
   python3 infra/installationen/check.py
   make plan
   TF_WORKSPACE="$INSTALLATION" TF_DATA_DIR="$PWD/infra/cell/.terraform/installations/$INSTALLATION" tofu -chdir=infra/cell show -json "$INSTALLATION.tfplan" |
     jq -c '[.resource_changes[] | select(.change.actions != ["no-op"]) | [.address, .change.actions[]]], [.output_changes | to_entries[] | select(.value.actions != ["no-op"]) | .key]'
   ```

   Der Plan muss zeigen: `Plan: 0 to add, 1 to change, 0 to destroy.`, darin nur `aws_eks_node_group.system` an Ort und Stelle mit `desired_size`, `min_size` und `max_size` von 1 auf 2, und als einzige Output-Änderung `cell_identity` (Hash des Manifests). Der zweite Befehl gibt genau `[["aws_eks_node_group.system","update"]]` und `["cell_identity"]` aus. `make plan` endet mit `Capacity accepted: N instances and M vCPU after the plan, Karpenter reserve included`, eine Instanz und 2 vCPU mehr als zuvor. Alles andere, auch ein Ersetzen der Node Group oder eine zweite Ressource, heißt: nicht anwenden. `Capacity refused` nennt die überschrittene Grenze; ein Go des Inhabers ist dann ein Eintrag unter `freigaben` in `stellwerk/kapazitaet.yaml` (Schema `stellwerk/kapazitaet.schema.json`).

3. **Apply.** Wendet genau den gespeicherten Plan an und prüft Identität und Kapazität vorher noch einmal:

   ```sh
   make apply
   ```

4. **Readback**, nur lesend:

   ```sh
   aws eks describe-nodegroup --region eu-central-1 --cluster-name "$INSTALLATION" --nodegroup-name system-ondemand \
     --query 'nodegroup.[status,scalingConfig,health.issues]'
   kubectl --context "$INSTALLATION" get nodes -l eks.amazonaws.com/nodegroup=system-ondemand \
     -L topology.kubernetes.io/zone,node.kubernetes.io/instance-type
   kubectl --context "$INSTALLATION" get daemonsets -A
   pods >"$stand/nachher"; comm -23 "$stand/vorher" "$stand/nachher"
   make plan
   rm -r "$stand"
   ```

   Erwartet: `ACTIVE` mit `desiredSize`, `minSize` und `maxSize` 2 und ohne Health-Issues; zwei Knoten `Ready`, beide `t4g.large` in derselben Zone; bei jedem DaemonSet `READY` gleich `DESIRED`, die DaemonSets des Systempools mit einem Pod mehr; `comm` gibt höchstens Pods inzwischen beendeter Jobs aus, kein laufender Pod hat UID oder Knoten gewechselt; der zweite Plan meldet `No changes`.

Ein kleinerer Wert leert einen Knoten, den EKS wählt, und verlegt dessen Pods; das ist ein eigener, angekündigter Schritt mit denselben Befehlen.

## NAT-Instanz ändern

`spec.natTyp` ändert nur den Instanztyp der NAT-Instanz ([Spec 11](../../docs/specs/11-cell-template.md#nat-instanz-je-cell-e14123)); Preise und Basis-Bandbreite je Typ stehen dort. Die Instanz wird nicht ersetzt, aber gestoppt und mit dem neuen Typ wieder gestartet: einige Minuten ohne Egress aus der Cell, die öffentliche IP wechselt. Darum nicht während einer Image-Runde oder eines Worker-Laufs. Die Schritte für Cell 01, im Hauptcheckout nach dem Merge, mit laufendem Tunnel; Plan, Prüfung und Apply wie in „Systemknoten ändern“, Schritt 2 und 3:

1. **Plan.** `make plan` mit `python3 infra/installationen/check.py` davor und dem `tofu show -json`-Befehl aus Schritt 2 von „Systemknoten ändern“. Erwartet: `Plan: 0 to add, 1 to change, 0 to destroy.`, darin nur `aws_instance.nat` mit `instance_type` von `t4g.nano` auf den neuen Typ (`update`, kein `replace`, `user_data` unverändert), als einzige Output-Änderung `cell_identity`; der zweite Befehl gibt genau `[["aws_instance.nat","update"]]` und `["cell_identity"]` aus. `Capacity accepted` meldet dieselbe Zahl von Instanzen und vCPU wie zuvor. Alles andere, besonders `delete` oder `replace` der Instanz, heißt: nicht anwenden.
2. **Apply.** `make apply`. Der Apply endet erst, wenn die Instanz wieder läuft.
3. **Readback**, nur lesend, und danach der Messwert:

   ```sh
   aws ec2 describe-instances --region eu-central-1 --filters "Name=tag:Name,Values=$INSTALLATION-nat" "Name=instance-state-name,Values=running" \
     --query 'Reservations[].Instances[].[InstanceType,State.Name,PublicIpAddress]'
   make plan
   ```

   Erwartet: genau eine laufende Instanz mit dem neuen Typ; der zweite Plan meldet `No changes`. Danach liest ein Pod in Cell 01 ein Image-Layer aus dem ECR-Spiegel und misst die Rate; über 100 Mbit/s gilt der Wechsel als wirksam, und der Wert geht in den Prüfbericht.

## Datenknoten der Zentrale

`spec.datenKnoten: 1` legt einen eigenen Knoten für Forgejo und seine Datenbank an ([Spec 11](../../docs/specs/11-cell-template.md#datenknoten-der-zentrale-e72e)); `datenknoten: true` in `infra/zentrale/eingabe/<installation>.yaml` verlegt danach Forgejo, `postgres-1` und `saat-upload` dorthin ([Spec 10](../../docs/specs/10-zentrale.md#forgejo-und-postgresql-auf-dem-datenknoten-e72e)). Zwei Applies in dieser Reihenfolge, im Hauptcheckout nach dem Merge, mit laufendem Tunnel. Der erste ändert an laufenden Pods nichts. Der zweite nimmt Forgejo 5 bis 10 Minuten weg und PostgreSQL 4 bis 6 Minuten, die Anmeldung an Keycloak scheitert 1 bis 3 Minuten *(Vorschlag, nicht gemessen)*.

1. **Vorher, alles lesend.** Der Root-Push dieser Runde ist durch und Argo CD hat ihn angewandt: Die Jobs neben Forgejo und `otel-knoten` dulden den Pool, und die Volumes liegen in der Zone des Systempools.

   ```sh
   export AWS_PROFILE=fabrik-admin INSTALLATION=<installation>
   kubectl --context "$INSTALLATION" -n zentrale get cronjob forgejo-dump forgejo-sicherung \
     -o jsonpath='{range .items[*]}{.metadata.name} {.spec.jobTemplate.spec.template.spec.tolerations[*].value}{"\n"}{end}'
   kubectl --context "$INSTALLATION" -n observability-knoten get daemonset otel-knoten -o jsonpath='{.spec.template.spec.tolerations[*].value}{"\n"}'
   kubectl --context "$INSTALLATION" get pv -o custom-columns='PVC:.spec.claimRef.name,ZONE:.spec.nodeAffinity.required.nodeSelectorTerms[*].matchExpressions[*].values[*]' | grep -E 'postgres-1|forgejo-data'
   kubectl --context "$INSTALLATION" get nodes -l eks.amazonaws.com/nodegroup=system-ondemand -L topology.kubernetes.io/zone
   ```

   Erwartet: beide CronJobs und das DaemonSet nennen `zentrale-daten`; beide Volumes und beide Systemknoten liegen in derselben Zone (11.11.2026: `eu-central-1a`). Sonst nicht beginnen.

   Nichts ist unterwegs: kein Worker-Lauf, kein Prüflauf über Forgejo, kein Task-Lauf, kein Sync von Argo CD, keine Wegwerfprobe mit State (ihr Plan hängt am Hash dieses Manifests), und im Fenster kein Root-Push.

   ```sh
   aws ec2 describe-instances --region eu-central-1 --filters "Name=tag:Name,Values=$INSTALLATION-build-verify,$INSTALLATION-build-image" \
     Name=instance-state-name,Values=pending,running --query 'Reservations[].Instances[].InstanceId' --output text
   kubectl --context "$INSTALLATION" -n bau-ci get workflows.argoproj.io --no-headers | grep -Ev ' (Succeeded|Failed|Error) '
   kubectl --context "$INSTALLATION" -n fab-pilot get pods --no-headers | grep -e '-x-stream-'
   kubectl --context "$INSTALLATION" -n argocd get applications --no-headers \
     -o custom-columns='NAME:.metadata.name,SYNC:.status.sync.status,OP:.status.operationState.phase' | grep -Ev ' Synced +(Succeeded|<none>)$'
   ```

   Erwartet: Keiner der vier Befehle gibt etwas aus.

2. **Knoten: Plan.**

   ```sh
   python3 infra/installationen/check.py
   make plan
   TF_WORKSPACE="$INSTALLATION" TF_DATA_DIR="$PWD/infra/cell/.terraform/installations/$INSTALLATION" tofu -chdir=infra/cell show -json "$INSTALLATION.tfplan" |
     jq -c '[.resource_changes[] | select(.change.actions != ["no-op"]) | [.address, .change.actions[]]], [.output_changes | to_entries[] | select(.value.actions != ["no-op"]) | .key]'
   ```

   Der Plan muss zeigen: `Plan: 1 to add, 0 to change, 0 to destroy.`, darin `aws_eks_node_group.daten[0]` mit `node_group_name = "zentrale-daten-ondemand"`, `instance_types = ["m7g.xlarge"]`, `capacity_type = "ON_DEMAND"`, Größe 1/1/1, Label und Taint `fabrik.example.org/node-pool` = `zentrale-daten`. Der zweite Befehl gibt genau `[["aws_eks_node_group.daten[0]","create"]]` und `["cell_identity"]` aus. `make plan` endet mit `Capacity accepted: N instances and M vCPU after the plan, Karpenter reserve included`, eine Instanz und 4 vCPU mehr als zuvor (ohne Worker-Lauf am 11.11.2026: 9 und 38). Jede Änderung an `aws_eks_node_group.system` oder `aws_launch_template.system` heißt: nicht anwenden. `Capacity refused: 11 instances, limit 10` heißt: Warme Worker oder Runner laufen noch, oder die Grenze `instanzen` braucht die Entscheidung des Inhabers (Spec 11, Absatz „Kapazitätsregel“ des Datenknotens).

3. **Knoten: Apply und Readback.** Rund 3 Minuten; kein laufender Pod bewegt sich.

   ```sh
   make apply
   aws eks describe-nodegroup --region eu-central-1 --cluster-name "$INSTALLATION" --nodegroup-name zentrale-daten-ondemand \
     --query 'nodegroup.[status,scalingConfig,instanceTypes,subnets,health.issues]'
   kubectl --context "$INSTALLATION" get nodes -l fabrik.example.org/node-pool=zentrale-daten -L topology.kubernetes.io/zone,node.kubernetes.io/instance-type
   kubectl --context "$INSTALLATION" get nodes -l fabrik.example.org/node-pool=zentrale-daten -o jsonpath='{.items[*].spec.taints}{"\n"}{.items[*].status.allocatable.cpu}{"\n"}'
   knoten=$(kubectl --context "$INSTALLATION" get nodes -l fabrik.example.org/node-pool=zentrale-daten -o jsonpath='{.items[0].metadata.name}')
   kubectl --context "$INSTALLATION" get pods -A --field-selector "spec.nodeName=$knoten" -o custom-columns='NS:.metadata.namespace,POD:.metadata.name,PHASE:.status.phase'
   make plan
   ```

   Erwartet: `ACTIVE`, 1/1/1, `m7g.xlarge`, das Subnetz des Systempools, keine Health-Issues; ein Knoten `Ready` in der Zone der Volumes; Taint `fabrik.example.org/node-pool=zentrale-daten:NoSchedule`, verfügbar 3920m; auf dem Knoten laufen `aws-node`, `kube-proxy`, `ebs-csi-node`, `efs-csi-node`, `eks-pod-identity-agent` und `otel-knoten`, sonst nichts; der zweite Plan meldet `No changes`. Fehlt etwas davon, hier anhalten: Die Zentrale ist unberührt, zurück ist `datenKnoten: 0` mit denselben Befehlen.

4. **Umzug: Plan.** `datenknoten: true` steht in `infra/zentrale/eingabe/$INSTALLATION.yaml`. Kurz nach einem Lauf von `forgejo-dump` beginnen (Läufe um :05, :20, :35 und :50; nicht um 02:00 UTC, wenn `forgejo-sicherung` läuft), sonst hält der Job das Volume am alten Knoten:

   ```sh
   kubectl --context "$INSTALLATION" -n zentrale get jobs --no-headers | grep -E '^forgejo-(dump|sicherung)' | grep -v Complete
   kubectl --context "$INSTALLATION" -n zentrale get pods -o wide --no-headers | grep -E '^(forgejo-[0-9a-f]+-|postgres-1 |saat-upload-)'
   (cd infra/zentrale/wurzel && terragrunt plan)
   ```

   Erwartet: kein laufender Job; die drei Pods auf einem Systemknoten; `Plan: 0 to add, 1 to change, 0 to destroy.`, darin nur `helm_release.zentrale` mit einem weiteren Dokument `datenPool: zentrale-daten` in `values` und neuer `description`, dann `plan_guard: ok`. Bricht der Wrapper mit `datenknoten: no Ready node of the pool zentrale-daten` ab, fehlt Schritt 3.

5. **Umzug: Apply und Readback.**

   ```sh
   date -u +%H:%M:%S; (cd infra/zentrale/wurzel && terragrunt apply); date -u +%H:%M:%S
   kubectl --context "$INSTALLATION" -n zentrale get pods -o wide --no-headers | grep -E '^(forgejo-[0-9a-f]+-|postgres-1 |saat-upload-)'
   kubectl --context "$INSTALLATION" -n zentrale get cluster postgres -o jsonpath='{.status.phase}{"\n"}'
   kubectl --context "$INSTALLATION" -n zentrale get deployment forgejo saat-upload keycloak \
     -o custom-columns='NAME:.metadata.name,READY:.status.readyReplicas,CPU:.spec.template.spec.containers[0].resources.requests.cpu,LIMIT:.spec.template.spec.containers[0].resources.limits.cpu'
   kubectl --context "$INSTALLATION" -n zentrale get pod postgres-1 -o jsonpath='{.spec.containers[0].resources}{"\n"}'
   kubectl --context "$INSTALLATION" describe node -l fabrik.example.org/node-pool=zentrale-daten | grep -A6 'Allocated resources'
   (cd infra/zentrale/wurzel && terragrunt plan)
   ```

   Erwartet: Der Apply endet ohne Fehler (Helm wartet bis zu 20 Minuten auf die Deployments); `forgejo`, `postgres-1` und `saat-upload` laufen auf dem Knoten des Pools; `Cluster in healthy state`; `forgejo` und `saat-upload` mit 1 bereiten Replika, Forgejo mit CPU-Request `2` und ohne Limit, Keycloak unverändert; PostgreSQL mit `500m` und ohne CPU-Limit; am Knoten rund 2710m CPU in Requests (69 %); der zweite Plan meldet `No changes`.

   Forgejo antwortet, und ein Timeline-Request wird gemessen. `CA` ist die Datei mit dem öffentlichen `ca.crt` von Forgejo wie für den Browser; `HEADER_DATEI` enthält die Zeile `Authorization: token …` eines lesenden Kontos und wird nie ausgegeben; `REPO` und `NR` nennen ein Issue des Arbeitsgraphen:

   ```sh
   kubectl --context "$INSTALLATION" -n zentrale port-forward service/forgejo 8444:8444 &
   host=forgejo.zentrale.svc.cluster.local
   curl -sS --cacert "$CA" --resolve "$host:8444:127.0.0.1" -o /dev/null -w 'healthz %{http_code} %{time_total}s\n' "https://$host:8444/api/healthz"
   curl -sS --cacert "$CA" --resolve "$host:8444:127.0.0.1" -H @"$HEADER_DATEI" -o /dev/null -w 'timeline %{http_code} %{time_total}s\n' \
     "https://$host:8444/api/v1/repos/$REPO/issues/$NR/timeline"
   kill %1
   kubectl --context "$INSTALLATION" -n stellwerk logs deployment/agent-api --since=30m | grep arbeitsgraph.sync.cold | tail -3
   ```

   Erwartet: zweimal 200. Die Zeit des Timeline-Requests und die Zeilen `arbeitsgraph.sync.cold` des nächsten ersten Lesedurchgangs gehören in den Prüfbericht, als Vergleich zur Messung vom 11.11.2026. Der nächste Lauf von `forgejo-dump` endet `Complete` auf dem neuen Knoten.

**Anhalten.** Im Umzug: `postgres-1` oder der Pod von Forgejo ist länger als 10 Minuten `Pending` oder `ContainerCreating`. `kubectl describe pod` nennt den Grund: `Multi-Attach error` heißt, ein Pod am alten Knoten hält das Volume noch (laufender Job `forgejo-dump`, alter Pod `saat-upload`); `didn't match Pod's node affinity/selector` oder `untolerated taint` heißt, der Knoten fehlt oder trägt Label oder Taint nicht. Ersetzt CNPG `postgres-1` nicht von selbst, entscheidet der Koordinator über einen Neustart der Instanz; diese Anleitung schreibt nicht am Cluster.

**Zurück.** In dieser Reihenfolge, jeder Schritt mit Plan, Apply und den Rücklesungen oben: (1) `datenknoten: false` in der Eingabe der Zentrale, `terragrunt plan` der Zentrale und `apply`: Die drei Pods laufen wieder auf dem Systempool mit den kleinen Requests (zusammen 360m; frei waren dort am 11.11.2026 je Knoten über 600m), mit derselben Unterbrechung wie beim Umzug. (2) Erst danach `datenKnoten: 0` im Manifest, `make plan` (genau `aws_eks_node_group.daten[0]` mit `delete`) und `make apply`. Die Wurzel der Zentrale weist `datenknoten: true` ohne `spec.datenKnoten: 1` ab; die umgekehrte Reihenfolge kommt so nicht durch ihre Tests.

## Schlaf und Aufwachen

`spec.betrieb: schlaf` legt die Cell 01 außerhalb der Arbeitssitzungen schlafen ([Spec 11](../../docs/specs/11-cell-template.md#schlaf-der-cell-01-außerhalb-von-sitzungen-e23298)): Die Node Groups `system-ondemand`, `m1-pilot-ondemand` und, falls vorhanden, `zentrale-daten-ondemand` laufen mit 0 Knoten, die NAT-Instanz ist gestoppt. Control Plane, EBS-Volumes, EFS, S3, KMS-Schlüssel, ECR und State bleiben; nichts wird gelöscht. Aufwachen ist `betrieb: wach`. Plan und Apply der Cell brauchen keinen Tunnel; die beiden Prüfungen von `schlaf.py` lesen nur, und kein Schritt braucht ein Modell (Mode C). Alles im Hauptcheckout nach dem Merge. Die Dauern sind *(Vorschlag, nicht gemessen)*, bis die erste Probe sie misst.

Solange die Cell schläft, scheitern `infra/tunnel.sh` („no running system node“), jeder Port-Forward, `kubectl`, die Management Plane, Forgejo, Keycloak und alles, was über sie geht (Runden, Rollentest, Root-Push). Eine Runde endet so schon in der Vorprüfung von `infra/build/root-verify.sh` mit `root-verify <id>: abort access: kubectl auth can-i get secrets -n test-a answered '…', expected yes`, bevor Plan oder Worker entstehen; ein Worker ohne Ausgang über die gestoppte NAT-Instanz startet also nicht. Diese Zeile heißt: Die Cell schläft, erst aufwachen. Solange sie schläft, weist der Plan-Guard jede andere Änderung an `infra/cell` ab; was `main` inzwischen gemergt hat, kommt mit dem Wach-Plan, über den Plan-Guard der Cell und die Kapazitätsregel wie bei einer wachen Cell.

**Einmal vorher.** Schlaf- und Wach-Plan skalieren die Node Groups nur innerhalb ihres unveränderten `max_size`; für die Kapazitätsregel ist das kein Start, sie brauchen kein Go und warten auf kein Datum ([Spec 11](../../docs/specs/11-cell-template.md), Kapazitätsregel, Punkt 1). Der erste Plan nach dem Merge, wach, legt nur `aws_ec2_instance_state.nat[0]` mit `running` an und nennt den neuen Output `betrieb`; `make plan` und `make apply` wie in „NAT-Instanz ändern“, die Instanz läuft unverändert weiter.

**Einschlafen**, rund 10 bis 20 Minuten:

1. Wartungsfenster der Datenbank öffnen, sonst hält die PodDisruptionBudget von `postgres-1` den Drain auf: `postgresWartung: true` in `infra/zentrale/eingabe/<installation>.yaml`, dann Plan und Apply der Zentrale wie im [README der Wurzel](../zentrale/wurzel/README.md), Schritt 13, mit laufendem Tunnel:

   ```sh
   export AWS_PROFILE=fabrik-admin INSTALLATION=<installation>
   (cd infra/zentrale/wurzel && terragrunt plan)
   (cd infra/zentrale/wurzel && terragrunt apply)
   ```

2. **Plan.** `betrieb: schlaf` unter `spec:` in `infra/installationen/$INSTALLATION.yaml`, dann:

   ```sh
   python3 infra/installationen/check.py
   make plan
   TF_WORKSPACE="$INSTALLATION" TF_DATA_DIR="$PWD/infra/cell/.terraform/installations/$INSTALLATION" tofu -chdir=infra/cell show -json "$INSTALLATION.tfplan" |
     jq -c '[.resource_changes[] | select(.change.actions != ["no-op"] and .change.actions != ["read"]) | [.address, .change.actions[]]], [.output_changes | to_entries[] | select(.value.actions != ["no-op"]) | .key]'
   ```

   Erwartet: `Plan: 0 to add, 3 to change, 0 to destroy.`; `Betrieb accepted: sleep plan (wach -> schlaf) with 3 change(s)`; `Capacity accepted: the plan starts no compute`; der zweite Befehl gibt genau `[["aws_ec2_instance_state.nat[0]","update"],["aws_eks_node_group.m1_pilot[0]","update"],["aws_eks_node_group.system","update"]]` und `["betrieb","cell_identity"]` aus. `Betrieb refused` nennt die Ressource, die nicht in einen Schlaf-Plan gehört: Dann liegt noch eine andere Änderung an `infra/cell` an; sie kommt vorher, wach, mit eigenem Plan.

3. **Vorher prüfen und Apply** in einem Befehl, mit laufendem Tunnel, damit zwischen Prüfung und Apply nichts Neues startet. Die Prüfung liest nur; der Stand liegt außerhalb von `/tmp`, weil ein Neustart des Laptops `/tmp` leert. Erst stoppt die NAT-Instanz, dann leert EKS die Knoten; der Tunnel bricht dabei ab.

   ```sh
   stand="$HOME/.local/share/sfa/schlaf/$INSTALLATION.json"
   date -u +%H:%M:%S; python3 infra/installationen/schlaf.py vorher "$INSTALLATION" "$stand" && make apply; date -u +%H:%M:%S
   ```

   Erwartet: `Schlaf frei: Stand mit … Volumes, … Workloads, … Applications`, danach der Apply. Sonst nennt `Schlaf verweigert:` jeden Grund (`instanz`, `bau-ci`, `task`, `rollentest`, `argocd`, `pdb`, `lesen`; Tabelle in Spec 11), und nichts wird angewandt. Abwarten, bis Runde, Task-Lauf, Sync oder Rollentest fertig sind und Karpenter den Pool `ci` geleert hat, dann denselben Befehl erneut; der gespeicherte Plan bleibt gültig, solange `make plan` nicht neu lief. Nie etwas löschen oder skalieren. Wird der Schlaf aufgegeben, schließt `postgresWartung: false` das Wartungsfenster aus Schritt 1 wieder (wie in Schritt 5 des Aufwachens), und `betrieb` kommt zurück auf `wach`.

4. **Rücklesung**, nur AWS:

   ```sh
   for group in system-ondemand m1-pilot-ondemand; do
     aws eks describe-nodegroup --region eu-central-1 --cluster-name "$INSTALLATION" --nodegroup-name "$group" \
       --query 'nodegroup.[nodegroupName,status,scalingConfig]' --output text
   done
   aws ec2 describe-instances --region eu-central-1 --filters "Name=tag:Name,Values=$INSTALLATION-nat" \
     --query 'Reservations[].Instances[].State.Name' --output text
   vpc=$(aws ec2 describe-vpcs --region eu-central-1 --filters "Name=tag:Name,Values=$INSTALLATION" --query 'Vpcs[0].VpcId' --output text)
   aws ec2 describe-instances --region eu-central-1 --filters "Name=vpc-id,Values=$vpc" Name=instance-state-name,Values=pending,running \
     --query 'Reservations[].Instances[].InstanceId' --output text
   make plan
   ```

   Erwartet: beide Node Groups `ACTIVE` mit `desiredSize` und `minSize` 0 und `maxSize` 2; die NAT-Instanz `stopped`; keine Instanz im VPC; der zweite Plan meldet `No changes`. Steht doch noch eine Instanz im VPC, nennen ihre Tags den Schreiber (`aws ec2 describe-instances --region eu-central-1 --instance-ids <id> --query 'Reservations[].Instances[].Tags'`): Ein Karpenter-Knoten (`karpenter.sh/nodepool`) hat ohne Systemknoten keinen Controller mehr und bleibt stehen; dann aufwachen, warten, bis `vorher` frei ist, und wieder einschlafen. Eine Instanz eines anderen Schreibers, etwa ein Worker von `infra/build`, endet nur über dessen eigenen Weg. Nie eine Instanz von Hand beenden.

**Aufwachen**, rund 15 bis 30 Minuten bis alles zurück ist, auch in einer neuen Shell:

1. **Plan.** `betrieb: wach` in `infra/installationen/$INSTALLATION.yaml` (oder die Zeile entfernen), dann:

   ```sh
   export AWS_PROFILE=fabrik-admin INSTALLATION=<installation>
   stand="$HOME/.local/share/sfa/schlaf/$INSTALLATION.json"
   python3 infra/installationen/check.py
   make plan
   TF_WORKSPACE="$INSTALLATION" TF_DATA_DIR="$PWD/infra/cell/.terraform/installations/$INSTALLATION" tofu -chdir=infra/cell show -json "$INSTALLATION.tfplan" |
     jq -c '[.resource_changes[] | select(.change.actions != ["no-op"] and .change.actions != ["read"]) | [.address, .change.actions[]]], [.output_changes | to_entries[] | select(.value.actions != ["no-op"]) | .key]'
   ```

   Erwartet: `Plan: 0 to add, 3 to change, 0 to destroy.`, `Betrieb accepted: wake plan (schlaf -> wach) with 3 change(s)`, dieselben drei Adressen und dieselben zwei Outputs wie beim Einschlafen, `Capacity accepted: the plan starts no compute`. Hat `main` während des Schlafs `infra/cell` geändert, kommt das im selben Plan dazu: Der Guard prüft dann nur, dass Node Groups ihr `max_size` erreichen und die NAT-Instanz startet; den Rest prüfen der Plan-Guard der Cell und die Kapazitätsregel wie bei einer wachen Cell, die dann auch ein Go verlangen kann.

2. **Apply.** Erst startet die NAT-Instanz, dann die Knoten:

   ```sh
   start=$(date -u +%s); make apply; date -u +%H:%M:%S
   ```

3. **Tunnel**, in einem zweiten Terminal, sobald ein Systemknoten läuft; vorher endet er mit `no running system node`:

   ```sh
   infra/tunnel.sh "$INSTALLATION"
   ```

4. **Nach dem Aufwachen prüfen**, nur lesend. Die Prüfung fragt alle 20 Sekunden und endet, wenn alles aus dem Stand zurück ist, spätestens 45 Minuten nach `start`:

   ```sh
   python3 infra/installationen/schlaf.py wach "$INSTALLATION" "$stand" "$start"
   ```

   Erwartet: `wach: alles zurück, N min M s nach dem Start des Apply`; die Dauer gehört in den Prüfbericht. Bis dahin nennt sie, was noch fehlt (`nat`, `knoten`, `kubectl`, `volume`, `workload`, `postgres`, `argocd`).

5. Wartungsfenster schließen: `postgresWartung: false` in der Eingabe der Zentrale, `terragrunt plan` der Zentrale und `apply` wie in Schritt 1 des Einschlafens; danach steht die PodDisruptionBudget `postgres-primary` wieder. Zuletzt `make plan`: `No changes`.

**Wenn das Aufwachen halb hängen bleibt.** Nichts davon löscht etwas; die Volumes bleiben, was auch passiert.

- `make apply` scheitert: in einer neuen Shell erst die zwei Zeilen `export …` und `stand=…` aus Schritt 1, dann `make plan` und `make apply` erneut. Der Plan enthält nur, was noch fehlt; der Guard prüft beim Aufwachen nur die Richtung von Node Groups und NAT-Instanz, und trägt der State schon `wach`, ist es ein gewöhnlicher Plan der wachen Cell, der die Größen zurückholt. Skalieren innerhalb von `max_size` braucht in beiden Fällen kein Go. Ohne Tunnel meldet `cell.sh` nach einem gescheiterten Node-Group-Update `Could not read unschedulable nodes`; die Ursache nennt `aws eks describe-nodegroup … --query 'nodegroup.health.issues'`.
- Die Knoten laufen, aber `schlaf.py wach` endet nach der Frist mit offenen Punkten: nur lesend nachsehen (`kubectl --context "$INSTALLATION" -n <namespace> describe pod …`, `get events`). `volume: … hat … statt …` heißt, ein PVC hängt an einem anderen PV: anhalten, nie ein PVC löschen; der Koordinator entscheidet. `argocd: …` mit anderer Revision heißt, Forgejo antwortet nicht mit dem Stand von vorher. `postgres: …` heißt, CNPG hat `postgres-1` noch nicht auf seinem Volume gestartet.
- Zurück in den Schlaf geht jederzeit über denselben Weg mit `betrieb: schlaf`; die Volumes bleiben, wo sie sind.
- Nie im Pfad: `kubectl delete`, `scale` oder `annotate`, `tofu state rm`, `-target`, eine gelöschte oder neu angelegte NAT-Instanz.

## Prüfung

`python3 infra/installationen/check.py [Manifest…]` (Standardbibliothek, Exit 1 bei einem Befund) prüft auch das Schema selbst: jedes Feld braucht die Teile oben. `python3 infra/installationen/check_test.py` belegt Positiv- und Negativbeispiele und vergleicht die Urteile mit `jsonschema` und PyYAML, wenn beide installiert sind. `python3 -B infra/installationen/schlaf_test.py` belegt Plan-Guard und Prüfungen von Schlaf und Aufwachen mit synthetischen Plänen und Rücklesungen, ohne AWS und Cluster.
