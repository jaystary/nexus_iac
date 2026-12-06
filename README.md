# nexus_iac

Infrastructure as code for one **installation** of the Nexus workspace platform on AWS.

An installation is a single EKS host cluster (AWS region from `spec.region`; the live probe uses `eu-central-1`) with its complete operational base:

- **Platform base:** identity (Keycloak with the static dark Nexus login and error theme), Git (Forgejo), GitOps delivery (Argo CD), container and chart registry (ECR mirror), workload trust root (SPIRE), secret federation (External Secrets Operator), entry gateway (AgentGateway + `oauth2-proxy` with dark error recovery), and observability (Mimir, OpenTelemetry).
- **Workspace layer:** `nexus-workspaces` runs Streams on the host as isolated virtual clusters (`vCluster`) and reconciles Connect Portal, Stream gateways, and boundary policies from the installation's Forgejo declaration repository.
- **Optional core (`spec.core`):** core gateway, `nexus_v2` kernel (`kern` RDS database), W1 `schema-pg-rds` binding adapters (`enterprise` RDS database), non-stream schedulers, PgBouncer poolers, and the `rule_store` database. Omitting `spec.core` renders none of it.
- **Optional host components & ledger:** deployable host components (`spec.components.normen` for the normative rule store, API, seed, and zero-egress intake) and the per-installation daily CUR 2.0 cost ledger (`spec.kosten`, [`ledger/`](ledger/README.md)).
- **Optional off-host witness ([`infra/witness/`](infra/witness/README.md)):** standalone Terragrunt/OpenTofu unit and Helm chart for an independent replay verifier and KMS-backed C2SP witness (`ECS` or independent `EKS`).

Hard isolation between tenants or environments is a second installation.

## Documentation

| Document | Purpose |
|---|---|
| [`docs/README.md`](docs/README.md) | Full documentation index across core specs, runbooks, and subsystem READMEs |
| [`AGENTS.md`](AGENTS.md) | Engineering, architecture, data-loss, pin, and review guardrails |
| [`docs/SPEC.md`](docs/SPEC.md) | Normative infrastructure specification (architecture, inputs, live proof, open points) |
| [`docs/testing.md`](docs/testing.md) | Offline `make pre-ci` suite, CI container proofs, and live AWS probe contract |
| [`docs/probe-runs.md`](docs/probe-runs.md) | Record of live AWS probe bring-ups, checks, and teardowns |
| [`tools/ausrollen/ausserhalb-iac.md`](tools/ausrollen/ausserhalb-iac.md) | Ordered manual runbook for rollout, Pass 3 adapter enablement, non-prod cell reset, drills, and teardown |
| [`docs/verified.md`](docs/verified.md) / [`docs/origin.md`](docs/origin.md) | Checked primary-source technical facts and starting-material provenance |

## Status

- Probe installations have been brought up cleanly from `main` and verified live against AWS with zero drift (`make installation-diff` exit `0`); throwaway probes are torn down to an empty inventory, while runs that intentionally stayed up are marked as such in [`docs/probe-runs.md`](docs/probe-runs.md) (from 25.11.2026 onward).
- Every OpenTofu root, Terragrunt unit, Helm chart, schema, and guard validates offline via `make pre-ci` ([`docs/testing.md`](docs/testing.md)), and CI additionally runs live ephemeral PG18 and `agentgateway` v1.7.0 container proofs ([`.github/workflows/pre-ci.yml`](.github/workflows/pre-ci.yml)).
- The core stack (`spec.core`), host components (`spec.components`), and cost ledger (`spec.kosten`) are strictly opt-in: omitting any block renders zero objects for it.
- Background on the starting material, what was left out, and the rename from `cell` to `installation` is in [`docs/origin.md`](docs/origin.md). Checked primary-source facts behind the specification are in [`docs/verified.md`](docs/verified.md). German identifiers from the starting material remain unchanged; [`infra/konto/README.md`](infra/konto/README.md) is mostly German and [`infra/spiegel/README.md`](infra/spiegel/README.md) is partially German (while [`infra/installationen/README.md`](infra/installationen/README.md) is in English).

## Prerequisites

