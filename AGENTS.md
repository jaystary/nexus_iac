# AGENTS.md

Engineering, operational, and safety rules for `nexus_iac` — the AWS infrastructure-as-code repository for one **installation** of the Nexus workspace platform.

Start here, then read [`README.md`](README.md), [`docs/README.md`](docs/README.md), [`docs/testing.md`](docs/testing.md), [`docs/origin.md`](docs/origin.md), and the sections of [`docs/SPEC.md`](docs/SPEC.md) your task names.

## 1. Requirements & Specification

- [`docs/SPEC.md`](docs/SPEC.md) is the normative specification. If it contradicts itself, the code, or the workspace layer, report it rather than building around it.
- New behavior enters [`docs/SPEC.md`](docs/SPEC.md) in the same pull request as the code.
- Mark any value or claim without a checked primary source `(proposal)` and any AWS/runtime behavior not yet verified live `(unverified)`.
- Reuse existing roots, charts, and checks before writing new ones. Build the smallest complete change and delete what becomes unused.
- Optional stacks (`spec.core`, `spec.components`, `spec.kosten`) are strictly opt-in: omitting any block must render zero objects and zero drift.

## 2. Workflow & Review Boundaries

- One issue, one branch, one pull request. The pull request body lists each proof bullet with its exact command and observed output.
- Agents do not file issues; questions and findings go to the coordinator.
- Fix findings in the issue where they were found. Two attempts per cause, then stop and fix the root cause; never re-run a red check hoping it turns green.
- The coordinator reviews and squash-merges (with `Closes #<n>` when every proof bullet is met).

## 3. AWS & Data-Loss Guardrails

