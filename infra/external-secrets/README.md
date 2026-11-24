# Rollen je Namespace für den External Secrets Operator

OpenTofu-Wurzel nach [Spec 51, Secrets aus Secrets Manager](../../docs/specs/51-revision-1-zustand.md#secrets-aus-secrets-manager-e1414e) (E14.14e, [E-122](../../docs/specs/02-festlegungen.md) Punkt 1). Sie legt je Namespace der Eingabe an:

- die IRSA-Rolle `<installation>-eso-<namespace>`, vertraut nur von `system:serviceaccount:<namespace>:external-secrets` (Audience `sts.amazonaws.com`, OIDC-Provider aus `infra/cell`), mit einer Policy, die zugleich Boundary ist: `secretsmanager:GetSecretValue` und `DescribeSecret` nur auf `fabrik/<factory>/<installation>/<namespace>/*`;
- je Secret-Name einen Container in Secrets Manager **ohne Wert**. Den Wert schreibt, wer ihn erzeugt (Spec 51); so liegt er nie im State;
- für die Namespaces unter `uebernahme` das Statement `TakeOver`: `secretsmanager:CreateSecret` und `TagResource` nur auf `fabrik/<factory>/<installation>/<namespace>/<name>-??????` je genanntem Namen, kein `PutSecretValue`, `UpdateSecret` oder `DeleteSecret` ([Übernahme mit PushSecret](../../docs/specs/51-revision-1-zustand.md#übernahme-mit-pushsecret-e1414k), E14.14k);
- mit `rdsMaster: true` für `zentrale` die Statements `ReadRdsMaster` (`GetSecretValue`, `DescribeSecret` genau auf dem von RDS verwalteten Master-Secret der Instanz `<installation>-zentrale`) und `DecryptRdsMaster` (`kms:Decrypt` genau auf dessen Schlüssel, nur über Secrets Manager und nur für dieses Secret), für den Job `temporal-rolle` der Zentrale ([Spec 51](../../docs/specs/51-revision-1-zustand.md#rolle-von-temporal-als-job-e23321), E23.321). ARN und Schlüssel liest die Wurzel frisch von der Instanz; der Schalter kommt erst nach dem Apply der Zentrale mit `rds`;
- für die Namespaces unter `ecr` (heute nur `argocd` mit `spiegel` und `eigenbau/blaupause`) zusätzlich `ecr:GetAuthorizationToken` und Lesen nur auf `repository/<präfix>` und `repository/<präfix>/*`, für die Credential-Templates von Argo CD.

ServiceAccount, Role, `SecretStore`, Generator und `ExternalSecret`s der Namespaces liegen in `blaupause/installations/<installation>/addons/external-secrets/README.md` und kommen über Argo CD; den Operator legt [`infra/cell-addons`](../cell-addons/README.md) an (E-124 Punkt 2).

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

Danach den Startwert der Probe setzen, aus einer Pipe, nie als Argument oder Datei:

```sh
openssl rand -hex 32 | tr -d '\n' | aws secretsmanager put-secret-value --region eu-central-1 \
  --secret-id fabrik/pilot/<installation>/eso-probe/probe --secret-string file:///dev/stdin --query VersionId
```

Den Wert von `stellwerk/forgejo-token` (Token der Agent API für den Arbeitsgraphen) schreibt der Forgejo-Bootstrap (`infra/forgejo-bau`, Konto `agent-api-leser`, [Spec 51 E14.14m](../../docs/specs/51-revision-1-zustand.md#lesekonto-und-token-der-agent-api-e1414m)), erst nach dem Apply dieses Containers. Ebenso schreibt er den Wert von `stellwerk/gate-forgejo-token` (Token des Gate Service für `pilot/referenz`, Konto `gate-status-referenz`, Spec 51 E13.26) und von `stellwerk/gate-revision-forgejo-token` (Lesetoken des Snapshot-Jobs der Gate-Runde für `pilot/referenz`, Konto `gate-revision-referenz`, Spec 51 E13.30) und von `stellwerk/kontext-forgejo-token` (Lesetoken der Factory API nur für `pilot/kontext`, Konto `agent-api-kontext-leser`, Spec 32 E22.35) und von `stellwerk/kontext-gateway-token` (Lesetoken der Route `kontext-repo` nur für `pilot/kontext`, Konto `kontext-gateway-leser`, Spec 46 E5.6d) und von `stellwerk/graph-unternehmen-forgejo-token` (Lesetoken der Factory API nur für die Issues von `pilot/unternehmen`, Konto `agent-api-leser-unternehmen`, Spec 52 Abschnitt 2.4, E23.320) und von `stellwerk/hold-forgejo-token` (Schreibtoken der Hold Queue für den Decision Record in `pilot/kontext`, Konto `hold-writer-pilot`, Spec 51 E14.29, E23.236).

Den Wert von `fabrik-system/factory-operator-keycloak` (Client-Secret des Keycloak-Kontos `factory-operator-pilot`, mit dem der Factory Operator die Mitgliedschaften der Leitung schreibt) schreibt die Wurzel der Zentrale write-only aus dem Output `operator_client_secrets` des Moduls `infra/zentrale/keycloak` ([Spec 20 E18.16](../../docs/specs/20-factory-operator.md#mitgliedschaften-der-leitung-e1816)), ebenfalls erst nach dem Apply dieses Containers. Ebenso schreibt sie den Wert von `stellwerk/gate-service-keycloak` (Client-Secret von `gate-service-pilot`, Output `gate_client_secrets`, [Spec 56](../../docs/specs/56-capability.md) Abschnitt 12.1, E23.122).

Den Container `werkstatt-runner/github-app` (GitHub App der Werkstatt-Runner, [Spec 60](../../docs/specs/60-werkstatt-runner.md), E23.82) hat der Inhaber am 14.11.2026 von Hand mit Wert angelegt (`aws secretsmanager create-secret`, ohne KMS-Schlüssel und Tags, 09:23:38 UTC). Die Wurzel hat ihn am selben Tag mit einem `import`-Block übernommen, die ARN aus den Metadaten des Eintrags gelesen (`DescribeSecret`, nie der Wert). Der Apply zeigte `1 imported, 3 added, 1 changed, 0 destroyed`: Rolle, Policy und Attachment des Namespace neu, am Container nur Beschreibung, Tags und `recovery_window_in_days` in place; der zweite Plan zeigte keine Änderung. Seitdem steht der Container im State der Wurzel, und `import`, Data Source und Variable `adoptieren` sind wieder entfernt.

## Konfiguration

Einzige Variable `eingabe`: `eingabe/<installation>.yaml` mit `installation`, `namensraeume`, `uebernahme`, `ecr` und `rdsMaster`, beschrieben in [`eingabe/external-secrets.schema.json`](eingabe/external-secrets.schema.json) und geprüft von `tools/eingaben/lint.py`. `installation` muss gleich dem Workspace sein (State `installations/<installation>/external-secrets.tfstate`). Ein Namespace kommt dazu, indem er in `namensraeume` eingetragen wird und im selben PR seine Datei unter `blaupause/installations/<installation>/addons/external-secrets/namensraeume/` bekommt; `external_secrets_test.py` prüft, dass beide übereinstimmen.

## Übernahme laufender Secrets (E14.14k)

Ein Name in `uebernahme` ist ein laufendes Kubernetes Secret, das ESO einmal nach Secrets Manager kopiert, mit dem `PushSecret` gleichen Namens in `blaupause/installations/<installation>/addons/external-secrets/README.md` (`updatePolicy: IfNotExists`, `deletionPolicy: None`). Ein Name steht nie zugleich in `namensraeume`; die Wurzel verweigert sonst den Plan. Ablauf, Rücklesungen und Abbau stehen in [Spec 51, Reihenfolge je Secret](../../docs/specs/51-revision-1-zustand.md#reihenfolge-je-secret-e1414k); kein Schritt liest einen Wert. Kurz:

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