- An AWS account with an admin identity and the account's OpenTofu state bucket (`spec.stateBucket` in the account file).
- On the machine running rollouts or offline checks: Python 3 (plus Python 3.12 or 3.13 for the `ledger` dbt fixture venv in `make pre-ci`, or set `LEDGER_PYTHON`), `make`, `git`, AWS CLI v2 with the Session Manager plugin (for `infra/tunnel.sh`), `jq`, `curl`, `openssl`, and `docker` with `buildx` (for building layer images, runbook A6.1). These host tools are not pinned here.
- Network access for the first `make toolchain`, which downloads the pinned tools in [`tools/toolchain/versions.json`](tools/toolchain/versions.json) into `$HOME/.cache/nexus_iac`, verifying every archive against its pinned SHA-256 digest:

  | Tool | Version |
  |---|---|
  | OpenTofu | 1.12.12 |
  | Terragrunt | 1.2.1 |
  | Helm | 4.0.4 |
  | kubectl | 1.37.1 |
  | crane | 0.22.1 |
  | jv | 6.0.3 |
  | otelcol-contrib | 0.164.0 |
  | PyYAML | 6.0.4 |
  | pip | 26.3 |

- A checkout of `nexus-workspaces` at the commit pinned in [`infra/installation/schema/PIN.json`](infra/installation/schema/PIN.json) (`b7dbe6f`); with `spec.core`, a checkout of `nexus_v2` at the commit pinned in [`infra/host/chart/ci/kernel-contract/PIN.json`](infra/host/chart/ci/kernel-contract/PIN.json) (`0.2.17-f029db9`, runbook block B6.1).

## Rollout and Teardown