- Agents have no AWS access and never request credentials. Request AWS runs with the exact command; the coordinator executes on the pull request head rebased on `main` and returns the output. A later rebase voids prior AWS proof output.
- Every AWS `apply` costs money and requires explicit owner approval. Name the AWS objects and instance classes before asking.
- Throwaway probe installations are torn down immediately after proof (`tools/ausrollen/ausserhalb-iac.md`, "Teardown of an installation") and verified to inventory count `0`.
- **Never delete OpenTofu state.** Never run `tofu state rm`. Agents never delete or schedule deletion of KMS keys; every teardown excludes all KMS keys, key policies, and aliases (`-exclude` in each unit's `terragrunt.hcl`, plus `prevent_destroy` on permanent keys; verified offline across every unit declaring a KMS resource — `infra/cell`, `infra/spire/aws`, `infra/datenbank`, `infra/forgejo-sicherung`, and `infra/witness` — by [`tools/ausrollen/schluessel_test.py`](tools/ausrollen/schluessel_test.py)). The only KMS deletion is runbook *Teardown of an installation* step 7 (`aws kms schedule-key-deletion`, 7-day pending window), run by the coordinator on the owner's explicit go ([`docs/SPEC.md` §9 check 9](docs/SPEC.md#9-the-live-proof)).
- **Never delete Forgejo or Keycloak data** (RDS databases, Forgejo volumes, DLM/S3 backups, Keycloak realm objects, and secret containers) of an installation without an end (`spec.lebensdauer: dauerhaft`); `infra/zentrale/keycloak/terragrunt.hcl` generates `prevent_destroy` for every resource in the realm root (except replaceable `aws_secretsmanager_secret_version` entries).
- Permanent installations (`spec.lebensdauer: dauerhaft`) and sleeping installations (`spec.betrieb: schlaf`) keep `prevent_destroy = true` across every unit in [`infra/root.hcl`](infra/root.hcl); wake a sleeping throwaway installation before tearing it down.
- Never name the Cell model's running Cell 01 in any command or input here; it shares the account.
- **Account-wide object ownership (`spec.kontoObjekte` in [`infra/konten/konto.schema.json`](infra/konten/konto.schema.json)):**
  - `eigen`: [`infra/konto`](infra/konto/README.md) manages the state bucket, monthly budget alarm, all nine cost allocation tag keys (applied by `spec.kontoweiteInstallation`), and deletion protection for every permanent installation of the account (minus `spec.loeschschutzAufgehoben`).
  - `vorhanden`: another repository owns existing account-wide objects; `infra/konto` writes only the cost allocation tag keys explicitly listed in `spec.costAllocationTags` (applied solely by `spec.costAllocationTagsInstallation` in its own workspace) and never touches the state bucket, budget, or deletion protection. Guarded by `infra/konten/vorhanden_test.py`.
- **Off-host witness teardown order ([`infra/witness/README.md`](infra/witness/README.md)):** always remove `spec.core.witness` from the witnessed installation and apply `infra/cell` + `infra/datenbank` **before** destroying `infra/witness`, so AWS does not rewrite the deleted role ARN into an `AROA...` principal in witnessed S3/KMS policies.

## 4. Architecture & Component Guardrails

| Subsystem | Location | Non-Negotiable Invariants |
|---|---|---|
| **Host cluster & base placement** | [`infra/cell/`](infra/cell/README.md), [`infra/cell-addons/`](infra/cell-addons/README.md) | Private EKS 1.36 (`infra/tunnel.sh`), Cilium 1.20.5 chained to AWS VPC CNI (`enableNetworkPolicy: "false"`), Argo CD Core 3.6.1 (chart 10.18.0, strict [`rechte.json`](infra/cell-addons/rechte.json) RBAC), ESO 2.15.0 (namespace-scoped stores only, [`access_check.py`](infra/external-secrets/access_check.py)). Non-DaemonSet base workloads pin to `system-ondemand` (`basis_test.py`); Stream control planes use tainted `steuerung`; Stream workloads use Karpenter `shared` / `own` / `sandboxed` (Kata `kata-clh-runtime-rs`, `kata_test.py`). |
| **Zentrale & RDS** | [`infra/datenbank/`](infra/datenbank/README.md), [`infra/zentrale/`](infra/zentrale/README.md), [`infra/forgejo-bau/`](infra/forgejo-bau/README.md), [`infra/forgejo-sicherung/`](infra/forgejo-sicherung/README.md) | Single RDS PostgreSQL 18+ (`rds.force_ssl=1`); DB role/schema bootstrap SQL (`bootstrap.sql`, `bootstrap-kern.sql`, `bootstrap-enterprise.sql`, `bootstrap-rule-store.sql`) runs exclusively inside `zentrale`'s `datenbank-rollen` hook Job so RDS master credentials never leave namespace `zentrale`. Keycloak 26.8.2 (2 replicas, `KC_CACHE=ispn`, `automountServiceAccountToken: false`, static zero-JS dark `nexus` login/error/info theme in `infra/zentrale/themes/nexus/login/`, 15m login/token lifespan, `login_theme_test.py`; realm root [`infra/zentrale/keycloak`](infra/zentrale/keycloak/README.md) runs via `keycloak_proxy.py`). Forgejo 15.0.11-rootless with DLM + S3 backup. |
| **Entry & Core Gateway** | `infra/host/chart/vorlagen/agentgateway/`, `core-gateway/` | `agentgateway` v1.7.0 + Gateway API v1.7.0. `Gateway/entry` is `ClusterIP` (TLS passthrough for Streams, `apps-login` `oauth2-proxy` v7.15.6 dark error recovery, MCP RFC 9728 discovery + private-CA JWKS + `POST /uploads/{ticket}` <= 10 MiB; `mcp_entry_test.py`, `apps_login_contract_test.py`). Optional `core-gateway`: `model-gateway` (SPIFFE mTLS `:8443`, Envoy `ratelimit` + `valkey`, **never** `policies.auth.passthrough`) and disjoint `model-gateway-internal` (`:9443`, `core/nexus-kernel` only). |
| **Trust root (SPIRE)** | [`infra/spire/`](infra/spire/README.md), `infra/host/chart/vorlagen/spire/` | Hardened chart `spire` 0.31.0 (`spire-server` 1.16.0 on `gp3-retain` PVC, `spire-agent` 1.16.0 with `rebootstrap_mode = "never"`, `spiffe-csi-driver` 0.3.0, `spire-controller-manager` 0.8.1); hourly DLM backup in `infra/spire/aws/`. Upgrade server before agent, at most one minor version per step. |
| **Optional Core & `schema-pg-rds` Pass 3** | `infra/host/chart/vorlagen/core/`, [`infra/installation/`](infra/installation/README.md) | `spec.core` deploys `core` namespace, multi-source `Application/kernel` (`nexus_v2@e2883d0`, chart `0.2.15`), KMS Ed25519 `kern_signer` (`infra/datenbank`, public key decoded by `infra/datenbank/ed25519`), `kern_blobs` S3 via Pod Identity, PgBouncer 1.26.0, `rule_store` DB (`rds_superuser` RDS catalog-audit boundary), non-stream schedulers (`spec.core.schedulers`), and W1 adapters (`spec.core.adapters`). `spec.core.simMode: true` and `sim-clock` are refused fail-closed on `spec.typ: prod` across five locks. Enable `kind: schema-pg-rds` (`enterprise` PG18 DB) strictly in the 5-step Day-2/Pass-3 order in [`tools/ausrollen/ausserhalb-iac.md`](tools/ausrollen/ausserhalb-iac.md) (`B3.10`): (a) `charts/adapter` creates `Namespace/adapter-<name>` (sole writer), (b) `rds.ready: false` + ESO inputs + `infra/external-secrets` & `infra/cell-addons` + `sha256` assertion-key parity, (c) `infra/datenbank` + `infra/zentrale/wurzel` `enterprise` DB bootstrap, (c.5) operator Server-Side Apply of `schemaConfigMap`/`catalogConfigMap`, (d) `rds.ready: true` `schema-migrate` + `catalog-sync`. |
| **Optional Normen component** | `infra/host/chart/vorlagen/core/normen.yaml`, `agentgateway/normen-uploads.yaml` | `spec.components.normen` requires `spec.core.ruleStore` and `spec.core.pgbouncer.enabled: true`. Deploys `Application/normen` (`charts/normen`) in `rule-store`, `BEARER-ONLY` Keycloak audience client, Option A single-audience `hostServices[]` exchange (`charts/boundary` owns Stream egress), and optional Wave-1 pass-through (`enterpriseBinding.{configMapName,configMapKey}` ConfigMap checked by `host.tf`, `seed.primaryCorpusDir`, `seed.primaryManifestSha256` mandatory on `prod` with `primaryCorpusDir`, and `seed.baselineContractsFile` forbidden on `prod`). Part B zero-egress `normen-intake` (`CiliumNetworkPolicy/normen-intake-zero-egress`, route-level `POST /normen-uploads/{ticket}` <= 50 MiB) and `regelwerk-pflege` governance (`replicas: 1`, optional `proverTools` PVC mounting `linux/x86_64` `decl`/`pflichten`/`z3`/`cvc5` on tainted Karpenter `NodePool/normen-prover-amd64` with `prover.dry_run`, and strictly disjoint `allowedHold4CallbackSpiffeIds` with least-privilege derived `NetworkPolicy` peers) are restricted to `spec.typ: bau` with strictly disjoint RWO PVCs. |
| **Cost ledger** | [`ledger/`](ledger/README.md), `ledger/aws/` | Opt-in via `spec.kosten`. Per-installation CUR 2.0 export, Athena workgroup, Glue databases, and daily `kosten-publisher` dbt CronJob. Zero person/PSP fields (`ledger/tests/no_person_columns.sql`). Offline DuckDB fixture tests (`dbt-core` 1.11.16) require Python 3.12 or 3.13 (`LEDGER_PYTHON`). |
| **Off-host witness** | [`infra/witness/`](infra/witness/README.md) | Standalone Terragrunt unit + Helm chart (`witness-replay-verifier`) for off-host `kernel-core` replay verification and KMS C2SP witness (`ML_DSA_44` / `ECC_NIST_EDWARDS25519`; `ecs`, `eks_pod_identity`, or `eks_irsa`). Never installed on the witnessed host cluster; never includes `infra/root.hcl`; excluded from `make ausrollen` / `make abbauen` unless `WITNESS_DEPLOY=1`. |

## 5. Code, Inputs, Pins & Hygiene

### Inputs & single-writer discipline

- Every setting comes from a schema-validated input file; no installation, account, Factory, or Stream name is hardcoded in code, and a disjoint second example (`infra/host/chart/ci/second-values.yaml`) must render without naming `nordwind`.
- Schema-checked input types (committed examples are `nordwind`, `harbor`, `999988887777`, `witness-north`; real inputs are `.gitignore`d):
  - `infra/installationen/<installation>.yaml` (`installation.schema.json`, `python3 infra/installationen/check.py`)
  - `infra/konten/<account>.yaml` (`konto.schema.json`, `python3 infra/konten/check.py`)
  - `infra/external-secrets/eingabe/<installation>.yaml` (`external-secrets.schema.json`)
  - `infra/zentrale/eingabe/<installation>.yaml` (`zentrale.schema.json`)
  - `infra/witness/eingabe/<witness>.yaml` (`witness.schema.json`, `python3 infra/witness/check.py`)
- **One declarative writer per object:** an OpenTofu root, an Argo CD `Application`, or a controller. Scripts only check. Key boundaries:
  - `Namespace/adapter-<name>`: owned solely by `charts/adapter` (never created by `infra/host/chart` or `infra/external-secrets`).
  - `argocd-tls-certs-cm`: owned solely by `helm_release.argocd` (`infra/cell-addons/main.tf`).
  - Stream egress to `normen-api`: owned solely by `charts/boundary` via `installation.core.hostServices[]`; Forgejo ingress in `zentrale` is owned solely by `infra/zentrale/templates/grundlage-netz.yaml`.
  - [`infra/installation`](infra/installation/README.md): output-only root (no providers/resources/data/modules); `installation.yaml` lands on `main` of the declaration repo strictly via PR and is checked read-only via `make installation-diff`.

### Commands & manual runbook

- No wrapper script around `tofu`. Each rollout/teardown target (`ausrollen-plan`, `ausrollen`, `abbauen-plan`, `abbauen`) is one `terragrunt run --all` (`TG_FILTER=./infra/<root>` narrows to one root; `KEYCLOAK_PROXY=http://127.0.0.1:<port>` includes `infra/zentrale/keycloak` and `infra/installation`, and is required for `make abbauen`).
- Every manual step lives with its exact command and verification check in one file: [`tools/ausrollen/ausserhalb-iac.md`](tools/ausrollen/ausserhalb-iac.md). `tools/ausrollen/runbook_test.py` (in `make pre-ci`) verifies every `make <target>`, repository path, and `A6.1` artifact commit-tagging rule in that runbook.

### Digest pins, immutable OCI charts & golden renders

- Every third-party container image and chart is pinned by digest in [`infra/spiegel/images.txt`](infra/spiegel/images.txt) (Argo CD runtime pins in [`infra/argocd/runtime.json`](infra/argocd/runtime.json)) and pulled from the installation's ECR mirror. Workspace-layer, kernel, `normen`, and `rule_store` artifacts are pinned by version and digest in the installation manifest (`spec.workspaces`, `spec.core`, `spec.components`), and the host and observability charts in `spec.host`. Every OpenTofu root pulling an OCI chart must authenticate with an ephemeral `aws_ecr_authorization_token` (`infra/helm_registry_test.py`).
- A release must be at least **7 days old** before it is pinned (`infra/spiegel/age.py` enforces the 7-day gate and fail-closed release timestamps on both charts and images; `infra/spiegel/consumers.py` enforces 1-to-1 catalog consumption). For any new dependency, state in the pull request: last release, release date, maintainer, and alternatives considered.
- Toolchain binaries and Python packages are SHA-256 pinned in [`tools/toolchain/versions.json`](tools/toolchain/versions.json) and cached under `$HOME/.cache/nexus_iac` by `make toolchain`.
- Cross-repo contract pins are verified by SHA-256 against three `PIN.json` files:
  - [`infra/installation/schema/PIN.json`](infra/installation/schema/PIN.json) (`nexus-workspaces` `schemas/installation.schema.json`)
  - [`infra/host/chart/ci/layer-contract/PIN.json`](infra/host/chart/ci/layer-contract/PIN.json) (`nexus-workspaces` `charts/boundary` + `stream.schema.json`)
  - [`infra/host/chart/ci/kernel-contract/PIN.json`](infra/host/chart/ci/kernel-contract/PIN.json) (`nexus_v2` `kernel/deploy` + kernel image digest)
- **Chart version bumps:** any change under `infra/host/chart` (excluding `ci/`, which `.helmignore` keeps out of the packaged chart artifact) or `infra/host/observability` MUST raise that chart's `Chart.yaml` `version` in the same pull request — `infra/spiegel/chart-oci.sh` publishes into immutable ECR tags and refuses a changed chart under an existing version.
- Every `Chart.yaml` tracked in Git must be listed in `CHARTS` of [`Makefile`](Makefile).
- After intentional template or example changes, regenerate committed goldens (`make host-golden` for `infra/host/chart/ci/{nordwind,core}-golden.yaml`; `python3 infra/installation/check.py --update-golden` with toolchain on `PATH`/`PYTHONPATH` for `infra/installation/golden/nordwind.installation.yaml`) and update [`infra/cell-addons/rechte.json`](infra/cell-addons/rechte.json) if rendered Kubernetes kinds change.

### Secrets, privacy & naming hygiene

- **No secret value in Git or OpenTofu state.** Secrets are created either in-cluster by ESO `Password` generators + `PushSecret`, via ephemeral OpenTofu write-only `aws_secretsmanager_secret_version` (`secret_string_wo` in `infra/external-secrets`), or staged out-of-band without OpenTofu data sources reading them.
- **No real AWS account ID, secret, home path, or person's name in the repository.** The placeholder account is `999988887777`. Real installation and account inputs stay out of Git.
- **Installation neutrality & canonical naming:** never hardcode live installation, organization, or company names (or legal-form suffixes) anywhere in code, manifests, or documentation, and never use legacy Cell-model identifiers outside historical prose under `docs/`; committed offline fixtures use only the synthetic placeholders (`nordwind`, `harbor`, `witness-north`, account `999988887777`).
- [`tools/guard/guard.py`](tools/guard/guard.py) (first step of `make pre-ci`, see [`tools/guard/README.md`](tools/guard/README.md)) refuses real 12-digit account IDs, `/Users/<name>` or `/home/<name>` paths, symlinks/non-UTF-8 files, and bound Cell-model names outside `docs/`. Its baseline (`tools/guard/baseline.json`) is `{}` and may never grow.
- Existing German identifiers from the starting material (`installationen`, `konten`, `eingabe`, `wurzel`, `ausrollen`, `abbauen`, `spiegel`, `kosten`) stay as they are; new names, one-line "why" comments, and documentation are in English. No ticket numbers of other repositories in new code.

## 6. Verification & Proof

- **Offline checks (`make pre-ci`):** must pass locally and in CI before review (needs Python 3, Python 3.12 or 3.13 for `ledger` dbt fixtures via `LEDGER_PYTHON`, `make`, `git`, and network for the first `make toolchain`). No mock tests of AWS; offline tests cover data-loss guards, access rules, input/schema lints, generator drift, render/contract checks, and DuckDB ledger fixtures ([`docs/testing.md`](docs/testing.md)).
- **CI live container proofs ([`.github/workflows/pre-ci.yml`](.github/workflows/pre-ci.yml)):** on the self-hosted `nexus-build` runner (zero AWS credentials), the `pre-ci` job runs `make pre-ci` followed by the live ephemeral PG18 (`--network=none`) `enterprise` DB bootstrap proof and the live `agentgateway` v1.7.0 MCP entry E2E proof.
- **Testing-doc guard:** `tools/guard/guard.py` enforces that every `.github/workflows/` file defines parseable jobs and [`docs/testing.md`](docs/testing.md) lists every CI job in `CI job`, lists every non-excluded `Makefile` target as `make <target>` (and refuses any unknown `make <target>` in `Command`), names every `*.tftest.hcl` in `Where`, cites `probe-runs.md` on every `Tested on AWS` row, and that every tracked Python test file outside `tools/guard/` runs in `Makefile`'s `pre-ci` recipe.
- **Live proof:** real AWS behavior is proved only by `plan`, `apply`, [`docs/SPEC.md`](docs/SPEC.md#9-the-live-proof) checks, and teardown on a probe installation, recorded in [`docs/probe-runs.md`](docs/probe-runs.md).
- Never weaken a test to make a change pass. Name any removed test in the pull request with its reason. Never claim what you did not run; state what remains unverified.

## 7. Commits, Pull Requests & Language

- Conventional Commits in English. One commit, one intent. End commit bodies with `Refs #<issue>` (or `Closes #<issue>` on coordinator merge when every proof bullet is met).
- **Zero attribution** to any AI model, vendor, or tool in commits, pull requests, or files.
- A pull request states what changed, each proof bullet with command and output, any requested AWS runs with their cost objects, and what remains unverified.
- Write concise, plain English with short sentences. Keep product terms intact: `installation`, `Stream`, `Factory`, `Zentrale`, `Gate`, `Werkbank`.
