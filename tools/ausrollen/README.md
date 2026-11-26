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
  FGAP v2 read-only audit, and optional Stream application walk behind `apps-login`; Issue #111). Its 69-check offline
  self-test runs in `make pre-ci`.
- `children.py`, `render_check.py`, `valuesobject.py`, `otelcol_validate.py`, `schluessel_test.py`: the offline render
  checks of `make pre-ci` (`docs/testing.md`).

## Start

With an admin AWS profile, the installation's tunnel open (`infra/tunnel.sh <installation>`), and
`make ausrollen-plan INSTALLATION=<installation>` run first for both installations (it initialises every unit):

```sh
python3 tools/ausrollen/vergleich.py --check
python3 tools/ausrollen/vergleich.py lesen --installation <installation> --out .artifacts/ausrollen/vergleich/<installation>
python3 tools/ausrollen/vergleich.py vergleichen --a <dir-a> --b <dir-b> --out .artifacts/ausrollen/vergleich/ergebnis.json
```

## Configuration

- `infra/ausrollen-vergleich.yaml` with its schema `infra/ausrollen-vergleich.schema.json`: the checks.
- `infra/installationen/<installation>.yaml` and `infra/konten/<account>.yaml`: names, account, region and features of
  the installation.

## Operation without a model

No model is in the path: `vergleich.py` is standard-library Python over `kubectl`, the AWS CLI and Terragrunt, and only
reads. When the cluster or AWS fails, a check stands as `nicht-gelesen`, never as `gleich`.
