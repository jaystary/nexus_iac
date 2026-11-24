# Operational and Security Hardening Handover Specification

This specification documents the deferred operational and security hardening work for Cells deployed with `factory-iac` Release 1. Each item is actionable on top of a Factory repository checkout and is intentionally separated from the Release 1 bootstrap proof so operators and engineering teams can schedule, test, and roll out hardening changes safely.

## Guiding Invariants

Every remediation below must preserve the core invariants of the Factory:

- **Single declarative writer per object:** Every AWS resource, Kubernetes object, and service configuration has exactly one declarative writer (an OpenTofu root, an Argo CD Application, a controller, or a declared seeder). Do not patch live clusters by hand.
- **No static secrets in Git, images, environment variables, or logs:** Secrets live in AWS Secrets Manager and enter workloads through External Secrets Operator (ESO) mounted files or short-lived workload identity (SPIFFE / OIDC).
- **Mode C operability:** None of the operational, ingress, backup, or authorization paths below may depend on a model call.
- **Supply-chain pinning:** Every container image and Helm chart is mirrored to ECR by immutable SHA-256 digest and must satisfy the release-age gate before adoption.
- **Data and state protection:** Never delete OpenTofu state, KMS keys, Forgejo data, or Keycloak data. Validate every cluster-level or destructive migration in a probe Cell with `spec.lebensdauer` set to an end date (not the `kontoweiteCell`, and without `wiederaufbauVon` when testing `eksSecretsEncryption` or `vclusterSicherung`) before applying to a permanent Cell.

## Summary Matrix

| # | Ticket / Ref | Priority | Hardening Area | Status | Migration Impact |
|---|---|---|---|---|---|
| 1 | `E14.98` | P1 | Tenant host-namespace isolation & `ValidatingAdmissionPolicy` | Open | Breaking cutover for active human delegations |
| 2 | Agent Identity Best Practices | P1 | EKS Secrets KMS encryption, OpenShell Mode-1 guard & gateway mTLS | Partial (EKS KMS & CI secret guard implemented; admission policy, gateway mTLS & decoy alarm open) | Irreversible on existing EKS cluster; staged mTLS rollout |
| 3 | `E23.263` | P1 | `agent-api` cold-read readiness decoupling | Open | Spec update required; brief graph `503` window unless snapshot-warmed |
| 4 | `E23.224` | P1 | `agent-api` memory profiling & bounded graph ingestion | Open | Limit temporarily at `1Gi`; profile before tightening |
| 5 | `E23.338` | P2 | Forgejo CPU credit exhaustion & polling reduction | Open | Cost/budget review if enabling non-burstable nodes; Spec freshness update |
| 6 | `E14.124` | P2 | Zentrale PostgreSQL HA (`instances: 2`) & backup job resilience | Open | Requires `>= 2` schedulable nodes in the PostgreSQL node pool |
| 7 | `E23.319`, `E23.320` | P1 | Workbench UI acceptance & per-stream work-graph reader isolation | Code merged; live verification open | Per-stream reader tokens + ConfigMap rollout per non-platform Stream |

---

## 1. Tenant Host-Namespace Isolation & ValidatingAdmissionPolicy (`E14.98`)

### Priority

`P1` — Security boundary hardening between the tenant vCluster control plane and host-level platform credentials.

### Scope / Component

- Host namespace `fab-<factory>` and a dedicated platform-owned host namespace (for example `stellwerk` or `fab-ctrl-<factory>`)
- `blaupause/factory-host/vorlagen/plattform/factory-operator/zugang.yaml`
- `blaupause/factory-host/vorlagen/plattform/hookd-pki.yaml`
- `blaupause/factory-host/vorlagen/addons/external-secrets/namensraeume/fab-pilot.yaml`
- `blaupause/factory-host/vorlagen/plattform/stellwerk/token-broker.yaml` and `token-broker-ausfuehrer.yaml`
- `blaupause/factory-host/vorlagen/plattform/agent-controller-teilen.yaml`
- `infra/zentrale/templates/database.yaml` (`agent-controller-event-log` ExternalSecret and `agent-controller-postgres-ca` ConfigMap)
- `infra/external-secrets/eingabe/<cell>.yaml` (ESO IRSA role trust subjects)
- `cmd/factory-operator/` (`access_test.go`), `cmd/agent-api/` (`-owner-grant-config`), and `cmd/token-broker/` (`broker-store.json`)

### Current Behavior & Root Cause

The vCluster control plane (`ServiceAccount/vc-fab-<factory>`) runs inside host namespace `fab-<factory>` with broad namespace-scoped RBAC rendered from the pinned vCluster chart (`vcluster:0.37.3`) so the syncer can manage tenant pods, secrets, services, and interactive subresources (`pods/exec`, `pods/attach`, `pods/portforward`).

Platform-owned sensitive resources currently co-reside in `fab-<factory>`:

- Human-delegation grant stores (`Secret/human-grants-*`, such as `human-grants-agent-nia` and `human-grants-agent-ausfuehrer-<factory>-<stream>`) and runtime binding ConfigMaps.
- Agent Controller secrets (`Secret/agent-controller-event-log` synced by the Zentrale release and `Secret/agent-controller-shared-forge` synced by `agent-controller-teilen.yaml`).
- The namespace ESO `SecretStore/secrets-manager`, `ServiceAccount/external-secrets` (bound to IRSA role `<cell>-eso-fab-<factory>`), and `Role/external-secrets-token`.
- `hookd` PKI issuers and CA private-key Secrets (`Issuer/hookd-server-ca`, `Issuer/hookd-client-ca`, `Certificate/hookd-server-ca`, `Certificate/hookd-client-ca`), plus `ServiceAccount/hookd` and session `hookd-*` pods carrying IAM permissions.
- When `spec.vclusterSicherung.aktiv: true` is enabled (`infra/forgejo-sicherung/main.tf`), `ServiceAccount/vcluster-sicherung` bound to EKS Pod Identity with S3 write access to the Cell's backup bucket under `vcluster/<factory>/` (mitigated by 30-day object versioning, off by default).

