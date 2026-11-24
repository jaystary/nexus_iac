# Zentrale-Datenbank (RDS PostgreSQL 16)

Eine kleine Instanz für Event Log und Temporal nach [Spec 10](../../../docs/specs/10-zentrale.md) „Zentrale-Datenbank“. Modul der [Wurzel der Zentrale](../wurzel/README.md), nicht in `module.cell`; ob es die Instanz gibt und wie groß sie ist, steht in der Eingabe `infra/zentrale/eingabe/<installation>.yaml` (`rds`). Netz und Cluster-Security-Group werden über die Tags der Cell gefunden, nie über IDs.

**Legt an:** DB-Subnetzgruppe aus den privaten Subnetzen, eine Security Group (5432 nur von der EKS-Cluster-Security-Group), Instanz der Klasse aus der Eingabe, Single-AZ, gp3, verschlüsselt mit dem AWS-verwalteten Key, nicht öffentlich, Master-Passwort nur in Secrets Manager. Destroy hinterlässt einen Final Snapshot `<installation>-zentrale-final-<Anlagezeit>`. Deletion Protection ist nur in einer Wiederaufbau-Cell (`spec.wiederaufbauVon`) aus.

## Start und Abbau

Über die Wurzel (`infra/zentrale/wurzel/terragrunt.hcl`). Vor dem Abbau der Cell wird die Wurzel zerstört, denn die Subnetzgruppe hält die VPC fest ([Spec 11](../../../docs/specs/11-cell-template.md)). Danach:

```bash
aws rds describe-db-snapshots --db-snapshot-identifier "<final_snapshot aus tofu output>" --query 'DBSnapshots[0].Status'   # erwartet: "available"
aws rds describe-db-subnet-groups --db-subnet-group-name <installation>-zentrale   # erwartet: DBSubnetGroupNotFoundFault
```

## Datenbanken anlegen

`bootstrap.sql` legt als RDS-Master die Rollen `temporal`, `context_owner`, `context_writer`, `context_reader`, `sicherung` (neu immer `NOLOGIN`), die Datenbanken `temporal`, `temporal_visibility`, `:factory_db` (Standard `factory_pilot_context`, für eine andere Factory `-v factory_db=factory_<factory>_context`) und die Erweiterungen `btree_gin` und `vector` an; ein zweiter Lauf ändert nichts. Root führt es mit `psql -X -d "host=<Adresse> … user=fabrik_admin dbname=postgres sslmode=verify-full sslrootcert=<RDS-CA der Region>" [-v factory_db=factory_<factory>_context] -f bootstrap.sql` in einem einmaligen Pod aus, das Master-Passwort aus dem Secret der Instanz nur über stdin und `PGPASSFILE` im Speicher des Pods. Ein Pod in `zentrale` ohne eigene Freigabe in den DNS-Policies von `kube-system` löst keine Namen auf; er verbindet sich mit `hostaddr` aus einem frischen Readback und prüft das Zertifikat gegen `host`. Lauf in Cell 01: [Prüfbericht](../../../docs/specs/00-pruefbericht.md) (E5.2c).

## Prüfung

`bash infra/zentrale/rds/verify-tofu.sh`: Literal-Suche, `tofu test` im Plan-Modus mit Mock-Provider (Wiederaufbau-Cell und behaltene Cell, Klasse außerhalb des Schemas abgelehnt).

## Mode C

Kein Modell beteiligt. Die Datenbank hängt an keinem Modus.
