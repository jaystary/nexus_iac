# nexus_iac

Infrastructure as code for one **installation** of the Nexus workspace platform on AWS.

An installation is a single EKS host cluster (`eu-central-1`) with its complete operational base:

- **Platform base:** identity (Keycloak with the static dark Nexus login and error theme), Git (Forgejo), GitOps delivery (Argo CD), container and chart registry (ECR mirror), workload trust root (SPIRE), secret federation (External Secrets Operator), entry gateway (AgentGateway + `oauth2-proxy` with dark error recovery), and observability (Mimir, OpenTelemetry).
- **Workspace layer:** `nexus-workspaces` runs Streams on the host as isolated virtual clusters (`vCluster`) and reconciles Connect Portal, Stream gateways, and boundary policies from the installation's Forgejo declaration repository.
- **Optional core (`spec.core`):** core gateway, `nexus_v2` kernel (`kern` RDS database), W1 `schema-pg-rds` binding adapters (`enterprise` RDS database), non-stream schedulers, PgBouncer poolers, and the `rule_store` database. Omitting `spec.core` renders none of it.
- **Optional host components & ledger:** deployable host components (`spec.components.normen` for the normative rule store, API, seed, and zero-egress intake) and the per-installation daily CUR 2.0 cost ledger (`spec.kosten`, `ledger/`).
- **Optional off-host witness (`infra/witness/`):** standalone Terragrunt/OpenTofu unit and Helm chart for an independent replay verifier and KMS-backed C2SP witness (`ECS` or independent `EKS`).

Hard isolation between tenants or environments is a second installation.

## Status

- Probe installations have been brought up cleanly from `main`, verified live against AWS, and torn down to an empty inventory with zero drift (`make installation-diff` exit `0`); the run record from 25.11.2026 onward is in [`docs/probe-runs.md`](docs/probe-runs.md).
- Every OpenTofu root, Terragrunt unit, Helm chart, schema, and guard validates offline via `make pre-ci` ([`docs/testing.md`](docs/testing.md)).
- The core stack (`spec.core`), host components (`spec.components`), and cost ledger (`spec.kosten`) are strictly opt-in: omitting any block renders zero objects for it.
- Background on the starting material, what was left out, and the rename from `cell` to `installation` is in [`docs/origin.md`](docs/origin.md). Checked primary-source facts behind the specification are in [`docs/verified.md`](docs/verified.md). German identifiers from the starting material remain unchanged; the READMEs of `infra/installationen`, `infra/konto`, and `infra/spiegel` remain in German.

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

- A checkout of `nexus-workspaces` at the commit pinned in [`infra/installation/schema/PIN.json`](infra/installation/schema/PIN.json); with `spec.core`, a checkout of `nexus_v2` at the commit named in runbook block B6.1.

## Rollout and Teardown

Every manual step lives in one runbook: [`tools/ausrollen/ausserhalb-iac.md`](tools/ausrollen/ausserhalb-iac.md). Its table **Order of an installation** takes an empty account to a ready installation (`docs/SPEC.md` section 3) in ordered passes (Pass 1 base cluster and Zentrale → Pass 2 workspace layer, kernel, and streams → optional Day-2 `schema-pg-rds` adapter enablement with `charts/adapter` as sole namespace writer), each with its exact command and verification check. Its table **Teardown of an installation** takes a disposable installation back down to an empty inventory. Everything else is declared in `infra/` and applied by `make ausrollen`.

| Command | What it does |
|---|---|
| `make toolchain` | Fetches the pinned tools into `$HOME/.cache/nexus_iac`; fails if any cached binary hash changes. |
| `make pre-ci` | Runs the complete offline check suite ([`docs/testing.md`](docs/testing.md)): repository guard, input schema and semantic lints, `tofu validate` and `tofu test` for every root, Terragrunt renders, Helm chart renders against committed goldens, mirror and access-rule tests, ledger SQL/fixture tests, and runbook consistency checks. |
| `make ausrollen-plan INSTALLATION=<name>` / `make ausrollen INSTALLATION=<name>` | Runs one `terragrunt run --all` plan or apply over every unit (`TG_FILTER=./infra/<root>` narrows to one root). Setting `KEYCLOAK_PROXY=http://127.0.0.1:<port>` (runbook step 7) includes `infra/zentrale/keycloak` and `infra/installation`; omitting it excludes both. |
| `make abbauen-plan INSTALLATION=<name>` / `make abbauen INSTALLATION=<name>` | Runs the guarded teardown plan or destroy, requiring `KEYCLOAK_PROXY=http://127.0.0.1:<port>` so `infra/zentrale/keycloak` cleans up first. Permanent installations are refused unless explicitly unlocked by the owner. |
| `make spiegel INSTALLATION=<name>` | Pushes non-OCI charts from `infra/spiegel/images.txt` plus this checkout's host and observability charts into the installation's ECR, prints the chart digests, starts the `infra/cell` CodeBuild mirror project to copy catalog images inside AWS, and streams its log. |
| `make installation-diff INSTALLATION=<name>` | Compares a fresh render of `installation.yaml` against `main` of the declaration repository (read-only). |

## Configuration

Every installation setting comes from a schema-validated input file; no installation, account, Factory, or Stream name is hardcoded. The committed examples are `nordwind` and `harbor` in the placeholder account `999988887777`. **Git ignores every other manifest, account file, and root input** (`.gitignore`) so real installation inputs stay solely on the operator's machine.

