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

## Next run, from `main` `1f53df7`, in one pass

**Not yet recorded: the run is in progress.** Its row is filled in from its logs, in the form above. The installation
may stay up after its checks; then teardown and inventory stay empty here.

| | |
|---|---|
| Commit applied | `1f53df7` |
| Host chart | `0.1.22` |
| Bring-up | *(pending)* |
| After the bring-up | *(pending)* |
| Streams | *(pending)* |
| Core (B6.2) | *(pending)* |
| Not run in this run | *(pending)* |
| Faults found and fixed on `main` during the run | *(pending)* |
| Issues closed by the run | *(pending)* |
| Teardown | *(pending)* |
| Inventory after teardown | *(pending)* |
