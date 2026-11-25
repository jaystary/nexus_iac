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
