# `nexus_iac` Documentation Index

Central navigation hub for specifications, verification contracts, live proof logs, operational runbooks, and subsystem guides in `nexus_iac`.

## Quick Start by Role

- **Contributing code, charts, or manifests:** read [`../AGENTS.md`](../AGENTS.md) -> [`SPEC.md`](SPEC.md) -> [`testing.md`](testing.md).
- **Rolling out, resetting (non-prod), rotating, or tearing down an installation:** read [`../README.md`](../README.md) -> [`../tools/ausrollen/ausserhalb-iac.md`](../tools/ausrollen/ausserhalb-iac.md) -> [`../tools/ausrollen/README.md`](../tools/ausrollen/README.md#resetting-a-non-prod-installation-reset_nonprod_cellpy) -> [`probe-runs.md`](probe-runs.md).
- **Auditing primary sources and provenance:** read [`verified.md`](verified.md) -> [`origin.md`](origin.md) -> [`gap.md`](gap.md).

## Core Repository Documents

| Document | Scope |
|---|---|
| [`../README.md`](../README.md) | Repository overview, prerequisites, pinned toolchain, all manifest/account `spec` keys, and `Makefile` commands |
| [`../AGENTS.md`](../AGENTS.md) | Engineering rules, AWS/KMS data-loss guardrails, component invariants, pin policies, and PR/commit contract |
| [`SPEC.md`](SPEC.md) | Normative infrastructure specification (decisions, target architecture, host chart, core, `normen`, ledger, live proof, open points) |
| [`testing.md`](testing.md) | Offline `make pre-ci` suite, `.github/workflows/pre-ci.yml` container proofs, live AWS probe proof, and `guard.py` enforcement |
| [`probe-runs.md`](probe-runs.md) | Hand-kept record of live AWS probe bring-ups, checks, faults fixed, and teardowns from 25.11.2026 onward |
| [`verified.md`](verified.md) | Checked primary-source technical facts behind `SPEC.md` (Cilium chaining, vCluster, EKS add-ons, agentgateway, SPIRE, RDS PG18, prefix delegation, pricing) |
| [`origin.md`](origin.md) | Starting material provenance (`factory-iac` release 1), exclusions, and `cell` -> `installation` rename map |
| [`gap.md`](gap.md) | Initial 2026-11-24 gap analysis against the workspace-layer host contract (kept as historical background to `SPEC.md`) |
| [`../tools/ausrollen/ausserhalb-iac.md`](../tools/ausrollen/ausserhalb-iac.md) | Single ordered manual runbook: Pass 1/Pass 2 rollout, Day-2/Pass 3 `schema-pg-rds` enablement (`B3.10`), sleep/wake, secret rotation, backup/restore drills, and teardown |

## Subsystem Guides

### Account, Inputs & Terragrunt Root

- [`../infra/README.md`](../infra/README.md) — shared OpenTofu/Terragrunt layout (`infra/root.hcl`)
- [`../infra/installationen/README.md`](../infra/installationen/README.md) — installation manifest schema and complete field reference
- [`../infra/konto/README.md`](../infra/konto/README.md) — account-level root (`eigen` vs `vorhanden` ownership, state bucket, budget, cost tags, permanent deletion protection; mostly German)

### Host Cluster, Add-ons, Registry & Observability

- [`../infra/cell/README.md`](../infra/cell/README.md) — VPC, private EKS cluster, managed node groups, Karpenter IAM, KMS keys, ECR mirror, S3 storage
- [`../infra/cell-addons/README.md`](../infra/cell-addons/README.md) — Cilium, Argo CD Core, External Secrets Operator, `Application/host`, `Application/installation`, guarded teardown drain
- [`../infra/argocd/README.md`](../infra/argocd/README.md) — pinned Argo CD and Redis runtime image digests (`runtime.json`)
- [`../infra/spiegel/README.md`](../infra/spiegel/README.md) — digest-pinned mirror catalog (`images.txt`), OCI chart packing, CodeBuild mirror copy, age & consumer gates (partially German)
- [`../infra/host/observability/README.md`](../infra/host/observability/README.md) — Mimir with ruler, OTel Collector, Grafana Alloy, `kube-state-metrics`, ceiling alerts

### Zentrale, Database, Secrets & Trust Root

- [`../infra/datenbank/README.md`](../infra/datenbank/README.md) — RDS PostgreSQL 18+ instance, DB bootstrap SQL (`keycloak`, `forgejo`, `kern`, `enterprise` incl. `outbox_worker`, `rule_store`), KMS Ed25519 `kern_signer`, `kern_blobs` S3 Pod Identity
- [`../infra/zentrale/README.md`](../infra/zentrale/README.md) — Zentrale Helm chart (Keycloak with static dark `nexus` login/error/info theme, Forgejo, TLS, DB role hook)
- [`../infra/zentrale/wurzel/README.md`](../infra/zentrale/wurzel/README.md) — OpenTofu root deploying the Zentrale chart and waiting on core/enterprise/rule-store DB Secrets Manager readiness
- [`../infra/zentrale/keycloak/README.md`](../infra/zentrale/keycloak/README.md) — Keycloak 26.8.2 realm, base groups, FGAP v2 controller scoping (`manage` strictly on `ebene2`, `view` on `ebene1`/`ebene2`), and client root (applied via `keycloak_proxy.py`)
- [`../infra/external-secrets/README.md`](../infra/external-secrets/README.md) — per-namespace ESO IAM roles, write-only Secrets Manager key generation, access audit
- [`../infra/forgejo-bau/README.md`](../infra/forgejo-bau/README.md) — Forgejo org, declaration repo, branch protection, technical accounts, and webhook bootstrap/rotation
- [`../infra/forgejo-sicherung/README.md`](../infra/forgejo-sicherung/README.md) — Forgejo DLM snapshots and S3 backup bucket
- [`../infra/spire/README.md`](../infra/spire/README.md) — SPIRE trust root (hardened chart, `rebootstrap_mode = "never"`, hourly DLM backup, upgrade order)

### Workspace Layer Output, Cost Ledger & Off-Host Witness

- [`../infra/installation/README.md`](../infra/installation/README.md) — output-only OpenTofu root rendering `workspaces/v1` `installation.yaml` and `make installation-diff`
- [`../ledger/README.md`](../ledger/README.md) — per-installation daily CUR 2.0 dbt cost ledger, Athena/Glue AWS root (`ledger/aws/`), and DuckDB fixture tests
- [`../infra/witness/README.md`](../infra/witness/README.md) — standalone off-host `kernel-core` replay verifier and KMS C2SP witness (`ECS` / `EKS`, independent state backend)

### Tooling & Repository Guards

- [`../tools/ausrollen/README.md`](../tools/ausrollen/README.md) — rollout/teardown helper tools (`vergleich.py`, `person_check.py`, `stage_enterprise_bundles.py`, `reset_nonprod_cell.py`, `runbook_test.py`, render & OTel validators)
- [`../tools/guard/README.md`](../tools/guard/README.md) — private-data, bound-name, and `docs/testing.md` invariant guard (`guard.py`)
