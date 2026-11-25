# infra/installationen: Cell-Manifeste

Eine Datei je Cell, `<installation>.yaml`; der Dateiname ist der Name der Cell und der Tofu-Workspace von `infra/cell`. Das Manifest ist die einzige Stelle mit account-spezifischen Werten ([Spec 04](../../docs/specs/04-ressourcen.md#cell-manifest-kein-controller)); ein anderer Account ist ein neues Manifest, kein geänderter Code. Das Schema daneben, [`installation.schema.json`](installation.schema.json) (JSON Schema 2020-12), beschreibt jedes Feld: `description`, erlaubte Werte, `default` oder `required` (optionale Felder ohne Default tragen `x-optional`) und `x-wirkung` mit `kosten`, `riskClass` (0–3 oder `null`) und `aenderbar` (`jederzeit`, `mit-neuaufbau`, `nie`) nach [Spec 55](../../docs/specs/55-bootstrap-admin.md) §4 Punkt 2. Ein Agent liest Optionen und Wirkung dort, nicht im Code.

## Felder

| Feld | Bedeutung | Erlaubt | Änderbar |
|---|---|---|---|
| `metadata.name` | Name der Installation, gleich Dateiname | `^[a-z][a-z0-9-]{0,19}[a-z0-9]$`, 2 bis 21 Zeichen, ohne `-zentrale-` (sonst könnte die Datenbankrolle einer anderen Installation ihre Instanz lesen, `infra/external-secrets`) | nie |
| `spec.typ` | Art der Cell | `bau`, `exp`, `prod` | nie |
| `spec.groesse` | Größenklasse; XS = `t4g.large` On-Demand als Systemknoten, je Knoten rund 56 USD im Monat | nur `XS` (S, M, L sind nicht gebaut) | mit Neuaufbau |
| `spec.systemKnoten` | Zahl der Knoten des Systempools `system-ondemand` (Dienste der Zentrale, Add-ons); je Knoten rund 56 USD im Monat | optional, 1–3; Default 1; eine Wegwerfprobe verlangt 1 | jederzeit, ohne Neuaufbau |
| `spec.natTyp` | Instanztyp der NAT-Instanz (Egress aller privaten Subnetze): 0,0048 USD/h (`t4g.nano`) bis 0,0768 USD/h (`t4g.large`), Basis-Bandbreite 0,032 bis 0,512 Gbit/s | optional, `t4g.nano` bis `t4g.large`; Default `t4g.nano` | jederzeit, ohne Neuaufbau, aber Stop und Start der Instanz |
| `spec.betrieb` | Betrieb der Cell: `wach`, oder `schlaf` außerhalb der Arbeitssitzungen; schlafend laufen keine Knoten von `infra/cell`, die NAT-Instanz ist gestoppt, Control Plane, Volumes und State bleiben | optional, `wach` oder `schlaf`; Default `wach`; eine Wegwerfprobe bleibt wach | jederzeit, ohne Neuaufbau, auf dem Weg in „Schlaf und Aufwachen“ |
| `spec.kubernetes.minor` | Minor version of the EKS cluster; the values are the host versions the pinned vCluster release supports | `1.34`, `1.35`, `1.36`; required | any time, upward only |
| `spec.kubernetes.addons.<add-on>` | Version of an EKS add-on of `infra/cell`: `vpcCni`, `kubeProxy`, `coredns`, `podIdentity`, `ebsCsi`, `snapshotController`, `certManager`; read with `aws eks describe-addon-versions` ([`infra/cell/README.md`](../cell/README.md), "Versions") | optional, `v<x.y.z>-eksbuild.<n>`; absent, EKS installs its default for the minor | any time |
| `spec.kubernetes.nodeRelease` | Release of the AL2023 image of the managed node groups | optional, `<Kubernetes version>-<date>` of `minor`; absent, the newest at creation | any time; replaces the nodes one by one |
| `spec.knoten.steuerung` | Managed node group `steuerung-ondemand` for the control planes of the Streams: `typ`, `min`, `max`; label and `NoSchedule` taint `<workspaces.labelPrefix>/pool: steuerung` | optional; `t4g.medium` (default) or `t4g.large`, 1 to 3 nodes *(proposal)*, default 1 | any time |
| `spec.knoten.shared` | Karpenter `NodePool` `shared` (`limits.cpu`, `limits.memory`), summed with managed compute and any other declared Karpenter pool limits in `infra/cell/kapazitaet` against `spec.kapazitaet.vcpuGesamt` | required (`limits.cpu`, `limits.memory`) | any time |
| `spec.knoten.sandboxed` | `EC2NodeClass` `sandboxed` for Kata microVM own pools: `nestedVirtualization` (`true` sets `cpuOptions.nestedVirtualization: enabled`, `false` omits it for `.metal`), `instanceFamilies` (default `["m7i"]`). Validated offline against AWS nested-virt / x86_64 `.metal` support and `spec.kapazitaet`; `infra/installation` forwards `nestedVirtualization` (default `true`) and `instanceFamilies` (default `["m7i"]` whenever `spec.knoten.sandboxed` is declared; `1..16` unique family names matching `^[a-z][a-z0-9]{1,15}$`, omitted only when `spec.knoten.sandboxed` is absent) into `installation.yaml` `pools.own` so the layer's boundary `NodePool` renders `karpenter.k8s.aws/instance-family` and selects the `4 CPU / 16Gi` nested-virt or `96 CPU / 192Gi` `.metal` capacity floor | optional; `nestedVirtualization` boolean (default `true`), `instanceFamilies` 1..16 supported x86_64 family names matching `^[a-z][a-z0-9]{1,15}$` (default `["m7i"]`) | any time |
| `spec.knoten.podPidsLimit` | Kubelet `podPidsLimit` of every node of the managed node groups and Karpenter `EC2NodeClass` objects | optional, 1 to 4096; default 4096 | any time; replaces the nodes one by one |
| `spec.workspaces.labelPrefix` | Prefix of the layer's labels, `labelPrefix` of `installation.yaml` | DNS name; required | with a rebuild |
| `spec.zugang.breakGlassRole` | IAM role that is cluster admin by its own access entry, beside `admins` | optional, role ARN of the account, none of `admins` | any time |
| `spec.namen.praefix` | Präfix der kontoweiten Namen dieser Cell nach `namen.json` (Lease-Tabelle, Memory, Owner-Memory); Cell 01 trägt `pilot`, ihre Namen bleiben | Pflicht für eine dauerhafte Cell, 2–16 Kleinbuchstaben und Ziffern, je Account verschieden; eine Wegwerfprobe hat kein `namen` | nie |
| `spec.trustDomain` | Trust domain of this installation's SPIRE root, read by `infra/spire/aws` and the host chart's SPIRE Application | Required for every installation without `wiederaufbauVon`, a DNS name, distinct across all installations in the repository (docs/SPEC.md 4.5); forbidden for a disposable rebuild (`wiederaufbauVon`), which keeps its owner's | nie |
| `spec.registry` | Image-Registry: `account`, `region`, `pfad`, `art` (`eigen` legt `spiegel/*` und `paket/*` an, `vorhanden` nutzt die der Cell mit `eigen`) ([Spec 11](../../docs/specs/11-cell-template.md#kontoweite-namen-e23321)) | Pflicht für eine dauerhafte Cell; Account und Region der Cell; `pfad` (etwa `<installation>/`) steht vor jedem Repository und in der Basis `registry`, leer ist er mit `eigen` in einem Account mit `kontoObjekte: vorhanden` verweigert (docs/SPEC.md 4.9); je Account, Region und `pfad` genau eine Cell mit `eigen`; eine Wegwerfprobe hat keine | mit Neuaufbau |
| `spec.eksSecretsEncryption` | optionale KMS-Umschlagverschlüsselung für Kubernetes Secrets im EKS-Cluster mit dem Cell-KMS-Schlüssel (`infra/cell/eks.tf`, E13.147): `{ aktiv: true }` | optional, `{ aktiv: boolean }`; Default `false`; mit `wiederaufbauVon` unzulässig | mit Neuaufbau (EKS erlaubt kein nachträgliches Entfernen oder Umhängen) |
| `spec.ecrHistorie` | Zahl der neuesten Bauten, die jedes `spiegel/`- und `paket/`-Repository behält ([Spec 11](../../docs/specs/11-cell-template.md#ecr-historie-lifecycle-regeln-je-repository)) | optional, 1–1000; Default 10 | jederzeit, ohne Neuaufbau |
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
| `spec.argocd` | Deklarative Abgleichszeiten für Argo CD (`infra/cell-addons`, `argocd-cm`, E13.161): `reconciliationTimeout` und optional `reconciliationJitter` | optional; `reconciliationTimeout` `10s`–`300s` (oder `1m`–`5m`, Default `60s`), `reconciliationJitter` `0s`–`120s` (oder `1m`–`2m`, höchstens `reconciliationTimeout`, weggelassen ohne Schlüssel) | jederzeit |
| `spec.wiederaufbauVon` | macht die Cell zur Wegwerfprobe dieser dauerhaften Build Cell | optional, Name einer Build Cell | nie |
| `spec.template` | Pin des Cell Template ([Spec 53](../../docs/specs/53-versionen-und-entwicklung.md), E16.2) | optional, nur die Form Objekt ist geprüft | jederzeit |

Kosten und Risk Class je Feld stehen im Schema. Nicht im Manifest, weil feste Entscheidungen: NAT-Instanz außer ihrem Typ (`spec.natTyp`) und ihrem Laufzustand (`spec.betrieb`), KMS-Fenster (Spec 55 §4 Punkt 3).

## Reihenfolge

1. Ein vorhandenes Manifest kopieren und anpassen; die Admin-Identität aus dem Account-Bootstrap muss vorher bestehen.
2. `make lint` (oder `python3 infra/installationen/check.py`) prüft jedes Manifest gegen das Schema, den Dateinamen gegen `metadata.name` und die `tunnelPort`-Werte auf Eindeutigkeit.
3. `make preflight`, `make plan`, `make apply` mit `INSTALLATION=<installation>` (über `infra/cell.sh`); die Preconditions in `infra/cell/identity.tf` sind die zweite Sperre und prüfen zusätzlich, was ein Schema nicht kann: Admin-ARNs im eigenen Account, Name gleich `<typ>-<region>`, Netz der Probe disjunkt zur Quelle, Quelle dauerhaft.
4. Weiter mit Tunnel, Spiegel und Basis wie im [README der Wurzel](../../README.md).

### Eine weitere Factory in einer laufenden Cell (E23.316)

Die Liste der Factories einer Cell hat genau eine Quelle: `keycloak.factories` in `infra/zentrale/eingabe/<installation>.yaml`, soweit `blaupause/cells/<installation>/factories/<factory>.yaml` besteht ([`infra/fabriken`](../fabriken/main.tf)). Jede Wurzel unten folgt ihr; keine nennt eine Factory von Hand. Mit Tunnel (`infra/tunnel.sh <installation>`) und `AWS_PROFILE=fabrik-admin`, im Hauptcheckout nach dem Merge, jeder Schritt Plan, Prüfung, Apply des geprüften Plans:

1. **Eingabe.** Die Factory in `keycloak.factories` der Eingabe der Zentrale (Streams, Gruppen) und ihr Manifest unter `blaupause/cells/<installation>/factories/`; Merge und Root-Push. `bootstrap` synct das Manifest, der Factory Operator legt ihren vCluster `fab-<factory>` an.
2. **Zentrale.** `INSTALLATION=<installation> terragrunt plan` in `infra/zentrale/wurzel`, dann `apply <installation>`: Gruppen und Clients in Keycloak, Temporal-Namespaces, Secrets-Container der Factory. Wartet auf 1.
3. **Secrets-Rollen.** `infra/external-secrets` wie in [seinem README](../external-secrets/README.md) (`tofu plan -var eingabe=… -out`, `tofu apply`): die Rollen der Namespaces der Factory. Wartet auf 2, denn die Rollen nennen die Container.
4. **Lease und Memory** sind Wurzeln des Factory-Modells und nicht in diesem Repository ([`docs/origin.md`](../../docs/origin.md)).
5. **Host-Objekte.** `infra/cell-addons/addons.sh plan <installation>`, dann `apply <installation>`: das AppProject nimmt `fab-<factory>` auf, das ApplicationSet `factory-host` bekommt das Element der Factory, die Application `factory-host-<factory>` synct ihre Host-Objekte ([README](../cell-addons/README.md#host-objekte-je-factory-applicationset-factory-host-e23316)). Wartet auf 2 und 3, denn ihre Pods brauchen Clients und Secrets.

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

   Der Plan muss zeigen: `Plan: 0 to add, 1 to change, 0 to destroy.`, darin nur `aws_eks_node_group.system` an Ort und Stelle mit `desired_size`, `min_size` und `max_size` von 1 auf 2, und als einzige Output-Änderung `cell_identity` (Hash des Manifests). Der zweite Befehl gibt genau `[["aws_eks_node_group.system","update"]]` und `["cell_identity"]` aus. `make plan` endet mit `Capacity accepted: N instances and M vCPU after the plan, Karpenter reserve included`, eine Instanz und 2 vCPU mehr als zuvor. Alles andere, auch ein Ersetzen der Node Group oder eine zweite Ressource, heißt: nicht anwenden. `Capacity refused` nennt die überschrittene Grenze; eine höhere Grenze ist ein Eintrag in `spec.kapazitaet` der Account-Datei.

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

## Schlaf und Aufwachen

`spec.betrieb: schlaf` legt die Cell 01 außerhalb der Arbeitssitzungen schlafen ([Spec 11](../../docs/specs/11-cell-template.md#schlaf-der-cell-01-außerhalb-von-sitzungen-e23298)): Die Node Groups `system-ondemand` und `steuerung-ondemand` laufen mit 0 Knoten, die NAT-Instanz ist gestoppt. Control Plane, EBS-Volumes, S3, KMS-Schlüssel, ECR und State bleiben; nichts wird gelöscht. Aufwachen ist `betrieb: wach`. Plan und Apply der Cell brauchen keinen Tunnel; die beiden Prüfungen von `schlaf.py` lesen nur, und kein Schritt braucht ein Modell (Mode C). Alles im Hauptcheckout nach dem Merge. Die Dauern sind *(Vorschlag, nicht gemessen)*, bis die erste Probe sie misst.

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

   Erwartet: `Plan: 0 to add, 3 to change, 0 to destroy.`; `Betrieb accepted: sleep plan (wach -> schlaf) with 3 change(s)`; `Capacity accepted: the plan starts no compute`; der zweite Befehl gibt genau `[["aws_ec2_instance_state.nat[0]","update"],["aws_eks_node_group.steuerung","update"],["aws_eks_node_group.system","update"]]` und `["betrieb","cell_identity"]` aus. `Betrieb refused` nennt die Ressource, die nicht in einen Schlaf-Plan gehört: Dann liegt noch eine andere Änderung an `infra/cell` an; sie kommt vorher, wach, mit eigenem Plan.

3. **Vorher prüfen und Apply** in einem Befehl, mit laufendem Tunnel, damit zwischen Prüfung und Apply nichts Neues startet. Die Prüfung liest nur; der Stand liegt außerhalb von `/tmp`, weil ein Neustart des Laptops `/tmp` leert. Erst stoppt die NAT-Instanz, dann leert EKS die Knoten; der Tunnel bricht dabei ab.

   ```sh
   stand="$HOME/.local/share/sfa/schlaf/$INSTALLATION.json"
   date -u +%H:%M:%S; python3 infra/installationen/schlaf.py vorher "$INSTALLATION" "$stand" && make apply; date -u +%H:%M:%S
   ```

   Erwartet: `Schlaf frei: Stand mit … Volumes, … Workloads, … Applications`, danach der Apply. Sonst nennt `Schlaf verweigert:` jeden Grund (`instanz`, `bau-ci`, `task`, `rollentest`, `argocd`, `pdb`, `lesen`; Tabelle in Spec 11), und nichts wird angewandt. Abwarten, bis Runde, Task-Lauf, Sync oder Rollentest fertig sind und Karpenter den Pool `ci` geleert hat, dann denselben Befehl erneut; der gespeicherte Plan bleibt gültig, solange `make plan` nicht neu lief. Nie etwas löschen oder skalieren. Wird der Schlaf aufgegeben, schließt `postgresWartung: false` das Wartungsfenster aus Schritt 1 wieder (wie in Schritt 5 des Aufwachens), und `betrieb` kommt zurück auf `wach`.

4. **Rücklesung**, nur AWS:

   ```sh
   for group in system-ondemand steuerung-ondemand; do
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

   Erwartet: beide Node Groups `ACTIVE` mit `desiredSize` und `minSize` 0 und `maxSize` unverändert (`systemKnoten`, `knoten.steuerung.max`); die NAT-Instanz `stopped`; keine Instanz im VPC; der zweite Plan meldet `No changes`. Steht doch noch eine Instanz im VPC, nennen ihre Tags den Schreiber (`aws ec2 describe-instances --region eu-central-1 --instance-ids <id> --query 'Reservations[].Instances[].Tags'`): Ein Karpenter-Knoten (`karpenter.sh/nodepool`) hat ohne Systemknoten keinen Controller mehr und bleibt stehen; dann aufwachen, warten, bis `vorher` frei ist, und wieder einschlafen. Eine Instanz eines anderen Schreibers, etwa ein Worker von `infra/build`, endet nur über dessen eigenen Weg. Nie eine Instanz von Hand beenden.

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
