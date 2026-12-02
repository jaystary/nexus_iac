# Cost ledger

## Purpose

The installation's cost per UTC day, per Stream and board item, and its overhead lines, from the installation's own hourly
CUR 2.0 export with split cost data; the lines of a day sum to the bill (`docs/SPEC.md` 6.12, the workspace layer's SPEC.md
section 9). "The bill" is this installation's tagged lines of the export (`fabrik.example.org/installation` or
`aws:eks:cluster-name` equal to the installation); tax, support and the untagged lines of the account are outside it. dbt
models on Athena (`ledger/aws` owns the workgroup and the Glue tables), run once a day by `publish.py`.

Every object of the ledger is the installation's own and exists exactly when its manifest sets `spec.kosten`, in an account
of ours and in one of another owner alike: export and bucket `<installation>-<account>-kosten` and the image repository
`spiegel/nexus-iac/kosten-publisher` (`infra/cell`), workgroup `<installation>-kosten`, Glue databases
`<installation>_kosten_roh` and `<installation>_kosten` (`-` becomes `_`), and the publisher's role, boundary and Pod
Identity (`ledger/aws`). `cloud_run.configure` derives the same names from `eingabe.json`.

Teardown: a throw-away installation's `make abbauen` destroys `ledger/aws` (the workgroup with its query history, both Glue
databases with every table and view in them, the role and the Pod Identity) and then `infra/cell`'s export and bucket
(`force_destroy`: delivered bills, day files and statements go with it). Nothing of it needs a hand step or a state step.
A permanent installation is never torn down (`infra/root.hcl` `prevent_destroy`). The cost tag keys belong to
`infra/konto`, which no teardown runs; they stay, like state and keys.

Taken over from the older platform's ledger: the dbt project (`models/`, `macros/`, `tests/`, `fixtures/`), `publish.py`
and `cloud_run.py` (now per installation, from `eingabe.json`), the manifest preparation of `cmd/cur-manifest` (now
`cloud_run.prepare_manifest`, in the same process), and the image. Dropped: `kosten_psp_tag`, the `spec64_*` macros and
tests, the `payer_*` models, `model_external_estimate`, the tests that mocked AWS (`publish_test.py` and `cloud_run_test.py`
of the old ledger; this repository proves AWS glue by plan and apply). New: `models/stream_bezug.sql`,
`models/kosten_bezug_tag.sql`, `bezug.py`, `tests/statement.sql`, the classification of `models/cur_zeilen.sql` and
`models/kosten_ereignis.sql`, the residual booking of `models/abgleich_tag.sql`.

## Start

- Offline, on fixtures (DuckDB): `make pre-ci` runs `ledger/publish_test.py`, `ledger/api_server_test.py`, and `ledger/sql_test.py` in a virtualenv from
  `requirements-test.txt` (dbt-core 1.11.16, dbt-duckdb 1.11.0, duckdb 2.0.0, hashed; pip 26.3 from the toolchain).
- On the installation: CronJob `kosten/kosten-publisher` (host chart `vorlagen/kosten/publisher.yaml`) runs
  `publish.py /etc/kosten/eingabe.json /arbeit` in the image of `Dockerfile` (`requirements.txt`: dbt-core 1.11.16,
  dbt-athena 1.11.1, hashed). Steps: `tools/ausrollen/ausserhalb-iac.md`, Issue #86.
- Optional read-only cost reader (`spec.kosten.api.enabled: true`): Deployment `kosten/kosten-api` (host chart
  `vorlagen/kosten/api.yaml`) runs `api_server.py` from the same `kosten-publisher` image with a separate read-only Pod
  Identity (`<installation>-kosten-api` in `ledger/aws/main.tf`, strictly `s3:GetObject`/`s3:ListBucket` under
  `kosten/<factory>/*` + `s3:GetBucketLocation`), serving `/v1/kosten/meta` and `/v1/kosten/days` over reloading TLS 1.3
  SPIFFE mTLS (`:8443`) to the declared Stream via `installation.core.hostServices`, plus plain HTTP probes on `:8081`.

## Configuration

`eingabe.json` (`eingabe.schema.json`), rendered from the installation manifest: `metadata.name`, `spec.factory`,
`spec.account`, `spec.region`, `spec.natTyp`, the clone URL of `spec.git.declarationRepo`, and `spec.kosten`
(`abbild`, `zeitplan`, optional `curAusschluesse`, `waehrung`, `wechselkurs`, `preise`, `providerRechnungen`). At run
time the publisher needs: its Pod Identity (role `<installation>-kosten-publisher` of `ledger/aws`), the bucket
`<installation>-<account>-kosten` with the export `<installation>-kosten` (`infra/cell/kosten.tf`), the workgroup
`<installation>-kosten`, Argo CD's read token of the declaration repository in Secrets Manager
(`fabrik/<factory>/<installation>/argocd/argocd-deklaration`), `git`, the Zentrale's CA, and its narrow Kubernetes
`Role/kosten-publisher-spend` for `ConfigMap/kosten/workspace-epic-spend`.

Writes, per completed UTC day: `kosten/<factory>/<day>.json` (cost per Stream and Task),
`kosten/<factory>/aufstellung/<day>.json` (the installation statement with `provisional` and gateway `modell_kosten`),
and `kosten/<factory>/aufstellung/workspace-cost-statement/<day>.json` (`workspace-cost-statement/v1` daily epic rows
in `ROUND_HALF_UP` integer cents across `compute`, `volumes`, `snapshots`, `model`, zero person/PSP fields). Writes per
billing month: `kosten/<factory>/aufstellung/mtd/<month>.json` (`workspace-epic-spend/v1`, exact integer sum of daily
statements, starting at `epics: []` on UTC day 1 before the first bill), and upserts the current UTC month's
`workspace-epic-spend/v1` into `ConfigMap/kosten/workspace-epic-spend` (`data["mtd.json"]`) so `workspace-controller`
reads MTD epic spend without cloud credentials. In the first 14 days of a month *(proposal)* it rebuilds the previous
month too; a month is final from 14 days after its end.

## Operation in Mode C

Nothing in it calls a model: SQL, Python and git only. Each month of a run is built on its own: a failed month writes
nothing and the run goes on with the next, then exits 1; the next day's run builds the failed month again. A commit of the
declaration repository that cannot be read is logged with its id and books its Streams as `unreferenced`. A statement whose lines differ from the bill is refused, never written.
