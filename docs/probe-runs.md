# Probe runs

The record of the runs on AWS that prove this repository: each one a probe installation applied from `main` and
checked by the steps of [`tools/ausrollen/ausserhalb-iac.md`](../tools/ausrollen/ausserhalb-iac.md). The coordinator
adds a run from its logs. A run's place is written before it ends, and says so; its result is filled in only from its
logs. No installation name, account number or resource id stands here.

The runs from 25.11.2026 on are here. Earlier runs (24.11.2026, and runs 1 to 3 of 25.11.2026) are recorded only in the
comments of issue #14 and in the pull requests that fixed what they found.

## 2026-11-25, from `main` `5c3044c`

| | |
|---|---|
| Commit applied | `5c3044c`; the later commits up to `1f53df7` change only the runbook |
| Host chart | `0.1.22` (`infra/host/chart/Chart.yaml` at `5c3044c`) |
| Bring-up | 95 minutes |
| After the bring-up | 9 units plan no change; `make installation-diff` exit 0 |
| Streams | two Streams created through the Gate; at the end 8 Argo CD Applications `Synced` and `Healthy`, two of them the Streams (7 before the second Stream) |
| Core (B6.2) | kernel node 2/2 ready; block 4a, Stream mTLS, 4b and 4c wired; receipts signed with the real KMS signer; 4e preflight 8/8; 4f archive, verify and restore with equal projections digests |
| Not run in this run | the issuer check from a pod (A6.5) and the controller wait of B6.2 step 3 |
| Faults found and fixed on `main` during the run | #80, #82, #84 (runbook block 4f; closed by pull requests #81, #83, #85); pull requests #77, #78, #79 (identity unit) |
| Issues closed by the run | #73, #45 (closed after the run and its teardown) |
| Teardown | 31 minutes in all. Streams out through the Gate (21:28 to 21:42 UTC): for each Stream a drain pull request with check and gate success, quiesce, detach with `ready_for_deletion=true`, namespace deleted; `stream namespaces left: 0`. Destroy (21:43 to 21:58 UTC): exit 0, 9 units succeeded |
| Inventory after teardown | empty; OpenTofu state and the two KMS keys kept (scheduling them for deletion is the teardown's last step, on the owner's go) |

## 2026-11-25, from `main` `1f53df7`, in one pass after a full teardown

The installation stays up after its checks; teardown and inventory are not part of this run.

