# How the installation base is checked

This document explains how `nexus_iac` is verified offline, in CI container proofs, and on live AWS probe installations, what claim each method supports, where it runs, and what it does not prove. The live proof specification is [`docs/SPEC.md` section 9](SPEC.md#9-the-live-proof); the manual steps outside OpenTofu live in [`tools/ausrollen/ausserhalb-iac.md`](../tools/ausrollen/ausserhalb-iac.md); repository rules live in [`AGENTS.md`](../AGENTS.md) and navigation in [`docs/README.md`](README.md).

`make pre-ci` runs identically on a developer workstation and on the self-hosted CI runner (`nexus-build`) with zero AWS credentials. [`.github/workflows/pre-ci.yml`](../.github/workflows/pre-ci.yml) additionally runs two Docker-backed live container proofs (ephemeral PostgreSQL 18 `--network=none` and `agentgateway` v1.7.0) on `nexus-build`. Live probe runs execute on AWS only through the coordinator after the owner's explicit approval.

## Two proofs, by rule

[`AGENTS.md`](../AGENTS.md) ("Verification & Proof") separates offline checks from the live AWS probe proof. Mapping those to the claim levels of the `nexus_v2` kernel's `REPORT.md` sections 4.1 to 4.3 (`proved`, `checked on the code within bounds`, `decided`, `tested`), every check in this repository is **tested**:

- **Offline checks (`make pre-ci`) and CI container proofs:** tested on cases, static schemas, OpenTofu validation, Helm renders, golden diffs, and isolated local containers (PG18 and `agentgateway` v1.7.0). By rule (`AGENTS.md`), offline tests cover data-loss guards, access rules, input lints, and generator drift — with no mock tests of AWS. In practice `make pre-ci` also runs unit and contract tests for helper scripts, toolchain fetching, chart/render rules, host components, and mirror consumers.
- **Live proof (probe installation):** tested on a real AWS probe installation (`plan`, `apply`, the live checks of SPEC 9, and `destroy` with inventory count 0). Only a live apply proves AWS IAM, networking, EKS, RDS, Secrets Manager, KMS, and cluster add-on behaviour.

## Offline: `make pre-ci`

```text
tracked files ──► tools/guard/guard.py (private data, names, baseline, test-doc coverage)
                        │
input files (manifests, accounts, eingabe/*)
  ──► input lints (installationen, konten, installation, witness) + vergleich.py --check
  ──► tofu fmt -check, init -backend=false, validate, tofu test (every root/module and .tftest.hcl)
  ──► Terragrunt unit discovery (every root with backend "s3") + offline render --all (KUBECONFIG=/dev/null)
  ──► helm lint + helm template (every chart in CHARTS)
  ──► golden diff (nordwind-golden.yaml, core-golden.yaml, nordwind.installation.yaml)
  ──► second-installation render (must not name nordwind)
  ──► child-chart renders + render_check + rechte_test + otelcol-contrib validate + mirror consumers
  ──► Python unit, contract, and DuckDB ledger fixture suites
```

| Method | Claim | Where | Command | CI job | Runs on |
|---|---|---|---|---|---|
| Guard | Tested: no account numbers, home paths or bound Cell/Factory/repo names; baseline only shrinks; test-doc coverage | `tools/guard/` | `make pre-ci` | `pre-ci` | workstation / build server |
| Input lints | Tested: installation manifests, account files, witness manifests and rendered `installation.yaml` match schemas and rules | `infra/installationen/check.py`, `infra/installation/check.py`, `infra/konten/check.py`, `infra/witness/check.py` (+ `*_test.py`) | `make pre-ci` | `pre-ci` | workstation / build server |
| Data-loss guards | Tested: destroy excludes KMS keys, key policies, aliases and data; reruns, drain rules, off-host witness teardown/KMS isolation, Store-2 DEK-shredding vs WORM `AccountLedger` separation, and the sleep check are safe | `tools/ausrollen/schluessel_test.py`, `infra/spire/aws/destroy_exclude_test.py`, `infra/datenbank/destroy_exclude_test.py`, `infra/datenbank/store2_dek_shredding_test.py`, `infra/forgejo-sicherung/destroy_rerun_test.py`, `infra/cell-addons/karpenter_drain_test.py`, `infra/installationen/schlaf_test.py`, `infra/witness/witness_test.py` | `make pre-ci` | `pre-ci` | workstation / build server |
| Access rules | Tested: External Secrets paths, child-chart RBAC within `rechte.json`, ephemeral ECR login per OCI-chart root, Karpenter policy, mirror CodeBuild IAM/boundary/trust/SG/`ERWARTET` hash parity, `steuerung-ondemand` startup-taint NodeConfig | `infra/external-secrets/access_check.py`, `infra/cell-addons/rechte_test.py`, `infra/helm_registry_test.py`, `infra/cell/karpenter_policy_test.py`, `infra/cell/spiegel_policy_test.py`, `infra/cell/steuerung_taint_test.py` | `make pre-ci` | `pre-ci` | workstation / build server |
| OpenTofu static checks | Tested: every root and module formats, inits without backend, and validates | every directory with `.tf` | `make pre-ci` | `pre-ci` | workstation / build server |
| `tofu test` | Tested: capacity bounds refused; ed25519 key parsing; Store-2 Authority Store KMS/IAM/S3 least-privilege policy builder, zero-wildcard KMS/IAM guards, and prefix disjointness; a short read of Stream namespaces never drops a listed Stream's groups; Keycloak 26.8.2 FGAP v2 positive controller/lead grants and negative least-privilege boundaries; Keycloak connect OIDC Back-Channel Logout same-origin path derivation and opt-in `spec.core.forge.oidc` (`federated-jwt`) client/scope/audience/collision guards; off-host witness D17/OD-NS-05 disjointness, cadence, and checkpoint-format guards (plan only, no providers, no mock provider) | `infra/cell/kapazitaet/kapazitaet.tftest.hcl`, `infra/datenbank/ed25519/ed25519.tftest.hcl`, `infra/datenbank/store2_policy/store2_policy.tftest.hcl`, `infra/zentrale/keycloak/streams/streams.tftest.hcl`, `infra/zentrale/keycloak/fgap/fgap.tftest.hcl`, `infra/zentrale/keycloak/clients/clients.tftest.hcl`, `infra/witness/guard/guard.tftest.hcl` | `make pre-ci` | `pre-ci` | workstation / build server |
| Terragrunt shape | Tested: every root with `backend "s3"` is a unit; offline `render --all` succeeds without kubeconfig | `infra/root.hcl` | `make pre-ci` | `pre-ci` | workstation / build server |
| Helm lint and template | Tested: every chart in Git is listed in `CHARTS`, lints and renders with example values | `infra/host/chart`, `infra/host/observability`, `infra/zentrale`, `infra/cell-addons/objects`, `infra/witness/chart` | `make pre-ci` | `pre-ci` | workstation / build server |
| Golden renders (generator drift) | Tested: committed renders equal fresh renders (standalone, core, `installation.yaml`) | `infra/host/chart/ci/nordwind-golden.yaml`, `infra/host/chart/ci/core-golden.yaml`, `infra/installation/golden/nordwind.installation.yaml` | `make pre-ci` (rewrite host goldens: `make host-golden`) | `pre-ci` | workstation / build server |
| Second installation render | Tested: no example installation name (`nordwind`) bound in host or observability templates | `infra/host/chart/ci/second-values.yaml` | `make pre-ci` | `pre-ci` | workstation / build server |
| Render and mirror checks | Tested: mirror images, Service/DNS rules, child charts, `otelcol-contrib validate`, mirror age/duplicate-pin/region lints and consumers | `tools/ausrollen/render_check.py`, `children.py`, `otelcol_validate.py`, `infra/spiegel/age.py`, `infra/spiegel/age_test.py`, `consumers.py` | `make pre-ci` | `pre-ci` | workstation / build server |
| Host chart, core, `normen`, Zentrale & layer contracts | Tested: dual standalone vs `spec.core` and `spec.components.normen` renders against pinned `nexus_v2` `kernel-contract/`, triple-gated non-prod cell generation/reset wall (`spec.core.generation`, `spec.nonprod.allowCellReset`, zero reset resources/nonprod annotations on `prod`, `host.tf` OpenTofu evaluation), cross-namespace `apps-login` / `terminal-workbench` / `hostServices` parity against pinned `nexus-workspaces` `layer-contract/`, `system-ondemand` base placement, Kata RuntimeClass/VAP, connect & FGAP v2 clients, and static dark `nexus` Keycloak login/error/info theme | `infra/host/chart/ci/core_test.py`, `infra/host/chart/ci/apps_login_contract_test.py`, `infra/host/chart/ci/basis_test.py`, `infra/host/chart/ci/connect_test.py`, `infra/host/chart/ci/kata_test.py`, `infra/zentrale/render_test.py`, `infra/zentrale/login_theme_test.py` | `make pre-ci` | `pre-ci` | workstation / build server |
| Cost ledger | Tested on fixtures: the ledger's dbt models on DuckDB (line classes incl. inter-region transfer, residual booking, references by hour from a git history incl. an unreadable commit, the statement sums to the bill, refusals, privacy), vendored digest-pinned `privacy-policy/v2` parity (`ledger/privacy-policy.vendor.yaml`, `ledger/privacy_gen.py`, NFKC + UTS #39 confusable folding), the publisher's input and per-installation names, manifest (`kosten/<factory>/aufstellung/manifest.json` with signed `mtd_ceil_delta_cent` & `kursdifferenz_cent`), months, a failed month that does not stop the next, statement refusal, and Glue IAM `local.views` parity with `cloud_run.py` `VIEWS` and `ledger/models/*.sql`; the read-only `kosten-api` service (`/v1/kosten/meta`, `/v1/kosten/days` with circuit-breaker-only `ebene=task` and zero human-facing token rows, `/v1/kosten/aufstellung` org-bound monthly `ka-6837` reconciliation, exact `Decimal` aggregation, bounded TTL cache, 8 MiB cap, vendored `INV-2` rejection, real TLS 1.3 SPIFFE mTLS handshake + live SVID hot-reload, and read-only IAM policy guard); which units run and what `infra/konto` writes in an account of another owner, and that the export follows `spec.kosten` (`infra/konten/vorhanden_test.py`); no AWS | `ledger/sql_test.py`, `ledger/privacy_policy_test.py`, `ledger/publish_test.py`, `ledger/api_server_test.py`, `ledger/requirements-test.txt` | `make pre-ci` | `pre-ci` | workstation / build server |
| All Python unit tests | Tested: scripts, render rules, toolchain fetch, key/wait/proxy helpers, guards | all `*_test.py` and `tools/guard/test_guard.py` | `make pre-ci` | `pre-ci` | workstation / build server |
| Comparison config lint | Tested: read-only comparison list parses cleanly | `tools/ausrollen/vergleich.py --check` | `make pre-ci` | `pre-ci` | workstation / build server |
| Enterprise DB PG18 bootstrap | Tested on ephemeral PG18 (`--network=none`, non-superuser `CREATEDB CREATEROLE` RDS-master simulation) + offline real `tofu console` mixed-adapter evaluation across 4 roots: idempotent 2x bootstrap of all four logical DBs, `btree_gist` installed and enforcing GiST exclusions, `enterprise_owner` non-inherited non-`ADMIN` `SET ROLE siegel_eigner`, `rolbypassrls = false` proven live under `FORCE ROW LEVEL SECURITY`, zero `DELETE`/`TRUNCATE` grants across `enterprise_api`, `catalog_writer`, and `outbox_worker`, drifted-privilege repair & pre-login fail-closed `DO $verify$`, `NOLOGIN`/`NOINHERIT` enforced on `outbox_worker` and `NOLOGIN` on `siegel_eigner` | `infra/datenbank/bootstrap-enterprise.sql`, `infra/datenbank/bootstrap_enterprise_test.py` | `make pre-ci` (+ live PG18 step in `.github/workflows/pre-ci.yml`) | `pre-ci` | workstation / build server (live PG18 in CI) |
| Rule-store DB PG18 & prod RDS sizing | Tested offline (SQL contract + real `tofu` evaluation): unified PostgreSQL 18 `rule_store` bootstrap, `rds_superuser` RDS catalog-audit boundary, PG18 security parameters, and production RDS right-sizing | `infra/datenbank/bootstrap-rule-store.sql`, `infra/datenbank/bootstrap_rule_store_test.py` | `make pre-ci` | `pre-ci` | workstation / build server |
| Edge Gateway TCB & N31 estimator route (`agentgateway v1.7.0`) | Tested offline (Helm render, CRD OpenAPI `jv` + explicit CEL invariant checks, zero golden drift, direct immutable Werkbank static bundle delivery retiring BFF `-static-upstream`, strict 3-route `/kernel-direct` allowlist with HTTP `404` catch-all on unallowlisted paths incl. `/v1/webauthn-revoke`, CSRF + `apps-login` OIDC `extAuth` + RFC 8693 `aud=kernel` `oauthTokenExchange` + SPIFFE `h2` backend TLS, cross-namespace `dead_hops` parity with `infra/zentrale` `werkbankKernelDirectEnabled`, kernel-only `POST /v1/estimator/estimate` on `model-gateway-internal:9443` enforcing `source.spiffeId == core.kernelSpiffeId` + 24h `gateway-ratelimit` + `backend-sanitize` with zero Stream `model-gateway` egress, and `kosten-api` circuit-breaker SPIFFE allowlist) | `infra/host/chart/vorlagen/agentgateway/werkbank.yaml`, `infra/host/chart/vorlagen/core-gateway/estimator.yaml`, `infra/host/chart/ci/edge_estimator_contract_test.py` | `make pre-ci` | `pre-ci` | workstation / build server |
| MCP entry & RFC 9728 (`agentgateway v1.7.0`) | Tested offline (Helm render, CRD OpenAPI + explicit CEL invariant checks, `Prune=true` / `rechte.json` delete parity, cross-namespace `dead_hops` egress/ingress parity for controller JWKS, `app-mcp`, and intake broker, canonical `:port` & zero-drift checks) + live on pinned `cr.agentgateway.dev/agentgateway:v1.7.0` (translating rendered CRDs into standalone proxy config; Kubernetes controller xDS attachment and controller `jwks-store` rotation over `entry-identity-ca` remain unverified until a live AWS probe run): private-CA HTTPS JWKS trust/rejection, JWKS key rotation, distinct per-path RFC 9728 §3.3 `resource` URIs at root vs. `/mcp` (443 & non-443 `:port`), missing/expired/wrong-audience/wrong-issuer token rejections, missing/rejected route policy fail-closed negative test, intact `Authorization: Bearer` passthrough to `app-mcp`, Gateway-wide stdout access-log ticket and query-string redaction, and ticketed `POST /uploads/{ticket}` credential stripping, `Upgrade:` (including non-UTF-8) stripping/rejection, and `FailClosed` byte cap (including chunked transfer) | `infra/host/chart/vorlagen/agentgateway/mcp.yaml`, `infra/host/chart/ci/mcp_entry_test.py` | `make pre-ci` (+ live `agentgateway v1.7.0` step in `.github/workflows/pre-ci.yml`) | `pre-ci` | workstation / build server (live proxy in CI) |
| Person login check self-test | Tested: synthetic login walk parsers, redirect/PKCE/secret/app/apply helpers (84 self-test checks + CLI guards, Issue #111) | `tools/ausrollen/person_check.py`, `tools/ausrollen/person_check_test.py` | `make pre-ci` | `pre-ci` | workstation / build server |
| Non-prod full-cell reset CLI | Tested offline: fail-closed triple-gate on manifest YAML & cluster attestation (refuses `prod`, non-`synthetisch`, `dauerhaft` without `nonprod.allowCellReset: true`, unpinned/tampered `PIN.json`, non-monotonic generation), Keycloak `/forgejo` + platform `admin`/`gitops`/`lead` preservation, ephemeral PSS-restricted `zentrale`-only DB reset manifests & cleanup in `finally`, and zero enterprise domain identifiers (Issue #175) | `tools/ausrollen/reset_nonprod_cell.py`, `tools/ausrollen/reset_nonprod_cell_test.py` | `make pre-ci` | `pre-ci` | workstation / build server |
| Runbook names | Tested: every `make <target>` of the runbook is a Makefile target, every repository path in its commands exists, and `A6.1` tags every layer artifact with the pinned commit | `tools/ausrollen/runbook_test.py` | `make pre-ci` | `pre-ci` | workstation / build server |
| Probe installation (live) | Tested on AWS: bring-up from `main`, the checks each run in [`probe-runs.md`](probe-runs.md) lists (with what it did not run), Streams out through the Gate, teardown to inventory 0; KMS keys kept, scheduling them is the teardown's last step, on the owner's go | `docs/SPEC.md` section 9, `tools/ausrollen/ausserhalb-iac.md` | `make ausrollen-plan`, `make ausrollen`, `make abbauen-plan`, `make abbauen` | none (by rule) | AWS probe (coordinator only) |
| Live declaration drift | Tested on AWS: fresh `infra/installation` render equals `origin/main:installation.yaml` in Forgejo; runs in [`probe-runs.md`](probe-runs.md) | `Makefile` (`installation-diff`) | `make installation-diff INSTALLATION=<name>` | none | live installation |
| Live comparison | Not run on an installation of this repository: read-only comparison of a rolled-out installation against a reference | `tools/ausrollen/vergleich.py` | `python3 tools/ausrollen/vergleich.py lesen` / `vergleichen` | none | live installation, read-only |

To count current OpenTofu roots, Terragrunt units, `.tftest.hcl` files and runs, charts, and Python tests from the repository root:

```sh
git ls-files '*.tf' | xargs -n1 dirname | sort -u | wc -l
for r in $(git ls-files '*.tf' | xargs -n1 dirname | sort -u); do grep -lq 'backend "s3"' "$r"/*.tf && echo "$r"; done | wc -l
find . -name '*.tftest.hcl' | wc -l && grep -rn '^run "' infra/ | wc -l
git ls-files '*Chart.yaml' | wc -l
find . -name '*_test.py' -o -name 'test_*.py' | wc -l
grep -rn 'def test_' $(find . -name '*_test.py' -o -name 'test_*.py') | wc -l
```

## Live: the probe installation

[`docs/SPEC.md` section 9](SPEC.md#9-the-live-proof) specifies the live proof: a standalone probe installation in `eu-central-1` with one `admin` Stream `probe`, brought up in dependency order (`infra/cell` -> `make spiegel` -> `make ausrollen` -> `infra/zentrale/keycloak` through `keycloak_proxy.py` -> bootstrap -> `infra/installation` -> `infra/cell-addons` -> `streams/probe.yaml`), followed by nine checks (Stream readiness, OIDC login, workload isolation, workload token acceptance, snapshot and restore using the workspace layer's restore runbook, layer preflight and `make installation-diff`, Argo CD sync, Forgejo status check, and teardown with inventory count 0 and KMS keys scheduled with a 7-day deletion window).

The runs from 25.11.2026 on are recorded in [`probe-runs.md`](probe-runs.md). Only the coordinator runs commands against AWS, and every `apply` requires the owner's explicit approval ([`AGENTS.md`](../AGENTS.md)). Pull-request proofs run on the pull request's head rebased on `main`; the full live proof of [`docs/SPEC.md` section 9](SPEC.md#9-the-live-proof) runs from `main`. Hourly billed objects in `eu-central-1` cost 0.32 USD/h (7.70 USD per 24 h; storage, snapshots, secrets, keys and data transfer are extra, [`docs/SPEC.md` section 9](SPEC.md#9-the-live-proof)).

## Where it runs

```text
┌──────────────────────────────────────────────────────────┐
│ Developer workstation OR CI runner (self-hosted,         │
│ nexus-build; no AWS credentials, 20 min CI timeout)      │
│   make pre-ci                                            │
│   + in CI (.github/workflows/pre-ci.yml):                │
│     - Live PG18 enterprise DB bootstrap proof            │
│     - Live agentgateway v1.7.0 MCP entry E2E proof       │
└────────────────────────────┬─────────────────────────────┘
                             │ PR head rebased on main (AGENTS.md)
                             │ or main (SPEC 9) + owner's yes
                             ▼
┌──────────────────────────────────────────────────────────┐
│ Coordinator AWS run (eu-central-1 probe)                 │
│   TG_FILTER=./infra/cell make ausrollen ->               │
│   make spiegel -> make ausrollen ->                      │
│   ausserhalb-iac.md steps -> SPEC 9 checks 1-9 ->        │
│   make abbauen (inv = 0)                                 │
└──────────────────────────────────────────────────────────┘
```

## Run it

```sh
make pre-ci                                    # workstation or CI; needs Python 3.12/3.13 for ledger fixtures & network for first toolchain/chart fetch
make ausrollen-plan INSTALLATION=<name>        # coordinator; needs AWS profile and SSM tunnel
make installation-diff INSTALLATION=<name>     # coordinator; needs AWS profile, tunnel and declaration clone
```

Runbook sections in [`tools/ausrollen/ausserhalb-iac.md`](../tools/ausrollen/ausserhalb-iac.md) start with the ordered summary tables `Order of an installation` and `Teardown of an installation`, followed by operational procedures and command blocks including `Sleeping and waking an installation`, `Moving the base onto the system nodes on a standing installation`, `A1 · Host roots`, `Issue #4`, `A2 (issue 3): Cilium`, `Issue #6 (A5)`, `Issue #5`, `Issue #7 (A6)`, `B1`, `Issue #10 (B3)`, `B2`, `B4`–`B6`, `Issue #86: cost ledger`, `Raising the workspace layer on a standing installation`, and `Switching on the application entry on a standing installation` (headings kept as in the starting material).

## What this does not prove

- **The probe record is written by hand:** [`probe-runs.md`](probe-runs.md) holds the runs from 25.11.2026 on, from their logs (commit, host chart, steps passed, faults fixed, teardown and inventory); nothing checks it against the logs, and the runs before it stand only in issue and pull request comments.
- **No scheduled drift check:** no CI workflow runs a periodic "plan shows no change" check on a standing installation ([`.github/workflows/pre-ci.yml`](../.github/workflows/pre-ci.yml) runs `make pre-ci` plus the two isolated local container proofs only, with zero AWS access); until one stands, the check is the manual step under the table "Order of an installation" of [`tools/ausrollen/ausserhalb-iac.md`](../tools/ausrollen/ausserhalb-iac.md).
- **Runbook checked by names and syntax only:** `tools/ausrollen/runbook_test.py` checks that the targets and paths of `tools/ausrollen/ausserhalb-iac.md` exist and that the `A6.1` snippet parses and tags layer artifacts by pinned commit, not that every live command succeeds; only a probe run shows that.
- **Narrow `tofu test` scope:** only provider-free helper modules have `.tftest.hcl` files (`infra/cell/kapazitaet`, `infra/datenbank/ed25519`, `infra/datenbank/store2_policy`, `infra/zentrale/keycloak/streams`, `infra/zentrale/keycloak/fgap`, `infra/zentrale/keycloak/clients`, `infra/witness/guard`); no root uses a mock provider.
- **Open live points:** [`docs/SPEC.md` section 12](SPEC.md#12-open-points) and [`docs/SPEC.md` section 4.11](SPEC.md#411-the-core-when-declared-decision-6) list AWS-side behaviour not yet proven live or outside upstream support (including `aws_kms` SPIRE key manager, Wave-4 off-host witness cross-account apply/replay in [`infra/witness/README.md`](../infra/witness/README.md), `spec.components.normen.intake` route-level `50 MiB` upload buffer override, non-`Completions` `agentgateway` `policies.ai.routes` / OTLP token extraction, and Cilium L7 chaining remaining outside upstream Cilium support).
- **No branch protection on `main`:** waiting for green `pre-ci` and review is enforced by the coordinator, not by GitHub.

## Kept in step

- [`tools/guard/guard.py`](../tools/guard/guard.py) (run first in `make pre-ci`) checks the method table in this file: every workflow file in `.github/workflows/` must parse jobs and every CI job must appear in `CI job`; every `Makefile` target outside its explicit non-checking exclude list (`toolchain`, `spiegel`, `host-golden`) must appear as `make <target>` in `Command`; every `make <target>` in `Command` must exist in `Makefile`; every `*.tftest.hcl` must be named in `Where`; every row whose `Claim` starts with `Tested on AWS` must cite `probe-runs.md`; and every tracked Python test file outside `tools/guard/` (`*_test.py`, `test_*.py`) must appear in a `pre-ci` recipe line of [`Makefile`](../Makefile) (`tools/guard/` itself is excluded from `guard.py`'s file scan and run via `unittest discover -s tools/guard` in `pre-ci`).
- [`tools/guard/test_guard.py`](../tools/guard/test_guard.py) verifies that removing a CI job, removing `make <target>` while keeping the target name elsewhere, leaving a Python test file out of the `pre-ci` recipe, or a `Tested on AWS` row without `probe-runs.md` makes the guard fail.
