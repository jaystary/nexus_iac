# tools/ausrollen

Was zum Ausrollen und Abbau einer Cell neben den Terragrunt-Einheiten liegt ([Spec 11](../../docs/specs/11-cell-template.md), Abschnitte „Ausrollen einer Cell (E23.321)“, „Vergleich zweier Cells“ und „Abbau einer Cell (E23.321)“). Ausgerollt und abgebaut wird mit `make ausrollen`, `make ausrollen-plan`, `make abbauen-plan` und `make abbauen` (`terragrunt run --all` über die Einheiten, die `infra/root.hcl` einbinden; Entscheidung des Inhabers 18.11.2026). Der frühere Runner `ausrollen.py` mit seiner Liste `infra/ausrollen.yaml` ist gelöscht.

## Zweck

- [`ausserhalb-iac.md`](ausserhalb-iac.md): alles, was noch von Hand oder per Skript außerhalb von IaC geschieht, je mit Ticket, und die geordneten Schritte zwischen den Läufen von `make ausrollen` und beim Abbau, je mit dem genauen Befehl und dem, was er freigibt.
- `vergleich.py`: vergleicht eine ausgerollte Cell nach der Prüfliste `infra/ausrollen-vergleich.yaml` nur lesend mit Cell 01. Eine `tofu`-Prüfung liest den State über die Einheit ihrer Wurzel (`terragrunt run --no-auto-init`), also mit Workspace und Datenordner aus `infra/root.hcl`.

## Start

Mit `AWS_PROFILE=fabrik-admin`, Tunnel der Cell offen (`infra/tunnel.sh <installation>`), Terragrunt nach `infra/README.md` auf `PATH` oder in `TERRAGRUNT`, vorher `make ausrollen-plan INSTALLATION=<installation>` für beide Cells (initialisiert jede Einheit):

```sh
python3 tools/ausrollen/vergleich.py --check
python3 tools/ausrollen/vergleich.py lesen --installation <installation> --out .artifacts/ausrollen/vergleich/<installation>
python3 tools/ausrollen/vergleich.py vergleichen --a <dir-a> --b <dir-b> --out .artifacts/ausrollen/vergleich/ergebnis.json
```

## Konfiguration

- `infra/ausrollen-vergleich.yaml` mit Schema `infra/ausrollen-vergleich.schema.json`: die Prüfungen.
- `infra/installationen/<installation>.yaml` und `infra/konten/<account>.yaml`: Namen, Account, Region und Merkmale der Cell.

## Betrieb in Mode C

Kein Modell im Pfad (Invariante 8): `vergleich.py` ist Python der Standardbibliothek über `kubectl`, die AWS CLI und Terragrunt, nur lesend. Fällt der Cluster oder AWS aus, steht die Prüfung als `nicht-gelesen`, nie als `gleich`.
