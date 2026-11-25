# Probe runs

The record of the runs on AWS that prove this repository: each one a throwaway probe installation, applied from `main`,
checked by the steps of [`tools/ausrollen/ausserhalb-iac.md`](../tools/ausrollen/ausserhalb-iac.md) and torn down. The
coordinator adds a run after its teardown, from the run's logs. A run's place is written before it ends, and says so;
its result is filled in only from its logs. No installation name, account number or resource id stands here.

Earlier runs (24.11.2026, and runs 1 to 3 of 25.11.2026) are recorded only in the comments of issue #14 and in the pull
requests that fixed what they found.

## 2026-11-25, from `main` `5c3044c`

| | |
|---|---|
| Commit applied | `5c3044c`; the later commits up to `1f53df7` change only the runbook |
| Host chart | `0.1.22` (`infra/host/chart/Chart.yaml` at `5c3044c`) |
| Bring-up | 95 minutes |
| After the bring-up | 9 units plan no change; 8 Argo CD Applications `Synced` and `Healthy` |
| Streams | two Streams created and removed through the Gate |
| Core (B6.2) | kernel node 2/2 ready; block 4a, Stream mTLS, 4b and 4c wired; receipts signed with the real KMS signer; 4e preflight 8/8; 4f archive, verify and restore with equal projections digests |
| Faults found and fixed on `main` during the run | pull requests #77, #78, #79 (identity unit) and #81, #83, #85 (runbook block 4f) |
| Teardown | 31 minutes; destroy exit 0, 9 units succeeded |
| Inventory after teardown | empty; OpenTofu state and the two KMS keys kept |

## Next run, from `main` `1f53df7`, in one pass

**Not yet recorded: the run is in progress.** Its row is filled in from its logs after its teardown, in the form above.

| | |
|---|---|
| Commit applied | `1f53df7` |
| Host chart | `0.1.22` |
| Bring-up | *(pending)* |
| After the bring-up | *(pending)* |
| Streams | *(pending)* |
| Core (B6.2) | *(pending)* |
| Faults found and fixed on `main` during the run | *(pending)* |
| Teardown | *(pending)* |
| Inventory after teardown | *(pending)* |