Although the vCluster syncer translates tenant object names, a vulnerability or compromise in the vCluster control plane grants `vc-fab-<factory>` direct host-API privileges in `fab-<factory>` to read or overwrite `human-grants-*` (forging human consent), exfiltrate PostgreSQL or Forgejo tokens, schedule pods as `ServiceAccount/hookd` or `ServiceAccount/external-secrets`, or invoke `pods/exec` against host-side `hookd` pods.

### Concrete Remediation Steps

1. **Relocate platform secrets, ESO store, and `hookd` CA issuers into a platform-owned host namespace** (enforcing Pod Security `restricted`) where `vc-fab-<factory>` holds zero RBAC permissions:
   - Move all `human-grants-*` Secrets and `runtime-bindings-*` ConfigMaps out of `fab-<factory>`; update `broker-store.json` (`token-broker`), `-owner-grant-config` (`agent-api`), and their `Role`/`RoleBinding` manifests accordingly.
   - Move `ExternalSecret/agent-controller-event-log` and `ConfigMap/agent-controller-postgres-ca` in `infra/zentrale/templates/database.yaml` (updating the chart's secret-path validation) and `ExternalSecret/agent-controller-shared-forge` in `agent-controller-teilen.yaml` into the platform namespace; update `factory-operator`'s `resourceNames`-scoped `Role` so it reads from the platform namespace and continues copying into the tenant `stellwerk` namespace.
   - Move `ServiceAccount/external-secrets`, `Role/external-secrets-token`, and `SecretStore/secrets-manager` out of `fab-<factory>`; update the corresponding namespace entry and IRSA trust policy in `infra/external-secrets/eingabe/<cell>.yaml`.
   - Move `hookd-server-ca`, `hookd-client-ca` (`Issuer`, `Certificate`, and CA Secrets), `ServiceAccount/hookd`, and session `hookd-*` workloads into the platform namespace; update `hookd-pki.yaml`, `zugang.yaml`, `internal/hookbinding`, and NetworkPolicies (`token-broker`, `observability`).
2. **Enforce a `ValidatingAdmissionPolicy` and `ValidatingAdmissionPolicyBinding`** (`failurePolicy: Fail`, `validationActions: [Deny]`) scoped to `request.namespace == 'fab-<factory>'` and `request.userInfo.username == 'system:serviceaccount:fab-<factory>:vc-fab-<factory>'`:
   - On `pods` (`CREATE`, `UPDATE`): require `object.spec.serviceAccountName == 'vc-workload-fab-<factory>'` and require the vCluster syncer label (`vcluster.loft.sh/managed-by == 'fab-<factory>'`).
   - On `pods/exec`, `pods/attach`, and `pods/portforward` (`CREATE`, `CONNECT`): deny requests targeting any pod lacking `vcluster.loft.sh/managed-by == 'fab-<factory>'` (explicitly protecting `fab-<factory>-0` and any non-synced host pod).
3. **Extend RBAC and admission regression tests:** Expand `TestPinnedNativeBootstrapRBAC` in `cmd/factory-operator/access_test.go` to prove that `vc-fab-<factory>` has no `get`, `list`, or `update` access to relocated platform secrets and that the `ValidatingAdmissionPolicy` blocks disallowed ServiceAccounts and unsynced pod subresources.

### Verification / Acceptance Criteria

- `kubectl auth can-i --as system:serviceaccount:fab-<factory>:vc-fab-<factory> get secrets -n <platform-namespace>` returns `no` for `human-grants-*`, `agent-controller-event-log`, `agent-controller-shared-forge`, `hookd-server-ca`, and `hookd-client-ca`.
- `kubectl get secrets,secretstores.external-secrets.io,issuers.cert-manager.io -n fab-<factory>` shows zero platform secrets, zero ESO stores, and zero `hookd` CA issuers.
- Negative admission checks (envtest and live probe Cell): attempting as `vc-fab-<factory>` to create a pod in `fab-<factory>` with `serviceAccountName: default` or `hookd`, or invoking `exec`/`attach`/`portforward` on an unsynced pod, is rejected with an admission denial.
- Positive end-to-end checks: tenant workloads sync and run under `vc-workload-fab-<factory>`, Agent Controller receives its Event Log and shared Forgejo secrets in the tenant cluster, `hookd` mints certificates and exports telemetry, and new human grants succeed through `agent-api` and `token-broker`.

### Operational Risks / Migration Notes

- **Active human delegations are invalidated on cutover:** Moving `human-grants-*` Secrets out of `fab-<factory>` changes both their namespace and Kubernetes UID (`secretUID` pinned in `broker-store.json` and `-owner-grant-config`). All in-flight human delegations stop validating at cutover and require operator re-grant via `fleet delegate` or the Management Plane consent view.
- **Stage the cutover in order:** (1) Apply `infra/external-secrets` with the new platform namespace IRSA trust; (2) deploy the relocated Secrets, SecretStore, and `hookd` CA issuers; (3) update `factory-operator`, `agent-api`, and `token-broker` references and verify green sync; (4) remove legacy objects from `fab-<factory>`; (5) activate the `ValidatingAdmissionPolicy`.
- **Keep single-writer discipline:** Update the Zentrale Helm release and Argo CD `factory-host` manifests rather than deleting objects imperatively, or Argo CD / Helm will recreate legacy resources in `fab-<factory>`.

---

## 2. EKS Secrets Encryption, OpenShell Mode-1 Guard & Gateway mTLS Hardening

### Priority

`P1` — Cryptographic defense-in-depth, secret custody enforcement, and service-to-service authentication hardening (Agent Identity Best Practices).

### Scope / Component

- EKS cluster root (`infra/cell/eks.tf`, Cell KMS key declarations)
- OpenShell runtime configuration and policy guards (`infra/openshell-gateway/`, `blaupause/factory-host/`, static lint in `tools/`)
- `agentgateway` ↔ `token-broker` `extAuthz` path (`infra/gateways/e42-profile.py`, `infra/gateways/tool-profile.py`, `infra/gateways/tool-profile.json`, `cmd/token-broker/`, `blaupause/factory-host/vorlagen/plattform/stellwerk/token-broker.yaml`)
- CloudTrail / KMS alerting (`infra/cell/` or observability stack)
- Mirrored upstream images (`infra/spiegel/images.txt`) and future 3-legged external SaaS OAuth integrations

### Current Behavior & Root Cause

1. **Customer-managed KMS envelope encryption on EKS Secrets (implemented opt-in, live proven):** `infra/cell/eks.tf` supports opt-in `encryption_config` (`resources = ["secrets"]`) via `spec.eksSecretsEncryption: { aktiv: true }` reusing the Cell KMS key (`aws_kms_key.ebs`, `dc9034842`, live proven on AWS EKS 1.37 in an empty probe Cell with an end date). Pre-existing permanent Cells keep the default (`aktiv: false`, and `wiederaufbauVon` rebuild probes force it off) so `make ausrollen-plan` triggers zero cluster replacements; enabling it on an existing EKS cluster remains a one-way change.
2. **OpenShell Mode-1 static-secret CI guard implemented; Kubernetes admission policy open:** A static CI lint guard (`tools/regeln/openshell_secrets_lint.py`, tested by `tools/regeln/openshell_secrets_lint_test.py` and enforced in `make pre-ci` and `make lint`, commits `b96038d86` / `067ea1396`) now blocks real static upstream secrets in OpenShell provider manifests. An in-cluster Kubernetes `ValidatingAdmissionPolicy` blocking live mutations remains open.
3. **One-way TLS on `agentgateway` → `token-broker` `extAuthz`:** `agentgateway` (`v1.6.0`) calls `token-broker` (`:8447`) over server-authenticated TLS (`backendTLS` root CA + hostname check) and NetworkPolicy isolation, without client-certificate mTLS or a single-use freshness proof binding each authorization request to an authentic gateway instance. No KMS decoy/honeytoken alarm exists to detect unauthorized secret enumeration.
4. **Upstream pins and future SaaS OAuth scaling:** `infra/spiegel/images.txt` pins `cr.agentgateway.dev/agentgateway:v1.6.0` and `ghcr.io/nvidia/openshell/{gateway,sandbox}:0.1.4`. Upgrading to `agentgateway` `1.7+` and `OpenShell` `0.1.6+` (after release-age compliance) is pending. For future 3-legged external SaaS OAuth integrations, invoking KMS `CreateGrant` per request would hit AWS KMS ~50 RPS limits, and co-locating OAuth refresh tokens with runtime brokers would widen blast radius.

### Concrete Remediation Steps

1. **Roll out KMS `encryption_config` on new Cells (already implemented opt-in in `infra/cell/eks.tf`):**
   - Set `spec.eksSecretsEncryption: { aktiv: true }` in every new non-rebuild Cell manifest before its first `make ausrollen` so EKS creates the cluster with `encryption_config` (`resources = ["secrets"]`) bound to `aws_kms_key.ebs`.
   - If stricter key separation between EBS and EKS etcd Secrets is desired for future greenfield Cells only, introduce an optional separate key input before cluster creation — never change `key_arn` on an existing cluster, as EKS cannot re-key `encryption_config` in place without cluster replacement.
2. **Add the in-cluster OpenShell Mode-1 Kubernetes admission guard (CI lint already implemented):**
   - Keep `tools/regeln/openshell_secrets_lint.py` enforced in CI and add a Kubernetes `ValidatingAdmissionPolicy` rejecting live OpenShell provider configurations or Secrets containing real long-lived static upstream credentials (API keys, PATs, or non-placeholder bearer tokens).
   - Require every OpenShell provider configuration to operate strictly in Mode 1: SPIFFE `token_grant` exchange or explicit non-secret placeholders overwritten downstream by `agentgateway` via broker-issued short-lived credentials or `backendAuth`.
3. **Add `agentgateway` → `token-broker` mTLS, freshness proof, and a KMS decoy alert:**
   - Issue dedicated client certificates (via `cert-manager` or SPIFFE X509-SVID) to each `agentgateway` instance and configure `backendTLS` client cert/key presentation in `infra/gateways/e42-profile.py`, `tool-profile.py`, and gateway templates.
   - Configure `cmd/token-broker` `extAuthz` handlers to enforce `tls.RequireAndVerifyClientCert`, validating the client certificate's allowed SAN/SPIFFE URI against the declared gateway identity.
   - Require a short-lived, single-use freshness proof header on every `extAuthz` request (signed timestamp + unique nonce/JTI, TTL `<= 30s`, checked against a bounded replay cache in `token-broker`).
   - Provision a Secrets Manager decoy/honeytoken secret encrypted with a dedicated KMS key referenced by no legitimate workload or IAM role, plus an EventBridge/CloudWatch alarm firing on any CloudTrail `kms:Decrypt` or `secretsmanager:GetSecretValue` call against that key ARN.
4. **Upgrade pinned `agentgateway` and `OpenShell` releases and establish the 3-legged SaaS OAuth pattern:**
   - Once target versions pass the release-age gate (`>= 7` days during v1 build-out; `>= 14` days post-v1 acceptance), update `infra/spiegel/images.txt` by immutable digest for `agentgateway` (`v1.6.0` → `1.7+`) and `OpenShell` (`0.1.4` → `0.1.6+`), mirror to ECR, and run native gateway/sandbox test suites.
   - For any future 3-legged external SaaS OAuth integration, enforce two architectural rules before implementation:
     - Encrypt stored OAuth tokens with KMS-wrapped DEKs unwrapped in memory by the Token Broker (avoiding per-call KMS `CreateGrant` 50 RPS throttling).
     - Isolate OAuth refresh-token custody and refresh execution inside a dedicated **Refresher trust domain** (separate namespace, IAM role, and SPIFFE trust identity) to eliminate refresh-token dwell time in runtime brokers and gateways.

### Verification / Acceptance Criteria

- On a newly bootstrapped probe Cell with an end date (`spec.lebensdauer` set to a date, without `wiederaufbauVon`) and `spec.eksSecretsEncryption: { aktiv: true }`, `aws eks describe-cluster --name <cell> --query cluster.encryptionConfig` reports `resources: ["secrets"]` bound to the Cell's KMS key; `make ausrollen-plan` against an existing permanent Cell shows zero cluster replacements.
- CI lint and live admission reject a test OpenShell provider manifest containing a static credential while allowing SPIFFE `token_grant` and non-secret placeholder configs.
- `cmd/token-broker` unit tests and live cluster checks confirm: missing/untrusted client cert fails the TLS handshake; replayed or expired freshness proof returns `401`/`403`; valid gateway client cert + fresh proof returns `200`.
- Controlled canary test invoking `kms:Decrypt` on the decoy key triggers the CloudTrail/EventBridge alarm.
- Upgraded `agentgateway` (`1.7+`) and `OpenShell` (`0.1.6+`) digests pass `infra/spiegel/` age checks and end-to-end model/tool gateway tests.

### Operational Risks / Migration Notes

- **Irreversibility of EKS `encryption_config`:** Enabling `encryption_config` on an existing EKS cluster is one-way and cannot be removed or re-keyed in place. Verify OpenTofu provider plan output in a probe Cell first to confirm whether `encryption_config` triggers an in-place `AssociateEncryptionConfig` or a destructive cluster replacement before touching any permanent Cell.
- **Staged mTLS cutover:** Roll out `agentgateway` client certificates first while `token-broker` accepts and logs client certs (`VerifyClientCertIfGiven`), confirm 100% verified gateway calls in logs/metrics, then switch `token-broker` to mandatory mTLS + freshness proof to prevent transient authorization outages.
- **KMS teardown exclusion:** Ensure both the EKS Secrets KMS key and any decoy KMS key are excluded from teardown destroy plans (`prevent_destroy` / destroy exclusion) and deleted only through the scheduled post-teardown deletion step.

---

## 3. `agent-api` Cold-Read Readiness Decoupling (`E23.263`)

### Priority

`P1` — Control-plane availability and rollout duration.

### Scope / Component

- `cmd/agent-api/bereit.go` (`graphReadyWait = 10 * time.Minute`, `(*api).ready()`, `(*graphSource).ready()`)
- `cmd/agent-api/arbeitsgraph_forgejo.go` and `cmd/agent-api/main.go`
- `blaupause/factory-host/vorlagen/plattform/agent-api/agent-api.yaml` (`readinessProbe: /readyz`, `progressDeadlineSeconds: 900`)
- Specs `47` (`AK-47-113`, `AK-47-114`) and `52` (`§2.4`, `§2.5`)

### Current Behavior & Root Cause

`cmd/agent-api/bereit.go` keeps `/readyz` returning `503` until every declared `-arbeitsgraph` source completes its initial full Forgejo crawl (`s.snap != nil`) or until `graphReadyWait` (`10m`) elapses. On repositories with 1,300+ issues and full timelines/dependencies, cold warming takes several minutes and under Forgejo contention hits the 10-minute cap, resulting in ~11 minutes of rollout stall or full Management Plane API unavailability after a pod restart, node drain, or OOMKill — even though non-graph routes (streams, tasks, holds, events, capabilities, consent) are immediately ready.

### Concrete Remediation Steps

1. **Decouple `/readyz` from initial work-graph warming:**
   - Update `(*api).ready()` in `cmd/agent-api/bereit.go` so `/readyz` reflects core process readiness (OpenAPI contract, embedded role sources, TLS certificates, and tenant/config initialization) and turns green (`200`) immediately at startup.
   - Ensure all work-graph HTTP routes continue returning `503` (with `Retry-After` and provenance headers indicating cold warming) whenever `s.snap == nil`, while non-graph routes serve normally.
2. **Eliminate full cold crawls on restart (snapshot warm-start and/or webhook invalidation):**
   - Persist the last clean work-graph snapshot (for example in PostgreSQL or the Cell's S3 bucket) so a newly started `agent-api` pod loads the persisted snapshot immediately (marked stale in `X-Fabrik-Antwortstand` until the first live Forgejo confirmation completes) and reconciles only deltas since `Synced`.
   - Pair with Item 5 (`E23.338`) webhook-driven updates so restarts do not re-crawl full historical timelines.
3. **Update Deployment probe timing and Specs:**
   - Update Spec 47 and Spec 52 in the same commit as the code change.
   - Review `progressDeadlineSeconds` in `blaupause/factory-host/vorlagen/plattform/agent-api/agent-api.yaml` while retaining `RollingUpdate` (`maxSurge: 1, maxUnavailable: 0`) and the 5-second `preStop` hook.

### Verification / Acceptance Criteria

- Unit tests (`cmd/agent-api/`): with a stalled or unreachable Forgejo test server, `GET /readyz` returns `200` immediately after startup; non-graph endpoints return `200`; work-graph endpoints return `503` with `Retry-After` until the initial snapshot arrives, then return `200`.
- If snapshot warm-start is implemented: restarting `agent-api` serves the persisted snapshot immediately with `veraltet` provenance and transitions to `aktuell` after the first incremental Forgejo sync.
- Live rollout test in a probe Cell: `kubectl rollout restart deployment/agent-api -n stellwerk` completes in `< 30 s` with zero `503` errors on non-graph Management Plane routes.

### Operational Risks / Migration Notes

- **Temporary graph `503` window without snapshot warm-start:** Previously, during a planned `RollingUpdate`, the old pod kept serving cached work-graph responses while the new surge pod warmed. Decoupling `/readyz` without persisted snapshot warm-start shifts traffic to the new pod immediately, exposing a brief `503` window on graph routes while the new pod warms. Implementing persisted snapshot warm-start alongside readiness decoupling avoids that regression completely.
- **Lease handoff:** Verify `agent-api-schalter` Lease transfer (`cmd/agent-api/schalter_lease.go`) stays clean during rapid pod turnover.

---

## 4. `agent-api` Memory Profiling & Bounded Graph Ingestion (`E23.224`)

### Priority

`P1` — Service stability and OOM prevention as issue graphs and bound Streams grow.

### Scope / Component

- `cmd/agent-api/arbeitsgraph_forgejo.go` (`graphSnapshot`, `graphIssue`, `forgejoIssue`, `forgejoEvent`, `graphPages`, `graphResponseMax`, `graphPageMax`)
- `blaupause/factory-host/vorlagen/plattform/agent-api/agent-api.yaml` (`resources.requests.memory: 256Mi`, `resources.limits.memory: 1Gi`)
- `blaupause/cell-host/vorlagen/plattform/agent-api/arbeitsgraph.yaml` (`arbeitsgraph-grenze: "5000"`)

### Current Behavior & Root Cause

`agent-api` suffered OOMKills under a `384Mi` memory limit during load testing against large work graphs; the limit was raised to `1Gi` (`requests: 256Mi`) as a temporary mitigation (`shortcut` in `agent-api.yaml`).

`arbeitsgraph_forgejo.go` retains full `forgejoIssue` records (including entire markdown `Body` strings) and complete `[]forgejoEvent` slices in memory per issue, duplicating state during snapshot swaps (`graphSnapshot`). As repositories scale toward `arbeitsgraph-grenze: "5000"` and additional non-platform Streams bind their own work-graph repositories (Item 7), resident heap and GC spikes grow unboundedly without explicit memory budgets.

### Concrete Remediation Steps

1. **Profile heap and allocations under multi-stream scale:**
   - Capture Go `pprof` heap and allocation profiles against synthetic fixtures of 2,000–5,000 issues with dense timelines across multiple concurrent Stream repositories to quantify top retainers.
2. **Project minimally during streaming ingestion and enforce hard bounds:**
   - Decode Forgejo API pages incrementally and strip non-essential fields immediately (retain only the structured fields and timeline event types actually read by the graph projection; do not retain raw issue `Body` text after parsing metadata/markers).
   - Enforce explicit bounds on per-issue timeline items, total retained memory/object count per source, and concurrent page decode buffers (`graphColdWorkers`, `graphWorkers`), failing closed or marking truncated sources explicitly rather than OOM-crashing the process.
   - Deduplicate/intern repeated label names, milestone titles, and login strings.
3. **Add OOM regression coverage and right-size container limits:**
   - Add a Go memory-bound regression test (`cmd/agent-api/`) asserting peak heap allocation below a defined ceiling for a 5,000-issue multi-stream synthetic graph.
   - Replace the temporary `shortcut` sizing comment in `agent-api.yaml` with measured `requests`/`limits` and add alerting on working-set memory ratio (`> 80%` of limit).

### Verification / Acceptance Criteria

- Recorded `pprof` heap benchmark on a synthetic 5,000-issue, multi-stream fixture shows stable heap well below the container memory limit (`< 50%` of limit under concurrent read queries).
- Automated Go memory-regression test passes deterministically in CI without AWS dependencies.
- 24-hour soak test in a running Cell shows flat RSS trend and zero OOMKill container restarts.

### Operational Risks / Migration Notes

- **Preserve projection semantics:** Dropping unused raw fields during JSON ingestion must not alter work-graph node states, dependency edges, or `X-Fabrik-Antwortstand` version hashing. All existing tests in `cmd/agent-api/arbeitsgraph*_test.go` must remain green without relaxing assertions.
- **Do not lower memory limits prematurely:** Keep `limits.memory: 1Gi` until profiling and multi-stream soak metrics verify safe headroom.

---

## 5. Forgejo CPU Credit Exhaustion & Polling Reduction (`E23.338`)

### Priority

`P2` — Operational resilience, Forgejo responsiveness, and SSM operator-tunnel stability.

### Scope / Component

- `cmd/agent-api/arbeitsgraph_forgejo.go` (`graphInterval = 8 * time.Second`, `graphListTTL = 1m`, `graphIssueTTL = 5m`, `graphExpiredMax = 20`)
- `cmd/forge-bridge/main.go` (`pollEvery = 15 * time.Second`)
- `infra/cell-addons/main.tf` and `infra/zellen/<cell>.yaml` (`spec.argocd.reconciliationTimeout`, default `"60s"`, and optional `spec.argocd.reconciliationJitter`, `a6befd8c3`)
- `infra/cell/eks.tf` (`system-ondemand` on burstable `t4g.large`; optional `zentrale-daten-ondemand` on non-burstable `m7g.xlarge` controlled by `spec.datenKnoten`)
- `infra/tunnel.sh` (SSM tunnel to private EKS API through system node)

### Current Behavior & Root Cause

The XS system node pool (`system-ondemand`) runs on burstable `t4g.large` instances (2 vCPU with finite CPU credits). Multiple cluster components poll Forgejo continuously over TLS:

- `agent-api`: polls every bound Stream repository every `8s`, refreshes full issue lists every `60s`, and re-fetches up to 20 issue timelines/dependencies per cycle (`5m` TTL).
- `forge-bridge`: polls Forgejo every `15s`.
- Argo CD: polls Forgejo Git repositories every `60s`.

Under sustained polling and TLS handshake load, `t4g.large` CPU credits drain to zero and AWS throttles the instance to baseline CPU (~20%). Because SSM tunnels (`infra/tunnel.sh`) and core control-plane agents share the system node, credit exhaustion causes `net/http: TLS handshake timeout` errors on operator tunnels, slows Forgejo/PostgreSQL queries, and triggers cascading readiness probe failures.

### Concrete Remediation Steps

1. **Profile Forgejo API callers:**
   - Measure request counts, endpoints, and CPU impact per technical account (`agent-api-leser*`, `task-bridge-*`, `argocd`, `forgejo-export`) over a representative idle and active window.
2. **Replace high-frequency polling with webhooks, conditional requests, and backoff:**
   - **`agent-api`:** Support HTTP conditional requests (`ETag` / `If-None-Match` and `If-Modified-Since`) where Forgejo supports them, add an HMAC-verified Forgejo webhook receiver to trigger immediate incremental sync on issue/label/milestone changes, increase the background fallback poll interval (for example `60s`–`300s`), and apply exponential backoff on errors.
   - **`forge-bridge`:** Migrate from `15s` active polling (`cmd/forge-bridge/main.go`) to Forgejo webhooks with a slower fallback reconciliation loop (`60s`–`120s`).
   - **Argo CD:** Configure a Forgejo push webhook pointing at Argo CD's webhook receiver and raise `spec.argocd.reconciliationTimeout` in `infra/zellen/<cell>.yaml` from the default `60s` to `180s`–`300s` (with optional `reconciliationJitter`).
3. **Evaluate non-burstable compute or tunnel isolation:**
   - For busy permanent Cells, evaluate enabling `spec.datenKnoten: 1` (`zentrale-daten-ondemand`, non-burstable `m7g.xlarge`, already declared in `infra/cell/eks.tf`) to offload Forgejo and PostgreSQL off `t4g.large`, or replacing `t4g.large` in `system-ondemand` with a non-burstable instance type (`m7g.large` / `c7g.large`).
   - Isolate operator SSM tunnel termination from bursty Forgejo/CI workloads (or pin a dedicated low-load system node) so high Forgejo load never drops `infra/tunnel.sh`.
4. **Add monitoring:** Alert on `AWS/EC2 CPUCreditBalance` dropping below a safe threshold on any remaining `t4g.*` nodes and on elevated Forgejo request latency.

### Verification / Acceptance Criteria

- Steady-state Forgejo request volume during idle periods decreases by `>= 70%` compared to pre-change baseline, while webhook-delivered updates remain within the Spec 47 freshness target.
- Over a 24-hour soak run, `CPUCreditBalance` on any `t4g.*` node remains stable or recovering (zero throttling episodes), or Forgejo/system workloads run on non-burstable instances within the declared Cell budget.
- Operator SSM tunnel (`infra/tunnel.sh <cell>`) sustains continuous `kubectl` and port-forward connectivity without `TLS handshake timeout` under concurrent Forgejo sync and backup load.

### Operational Risks / Migration Notes

- **Budget and quota check:** Switching to non-burstable nodes or enabling `spec.datenKnoten: 1` adds On-Demand vCPU and monthly cost; check `spec.budgetDeckel` (`infra/zellen/<cell>.yaml`), `spec.quote` (`infra/konten/<account>.yaml`), and `stellwerk/kapazitaet.yaml` before applying.
- **Spec freshness invariant:** `cmd/agent-api/arbeitsgraph_abgleich_test.go` currently enforces `graphInterval + graphBudget <= 10s`. Moving to webhook-driven updates with a slower fallback interval requires updating Spec 47/Spec 52 and the provenance freshness check in the same commit.
- **Webhook security:** Provision all new Forgejo webhooks declaratively via `infra/forgejo-bau/bootstrap.py` with unique HMAC-SHA256 secrets stored in Secrets Manager and synced via ESO.

---

## 6. Zentrale PostgreSQL HA & Backup Job Resilience (`E14.124`)

### Priority

`P2` — Database availability during node maintenance and elimination of spurious backup CronJob failures.

### Scope / Component

- `infra/zentrale/templates/database.yaml` (`Cluster/postgres`, `spec.instances: 1`, `affinity`, `nodeMaintenanceWindow`)
- `infra/zentrale/values.yaml` and `infra/zentrale/eingabe/<cell>.yaml`
- `infra/forgejo-sicherung/sicherung.py` (`DUMP`, `KOPIE`, `ALLE`, `cronjob("forgejo-dump", ...)`) and `infra/forgejo-sicherung/daten.py` (`postgres_sichern`)

### Current Behavior & Root Cause

CloudNativePG `Cluster/postgres` in `infra/zentrale/templates/database.yaml` runs a single instance (`instances: 1`) without pod anti-affinity. Whenever the hosting EKS node rotates or drains (AMI upgrades, node replacement, or maintenance via `postgresWartung: true`), PostgreSQL must unmount and remount its EBS PVC, causing a ~3-minute outage across Keycloak, Forgejo, the Event Log, and the Systeme database.

During any such restart, the 15-minute `forgejo-dump` CronJob (`5,20,35,50 * * * *`, `backoffLimit: 1`) executes `pg_dump` immediately with no readiness wait or retry logic, failing at once with `Connection refused`.

### Concrete Remediation Steps

1. **Scale CNPG `Cluster/postgres` to `instances: 2` with Pod Anti-Affinity:**
   - Make `postgres.instances` configurable via `infra/zentrale/values.yaml` (defaulting to `2` for permanent multi-node Cells while allowing `1` on single-node disposable probe Cells) and template `spec.instances` in `infra/zentrale/templates/database.yaml`.
   - Configure CNPG pod anti-affinity (`enablePodAntiAffinity: true`, `podAntiAffinityType: required`, `topologyKey: kubernetes.io/hostname`; extend to `topology.kubernetes.io/zone` once multi-AZ node pools are used).
   - Ensure the target node pool provides at least 2 schedulable nodes (`spec.systemKnoten >= 2`, or 2 nodes in `zentrale-daten-ondemand` when `datenPool` is enabled).
   - Verify Zentrale NetworkPolicies allow CNPG primary↔standby replication traffic (`TCP 5432`) and CNPG instance-manager status/metrics traffic (`TCP 8000`) between pods labeled `cnpg.io/cluster: postgres`.
   - Use controlled CNPG switchover (`primaryUpdateMethod: switchover`, `primaryUpdateStrategy: unsupervised`, or `kubectl cnpg promote` prior to draining) instead of single-instance downtime maintenance.
2. **Add bounded readiness wait and retry to PostgreSQL backup CronJobs:**
   - Update `DUMP` and `KOPIE` in `infra/forgejo-sicherung/sicherung.py` and `postgres_sichern` in `infra/forgejo-sicherung/daten.py` to wait for `postgres-rw` readiness (`pg_isready` / bounded retry loop with backoff up to 90–120 s, well inside `activeDeadlineSeconds: 600`) before invoking `pg_dump`.
   - Re-render the Cell backup manifests via `sicherung.py zentrale` and keep `concurrencyPolicy: Forbid` and secret-leak scanning intact.

### Verification / Acceptance Criteria

- `kubectl -n zentrale get cluster postgres` shows `Instances: 2`, `Ready instances: 2`, `Cluster in healthy state`, with `postgres-1` and `postgres-2` placed on distinct nodes.
- Draining the node hosting the primary triggers CNPG failover/switchover with `< 15 s` write interruption (down from ~3 min), and Keycloak, Forgejo, and `agent-api` resume cleanly without manual restarts.
- Running `forgejo-dump` and `postgres-sicherung` concurrently with a controlled primary switchover succeeds with exit 0, valid `pg_restore --list`, and matching SHA-256 receipts.
- Existing `sicherung.py postgres-probe` restore drill continues passing with RPO/RTO inside declared limits.

### Operational Risks / Migration Notes

- **Single-node scheduling deadlock:** Enabling `instances: 2` with `required` hostname anti-affinity on a Cell with only 1 node in the target pool leaves `postgres-2` permanently `Pending`. Scale the target node pool to `>= 2` nodes before increasing `instances` to `2`.
- **Resource & EBS footprint:** A second PostgreSQL instance adds one 10 GiB `gp3` PVC plus `512Mi` memory request (`1Gi` limit) and `250m`–`500m` CPU request; validate capacity before rolling out.
- **Primary-only snapshot semantics:** Keep `forgejo-dump` and `postgres-sicherung` connected to `postgres-rw` (primary), because `SYSTEME_SNAPSHOT` in `daten.py` relies on `pg_export_snapshot()`, which requires the primary instance. Never delete CNPG PVCs or `Cluster/postgres` during upgrade.

---

## 7. Workbench UI Acceptance & Per-Stream Work-Graph Reader Isolation (`E23.319`, `E23.320`)

### Priority

`P1` — Authorization verification and least-privilege Forgejo token isolation (code merged; live operational verification and Stream binding audit open).

### Scope / Component

- Management Plane Workbench UI (`web/src/pages/Werkbank.tsx`, `web/src/data/werkbank/erlaubt.ts`, `web/src/components/werkbank/`)
- `cmd/agent-api` (`erlaubt` action projection, `limit=200` pagination on list routes, `-arbeitsgraph` and `-arbeitsgraph-konto`)
- `infra/cell-addons/cell_host.tf` (`local.graph_quellen` → `graphQuellen`)
- `blaupause/cell-host/vorlagen/plattform/agent-api/arbeitsgraph.yaml` and `blaupause/factory-host/vorlagen/plattform/agent-api/agent-api.yaml`
- `infra/forgejo-bau/eingabe/<cell>.json` (`konten: agent-api-leser-<stream>`) and `infra/external-secrets/eingabe/<cell>.yaml`

### Current Behavior & Root Cause

Both implementation tickets are merged:

- **`E23.319`:** The Workbench UI gates every interactive action strictly on the server-returned `erlaubt` array, supports task click-through across Lanes, List, and Graph views (including reduced tasks), and `agent-api` supports `limit=200` pagination across list routes.
- **`E23.320`:** `infra/cell-addons/cell_host.tf` builds `graphQuellen` from `agent-api-leser-<stream>` entries in `infra/forgejo-bau/eingabe/<cell>.json` (or `infra/digest/eingabe/<cell>.json`), rendering one dedicated `ExternalSecret/agent-api-forgejo-<stream>` per Stream and passing `-arbeitsgraph-konto` to `agent-api` so each non-platform Stream reads its own Forgejo repository with a least-privilege token rather than reusing the platform `agent-api-leser` account.

Two operational gaps remain open before closing both items:

1. Live end-to-end UI and API verification has not yet been executed in a running Cell using synthetic non-owner accounts across distinct role profiles.
2. Each deployed Cell and non-platform Stream must be audited and wired so no non-platform Stream falls back to or shares the platform `agent-api-leser` token.

### Concrete Remediation Steps

1. **Bind every non-platform Stream to a dedicated least-privilege Forgejo reader token:**
   - For every non-platform Stream with a Forgejo work-graph repository, declare an account `agent-api-leser-<stream>` under `konten` in `infra/forgejo-bau/eingabe/<cell>.json` with `recht: "read"`, `scopes: ["read:issue", "read:repository"]`, `repository: "<org>/<stream-repo>"`, and a dedicated Secrets Manager secret path under `ablage`.
   - Declare the corresponding Secrets Manager entry in `infra/external-secrets/eingabe/<cell>.yaml` so ESO syncs `ExternalSecret/agent-api-forgejo-<stream>` into `stellwerk`.
   - Run `infra/forgejo-bau/bootstrap.py <cell>` to provision the token into Secrets Manager and confirm that the platform account `agent-api-leser` is **not** a collaborator on any non-platform Stream repository.
   - Apply `make ausrollen CELL=<cell>` (updating `cell-addons` / `graphQuellen`) and verify Argo CD syncs `agent-api-eingabe` (`arbeitsgraph` and `arbeitsgraph-konto`) and the per-stream `ExternalSecret` objects.
2. **Run live Workbench UI and pagination acceptance with synthetic non-owner accounts:**
   - Using strictly synthetic Keycloak test accounts (never an operator or owner login) spanning at least three role profiles — Stream member (read-only), Stream lead (write/decision verbs), and Governance/Steward (read-only / reduced task visibility) — open the Management Plane through the local tunnel.
   - Verify on Workbench and Task pages (Lanes, List, Graph, including reduced tasks) that:
     - Only actions present in each API response's `erlaubt` array are enabled in the UI.
     - Direct API write attempts for verbs absent from `erlaubt` return `403`.
     - Clicking any task (including reduced tasks) opens its details panel/route cleanly.
   - Call paginated list routes (`tasks`, `holds`, `events`, `kosten`) with `?limit=200` and follow `continue` cursors on datasets larger than 100 items to verify complete, non-truncated pagination.

### Verification / Acceptance Criteria

- `kubectl -n stellwerk get configmap agent-api-eingabe -o yaml` lists every non-platform Stream in both `arbeitsgraph` and `arbeitsgraph-konto`, and every `ExternalSecret/agent-api-forgejo-<stream>` reports `STATUS=SecretSynced` / `Ready=True`.
- Negative Forgejo token checks confirm:
  - Platform `agent-api-leser` token receives `403`/`404` when querying any non-platform Stream repository.
  - Each `agent-api-leser-<stream>` token receives `200` on its own Stream repository and `403`/`404` on `<org>/<factory-repo>` and every other Stream repository.
- Recorded live acceptance evidence (per synthetic role profile, without real user data or credentials) confirms `erlaubt` action gating, task click-through across all views, and `?limit=200` pagination with `continue` cursors.

### Operational Risks / Migration Notes

- **Pod restart on ConfigMap update:** After adding a new Stream to `graphQuellen` (`agent-api-eingabe`), ensure the `agent-api` Deployment rolls so the new `-arbeitsgraph-konto` flag and `/run/fabrik/forgejo-<stream>/token` volume mount are picked up (`fabrik.example.org/eingabe-sha256` where pinned).
- **Coupling with Items 3 and 4:** Each additional Stream repository bound in `graphQuellen` increases `agent-api` cold-read startup time and heap consumption; sequence new large Stream bindings with Items 3 (`E23.263`) and 4 (`E23.224`).
- **Synthetic accounts hygiene:** Declare temporary acceptance accounts only via Keycloak inputs (`infra/zentrale/eingabe/<cell>.yaml`) with synthetic identities under reserved domains (`example.org`) and remove them declaratively after acceptance completes.
