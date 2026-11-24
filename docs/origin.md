# Where the starting material comes from

The first commit of this repository holds existing code, copied unchanged, so that the work starts from what already ran
against AWS. Nothing in it has been planned or applied from this repository. Package ids (A0 to B7) are the work packages
of `docs/SPEC.md` section 8; each is one issue of this repository, filed in that order (A0 is #1, B7 is #14).

## Sources

| Tree here | Source | Commit | Path there |
|---|---|---|---|
| `.gitignore`, `infra/` (except `infra/host/`), `ledger/aws/`, `tools/ausrollen/`, `docs/handover-betrieb-haertung.md` | `factory-iac`, release 1 of the Cell model | `5db1d6ca48c5a9b097927201de7fe8ef658e4483` (2026-11-22), exported from the Factory repository at `f1f037f801918bbad4708d42f6a5408dba120dee` | the same path |
| `docs/release-1/README.md`, `docs/release-1/AGENTS.md` | `factory-iac`, same commit | as above | `README.md`, `AGENTS.md` (the top-level names belong to this repository's own files) |
| `infra/host/chart/` | the Factory repository | `f1f037f801918bbad4708d42f6a5408dba120dee` | `blaupause/cell-host/`, each file at the same path below it |
| `infra/host/chart/vorlagen/basis/images-aus-ecr.yaml` | the Factory repository | same | `infra/basis/images-aus-ecr.yaml` |
| `infra/host/observability/` | the Factory repository | same | `infra/observability/chart/` |

159 files come from the package and 43 from the Factory repository. Every package file had the sha256 that the package's
manifest `paket.json` records for it. Where the specification writes **P** `<path>`, read `<path>` here (`README.md` and
`AGENTS.md` of P are under `docs/release-1/`); **F** `blaupause/cell-host/<path>` is `infra/host/chart/<path>`.

The host chart keeps the paths it had (`vorlagen/addons/karpenter/…`). The target paths of section 4.0 of the
specification (`vorlagen/karpenter/…`) are part of package A3, together with the template changes they need.

## Left out, and why

From the package:

| Left out | Why |
|---|---|
| `infra/bau-ci/`, `infra/build/bau-ci-apply.sh` | CI of the Factory model |
| `infra/hold/`, `infra/fragen/`, `infra/lease/`, `infra/ledger/`, `infra/digest/`, `infra/saat/` | per-Factory stores and jobs of the Factory model |
| `infra/context/memory/`, `infra/factory/owner-memory-schedule/` | memory of the Factory model |
| `infra/fabriken/` | reads the list of Factories from a Cell directory that does not exist here |
| `infra/temporal/rolle.sql`, `infra/temporal/values.yaml` | Temporal belongs to the Factory model; the RDS trust bundle `infra/temporal/rds-ca/eu-central-1-bundle.pem` is kept for the database |
| `infra/spiegel/npm/` | npm mirror for the builds of the Factory's web app |
| `infra/spire/` except `aws/` and `README.md` | seeder scripts and hand-kept SPIRE manifests; SPIRE comes from the project's chart (specification 2.2 item 13) |
| `infra/zentrale/sql/workflow_events.sql`, `infra/zentrale/stand/{keep.py,saat.py,stand.py,stand.schema.json}` | links into the Factory repository; their targets do not exist here |
| `Makefile`, `paket.json`, `docs/factory-iac.svg` | checks of the package tree, its file manifest and its picture; this repository has its own |

Factory-only files inside a kept root (`infra/cell/{twin,evidence,experiment-acceptance,pruefwurzel,ack}.tf`,
`infra/cell-addons/scad_probe.tf`, `infra/zentrale/wurzel/{charter,systeme}.tf`, the Management Plane and Temporal
templates of `infra/zentrale`) are still here: a root is copied whole, and the package that owns the root removes them.

From the Factory repository, of `blaupause/cell-host/`:

| Left out | Why |
|---|---|
| `templates/factory-host.yaml`, `vorlagen/plattform/**`, `vorlagen/workloads/werkstatt-runner/**`, `vorlagen/workloads/basis/{bau-jobs-vorlage,bau-namespaces,fabrik-cell}.yaml` | belong to a Factory, not to a host (specification 4.0, "What stays") |
| `vorlagen/addons/external-secrets/namensraeume/{bau-ci,fabrik-system,stellwerk,werkstatt-runner,eso-probe}.yaml`, `vorlagen/addons/external-secrets/probe.yaml` | secret stores of Factory namespaces |
| `vorlagen/addons/cert-manager/{application,namespace}.yaml` | cert-manager is the EKS add-on of `infra/cell`, one writer |
| `verweise.yaml` | list of links for the render of a Cell directory; names the first Cell |
| `infra/observability/chart/values.yaml`, `infra/observability/chart/values.schema.json` | **each carries a real AWS account number** in its `registry` value; A3 writes both new, with the registry from values |

Kept although section 4.0 replaces them, as the pattern for what replaces them: `vorlagen/addons/spire/*` and
`templates/_spire-server.tpl` (A3, B2), `vorlagen/addons/karpenter/ci.yaml` (A3),
`vorlagen/addons/external-secrets/namensraeume/argocd.yaml` (moves into `infra/cell-addons`, A3).

## Private-data check of the copied tree

- AWS account numbers: `999988887777` (the package's placeholder) in 9 files; `123456789012` (the account of AWS's own
  documentation examples) in `infra/konto/README.md` and `infra/zentrale/README.md`; the real number named above, whose two
  files were left out. Other 12-digit runs are build timestamps of image tags and file times, and a zero UUID.
- Home paths: none with a user name. `$HOME/.local/share/…` and `~/.local/share/…` appear in three READMEs.
- Names of people, e-mail addresses: none.
- Secrets: none. Every `BEGIN CERTIFICATE` and `PRIVATE KEY` hit is a pattern in a check or the public RDS trust bundle.

## What still depends on a Factory checkout

The package's README (`docs/release-1/README.md`, "What the package reads from the Factory repository") lists every read.
This repository must end with none.

| Read in the Factory repository | Files here that still carry it | Removed by |
|---|---|---|
| `stellwerk/kapazitaet.yaml`, `stellwerk/kapazitaet.py` (capacity limits) | `infra/cell/main.tf` line 61 reads the file; the root does not validate without it | A0 |
| `go.mod`, `go.sum` (`go tool crane`) | `infra/spiegel.sh` | A0 |
| `Makefile` of the Factory repository (`ausrollen`, `ausrollen-plan`, `abbauen`, `abbauen-plan`, `spiegel`) | not in the package; `tools/ausrollen/ausserhalb-iac.md` calls the targets | A0 |
| `infra/context/memory`, `infra/fabriken` and the comparison checks of roots that were not copied | `infra/cell-addons/terragrunt.hcl` (dependency), `infra/cell-addons/main.tf` (module `fabriken`), `infra/ausrollen-vergleich.yaml`, `infra/root.hcl` (`exclude_from_copy`) | A0 |
| `infra/spire/bootstrap/` (seeder image) | `infra/cell/eigenbau.tf`, `infra/zellen/check.py`, `infra/zellen/cell.schema.json`, `infra/spire/aws/main.tf`, `infra/host/chart/values.yaml`, `infra/host/chart/vorlagen/addons/spire/grundlage.yaml` | A1 (`infra/cell`, schema), A3 (chart), B2 (`infra/spire/aws`) |
| `infra/build/` (image round: digests of `eigenbau/*` images and the Keycloak provider) | `infra/cell/eigenbau.tf`, `infra/zentrale/eingabe/*.yaml`, `infra/zentrale/wurzel/lesen.tf` (provider jar from the build result), `infra/zentrale/templates/{management-plane,native-*,fleet-client,forgejo-kontext}.yaml`, `infra/external-secrets/` | A1 (repositories), A5 (Zentrale) |
| `tools/cell_host/`, `tools/factory_host/`, `blaupause/cell-host/`, `infra/cell-addons/kontext.py`, `bau_passage.py`, `ontologie/aktionen/`, `blaupause/factories/` (render of the Cell directory) | `infra/cell-addons/cell_host.tf`, `infra/cell-addons/factory-host.json`, `infra/zellen/ruecklesung/`, `infra/host/chart/values.yaml`, `infra/host/chart/values.schema.json`, `tools/ausrollen/ausserhalb-iac.md` | A3 |
| `blaupause/cells/<cell>` and `blaupause/factory-host` on `main` in the Cell's Forgejo | `infra/cell-addons/main.tf` (Application `bootstrap`, ApplicationSet `factory-host`), `infra/forgejo-bau/zell_push.sh` | A3 |
| `tools/organisation/`, `infra/build/eingabe.py` (generated organisation file) | `infra/zentrale/eingabe/organisation/`, `infra/zentrale/wurzel/main.tf` | A5 |
| `extensions/keycloak/package.py` (Keycloak provider) | `infra/zentrale/wurzel/lesen.tf`, `infra/zentrale/templates/keycloak.yaml` | A5 |
| `streams/<stream>/systeme/`, `internal/events/schema.sql`, `tools/stand/*` | `infra/zentrale/wurzel/systeme.tf`, `infra/zentrale/templates/{database,saat,further-factory}.yaml`, `infra/zentrale/sql/` | A5 |
| `infra/temporal/` (role, values) | `infra/zentrale/wurzel/main.tf` lines 393 and 965, `infra/zentrale/templates/temporal-rolle.yaml`, `infra/zentrale/rds/` | A5 |
| `blaupause/factories/<factory>.yaml`, `blaupause/factories/<factory>/charters/`, `cmd/gate-service/` | `infra/zentrale/wurzel/charter.tf`, `infra/zellen/check.py`, `tools/ausrollen/ausserhalb-iac.md` | A5 (root), B7 (order of hand steps) |
| `stellwerk/*.cel.yaml`, `infra/context/lakehouse/` | none: their roots were not copied | – |