Every manual step lives in one runbook: [`tools/ausrollen/ausserhalb-iac.md`](tools/ausrollen/ausserhalb-iac.md). Its table **Order of an installation** takes an empty account to a ready installation ([`docs/SPEC.md` section 3](docs/SPEC.md#3-target-picture)) in ordered steps (`infra/cell` -> `make spiegel` -> Pass 1 base units and Zentrale -> Pass 2 workspace layer and optional kernel -> Streams, plus optional Day-2/Pass 3 5-step `schema-pg-rds` adapter enablement with `charts/adapter` as sole namespace writer, runbook `B3.10`), each with its exact command and verification check. Its table **Teardown of an installation** takes a disposable installation back down to an empty inventory, and **Resetting a non-prod installation** ([`tools/ausrollen/README.md`](tools/ausrollen/README.md#resetting-a-non-prod-installation-reset_nonprod_cellpy)) resets `kern` and `enterprise` cleanly to the next monotonic generation (`gen-NNNN`) on synthetic `bau`/`exp` installations without touching Forgejo, Keycloak, or workspaces. Everything else is declared in `infra/` and applied by `make ausrollen`.

| Command | What it does |
|---|---|
| `make toolchain` | Fetches the pinned tools into `$HOME/.cache/nexus_iac`; fails if any cached binary hash changes. |
| `make pre-ci` | Runs the complete offline check suite ([`docs/testing.md`](docs/testing.md)): repository guard, input schema and semantic lints, `tofu validate` and `tofu test` for every root, Terragrunt renders, Helm chart renders against committed goldens, mirror and access-rule tests, ledger SQL/fixture tests, and runbook consistency checks. |
| `make host-golden` | Rewrites the committed `infra/host/chart/ci/{nordwind,core}-golden.yaml` renders after an intentional host chart or example input change. |
| `make ausrollen-plan INSTALLATION=<name>` / `make ausrollen INSTALLATION=<name>` | Runs one `terragrunt run --all` plan or apply over every installation unit (`TG_FILTER=./infra/<root>` narrows to one root). Setting `KEYCLOAK_PROXY=http://127.0.0.1:<port>` (runbook step 7) includes `infra/zentrale/keycloak` and `infra/installation`; omitting it excludes both. |
| `make abbauen-plan INSTALLATION=<name>` / `make abbauen INSTALLATION=<name>` | Runs the guarded teardown plan or destroy, requiring `KEYCLOAK_PROXY=http://127.0.0.1:<port>` so `infra/zentrale/keycloak` cleans up first. Permanent and sleeping installations are refused (`prevent_destroy`). |
| `make spiegel INSTALLATION=<name>` | Pushes non-OCI charts from `infra/spiegel/images.txt` plus this checkout's host and observability charts into the installation's ECR, prints the chart digests, starts the `infra/cell` CodeBuild mirror project to copy catalog images inside AWS, and prints its log. |
| `make installation-diff INSTALLATION=<name>` | Compares a fresh render of `installation.yaml` against `origin/main:installation.yaml` of the declaration repository clone (read-only; optional `DECL_REPO=<path>`). |

> **Off-host witness:** [`infra/witness/`](infra/witness/README.md) uses its own state backend (`WITNESS_STATE_BUCKET` / `WITNESS_STATE_REGION`), never includes `infra/root.hcl`, and is excluded from `make ausrollen` / `make abbauen` unless `WITNESS_DEPLOY=1`.

## Configuration

Every installation setting comes from a schema-validated input file; no installation, account, Factory, or Stream name is hardcoded. The committed examples are `nordwind`, `harbor`, and `witness-north` in the placeholder account `999988887777`. **Git ignores every other manifest, account file, and root input** (`.gitignore`) so real installation inputs stay solely on the operator's machine.

| File | Schema and validation |
|---|---|
| `infra/installationen/<installation>.yaml` | [`installation.schema.json`](infra/installationen/installation.schema.json), `python3 infra/installationen/check.py` (field reference in [`infra/installationen/README.md`](infra/installationen/README.md)) |
| `infra/konten/<account>.yaml` | [`konto.schema.json`](infra/konten/konto.schema.json), `python3 infra/konten/check.py` (account root docs in [`infra/konto/README.md`](infra/konto/README.md)) |
| `infra/external-secrets/eingabe/<installation>.yaml` | [`external-secrets.schema.json`](infra/external-secrets/eingabe/external-secrets.schema.json) ([`infra/external-secrets/README.md`](infra/external-secrets/README.md)) |
| `infra/zentrale/eingabe/<installation>.yaml` | [`zentrale.schema.json`](infra/zentrale/eingabe/zentrale.schema.json) ([`infra/zentrale/README.md`](infra/zentrale/README.md)) |
| `infra/witness/eingabe/<witness>.yaml` | [`witness.schema.json`](infra/witness/witness.schema.json), `python3 infra/witness/check.py` ([`infra/witness/README.md`](infra/witness/README.md)) |

### Installation manifest (`spec` keys, required marked \*)

| Key | What it configures |
|---|---|
| `typ`\* | Installation tier: `bau`, `exp`, or `prod`. |
| `account`\*, `region`\* | Twelve-digit AWS account ID (as text) and AWS region; OpenTofu refuses any mismatch. |
| `factory`\* | The installation's single Factory identifier, propagated to `installation.yaml`. |
| `lebensdauer`\* | `dauerhaft` (permanent) or an end date after which only teardown is permitted. |
| `groesse`\* | Capacity class (`XS` is currently implemented). |
| `kubernetes`\* | EKS Kubernetes minor version, node AMI release, and managed EKS add-ons. |
| `knoten`\* | Compute pools beyond system nodes: `steuerung`, Karpenter `shared` and `sandboxed` pools, and `podPidsLimit`. |
| `systemKnoten`, `natTyp` | System node count and NAT instance type. |
| `netz`\* | VPC and service CIDRs and CNI configuration. |
| `zugang`\* | Cluster admins (`admins`, `breakGlassRole`) and local tunnel / Keycloak proxy ports. |
| `workspaces`\* | Workspace layer: controller image and chart pins, `labelPrefix`, `installationReady`, Connect Portal, capacities, sizes, data classes, snapshots, budgets, and runtimes. |
| `registry`, `ecrHistorie` | Own ECR repositories or another installation's registry mirror, path prefix, and image retention count. |
| `host` | Version and digest of the host chart (`0.1.53`) and observability chart (`0.1.7`) in the installation's ECR. |
| `datenbank` | Zentrale RDS PostgreSQL instance: class, version (`18+` required for `schema-pg-rds` and `rule_store`), storage, `gp3Iops`, `multiAz` (default `true` on `prod`), backup retention, and restore endpoint override. |
| `identity` | Keycloak realm, group claim and scheme, controller client, stream declarations, and synthetic probe user. |
| `eintritt`, `git` | Entry domains (`domain`, `appDomain`, `identityHost`), optional `mcp` entry/intake-broker routing, and Forgejo declaration repository and status context. |
| `trustDomain`, `spireSchluessel` | SPIFFE trust domain and SPIRE key storage backend. |
| `grundlageVorForgejo` | Installs cert-manager and `gp3` storage class ahead of Forgejo without Argo CD (required for new installations). |
| `verschluesselung`, `eksSecretsEncryption` | Shared or per-root KMS keys; opt-in KMS envelope encryption for Kubernetes Secrets. |
| `observability` | Optional Alertmanager receiver (`alertReceiver`, `alertReceiverTargetPort`) for Mimir's ruler. |
| `argocd` | Argo CD reconciliation interval and jitter. |
| `core` | Optional core stack: core gateway, kernel (`kernelChart`, `kernelImage`, `kernelReady`, sealed at `nexus_v2` `0.2.17-f029db9`), signer (`signer.kms: true` required on `prod`), trust keys, optional non-prod `simMode` and monotonic `generation` (`^gen-[0-9]{4}$` excluding `gen-0000`, restricted to standalone `bau`/`exp` + `datenklasse: synthetisch` + `PIN.json` `kernelGeneration: true`), W1 `schema-pg-rds` adapters (with pin-gated single-container Wave-2 `sync-bundles` via `catalogConfigMap` without `catalogFile`, `adapterSyncBundles: true`), non-stream schedulers, PgBouncer, `ruleStore`, and witness metadata. Absent renders zero core objects. |
| `nonprod` | Optional non-production lifecycle block (`nonprod.allowCellReset`, boolean, default `false`): strictly limited to standalone `bau`/`exp` installations (refused on `prod` and disposable rebuilds `wiederaufbauVon`), requires `datenklasse: synthetisch` when `true`, and authorizes bounded cell resets via `tools/ausrollen/reset_nonprod_cell.py` on permanent (`lebensdauer: dauerhaft`) non-prod installations (synthetic `bau`/`exp` installations with an end date can be reset without it). Absent renders zero objects. |
| `components` | Optional deployable host components surfaced in Werkbank and Connect Portal (`components.normen` for API, `enterpriseBinding` ConfigMap, seed with optional primary corpus & baseline contracts, governance with optional `proverTools` & Hold-4 callbacks, and zero-egress intake). Absent renders zero objects. |
| `kosten` | Optional per-installation daily CUR 2.0 cost ledger (`kosten-publisher` CronJob, Athena workgroup, Glue databases, and publisher Pod Identity). Absent renders none. |
| `datenklasse`\*, `connectivity`\* | Maximum data classification the installation may hold and its external connectivity tier. |
| `budgetDeckel`\* | Installation monthly cost cap. |
| `namen`, `betrieb`, `ausgerollt`, `wiederaufbauVon`, `template` | Account-wide naming prefix; `wach` or `schlaf` operating mode; rollout marker; permanent source installation for a disposable rebuild; template pin. |

### Account manifest (`spec` keys, required marked \*)

| Key | What it configures |
|---|---|
| `kontoObjekte`\* | Ownership of account-wide objects: `eigen` (`infra/konto` manages them) or `vorhanden` (managed externally; `infra/konto` writes only cost allocation tag keys when configured). |
| `region`\*, `stateBucket`\* | Home AWS region and S3 state bucket shared by every OpenTofu root. |
| `kapazitaet`\* | Compute ceiling one installation may provision, enforced by `infra/cell/kapazitaet`. |
| `kontoweiteInstallation` | The single permanent installation that owns account-wide objects. |
| `quote`, `budgetDeckel`, `costAllocationTags`, `costAllocationTagsInstallation`, `scad` | Expected vCPU quotas, account monthly budget alarm, nine cost allocation tag keys (and their owning installation), and EKS split cost allocation data. |
| `loeschschutzAufgehoben` | Permanent installations whose deletion guard has been explicitly lifted by the owner. |

## Cost

While a probe installation runs ([`docs/SPEC.md` section 9](docs/SPEC.md#9-the-live-proof)), hourly infrastructure consists of the EKS control plane, nodes (`t4g.large` ×2 and `t4g.medium` ×1), the NAT instance (`t4g.nano`) with its public IPv4 address, and RDS (`db.t4g.micro` with 20 GiB), plus EBS volumes and snapshots, Secrets Manager secrets, KMS keys, and ECR storage. The hourly compute, IPv4, and database items total 0.32 USD/hour (7.70 USD/24 hours) at on-demand prices in `eu-central-1`; storage, snapshots, secrets, keys, and data transfer are additional *(unverified)*. After teardown, the empty OpenTofu state objects stay; KMS keys stay until the coordinator schedules them for deletion on the owner's explicit go (runbook Teardown step 7) and their 7-day pending window expires.

## Deterministic Operation

Every operational change is a declarative input update and deterministic apply ([`docs/SPEC.md` section 7](docs/SPEC.md#7-operating-the-installation-without-a-model)):

- **Release:** bump a digest pin in [`infra/spiegel/images.txt`](infra/spiegel/images.txt), [`infra/argocd/runtime.json`](infra/argocd/runtime.json), or a chart/manifest input, then run `make spiegel` and `make ausrollen`; Argo CD reconciles strictly by digest.
- **Rollback:** restore the prior version and digest in the input and run the same two commands.
- **Database restore & credential rotation:** RDS point-in-time recovery (via `spec.datenbank.endpunkt`) and zero-downtime password/key rotation follow runbook blocks B1–B3 ([`tools/ausrollen/ausserhalb-iac.md`](tools/ausrollen/ausserhalb-iac.md)).
- **Scaling:** Karpenter `NodePool` caps, node group sizes in the manifest, and Stream declarations in Forgejo.

None of these procedures requires an AI model at runtime.

## Layout

```text
AGENTS.md                    Engineering, architecture, data-loss, and review rules
docs/README.md               Documentation index and cross-repo/subsystem navigation
docs/SPEC.md                 Normative infrastructure specification
docs/testing.md              Offline check suite, CI proofs, and live proof contract
docs/probe-runs.md           Record of live AWS probe bring-ups and teardowns
docs/verified.md             Primary-source technical facts behind SPEC.md
docs/gap.md                  Initial gap analysis
docs/origin.md               Starting material provenance and cell -> installation rename
infra/root.hcl               Shared Terragrunt configuration
infra/installationen/        Installation manifests, schema, and semantic lint
infra/konten/                Account manifests, schema, and lint
infra/konto/                 Account-wide resources (state bucket, budget, cost tags)
infra/cell/                  VPC, EKS, Karpenter pools, KMS keys, ECR mirror, S3 storage
infra/cell-addons/           Cilium, Argo CD, External Secrets, host Application
infra/argocd/                Pinned Argo CD and Redis runtime image digests
infra/host/chart/            Host Helm chart (gateway, core, adapters, normen, budgets)
infra/host/observability/    Observability chart (Mimir, OpenTelemetry, alerts)
infra/datenbank/             Zentrale RDS PostgreSQL instance and DB bootstrap SQL
infra/zentrale/              Keycloak (with static dark Nexus theme) and Forgejo chart, root, and realm
infra/installation/          Output-only root rendering installation.yaml
infra/spiegel/               Mirrored image/chart catalog (by digest) and CodeBuild copy step
infra/external-secrets/      Per-namespace ESO IAM roles and Secrets Manager wiring
infra/forgejo-bau/           Forgejo organization, repository, and branch protection bootstrap
infra/forgejo-sicherung/     Forgejo backup wiring
infra/spire/aws/             SPIRE AWS trust infrastructure
infra/witness/               Standalone off-host replay verifier and KMS C2SP witness (ECS / EKS)
ledger/                      Daily CUR 2.0 dbt cost ledger, publisher, and AWS root (ledger/aws/)
tools/ausrollen/             Ordered manual runbook, checks, Wave-2 bundle stager, non-prod cell reset CLI, and installation diff
tools/guard/                 Repository hygiene and invariant guard for make pre-ci
tools/toolchain/             Pinned SHA-256-verified tool fetcher
```

German identifiers in paths and inputs come from the starting material (`installationen`, `konten`, `eingabe`, `wurzel`, `ausrollen`, `abbauen`, `spiegel`, `kosten`) and are kept stable for compatibility.

## Development Workflow

- [`docs/SPEC.md`](docs/SPEC.md) is the source of truth; new behavior updates the specification in the same pull request.
- One issue, one branch, one pull request, using Conventional Commits and listing each proof bullet with its exact command and output.
- `make pre-ci` must pass locally and in CI before review.
- The [`pre-ci`](.github/workflows/pre-ci.yml) GitHub Actions workflow runs `make pre-ci` plus the live ephemeral PG18 enterprise DB bootstrap proof and live `agentgateway` v1.7.0 MCP entry E2E proof as the runner user on the shared self-hosted `nexus-build` host (no AWS credentials; accepted for this private repository with trusted authors only).
- AWS proof runs use throwaway probe installations torn down immediately afterward unless intentionally kept up (marked in [`docs/probe-runs.md`](docs/probe-runs.md)); every AWS apply requires explicit owner approval; OpenTofu state is never deleted, and KMS keys are only scheduled for deletion by the coordinator on the owner's explicit go (runbook Teardown step 7).
- See [`AGENTS.md`](AGENTS.md) for the full engineering and safety rules.

## Known Operational Trade-offs

Carried forward from the hardening handover ([`docs/origin.md`](docs/origin.md)):

- Envelope encryption of Kubernetes Secrets with KMS (`spec.eksSecretsEncryption`) is opt-in and off by default; enabling it on an existing cluster is one-way.
- System nodes use burstable `t4g` instances and Argo CD polls Forgejo (`spec.argocd`, 60 s default); no alarm currently monitors node CPU credit balance.

## Future Scope

- **Direct private access without a tunnel:** internal load balancer and private hosted zone when required; today entry is a `ClusterIP` Service reached over SSM tunnel and `kubectl port-forward` ([`tools/ausrollen/ausserhalb-iac.md`](tools/ausrollen/ausserhalb-iac.md), block "Issue #5").
- **Air-gapped VPC endpoints:** AWS PrivateLink endpoints replacing the Internet Gateway and NAT instance in a separate account.
