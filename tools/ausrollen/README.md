# tools/ausrollen

What lies beside the Terragrunt units for rolling an installation out and tearing it down. Roll-out and teardown are
`make ausrollen`, `make ausrollen-plan`, `make abbauen-plan` and `make abbauen` (one `terragrunt run --all` over the
units that include `infra/root.hcl`).

## Purpose

- [`ausserhalb-iac.md`](ausserhalb-iac.md): every step a person takes outside OpenTofu, in order, each with its exact
  command and the check after it.
- `runbook_test.py`: checks that every `make <target>` of `ausserhalb-iac.md` is a Makefile target and every repository
  path in its commands exists. It runs in `make pre-ci`.
- `vergleich.py`: compares a rolled-out installation read-only with another by the list `infra/ausrollen-vergleich.yaml`.
  A `tofu` check reads a unit's state through Terragrunt (`terragrunt run --no-auto-init`), so with the workspace and
  data directory of `infra/root.hcl`.
- `person_check.py` (+ `person_check_test.py`, `person_check_app.yaml`): synthetic person login check through the entry
  gateway (connect page, PKCE S256 login at Keycloak, kubeconfig secret scan, Stream API access/refusal, optional lead
  FGAP v2 read-only audit, and optional Stream application walk behind `apps-login`; Issue #111). Its 84-check offline
  self-test (`--selftest`) and 11-test unit suite (`person_check_test.py`) run in `make pre-ci`.
- `stage_enterprise_bundles.py` (+ `stage_enterprise_bundles_test.py`): read-only ConfigMap renderer and
  `--verify-manifest` checker for pin-gated Wave-2 `schema-pg-adapter sync-bundles` (renders `schemaConfigMap` and
  `catalogConfigMap` for Server-Side Apply under the 900 KiB etcd safety margin, checks `catalogs[]` +
  `entities[declarativeSync == true]` parity and NFC-normalized keys, and skips `catalogConfigMap` on 0-dataset
  fixtures; never mutates cluster state itself).
- `reset_nonprod_cell.py` (+ `reset_nonprod_cell_test.py`): triple-gated non-production (`spec.typ: bau|exp` +
  `spec.datenklasse: synthetisch` + an end date in `spec.lebensdauer`, or explicit `spec.nonprod.allowCellReset: true`
  when `spec.lebensdauer: dauerhaft`), and pin-gated on `kernel-contract/PIN.json` `kernelGeneration: true`, cell
  generation & reset CLI (read-only `--dry-run` by default; executing requires
  `--execute --confirm-installation <name> --kube-context <context> --phase {prepare,reconcile} --next-generation gen-NNNN`
  enforcing step-by-one monotonicity, ephemeral namespace-`zentrale` DB drop/re-bootstrap of `kern` and `enterprise`
  only, and Keycloak session logout + synthetic non-platform pruning while never touching Forgejo, `keycloak`/`forgejo`/
  `rule_store` DBs, or OpenTofu-managed realm objects).
- `children.py`, `render_check.py`, `valuesobject.py`, `otelcol_validate.py`, `otelcol_validate_test.py`,
  `schluessel_test.py`: the offline render and KMS-exclusion checks of `make pre-ci` (`docs/testing.md`).

## Start

With an admin AWS profile, the installation's tunnel open (`infra/tunnel.sh <installation>`), and
`make ausrollen-plan INSTALLATION=<installation>` run first for both installations (it initialises every unit):

```sh
python3 tools/ausrollen/vergleich.py --check
python3 tools/ausrollen/vergleich.py lesen --installation <installation> --out .artifacts/ausrollen/vergleich/<installation>
python3 tools/ausrollen/vergleich.py vergleichen --a <dir-a> --b <dir-b> --out .artifacts/ausrollen/vergleich/ergebnis.json
```

### Resetting a non-prod installation (`reset_nonprod_cell.py`)

Resets only the `kern` and `enterprise` databases, revokes Keycloak sessions, and prunes non-platform Stream subgroups on a synthetic `bau`/`exp` installation while preserving Forgejo, `keycloak`/`forgejo`/`rule_store`, OpenTofu-managed realm objects, human users, and KMS keys. Full safety gates, optional pre-reset group snapshot, recovery rules, and verification checks live in [`ausserhalb-iac.md`](ausserhalb-iac.md#resetting-a-non-prod-installation-issue-175).

With the SSM tunnel (`bash infra/tunnel.sh <installation>`) open and `<gen-NNNN>` set to `+1` above the current generation (`<unset> -> gen-0001 -> gen-0002`):

```sh
# 1. Dry-run plan (read-only default)
python3 tools/ausrollen/reset_nonprod_cell.py \
  --manifest infra/installationen/<installation>.yaml \
  --next-generation <gen-NNNN> \
  --kube-context <installation>

# 2. Phase 1 (prepare): with keycloak_proxy.py listening on <port>
HTTPS_PROXY=http://127.0.0.1:<port> python3 tools/ausrollen/reset_nonprod_cell.py \
  --manifest infra/installationen/<installation>.yaml \
  --next-generation <gen-NNNN> \
  --execute --phase prepare \
  --confirm-installation <installation> \
  --kube-context <installation>

# 3. Set spec.core.generation: "<gen-NNNN>" in infra/installationen/<installation>.yaml, then:
python3 infra/installationen/check.py
TG_FILTER=./infra/cell-addons make ausrollen-plan INSTALLATION=<installation>
TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION=<installation>

# 4. Phase 2 (reconcile)
python3 tools/ausrollen/reset_nonprod_cell.py \
  --manifest infra/installationen/<installation>.yaml \
  --next-generation <gen-NNNN> \
  --execute --phase reconcile \
  --confirm-installation <installation> \
  --kube-context <installation>
```

After Step 4, confirm zero leftover `nonprod-db-reset` resources in `zentrale`, all Argo CD Applications `Synced/Healthy`, `make installation-diff INSTALLATION=<installation>` exit `0`, and re-attach human operators to any recreated non-platform `/{factory}/{stream}/<role>` subgroups.

## Configuration

- `infra/ausrollen-vergleich.yaml` with its schema `infra/ausrollen-vergleich.schema.json`: the checks.
- `infra/installationen/<installation>.yaml` and `infra/konten/<account>.yaml`: names, account, region and features of
  the installation.

## Operation without a model

No model is in the path: `vergleich.py` and `stage_enterprise_bundles.py` are strictly read-only Python tools (when the
cluster or AWS fails, a `vergleich.py` check stands as `nicht-gelesen`, never as `gleich`), and `reset_nonprod_cell.py`
is read-only `--dry-run` by default unless explicitly invoked with `--execute` under its triple-gated (`bau|exp`,
`synthetisch`, end date or `allowCellReset: true`) and `kernelGeneration: true` guards.
