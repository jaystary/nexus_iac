# infra/konto: Account-Ebene

OpenTofu-Wurzel der Account-Ebene. Sie schreibt den State-Bucket, den bestehenden Monatsalarm, die neun Cost Allocation Tags und den Löschschutz der dauerhaften Cells; in einem Account eines anderen Eigentümers nur die Cost Allocation Tags, die die Account-Datei nennt (unten). Der State-Bucket bleibt versioniert, privat, Bucket-owner-enforced, SSE-S3, nur TLS und gegen Löschen geschützt. Budget und Tags liegen ebenfalls unter `prevent_destroy`; kein Abbau läuft diese Unit (`exclude` auf `zerstoeren`), ein Tag-Key bleibt also wie State und Schlüssel. Der frühere Saat-Bucket (`infra/saat` aus dem Ausgangsmaterial) ist in diesem Repository nicht enthalten ([`docs/origin.md`](../../docs/origin.md)).

## Eingabe

Einzige Eingabe ist die Account-Datei [`infra/konten/<account>.yaml`](../konten/), beschrieben in [`konto.schema.json`](../konten/konto.schema.json) (JSON Schema 2020-12, je Feld `description`, erlaubte Werte, `default` oder `required`, `x-wirkung`). Die Wurzel bekommt nur ihren Pfad (`-var konto_datei=…`); Account-ID und Heimatregion stehen nirgends im Code. AWS Billing nutzt den festen Service-Endpunkt `us-east-1`; das Empfänger-Secret liegt in der Heimatregion `spec.region`. Der referenzierte Cell-Deckel bleibt die einzige Quelle des Monatsbetrags. Eine Cell nennt ihren Account in `spec.account`; der Dateiname der Account-Datei ist diese ID.

| Feld | Bedeutung | Erlaubt | Änderbar | Wert für 999988887777, Herkunft |
|---|---|---|---|---|
| `metadata.name` | Account-ID, gleich Dateiname | zwölf Ziffern | nie | aus `infra/installationen/<installation>.yaml` |
| `spec.region` | Heimatregion von State-Bucket und Backend | Regionsname | nie | `eu-central-1`, Backend aller Wurzeln |
| `spec.stateBucket.name` | Name des State-Buckets | S3-Bucketname | nie | `<installation>-999988887777-rebuild-state`, bisher in der Cell-Wurzel (`rebuild-state.tf`, gelöscht) |
| `spec.stateBucket.uebernehmen` | Bucket besteht schon und wird per `import` übernommen | `true`, `false` (Default) | jederzeit | `true`: ein früherer Schreiber hat ihn angelegt |
| `spec.quote.vcpuOnDemand` | Mindestquote On-Demand in vCPU | ganze Zahl ≥ 0 | jederzeit | 8, bisher `MIN_VCPU` in `infra/preflight.sh` |
| `spec.quote.vcpuSpot` | Mindestquote Spot in vCPU | ganze Zahl ≥ 0 | jederzeit | 8, ebenso |
| `spec.scad` | Sollwert Split Cost Allocation Data | `aus`, `resource-requests` | jederzeit | `resource-requests` |
| `spec.budgetDeckel.installationDatei` | Cell-Manifest relativ zur Account-Datei: Name, Factory und Monatsdeckel | relativer YAML-Pfad | nie | `../installationen/<installation>.yaml`; Deckel bleibt dort 350 EUR |
| `spec.budgetDeckel.euroProUtcTag` | beschriebenes Tageslimit; keine AWS-Ressource | Zahl > 0 | jederzeit | 20 EUR/UTC-Tag; ein befristeter Record kann abweichen |
| `spec.budgetDeckel.usdProEuro` | Kurs, USD je EUR; Limit wird auf Cents abgerundet | Zahl > 0 | jederzeit | 1,1172; 350 EUR ergeben 391,02 USD |
| `spec.budgetDeckel.kursdatum` | Provenienz des Kurses und Budget-Tag | gültiges `YYYY-MM-DD` | jederzeit | `2026-10-30`, der Tag am bestehenden Budget (gelesen im Plan vom 18.11.2026) |
| `spec.budgetDeckel.periodeAb` | bestehender Periodenbeginn, UTC-Mitternacht | gültiges `YYYY-MM-DD` | nie | `2026-10-01` |
| `spec.budgetDeckel.schwellenProzent` | ACTUAL-Warnungen bei GREATER_THAN | 1–5 verschiedene Zahlen > 0 und ≤ 100 | jederzeit | 50, 80, 100; unverändert |
| `spec.budgetDeckel.empfaengerSecret` | Secrets-Manager-Name, `x-secret-ref`; reine Adresse in SecretString | Name, keine Adresse/kein ARN | jederzeit | `fabrik/werk/budget-empfaenger` (the example account file) *(Vorschlag)*; Admin muss Secret erst anlegen |
| `spec.budgetDeckel.installationen` | erfasste Cell- und EKS-Cluster-Tags, Tax ausgeschlossen | nichtleere eindeutige Liste von Cell-Namen | jederzeit | je erfasster Cell `<installation>` |
| `spec.budgetDeckel.uebernehmen` | vorhandenes Monatsbudget importieren | `true`, `false` (Default) | jederzeit | `true` |
| `spec.costAllocationTags.{factory,installation,stream,task,agent,eksCluster,eksNamespace,karpenterNodepool,installationPvc}.schluessel` | die neun Kostentags; mit `eigen` alle neun, mit `vorhanden` eine beliebige Teilmenge | `fabrik.example.org/{factory,installation,stream,task,agent,installation-pvc}`, `aws:eks:cluster-name`, `aws:eks:namespace`, `karpenter.sh/nodepool` | jederzeit | bisherige Aktivierungsliste und die drei Schlüssel des Cost Ledgers (`docs/SPEC.md` 6.12) |
| `spec.costAllocationTagsInstallation` | nur mit `vorhanden`: die Installation dieses Accounts, deren Läufe die Tags schreiben | Name aus `infra/installationen` | jederzeit | fehlt im Beispiel-Account (`eigen`) |
| `spec.costAllocationTags.<eintrag>.uebernehmen` | genau diesen Tag importieren | `true`, `false` (Default) | jederzeit | je Eintrag `true` |
| `spec.loeschschutzAufgehoben` | dauerhafte Cells ohne Löschschutz durch AWS | Liste dauerhafter Cells des Accounts, Default leer | nur mit Go des Inhabers | fehlt: jede dauerhafte Cell geschützt |

