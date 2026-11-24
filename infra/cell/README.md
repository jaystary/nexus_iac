# infra/cell: Cell Template

Die OpenTofu-Wurzel einer Cell ([Spec 11](../../docs/specs/11-cell-template.md)): Netz, EKS, Knoten, Evidence, Prüfwurzel, Registry. Der Workspace ist der Name der Cell; alle Werte kommen aus ihrem Manifest [`infra/installationen/<installation>.yaml`](../installationen/README.md), kein Name steht im Code.

- **Start.** `INSTALLATION=<installation> terragrunt plan|apply` in diesem Verzeichnis (oder `make plan`/`make apply INSTALLATION=<installation>`); die Unit [`terragrunt.hcl`](terragrunt.hcl) setzt Backend, Workspace und Datenverzeichnis der Cell und schließt im Destroy die KMS-Schlüssel aus. Was der frühere Guard prüfte, steht als Vor- und Nachbedingung und `prevent_destroy` in der Wurzel ([Spec 11](../../docs/specs/11-cell-template.md), „Cell als Terragrunt-Unit“). `infra/cell-module` ist dieselbe Wurzel ohne Provider (Symlinks), die `infra/cell-rebuild` für die Wegwerfprobe nutzt.
- **Tests.** Die Suite der Cell (die `-filter` in `infra/build/run.sh`, darunter `twin.tftest.hcl`) läuft mit Mock-Providern in den Workspaces von Cell 01 und Cell 99 im Verify-Lauf, nicht auf dem Laptop.
- **Mode C.** Kein Schritt braucht ein Modell.

## Twin-Identität

[`twin.tf`](twin.tf), [Spec 11](../../docs/specs/11-cell-template.md#prüfwurzel-der-cell-vorschlag-e23324) AK-11-72 bis AK-11-88, Entwurf in [Spec 46](../../docs/specs/46-universelle-factory-blaupause.md) 3.8.2:

- **Eingabe.** `spec.twins` des Manifests, Namen nach `^[a-z][a-z0-9]{0,17}$`, Default leer. Ohne Eintrag plant `twin.tf` nichts; Cell 01 erklärt keinen. Eine Wegwerfprobe hat keine Prüfwurzel und damit keinen Twin.
- **Wer die Rolle annimmt.** Je Twin `t` die Rolle `<installation>-twin-<t>` mit dem Tag `fabrik.example.org/twin = <t>`, über EKS Pod Identity nur vom Gate `stellwerk/gate-service-<t>` und vom Job `fab-<t>/twin-erzeugen` im Cluster der Cell, eine Aussage je Paar (Zuordnungen `twin["<t>/gate-service"]` und `twin["<t>/twin-erzeugen"]`).
- **Was sie darf.** Genau die Tabelle aus Spec 46 3.8.2 in der einen Policy `aws_iam_role_policy.twin["<t>"]`: `kms:Sign` und `kms:GetPublicKey` auf der Prüfwurzel (`aws_kms_key.pruefwurzel`); im Evidence-Bucket der Cell `evidenz/<t>/` listen, lesen und mit `If-None-Match` schreiben, `antraege/<t>/` listen und lesen, `evidenz/<spec.factory>/` listen und lesen; im Bucket `bau-ci` `nachweise/` listen und lesen. Sonst nichts: kein Managed-Policy-Attachment, keine Grenze, kein Grant; jeder Betriebsschlüssel verweigert ihr `kms:Sign` (`KeinTwin`). Die Prüfwurzel selbst lässt nur Rollen `<installation>-twin-*` des Kontos mit dem Twin-Tag signieren, ein Session-Tag allein genügt nicht.
- **Reihenfolge.** Trust und Policy nennen die ARNs von Cluster und Prüfwurzel: einen Twin erst erklären, wenn beide bestehen.

## Optionale Cell-RDS

[`rds.tf`](rds.tf), [Spec 64](../../docs/specs/64-projektraeume-rechenkapazitaet-anwendungen.md) §1.1 D2, §3.1, §6.2 (`AK-64-18`, `AK-64-22`):

- **Eingabe.** Optionales Objekt `spec.cellRds` in [`infra/installationen/installation.schema.json`](../installationen/installation.schema.json) (`aktiv`, `klasse`, `speicherGb`, `sicherungTage`). Ohne `spec.cellRds`, bei `aktiv: false` oder in einer Wegwerfprobe (`wiederaufbauVon`) plant `rds.tf` null Ressourcen und keine Root-Ausgaben.
- **Vertrag.** Private, verschlüsselte PostgreSQL-16-Instanz (`gp3`, IAM-DB-Authentifizierung, AWS-verwaltetes Master-Passwort ohne Passwort im State, `backup_retention_period >= 7`, Löschschutz für dauerhafte Cells, Task-Tag `fabrik.example.org/task = sp-cell-rds`), gebunden an die privaten Subnetze der Cell und eine eigene Security Group mit TCP-5432-Ingress ausschließlich von der EKS-Cluster-Security-Group und ohne Egress-Regeln; strikt getrennt von der Zentrale-Datenbank (`infra/zentrale/rds/`).

## Optionale EKS-Secret-Verschlüsselung

[`eks.tf`](eks.tf), [Spec 11](../../docs/specs/11-cell-template.md#optionale-eks-secret-verschlüsselung-e13147), Tests in `eks_encryption.tftest.hcl`:

- **Eingabe.** Optionales Objekt `spec.eksSecretsEncryption` in [`infra/installationen/installation.schema.json`](../installationen/installation.schema.json) (`aktiv`, Default `false`). Fehlt das Feld, ist `aktiv: false` oder läuft eine Wegwerfprobe (`wiederaufbauVon`), plant `eks.tf` keinen `encryption_config`-Block (null Drift für bestehende Cells).
- **Vertrag.** Bei `aktiv: true` in einer dauerhaften Cell oder zeitlich begrenzten Probe-Cell ohne `wiederaufbauVon` aktiviert `aws_eks_cluster.cell` Envelope-Verschlüsselung für `resources = ["secrets"]` mit dem bestehenden Zellschlüssel (`local.cell_ebs_key.arn`). `data.aws_iam_policy_document.ebs_key`, `aws_iam_policy.cluster_boundary`, `aws_kms_key.ebs.description` und der Teardown-Pfad (`-exclude=aws_kms_key.ebs`) bleiben unverändert, weil AWS KMS beim `CreateCluster` den Aufrufer über `EnableAccountIAMPermissions` prüft.
