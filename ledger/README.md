# Cost ledger

## Purpose

The installation's cost per UTC day, per Stream and board item, and its overhead lines, from the account's hourly CUR 2.0
export with split cost data; the lines of a day sum to the bill (`docs/SPEC.md` 6.12, the workspace layer's SPEC.md
section 9). dbt models on Athena (`ledger/aws` owns the workgroup and the Glue tables), run once a day by `publish.py`.

Taken over from the older platform's ledger: the dbt project (`models/`, `macros/`, `tests/`, `fixtures/`), `publish.py`
and `cloud_run.py` (now per installation, from `eingabe.json`), the manifest preparation of `cmd/cur-manifest` (now
`cloud_run.prepare_manifest`, in the same process), and the image. Dropped: `kosten_psp_tag`, the `spec64_*` macros and
tests, the `payer_*` models, `model_external_estimate`, the tests that mocked AWS (`publish_test.py` and `cloud_run_test.py`
of the old ledger; this repository proves AWS glue by plan and apply). New: `models/stream_bezug.sql`,
`models/kosten_bezug_tag.sql`, `bezug.py`, `tests/statement.sql`, the classification of `models/cur_zeilen.sql` and
`models/kosten_ereignis.sql`, the residual booking of `models/abgleich_tag.sql`.

## Start

- Offline, on fixtures (DuckDB): `make pre-ci` runs `ledger/publish_test.py` and `ledger/sql_test.py` in a virtualenv from
  `requirements-test.txt` (dbt-core 1.11.16, dbt-duckdb 1.11.0, duckdb 2.0.0, hashed; pip 26.3 from the toolchain).
- On the installation: CronJob `kosten/kosten-publisher` (host chart `vorlagen/kosten/publisher.yaml`) runs
  `publish.py /etc/kosten/eingabe.json /arbeit` in the image of `Dockerfile` (`requirements.txt`: dbt-core 1.11.16,
  dbt-athena 1.11.1, hashed). Steps: `tools/ausrollen/ausserhalb-iac.md`, Issue #86.

## Configuration

`eingabe.json` (`eingabe.schema.json`), rendered from the installation manifest: `metadata.name`, `spec.factory`,
`spec.account`, `spec.region`, `spec.natTyp`, the clone URL of `spec.git.declarationRepo`, and `spec.kosten`
(`abbild`, `zeitplan`, optional `curAusschluesse`). At run time the publisher needs: its Pod Identity (role
`<installation>-kosten-publisher` of `ledger/aws`), the bucket `<installation>-<account>-kosten` with the export
`<installation>-kosten` (`infra/cell/kosten.tf`), the workgroup `fabrik-ledger`, Argo CD's read token of the declaration
repository in Secrets Manager (`fabrik/<factory>/<installation>/argocd/argocd-deklaration`), `git`, and the Zentrale's CA.

Writes, per completed UTC day: `kosten/<factory>/<day>.json` (cost per Stream and Task) and
`kosten/<factory>/aufstellung/<day>.json` (the installation statement with `provisional`). In the first 14 days of a month
it rebuilds the previous month too *(proposal)*; a month is final from 14 days after its end.

## Operation in Mode C

Nothing in it calls a model: SQL, Python and git only. A failed run writes nothing and exits 1; the next day's run builds
the month again. A statement whose lines differ from the bill is refused, never written.