| | |
|---|---|
| Commit applied | `1f53df7` |
| Host chart | `0.1.22` |
| Bring-up | 90 minutes to the last working check (21:59 to 23:29 UTC), 101 minutes with every block below (23:40 UTC); one pass, no step repeated, no hand patch. The image mirror ran from 22:11 to 23:03 UTC and was the only work of the last 40 of those minutes (#90) |
| After the bring-up | 9 units plan no change; `make installation-diff` exit 0 |
| Streams | two Streams created through the Gate (pull request, check, approval, merge; the first virtual cluster ready after 295 s); 7 Argo CD Applications `Synced` and `Healthy` before the second Stream |
| Core (B6.2) | kernel node 2/2 ready; block 4a, Stream mTLS (unauthenticated post 401), 4b and 4c wired; receipts with the real KMS signer; 4e preflight 8/8; 4f archive, verify and restore, unpatched; the issuer check from a pod (A6.5): discovery 200, issuer matches; the entry Gateway `Programmed` |
| Also run | the secret-scan drill (B3, drill 6): 0 hits; the views key rotation (B3.9) with a full apply, 9 units succeeded |
| Not run in this run | the login of a person through the connect page in a browser (the check stops at the redirect to the identity service); the token of the login check carries no groups because the check uses the admin client |
| Faults found and fixed on `main` during the run | none in the run. Opened from it: #89 (the sleep check reads a database cluster the installation does not have), #90 (the mirror) |
| Issues closed by the run | #74 (this record) |
| Teardown | none: the installation stays up |
| Inventory after teardown | none |

## 2026-11-27, from `main` `471c766`, Stage-1 live bring-up with empty-mirror benchmark (#90)

The installation stays up after its checks for subsequent enterprise acceptance; teardown and inventory are not part of this run (only temporary probe Streams were removed through the Gate).

| | |
|---|---|
| Commit applied | `471c766` (pinned `nexus_v2` `125cc96f` chart `0.2.7`, `nexus-workspaces` `93587201` charts `installation 0.1.6` / `boundary 0.1.1` / `adapter 0.2.0` / `scheduler 0.1.0`) |
| Host chart | `0.1.37` (observability chart `0.1.7`) |
| Image mirror (#90, empty ECR) | **2 min 44 s (`164 s`)** wall-clock (14:47:09 to 14:49:53 UTC): four charts pushed from the operator's machine, then the CodeBuild mirror run in the installation's VPC `SUCCEEDED` in `140 s` (`QUEUED 1 s`, `PROVISIONING 22 s`, `BUILD 115 s`; `spiegel: 39 lines in 110 s`, build log tally: 37 copied, 2 present for the two charts pushed moments earlier, 39 unique, 0 duplicates) — down from **52 minutes** (22:11 to 23:03 UTC) for the 38-line list at `1f53df7` on 2026-11-25 (one line fewer than now), before #90 |
| Bring-up | 59 minutes to zero-drift full stack including RDS `enterprise` database (14:34 to 15:33 UTC: `infra/cell` 11 min, empty-ECR `make spiegel` 2 min 44 s, RDS PostgreSQL 18.6 9 min, Pass 1 + Pass 2 + `kind: schema-pg-rds` bootstrap); no hand patch |
| After the bring-up | 11 units plan no change; `make installation-diff` exit 0; 7 Argo CD Applications `Synced` and `Healthy` (including `kind: schema-pg-rds` adapter release) |
| Enterprise RDS (`kind: schema-pg-rds`) | adapter Namespace owned solely by `charts/adapter`, `A9` adapter pod admission policy verified live (denied pod missing `nodeSelector`), `enterprise-owner-db` / `enterprise-api-db` / `catalog-writer-db` / `enterprise-seal-key` synced via ESO, `datenbank-rollen` `bootstrap-enterprise.sql` fail-closed `DO $verify$` + `DO $verify_logins$` passed (`enterprise` DB, `btree_gist`, 4 non-inheriting roles) |
| Streams | three temporary probe Streams (`shared` standalone, `shared` `usesKernel: true`, and `pool: own`) created through the Gate (PR check + KMS-signed gate 6.9–11.7 s; vCluster ready 126–257 s); Karpenter provisioned `shared` and `workspace-own-*` (`86.5 s`) nodes on demand; `podPidsLimit=4096` verified across all nodes; zero base pods colocated on Stream nodes (#102); live `K3` hourly usage metering (`POST /v1/usage-append`, `outcome=accepted`) observed across all 3 Streams; all 3 temporary Streams drained/quiesced/detached/tombstoned and removed cleanly through the Gate (`0` Stream namespaces left) |
| Core (B6.2) | kernel node 2/2 ready, `kernel-node check` OK; block `4a` live Stream SPIFFE mTLS positive (`readyz=200`, unauth `401`, auth `403`, gateway verified stream) and negative (`DNS` and `TCP 8443` refused); `4b` S3 publish (`aws:kms` + 412 read-back); `4c` KMS Ed25519 signer wired + live `/v1/gate` and C2SP `/v1/checkpoint` receipts cryptographically verified; `4e` preflight `8/8` + `10/10` `workspace.host.ceilings` alert rules live in Mimir; `4f` S3 archive, `kernel-node verify`, and scratch RDS `restore` + `verify` with equal `projections` digests (`after=0`, `node_signer_errors=0`); `A6.5` discovery `200`, `matches=True`; Connect Page `HTTP/2 302` OAuth2 PKCE redirect via `entry` Gateway |
| Not run in this run | B6.2 block `4d` (live multi-source `kernel/enterprise.generated.yaml` merge, `checksum/input`, and view-paging check); interactive browser login through the connect page (check stops at OIDC PKCE redirect); Forgejo native Bearer JWT auth (`471c766` pins Forgejo `15.0.11-rootless` with `git-token` PAT auth) |
| Faults found and fixed on `main` during the run | none |
| Issues closed by the run | #90 (fresh empty-mirror duration and zero-duplicate proof) |
| Teardown | none: the installation stays up (temporary probe Streams removed through the Gate) |
| Inventory after teardown | none |