| File | Schema and validation |
|---|---|
| `infra/installationen/<installation>.yaml` | `installation.schema.json`, `python3 infra/installationen/check.py` (field reference in [`infra/installationen/README.md`](infra/installationen/README.md)) |
| `infra/konten/<account>.yaml` | `konto.schema.json`, `python3 infra/konten/check.py` |
| `infra/external-secrets/eingabe/<installation>.yaml` | `infra/external-secrets/eingabe/external-secrets.schema.json` |
| `infra/zentrale/eingabe/<installation>.yaml` | `infra/zentrale/eingabe/zentrale.schema.json` |
| `infra/witness/eingabe/<witness>.yaml` | `infra/witness/witness.schema.json`, `python3 infra/witness/check.py` (standalone off-host witness) |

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
| `host` | Version and digest of the host chart and observability chart in the installation's ECR. |
| `datenbank` | Zentrale RDS PostgreSQL instance: class, version (`18+` required for `schema-pg-rds` and `rule_store`), storage, backup retention, and restore endpoint override. |
| `identity` | Keycloak realm, group claim and scheme, controller client, stream declarations, and synthetic probe user. |
| `eintritt`, `git` | Entry domains (`domain`, `appDomain`, `identityHost`) and Forgejo declaration repository and status context. |
| `trustDomain`, `spireSchluessel` | SPIFFE trust domain and SPIRE key storage backend. |
| `grundlageVorForgejo` | Installs cert-manager and `gp3` storage class ahead of Forgejo without Argo CD (required for new installations). |
| `verschluesselung`, `eksSecretsEncryption` | Shared or per-root KMS keys; opt-in KMS envelope encryption for Kubernetes Secrets. |
| `observability` | Metrics, Mimir, OpenTelemetry, and alert stack settings. |
| `argocd` | Argo CD reconciliation interval and jitter. |
| `core` | Optional core stack: core gateway, kernel (`kernelChart`, `kernelImage`, `kernelReady`), signer, trust keys, W1 `schema-pg-rds` adapters, non-stream schedulers, PgBouncer, `ruleStore`, and witness metadata. Absent renders zero core objects. |
| `components` | Optional deployable host components surfaced in Werkbank and Connect Portal (`components.normen` for API, seed, governance, and zero-egress intake). Absent renders zero objects. |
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

While a probe installation runs (`docs/SPEC.md` section 9), hourly infrastructure consists of the EKS control plane, nodes (`t4g.large` ×2 and `t4g.medium` ×1), the NAT instance (`t4g.nano`), and RDS (`db.t4g.micro` with 20 GiB), plus EBS volumes and snapshots, Secrets Manager secrets, KMS keys, and ECR storage. The hourly compute and database items total 0.32 USD/hour (7.70 USD/24 hours) at on-demand prices in `eu-central-1`; storage, snapshots, secrets, keys, and data transfer are additional *(unverified)*. After teardown, OpenTofu state objects and KMS keys remain until KMS deletion windows expire.

## Deterministic Operation

Every operational change is a declarative input update and deterministic apply (`docs/SPEC.md` section 7):

- **Release:** bump a digest pin in `infra/spiegel/images.txt`, `infra/argocd/runtime.json`, or a chart/manifest input, then run `make spiegel` and `make ausrollen`; Argo CD reconciles strictly by digest.
- **Rollback:** restore the prior version and digest in the input and run the same two commands.
- **Database restore & credential rotation:** RDS point-in-time recovery (via `spec.datenbank.endpunkt`) and zero-downtime password/key rotation follow runbook blocks B1–B3 (`tools/ausrollen/ausserhalb-iac.md`).
- **Scaling:** Karpenter `NodePool` caps, node group sizes in the manifest, and Stream declarations in Forgejo.

None of these procedures requires an AI model at runtime.

## Layout

```text
docs/SPEC.md                 Normative infrastructure specification
docs/testing.md              Offline check suite and pre-ci contract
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
tools/ausrollen/             Ordered manual runbook, checks, and read-only installation diff
tools/guard/                 Repository hygiene and invariant guard for make pre-ci
tools/toolchain/             Pinned SHA-256-verified tool fetcher
```

German identifiers in paths and inputs come from the starting material (`installationen`, `konten`, `eingabe`, `wurzel`, `ausrollen`, `abbauen`, `spiegel`, `kosten`) and are kept stable for compatibility.

## Development Workflow

- [`docs/SPEC.md`](docs/SPEC.md) is the source of truth; new behavior updates the specification in the same pull request.
- One issue, one branch, one pull request, using Conventional Commits and listing each proof bullet with its exact command and output.
- `make pre-ci` must pass locally and in CI before review.
- The `pre-ci` GitHub Actions workflow runs pull-request code as the runner user on the shared build host with a shared writable cache (accepted for this private repository with trusted authors only).
- AWS proof runs use throwaway probe installations torn down immediately afterward; every AWS apply requires explicit owner approval, and OpenTofu state and KMS keys are never deleted.
- See [`AGENTS.md`](AGENTS.md) for the full engineering and safety rules.

## Known Operational Trade-offs

Carried forward from the hardening handover ([`docs/origin.md`](docs/origin.md)):

- Envelope encryption of Kubernetes Secrets with KMS (`spec.eksSecretsEncryption`) is opt-in and off by default; enabling it on an existing cluster is one-way.
- System nodes use burstable `t4g` instances and Argo CD polls Forgejo (`spec.argocd`, 60 s default); no alarm currently monitors node CPU credit balance.

## Future Scope

- **Direct private access without a tunnel:** internal load balancer and private hosted zone when required; today entry is a `ClusterIP` Service reached over SSM tunnel and `kubectl port-forward` (runbook block "Issue #5").
- **Air-gapped VPC endpoints:** AWS PrivateLink endpoints replacing the Internet Gateway and NAT instance in a separate account.
