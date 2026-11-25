# Rollen je Namespace für den External Secrets Operator

OpenTofu-Wurzel nach [Spec 51, Secrets aus Secrets Manager](../../docs/specs/51-revision-1-zustand.md#secrets-aus-secrets-manager-e1414e) (E14.14e, [E-122](../../docs/specs/02-festlegungen.md) Punkt 1). Sie legt je Namespace der Eingabe an:

- die IRSA-Rolle `<installation>-eso-<namespace>`, vertraut nur von `system:serviceaccount:<namespace>:external-secrets` (Audience `sts.amazonaws.com`, OIDC-Provider aus `infra/cell`), mit einer Policy, die zugleich Boundary ist: `secretsmanager:GetSecretValue` und `DescribeSecret` nur auf `fabrik/<factory>/<installation>/<namespace>/*`;
- je Secret-Name einen Container in Secrets Manager **ohne Wert**. Den Wert schreibt, wer ihn erzeugt (Spec 51); so liegt er nie im State;
- für die Namespaces unter `uebernahme` das Statement `TakeOver`: `secretsmanager:CreateSecret` und `TagResource` nur auf `fabrik/<factory>/<installation>/<namespace>/<name>-??????` je genanntem Namen, kein `PutSecretValue`, `UpdateSecret` oder `DeleteSecret` ([Übernahme mit PushSecret](../../docs/specs/51-revision-1-zustand.md#übernahme-mit-pushsecret-e1414k), E14.14k);
- mit `rdsMaster: true` für `zentrale` die Statements `ReadRdsMaster` (`GetSecretValue`, `DescribeSecret` auf `rds!db-*`, nur wenn der Tag `aws:rds:primaryDBInstanceArn` die Instanz `<installation>-zentrale` nennt oder eine auf eine Minute wiederhergestellte `<installation>-zentrale-<YYYYMMDDHHMM>` (`spec.datenbank.endpunkt`; das Muster `-????????????` lässt zwölf beliebige Zeichen zu, und `infra/installationen/check.py` verweigert jeden Installationsnamen mit `-zentrale-`, so dass keine Instanz einer anderen Installation passt), also genau deren von RDS verwaltete Master-Secrets) und `DecryptRdsMaster` (`kms:Decrypt` nur über Secrets Manager der Region und nur für ein `rds!db-*`-Secret), für den Job `datenbank-rollen` des Release `zentrale` ([`infra/datenbank`](../datenbank/README.md)). Die Wurzel liest nichts von `infra/datenbank`: sie läuft vor `infra/cell-addons`, die Datenbank danach;
- für die Namespaces unter `ecr` (heute nur `argocd` mit `spiegel` und `eigenbau/blaupause`) zusätzlich `ecr:GetAuthorizationToken` und Lesen nur auf `repository/<präfix>` und `repository/<präfix>/*`, für die Credential-Templates von Argo CD.

ServiceAccount, Role, `SecretStore`, Generator und `ExternalSecret`s der Namespaces liegen in `blaupause/cells/<installation>/addons/external-secrets/README.md` und kommen über Argo CD; den Operator legt [`infra/cell-addons`](../cell-addons/README.md) an (E-124 Punkt 2).

## Start

Root, Admin-Profil aus `zugang.admins`, Standing Go für Cell 01 (E-104). Kein Tunnel nötig (nur AWS):

```sh
cd infra/external-secrets
export AWS_PROFILE=fabrik-admin
tofu init -lockfile=readonly -backend-config=bucket=<installation>-999988887777-rebuild-state
tofu workspace select -or-create <installation>
tofu plan -var eingabe=eingabe/<installation>.yaml -out="$TMPDIR/eso.tfplan"   # erster Apply: 38 to add (je Namespace Rolle, Policy, Attachment; je Name in namensraeume ein Container)
tofu apply "$TMPDIR/eso.tfplan" && rm "$TMPDIR/eso.tfplan"
tofu plan -var eingabe=eingabe/<installation>.yaml -detailed-exitcode # zweiter Plan: No changes (Exit 0)
```

## Konfiguration

Einzige Variable `eingabe`: `eingabe/<installation>.yaml` mit `installation`, `namensraeume`, `uebernahme`, `ecr` und `rdsMaster`, beschrieben in [`eingabe/external-secrets.schema.json`](eingabe/external-secrets.schema.json) und geprüft von `tools/eingaben/lint.py`. `installation` muss gleich dem Workspace sein (State `installations/<installation>/external-secrets.tfstate`). Ein Namespace kommt dazu, indem er in `namensraeume` eingetragen wird und im selben PR seine Datei unter `blaupause/cells/<installation>/addons/external-secrets/namensraeume/` bekommt; `external_secrets_test.py` prüft, dass beide übereinstimmen.

## Übernahme laufender Secrets (E14.14k)

Ein Name in `uebernahme` ist ein laufendes Kubernetes Secret, das ESO einmal nach Secrets Manager kopiert, mit dem `PushSecret` gleichen Namens in `blaupause/cells/<installation>/addons/external-secrets/README.md` (`updatePolicy: IfNotExists`, `deletionPolicy: None`). Ein Name steht nie zugleich in `namensraeume`; die Wurzel verweigert sonst den Plan. Ablauf, Rücklesungen und Abbau stehen in [Spec 51, Reihenfolge je Secret](../../docs/specs/51-revision-1-zustand.md#reihenfolge-je-secret-e1414k); kein Schritt liest einen Wert. Kurz:

1. Apply dieser Wurzel (Plan `6 to add, 1 to change, 0 to destroy`), dann `infra/cell-addons` (PushSecret an), dann Merge und Push der `PushSecret`s. Rücklesung je Eintrag: `aws secretsmanager describe-secret --secret-id <eintrag> --query '{v:VersionIdsToStages,t:Tags}'` zeigt genau eine Version `AWSCURRENT` und den Tag `managed-by: external-secrets`.
2. Danach übernehmen die `ExternalSecret`s die Secrets; zuletzt fallen in einem späteren Commit die `PushSecret`s, `TakeOver` und die PushSecret-Schalter, und die Namen wandern mit je einem `import`-Block nach `namensraeume`.

Rücknahme vor dem ersten `ExternalSecret`: die `PushSecret`s aus dem Repository nehmen, `uebernahme` leeren und anwenden; Argo CD löscht nichts (`Prune=false`), das Abschalten der CRD in `infra/cell-addons` entfernt die Objekte. Ein geschriebener Eintrag bleibt; löschen kann ihn nur Root mit Wiederherstellungsfrist, nach dem Go des Inhabers. Ein übernommenes Secret hängt am `ExternalSecret` (Owner Reference), deshalb wird das `ExternalSecret` nie gelöscht.

## Prüfen

```sh
bash infra/external-secrets/verify-tofu.sh   # tofu test (Mock-Provider), external_secrets_test.py
```

Live, nach Apply und Sync, nur lesend (Ergebnisse unter `.artifacts/e14-14e/`):

```sh
python3 infra/external-secrets/probe_eso.py rollen     # AK-51-19
python3 infra/external-secrets/probe_eso.py pod        # AK-51-20, merkt sich die Version
# Root rotiert: der Befehl unter Start, noch einmal
python3 infra/external-secrets/probe_eso.py rotation   # AK-51-21, wartet bis 15 min
python3 infra/external-secrets/probe_eso.py logs       # AK-51-22
```

## Mode C und Ausfall

Kein Schritt braucht ein Modell. Fällt Secrets Manager oder STS aus, bleiben die zuletzt geschriebenen Kubernetes Secrets stehen (`deletionPolicy: Retain`), Pods laufen weiter; neue Werte kommen erst nach dem Ausfall. Kosten *(Vorschlag)*: 0,40 USD je Secret und Monat, Abrufe vernachlässigbar.