Die Manifeste `infra/installationen/*.yaml` neben `infra/konten` liest die Wurzel zusätzlich: welche Cells des Accounts dauerhaft sind (`spec.lebensdauer`) und wer sie ausrollt (`spec.zugang.admins`).

SCAD und Quoten bleiben Handgriffe in der Billing-Konsole bzw. in Service Quotas (`infra/preflight.sh` aus dem Ausgangsmaterial ist in diesem Repository nicht enthalten; derzeit prüft kein Skript hier Live-Quoten oder SCAD gegen `spec.quote` / `spec.scad`).

### An account whose objects another repository owns

`spec.kontoObjekte: vorhanden` *(proposal)* in the account file says that the state bucket, the budget, the deletion protection and the existing cost allocation tags of the account were written elsewhere. The account file carries `region` and `stateBucket` (the backend of every other root) and none of `kontoweiteInstallation`, `scad`, `budgetDeckel` and `loeschschutzAufgehoben`; [`infra/konten/check.py`](../konten/check.py) refuses them.

It may name in `costAllocationTags` the cost tag keys this repository adds to that account (any subset of the nine, only keys no other repository writes: one writer per key) and in `costAllocationTagsInstallation` the installation whose runs apply them; `check.py` wants both or neither. This unit then runs for that installation only (`konto_tags` of [`infra/root.hcl`](../root.hcl)) and writes nothing but one `aws_ce_cost_allocation_tag` per listed key: every other resource carries `enabled = local.eigen` (the budget's secret is not read either), and its state lies in that installation's workspace of the account's state bucket, beside nothing of the other owner. A key AWS already shows active is taken over with `uebernehmen: true`. Without the two fields the unit is excluded from every run of every installation of the account, and its validation of `konto_datei` refuses such an account outside `run --all` too.

No teardown destroys a tag key: the unit is excluded from every `destroy` and every tag object carries `prevent_destroy`. `python3 infra/konten/vorhanden_test.py` asks Terragrunt and OpenTofu for both cases. The key `kontoObjekte` is required and has no default: an account file without it stops every run in `infra/root.hcl`.

## Start

Root, Go des Inhabers je Apply. Jede Zeile läuft aus der Wurzel des Repositorys.

### Budget und Kostentags übernehmen

Voraussetzung: Der Admin legt das in `empfaengerSecret` benannte Secret in `spec.region` außerhalb dieses Tickets an. SecretString enthält nur die freigegebene Adresse. Agenten lesen oder erzeugen das Secret nicht; der Provider liest es beim Plan. Ein fehlendes Secret bricht mit dem Fehler der Secret-Abfrage ab, ein ungültiger Inhalt mit einer Precondition. Es gibt keinen Ersatzwert und keinen Empfänger-Output. Plan und State enthalten den Wert und bleiben privat außerhalb von Git und Berichten.

Der State-Bucket ist bereits übernommen. Für den neuen Umzug sind ausschließlich diese sieben Imports zulässig:

| Adresse in `infra/konto` | Import-ID |
|---|---|
| `aws_budgets_budget.account` | `999988887777:<installation>-vor-steuern` |
| `aws_ce_cost_allocation_tag.account["fabrik.example.org/factory"]` | `fabrik.example.org/factory` |
| `aws_ce_cost_allocation_tag.account["fabrik.example.org/installation"]` | `fabrik.example.org/installation` |
| `aws_ce_cost_allocation_tag.account["fabrik.example.org/stream"]` | `fabrik.example.org/stream` |
| `aws_ce_cost_allocation_tag.account["fabrik.example.org/task"]` | `fabrik.example.org/task` |
| `aws_ce_cost_allocation_tag.account["fabrik.example.org/agent"]` | `fabrik.example.org/agent` |
| `aws_ce_cost_allocation_tag.account["aws:eks:cluster-name"]` | `aws:eks:cluster-name` |

Der Koordinator führt diese Schritte aus. Keine anderen Budgets lesen, importieren oder planen. Der gespeicherte Plan darf nur importieren; jede Update-, Create-, Replace- oder Delete-Aktion beendet die Migration zur Klärung. Insbesondere `limit_amount = "391.02"`, `MONTHLY`, Beginn `2026-10-01_00:00`, Filter, Schwellen und Tags müssen mit dem Bestand übereinstimmen.

```sh
set -eu
umask 077
export AWS_PROFILE=fabrik-admin
datei=infra/konten/999988887777.yaml
python3 infra/konten/check.py "$datei"
konto=$(python3 infra/konten/check.py --wert "$datei" metadata.name)
bucket=$(python3 infra/konten/check.py --wert "$datei" spec.stateBucket.name)
region=$(python3 infra/konten/check.py --wert "$datei" spec.region)
tmp=$(mktemp -d)
TF_WORKSPACE=default tofu -chdir=infra/konto init -input=false -lockfile=readonly \
  -backend-config=bucket="$bucket" -backend-config=region="$region"
TF_WORKSPACE=default tofu -chdir=infra/konto plan -input=false \
  -var konto_datei="../konten/$konto.yaml" -out="$tmp/konto.tfplan"
TF_WORKSPACE=default tofu -chdir=infra/konto show -json "$tmp/konto.tfplan" | python3 -c '
import json, sys
changes = json.load(sys.stdin)["resource_changes"]
imports = [r["address"] for r in changes if r["change"].get("importing")]
bad = [r["address"] for r in changes if r["mode"] == "managed" and r["change"]["actions"] != ["no-op"]]
print("Imports:", imports, "abweichende Aktionen:", bad)
sys.exit(1 if len(imports) != 7 or bad else 0)'
```

Zwischen Wurzeln gibt es kein `moved`. Vor dem Apply wird ausschließlich die alte State-Bindung `aws_budgets_budget.cell` vergessen, ohne AWS-Löschung. Der frühere Backend-Schlüssel bleibt `ledger-budget.tfstate`, Workspace `default`; der Koordinator legt dafür im privaten temporären Verzeichnis eine reine Backend-Wurzel an. Keine alte Plan-Datei verwenden oder anfassen.

```sh
mkdir "$tmp/alt"
cat >"$tmp/alt/main.tf" <<'HCL'
terraform {
  backend "s3" {
    key                  = "ledger-budget.tfstate"
    workspace_key_prefix = "installations"
    encrypt              = true
    use_lockfile         = true
  }
}
HCL
TF_WORKSPACE=default tofu -chdir="$tmp/alt" init -input=false \
  -backend-config=bucket="$bucket" -backend-config=region="$region"
TF_WORKSPACE=default tofu -chdir="$tmp/alt" state rm -dry-run aws_budgets_budget.cell
# Nach geprüftem Plan und Go: State-Bindung vergessen, dann sieben Objekte übernehmen.
TF_WORKSPACE=default tofu -chdir="$tmp/alt" state rm aws_budgets_budget.cell
TF_WORKSPACE=default tofu -chdir=infra/konto apply -input=false "$tmp/konto.tfplan"
TF_WORKSPACE=default tofu -chdir=infra/konto plan -input=false \
  -var konto_datei="../konten/$konto.yaml" -detailed-exitcode
# Erst nach Exit 0 des zweiten Plans und dokumentierter Übernahme:
rm -rf "$tmp"
```

Falls die Übernahme nach dem Vergessen scheitert, bleiben AWS-Objekte unverändert bestehen. Den Account-Plan erneut prüfen; das alte Budget nicht neu anlegen. Noch nicht entdeckte Tags oder Providerfehler brechen den Apply ab; erst nach Entdeckung neu planen und alle sechs `Active`-Status belegen. Ein teilweise erfolgreicher Apply ist keine vollständige Abnahme. Die Imports werden durch `uebernehmen` gesteuert und sind bei bereits gebundenen Objekten inert. `prevent_destroy` schützt vor Destroy, nicht vor dem Entfernen der Ressourcendeklaration selbst.

### Neuer Account (der einzige Henne-Ei-Schritt)

Der State-Bucket muss bestehen, bevor eine Wurzel ihren State darin ablegen kann, auch diese. Deshalb läuft der erste Apply einmal mit lokalem State in einem Verzeichnis außerhalb des Repositorys und zieht danach in den eigenen Bucket um; kein State und kein `backend "local"` liegen je unter `infra/`. Zuerst `infra/konten/<account>.yaml` nach dem Schema anlegen, mit `uebernehmen: false` oder ohne die Schalter. Cell-Manifest und administrativ angelegtes Empfänger-Secret müssen bereits vor dem ersten Plan vorhanden sein.

```sh
set -eu
umask 077
export AWS_PROFILE=fabrik-admin
datei=$PWD/infra/konten/<account>.yaml
python3 infra/konten/check.py "$datei"
bucket=$(python3 infra/konten/check.py --wert "$datei" spec.stateBucket.name)
region=$(python3 infra/konten/check.py --wert "$datei" spec.region)
tmp=$(mktemp -d)
cp -R infra/konto "$tmp/konto"
cp infra/tags.yaml "$tmp/tags.yaml"   # default_tags aus der zentralen Definition
printf 'terraform {\n  backend "local" {\n    path = "%s/konto.tfstate"\n  }\n}\n' "$tmp" >"$tmp/konto/backend_override.tf"
tofu -chdir="$tmp/konto" init -input=false -lockfile=readonly
tofu -chdir="$tmp/konto" plan -input=false -var konto_datei="$datei" -out="$tmp/erst.tfplan"
tofu -chdir="$tmp/konto" apply -input=false "$tmp/erst.tfplan"
rm "$tmp/konto/backend_override.tf"
tofu -chdir="$tmp/konto" init -input=false -lockfile=readonly -migrate-state -force-copy \
  -backend-config=bucket="$bucket" -backend-config=region="$region"
rm -rf "$tmp"
tofu -chdir=infra/konto init -input=false -lockfile=readonly -backend-config=bucket="$bucket" -backend-config=region="$region"
tofu -chdir=infra/konto plan -input=false -var konto_datei="$datei" -detailed-exitcode
```

Der letzte Plan endet mit Exit 0 (keine Änderung).

## Löschschutz der dauerhaften Cells

Auftrag des Inhabers (18.11.2026): AWS selbst verweigert das Löschen jeder dauerhaften Cell, erklärt in OpenTofu. [`loeschschutz.tf`](loeschschutz.tf) liest `infra/installationen/*.yaml` neben `infra/konten`, nimmt jede Cell mit `spec.account` gleich diesem Account und `spec.lebensdauer: dauerhaft`, ohne die Namen in `spec.loeschschutzAufgehoben`, und schreibt die IAM-Policy `loeschschutz-dauerhafte-cells` (`prevent_destroy`). Sie hängt an jedem User und jeder Rolle aus `spec.zugang.admins` aller Manifeste des Accounts (`aws_iam_user_policy_attachment`, `aws_iam_role_policy_attachment`); unter ihnen laufen `tofu`, die Wrapper und der Runner (`AWS_PROFILE`). Nie am Root-User: er ist kein Admin eines Manifests, und eine Identitäts-Policy bindet ihn nicht. Build-Worker, CI-Pods (`infra/build`, `infra/bau-ci`) und die übrigen Rollen wenden kein OpenTofu an und haben keine dieser Löschaktionen außer den eng auf ihre Wegwerf-Cell begrenzten Rollen von `infra/cell-rebuild-recovery` und `infra/experiment-acceptance`; sie tragen die Policy nicht, sonst scheiterte ihr eigener Abbau am Anhang (`DeleteConflict`).

**Verweigert** (`Deny`, `aws:ResourceTag/fabrik.example.org/installation` gleich einer geschützten Cell; jede Aktion laut Service Authorization Reference mit diesem Schlüssel am Ressourcentyp):

| Dienst | Aktionen |
|---|---|
| EC2 | `TerminateInstances`, `DeleteVolume`, `DeleteSnapshot`, `DeleteVpc`, `DeleteSubnet`, `DeleteSecurityGroup`, `DeleteNatGateway`, `DeleteInternetGateway`, `DeleteRouteTable`, `DeleteLaunchTemplate`, `DeleteVpcEndpoints` |
| EKS | `DeleteCluster`, `DeleteNodegroup`, `DeleteAddon`, `DeleteAccessEntry`, `DisassociateAccessPolicy`, `DeletePodIdentityAssociation` |
| RDS | `DeleteDBInstance`, `DeleteDBCluster`, `DeleteDBSnapshot` |
| EFS | `DeleteFileSystem`, `DeleteMountTarget` (Tag des Dateisystems) |
| Secrets Manager | `DeleteSecret` |
| KMS | `ScheduleKeyDeletion`, `DisableKey`, `DeleteAlias` (AWS prüft Alias und Schlüssel; der Alias hat keinen Tag, der Tag des Schlüssels entscheidet) |
| IAM | `DeleteRole`, `DeletePolicy`, `DeleteRolePolicy`, `DetachRolePolicy`, `DeleteInstanceProfile`, `DeleteOpenIDConnectProvider` |
| DynamoDB | `DeleteTable` |
| ECR | `DeleteRepository` |
| CloudWatch Logs | `DeleteLogGroup` |
| S3 | `DeleteBucket`, `DeleteBucketPolicy` auf `arn:aws:s3:::<installation>-*` und den State-Bucket, nach Namen statt Tag: ein Bucket wertet `aws:ResourceTag`/`s3:BucketTag` nur aus, wenn ABAC an ihm eingeschaltet ist (`PutBucketABAC`, Vorgabe aus), und das schriebe die Wurzel des Buckets. Jeder Bucket einer Cell heißt `<installation>-…` (`infra/cell`, `saat`, `hold`, `fragen`, `build`, `bau-ci`) |

**Ausnahmen**, die ihre Wurzel routinemäßig entfernt: Objekte mit dem Tag `fabrik.example.org/build-run` (Build-Worker jeder Runde, `infra/build`), mit `fabrik.example.org/agent` `*-probe` (`infra/pod-identity-probe`) oder `model-agentgateway` (Session-Rollen eines Modellfensters, `infra/gateways/aws`).

**Nicht betroffen:** Service-Linked Roles (EKS, Knotengruppen, Auto Scaling: Rollouts und Skalierung der Knoten), Karpenter, die CSI-Treiber, DLM, ESO und jede andere Rolle einer Arbeitslast; sie tragen die Policy nicht.

**Lücken:** ein Objekt ohne den Cell-Tag (etwa die Objekte von `infra/bau-ci/plattform`: ECR `loesung/*`, KMS-Schlüssel, IRSA-Rollen tragen nur ihre Labels; ihr Bucket ist über den Namen geschützt); Daten in einem Objekt (`s3:DeleteObject`/`DeleteObjectVersion`, `ecr:BatchDeleteImage`, `secretsmanager:PutSecretValue`, Löschschutz-Schalter wie `rds:ModifyDBInstance`); S3 Tables (`s3tables:DeleteTableBucket`) und AgentCore Memory; der Bucket der Pod-Identity-Probe einer dauerhaften Cell (`<installation>-<account>-b0-probe`) fällt unter den Namen und braucht für ihren Abbau das Aufheben. Wer IAM schreiben darf, kann die Policy selbst lösen; sie schützt vor dem versehentlichen Löschen, nicht vor einem Admin, der sie bewusst entfernt.

**Wirkung auf eine dauerhafte Cell:** jeder Plan einer Wurzel, der ein Objekt der Cell löscht oder ersetzt (auch eine Knotengruppe, eine Security Group oder einen Anhang einer Rolle), scheitert jetzt beim Apply an `AccessDenied`. Updates an Ort und Stelle (`CreatePolicyVersion`, `PutRolePolicy`, `UpdateNodegroupVersion`, …) bleiben erlaubt.

**Erster Apply, Aufheben, Wiederherstellen** (Root, Go des Inhabers je Apply). Der Schritt `konto` des Runners wendet keine Änderung der Policy an (`nurUebernehmen`; `nurAendern` nennt nur das Budget): bis zum ersten Apply zeigt `make ausrollen-plan` für `konto` zwei Anlagen. Aufheben für eine Cell: ihren Namen unter `spec.loeschschutzAufgehoben` der Account-Datei eintragen; Wiederherstellen: ihn entfernen. Danach jeweils:

```sh
set -eu
umask 077
export AWS_PROFILE=fabrik-admin
datei=infra/konten/<account>.yaml
python3 infra/konten/check.py "$datei"
konto=$(python3 infra/konten/check.py --wert "$datei" metadata.name)
bucket=$(python3 infra/konten/check.py --wert "$datei" spec.stateBucket.name)
region=$(python3 infra/konten/check.py --wert "$datei" spec.region)
# Ein User trägt höchstens 10 verwaltete Policies (Quote); vor dem ersten Apply je User aus spec.zugang.admins zählen.
aws iam list-attached-user-policies --user-name <user> --query 'length(AttachedPolicies)'
tmp=$(mktemp -d)
TF_WORKSPACE=default tofu -chdir=infra/konto init -input=false -lockfile=readonly \
  -backend-config=bucket="$bucket" -backend-config=region="$region"
TF_WORKSPACE=default tofu -chdir=infra/konto plan -input=false \
  -var konto_datei="../konten/$konto.yaml" -out="$tmp/konto.tfplan"
TF_WORKSPACE=default tofu -chdir=infra/konto show -json "$tmp/konto.tfplan" | python3 -c '
import json, sys
eigene = ("aws_iam_policy.loeschschutz", "aws_iam_user_policy_attachment.loeschschutz[", "aws_iam_role_policy_attachment.loeschschutz[")
changes = [(r["address"], r["change"]["actions"]) for r in json.load(sys.stdin)["resource_changes"] if r["change"]["actions"] != ["no-op"]]
print("Änderungen:", changes)
sys.exit(0 if changes and all(a.startswith(eigene) and act in (["create"], ["update"]) for a, act in changes) else 1)'
# Nach geprüftem Plan und Go des Inhabers:
TF_WORKSPACE=default tofu -chdir=infra/konto apply -input=false "$tmp/konto.tfplan"
TF_WORKSPACE=default tofu -chdir=infra/konto plan -input=false -var konto_datei="../konten/$konto.yaml" -detailed-exitcode
rm -rf "$tmp"
```

Erwarteter erster Plan für ein Konto mit einem Admin `fabrik-admin`: `aws_iam_policy.loeschschutz` und `aws_iam_user_policy_attachment.loeschschutz["fabrik-admin"]` neu, sonst nichts; der zweite Plan endet mit Exit 0. Ein Admin, der aus allen Manifesten verschwindet, nimmt seinen Anhang mit: das verweigert `prevent_destroy`, so wie das Entfernen der Policy selbst; beides ist ein eigener Schritt mit Go.

## Prüfung

- `python3 infra/konten/check.py` (in `make pre-ci`): jede Account-Datei gegen das Schema, Dateiname gleich `metadata.name`, jedes Schema-Feld mit seinen Teilen; `python3 infra/konten/check_test.py` belegt Negativbeispiele und vergleicht mit `jsonschema` und PyYAML, wenn installiert.

## Pins und feste Entscheidungen

Provider `hashicorp/aws` 6.69.1 (`.terraform.lock.hcl`). Fest: Billing-Endpunkt `us-east-1`, genau ein MONTHLY-Alarm ohne Abschaltaktion, Versionierung ohne Ablaufregel, SSE-S3 statt KMS, nur TLS, kein Writer-Recht in der Bucket-Policy.

## Operation without a model

Kein Schritt braucht ein Modell. Fällt S3 aus, läuft kein OpenTofu-Befehl; laufende Cells sind davon nicht betroffen.
