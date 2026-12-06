# Hand steps of an installation

This file is the one list of what a person does outside OpenTofu to bring an installation of this repository up and take it down again: each step with its exact command and the check after it. The sections after the two tables hold the commands of each step. Everything else is declared in the units of `infra/` and applied by `make ausrollen`.

Placeholders: `<installation>` (the manifest `infra/installationen/<installation>.yaml`, also the `kubectl` context), `<account>` (the account file `infra/konten/<account>.yaml`), `<region>`, `<factory>` and the other fields named in A6 ("Placeholders and their sources"), `<port>` (the port `infra/zentrale/wurzel/keycloak_proxy.py` prints). Every command runs from the root of this repository with an AWS profile of an admin. Inputs of a real installation stay out of Git.

## Order of an installation

| # | Step | Who | Command | Check before the next step |
|---|---|---|---|---|
| 0 | Inputs | Admin | the account file (A1 step 5), the manifest `infra/installationen/<installation>.yaml`, `infra/external-secrets/eingabe/<installation>.yaml` and `infra/zentrale/eingabe/<installation>.yaml` after the example `nordwind`; the values of A1 steps 1 to 6; `spec.workspaces.installationReady: false` and, with `spec.core`, `spec.core.kernelReady: false` | `python3 infra/installationen/check.py infra/installationen/<installation>.yaml` ends `0 finding(s)`; `python3 infra/konten/check.py infra/konten/<account>.yaml` exits 0 |
| 1 | Host | Coordinator | `TG_FILTER=./infra/cell make ausrollen INSTALLATION=<installation>` | exit 0 |
| 2 | Tunnel | Admin | `bash infra/tunnel.sh <installation>` in its own terminal, open to the end | `kubectl --context <installation> get --raw /readyz` prints `ok` |
| 3 | Mirror and chart digests | Coordinator | `make spiegel INSTALLATION=<installation>` (only with `spec.registry.art: eigen`, from the checkout step 1 applied): it pushes the charts, then the CodeBuild project `<installation>-spiegel` of `infra/cell` copies the images inside AWS (issue #90) and its log is printed; run it once, never two at a time; set the two digests it prints (Issue #4) | the log names each line of `infra/spiegel/images.txt` once, as `copied  <ref>` or `present <ref>`, and ends `spiegel: build SUCCEEDED`; `spec.host.chart` and `spec.host.observability` carry version and digest |
| 4 | Layer artifacts, and the kernel's with `spec.core` | Coordinator | A6.1; with `spec.core` also B6.1 | the pins of A6.1 and B6.1 are set in the manifest |
| 5 | Pass 1 | Coordinator | `make ausrollen INSTALLATION=<installation>` (A5.1 (1)): `infra/external-secrets`, `infra/spire/aws`, `infra/cell-addons`, `infra/datenbank`, `infra/zentrale/wurzel`; `infra/zentrale/keycloak` is left out | exit 0 |
| 6 | Pods under Cilium | Coordinator | A2 step 1 | `every pod is under Cilium` |
| 7 | Identity service | Coordinator | A5.1 (2): `python3 infra/zentrale/wurzel/keycloak_proxy.py --context <installation>` kept running, then `make ausrollen INSTALLATION=<installation> KEYCLOAK_PROXY=http://127.0.0.1:<port>`; with `spec.workspaces.connect` the force-sync of Issue #5 row 6 | exit 0 |
| 8 | Git service | Coordinator | A5.2: `python3 infra/forgejo-bau/bootstrap.py <installation>` and its force-sync | `done`; `externalsecret/git-token` `Ready` |
| 9 | `installation.yaml` | Coordinator | A6.2, then A6.3 (first pull request, clone, `bootstrap.py` again) | `instance /tmp/installation.yaml: ok`; `merged PR #1`; `done` |
| 10 | Pass 2 | Coordinator | without `spec.core` A6.4, with it B6.2 step 3 (`installationReady: true`, and `kernelReady: true`), each ending with a full `make ausrollen INSTALLATION=<installation> KEYCLOAK_PROXY=http://127.0.0.1:<port>` | every Application `Synced/Healthy`; `deployment "workspace-controller" successfully rolled out` |
| 11 | Installation ready | Coordinator | A6.5 (drift, and the issuer from a pod); `make ausrollen-plan INSTALLATION=<installation> KEYCLOAK_PROXY=http://127.0.0.1:<port>` | `installation-diff` exit 0; `matches=True`; no unit plans a change |
| 12 | Streams | Member of `deklaration` (a realm admin puts that person into `/forgejo`, A5.4) | one pull request per Stream to the declaration repository (A6.6 step 1), then the identity unit's apply (A6.6 step 2a) | the Stream's `vc-<stream>` is ready; its three groups are in the unit's state |
| 13 | People | Realm admin, person | A5.3, A5.4, Issue #5 | a person's `kubectl` reaches a Stream |

A standing installation is checked by hand until a scheduled check exists: `make ausrollen-plan INSTALLATION=<installation> KEYCLOAK_PROXY=http://127.0.0.1:<port>` plans no change in any unit, and `make installation-diff INSTALLATION=<installation>` exits 0. The first such plan after `infra/zentrale/keycloak` began to read the Stream namespaces shows what `infra/zentrale/keycloak/README.md`, "What a plan shows on an existing installation", says: adds only, `0 to destroy`; read it before any apply.

## Teardown of an installation

Only an installation with an end, and awake (`python3 infra/installationen/check.py --ende <installation>` exits 0); for any other, and for one with `spec.betrieb: schlaf`, `prevent_destroy` in `infra/root.hcl` refuses every `destroy`: wake it first ("Sleeping and waking an installation"). OpenTofu state stays, and every teardown excludes the KMS keys, which keep their state entries. The order inside `make abbauen` (the Streams' objects, the drain of Karpenter, `infra/cell` last) is declared in the units.

| # | Step | Who | Command |
|---|---|---|---|
| 1 | Streams out | Member of `deklaration` | each Stream through the Gate: A6.6 step 7; a Stream with `usesKernel: true` by B6.2 steps 5a to 5d |
| 2 | Plan | Coordinator | with the tunnel and `python3 infra/zentrale/wurzel/keycloak_proxy.py --context <installation>` running: `make abbauen-plan INSTALLATION=<installation> KEYCLOAK_PROXY=http://127.0.0.1:<port>`; no `aws_kms_key` is planned for destruction |
| 3 | Teardown | Admin | `make abbauen INSTALLATION=<installation> KEYCLOAK_PROXY=http://127.0.0.1:<port>`; without `KEYCLOAK_PROXY` the unit `infra/zentrale/keycloak` stops in its hook and nothing after it is destroyed. A failed run is followed by the same command, never by `make ausrollen` |
| 4 | Snapshots | Coordinator | `for s in $(aws ec2 describe-snapshots --region <region> --owner-ids self --filters Name=tag:fabrik.example.org/installation,Values=<installation> --query 'Snapshots[].SnapshotId' --output text); do aws ec2 delete-snapshot --region <region> --snapshot-id "$s"; done` (AWS keeps the DLM snapshots when the policy goes) |
| 5 | Retained volumes | Coordinator | "Delete the retained volumes of a removed installation" (Issue #4) |
| 6 | Nothing left | Coordinator | with `<filter>` = `Name=tag:fabrik.example.org/installation,Values=<installation>`: `aws ec2 describe-instances --region <region> --filters <filter> Name=instance-state-name,Values=pending,running,shutting-down,stopping,stopped --query 'length(Reservations[].Instances[])'`, and with the same filter `describe-volumes` (`length(Volumes)`), `describe-snapshots --owner-ids self` (`length(Snapshots)`), `describe-network-interfaces` (`length(NetworkInterfaces)`), `describe-vpcs` (`length(Vpcs)`); `aws rds describe-db-instances --region <region> --query "length(DBInstances[?starts_with(DBInstanceIdentifier, '<installation>-')])"`; `aws secretsmanager list-secrets --region <region> --include-planned-deletion --filters Key=name,Values=fabrik/<factory>/<installation>/ --query 'length(SecretList)'`; `aws s3api list-buckets --query "length(Buckets[?starts_with(Name, '<installation>-')])"`; A1 step 7; for what EKS leaves without the installation's tag, the same EC2 counts with `Name=tag:kubernetes.io/cluster/<installation>,Values=owned` plus `describe-launch-templates` (`length(LaunchTemplates)`), `aws ec2 describe-network-interfaces --region <region> --filters Name=tag:cluster.k8s.amazonaws.com/name,Values=<installation> --query 'length(NetworkInterfaces)'` and `aws ec2 describe-security-groups --region <region> --filters Name=tag:aws:eks:cluster-name,Values=<installation> --query 'length(SecurityGroups)'`. Every count is 0; `aws resourcegroupstaggingapi get-resources --region <region> --tag-filters Key=fabrik.example.org/installation,Values=<installation> --query 'ResourceTagMappingList[].ResourceARN'` names only KMS keys (its index lags for hours; the answer of EC2 counts) |
| 7 | KMS keys | Coordinator, on the owner's go | per key of step 6 (the volume key of `infra/cell`; with `spec.core` also `kern_signer` and, when `spec.core.authorityStore.enabled` was set, `kern_identity_link_dek` of `infra/datenbank`): `aws kms schedule-key-deletion --key-id <id> --pending-window-in-days 7`; `aws kms cancel-key-deletion --key-id <id>` takes it back within the seven days. Before an installation of the same name is built on a scheduled kernel key, keep its public entry (B6, "Key rotation and replacement") |

## Resetting a non-prod installation (issue #175)

Wipes only the `kern` journal database and (when declared) the `enterprise` adapter database, revokes active Keycloak sessions, and prunes runtime-created non-platform `/{factory}/{stream}/<role>` subgroups so a synthetic non-production installation (`spec.typ: bau|exp`, `spec.datenklasse: synthetisch`, and either an end date in `spec.lebensdauer` or explicit `spec.nonprod.allowCellReset: true`) restarts cleanly on a new monotonic generation (`<unset> -> gen-0001 -> gen-0002 -> ...`, avoiding S3 WORM Object Lock collisions and D17 equivocation alerts). Never touches Forgejo, `keycloak`/`forgejo`/`rule_store` databases, OpenTofu-managed Keycloak objects (`probeUser`, `/forgejo`, platform `admin`/`gitops`/`lead` groups), human users, Streams/vClusters, or KMS keys. Verified live on AWS (`bau`, `synthetisch`, `<unset> -> gen-0001` on `2026-12-03`).

| # | Step | Who | Command | Check before the next step |
|---|---|---|---|---|
| 0 | Snapshot user groups *(optional)* | Admin | before `prepare`, export non-platform `/{factory}/{stream}/<role>` group memberships for human operators you want to re-attach after reset (`prepare` prunes non-platform subgroups so `workspace-controller` recreates them cleanly during `reconcile`, which detaches users from those non-platform subgroups) | snapshot saved outside Git |
| 1 | Dry-run plan | Coordinator | with `bash infra/tunnel.sh <installation>` running: `python3 tools/ausrollen/reset_nonprod_cell.py --manifest infra/installationen/<installation>.yaml --next-generation <gen-NNNN> --kube-context <installation>` | exit 0; `pinGateReady: True`, `clusterAttested: true`, and strict `+1` monotonic generation |
| 2 | Phase 1 (`prepare`) | Coordinator | keep `python3 infra/zentrale/wurzel/keycloak_proxy.py --context <installation>` running (or pass a local Keycloak port-forward port), then run `HTTPS_PROXY=http://127.0.0.1:<port> python3 tools/ausrollen/reset_nonprod_cell.py --manifest infra/installationen/<installation>.yaml --next-generation <gen-NNNN> --execute --phase prepare --confirm-installation <installation> --kube-context <installation>` (`reset_nonprod_cell.py` strips loopback proxy variables automatically when calling `aws rds describe-db-instances`, pauses owning `ApplicationSet`s before child `Application`s, ignores historical `Succeeded`/`Failed` pods, and drops `kern` + `enterprise` `WITH (FORCE)` in an ephemeral `zentrale` Job) | exit 0; `step4a_drop_databases.cleanedUp: true`, `cleanupErrors: []` |
| 3 | Bump generation & apply `cell-addons` | Coordinator | set `spec.core.generation: "<gen-NNNN>"` in `infra/installationen/<installation>.yaml`, run `python3 infra/installationen/check.py`, `TG_FILTER=./infra/cell-addons make ausrollen-plan INSTALLATION=<installation>`, then `TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION=<installation>` (if staging updated adapter schema/catalog bundles, apply them first with `tools/ausrollen/stage_enterprise_bundles.py`) | `check.py` `0 finding(s)`; plan shows `0 to destroy` (only `helm_release.host[0]` updated); apply exits 0 |
| 4 | Phase 2 (`reconcile`) | Coordinator | `python3 tools/ausrollen/reset_nonprod_cell.py --manifest infra/installationen/<installation>.yaml --next-generation <gen-NNNN> --execute --phase reconcile --confirm-installation <installation> --kube-context <installation>` (resumes `host`, attests `<gen-NNNN>` with 0 kernel pods, bootstraps `kern` + `enterprise` inside `zentrale`, verifies `core/*-input` convergence, resumes `installation` so Argo CD declaratively restores `ApplicationSet`s and workloads, and waits for `workspace-controller`, `nexus-kernel`, `binding-adapter`, Wave-1 `schema-migrate`, and Wave-2 `catalog-sync`/`sync-bundles`) | exit 0; `step4b_bootstrap.cleanedUp: true`, `kernelInputAttestedAfterBootstrap: <gen-NNNN>`, Wave-1/Wave-2 `Complete` |
| 5 | Verify & restore groups | Admin | `kubectl --context <installation> -n zentrale get jobs,externalsecrets,secrets,cm,netpol -l app.kubernetes.io/name=nonprod-db-reset`, `kubectl --context <installation> -n argocd get applications`, and `make installation-diff INSTALLATION=<installation>`; re-attach human operator memberships in recreated non-platform `/{factory}/{stream}/<role>` subgroups; note that Wave-2 loads declarative catalogs while operational domain tables start empty (`0` runs, `0` holds) and all browser sessions require a fresh SSO sign-in | `No resources found in zentrale namespace`; all Applications `Synced/Healthy`; `installation-diff` exit 0 |

For the full upgrade contract, recovery rules (interrupted `prepare`/`reconcile` idempotent re-run and pre-drop abort), and `kernel-contract/PIN.json` lockstep requirements, see the host chart `0.1.53` upgrade note below ("Standing-installation upgrade notes (host chart `0.1.53` — triple-gated Non-Prod Full-Cell Generation & Reset, Issue `#175`)").

## Sleeping and waking an installation (issue #89)

`docs/SPEC.md` 7.1 is the design. Any installation but a disposable rebuild (`spec.wiederaufbauVon`) may sleep; one with an end is woken before its teardown. Every command runs from the root of this repository at `main`. The plan lines below come from the code: `infra/cell-addons` passes the whole manifest as the values of `helm_release.host` (`host.tf`) and no other resource of that unit reads `spec.betrieb`; `infra/cell` reads it in `aws_ec2_instance_state.nat`, `aws_eks_node_group.system` and `aws_eks_node_group.steuerung`, and in the outputs `betrieb` and `cell_identity`. A plan that shows anything else holds another change: it comes first, awake, with its own plan. The times of sleep and wake are not measured yet *(unverified)*; those of the first rollout below are. Never in the path: `kubectl delete`, `scale`, `drain`, `cordon` or `annotate`, an instance ended by hand, `tofu state rm`, `-target`.

```sh
export INSTALLATION=<installation>
stand=".artifacts/schlaf/$INSTALLATION.json"   # outside /tmp, which a restart empties
```

**First rollout after this part was added** (host chart `0.1.26`), awake and before the first sleep, as any chart release: `make spiegel`, the host chart's digest into the manifest (the observability chart did not change in that release, its pin stays), then `make ausrollen-plan` and `make ausrollen` with their own plans. Seen on the running installation on 2026-11-26, 04:54 to 05:03 UTC: `infra/cell-addons` `Plan: 0 to add, 3 to change, 0 to destroy.` with `helm_release.argocd` (one `priorityClassName` added), `helm_release.external_secrets[0]` (three `priorityClassName` added) and `helm_release.host[0]` (version, digest, `targetRevision`, `ApplyOutOfSyncOnly=true`); its apply took 2 min 5 s. What restarts: the Argo CD pods (`global.priorityClassName`), ESO's controller, webhook and cert controller (`priorityClassName` of each), Karpenter's controller (its priority and the pod template without the old provenance annotations), and through Argo CD the `shared` node once: Karpenter starts a replacement because `terminationGracePeriod` was added (drift), then drains the old node. Measured: the replacement in 3 min 47 s (the new NodeClaim after 1:04, its node after 1:17, the old claim deleting at 1:42, gone at 3:47). While the pods moved, the kernel ran 1 of 2 for about 37 s, the workspace controller was not fully ready for about 25 s and the identity service ran 1 of 2 for about 113 s, because the base then still sat on that node; with the placement of issue #102 the base no longer moves at such a replacement. `Application/host` read `Synced/Progressing` for under a minute before `Healthy`, so the read-back waits instead of reading once, and the full plan shows no change afterwards:

```sh
until [ "$(kubectl --context "$INSTALLATION" -n argocd get application host -o jsonpath='{.status.sync.status}/{.status.health.status}')" = Synced/Healthy ]; do sleep 10; done
kubectl --context "$INSTALLATION" get nodeclaims.karpenter.sh -o custom-columns=N:.metadata.name,G:.spec.terminationGracePeriod
make ausrollen-plan INSTALLATION="$INSTALLATION"
```

Expected: the loop ends, every NodeClaim shows `10m`, no unit plans a change. Sleep's expected `1 to change` of `infra/cell-addons` holds only after this rollout, and `vorher` refuses until the drift replacement is done (`nodeclaim: … ohne terminationGracePeriod`).

**Fall asleep**

1. **Streams.** A member of `deklaration` takes each Stream that is `active` to `sleeping` by its own pull request in the declaration repository, as B5 step 5 shows; a Stream with `usesKernel: true` goes through `draining` first and, once the kernel reports it quiesced, to `sleeping` (B6.2 steps 5a and 5b, then of step 5c only the pull request up to its merge, with `lifecycle: sleeping` in place of `detached`: 5c's waits for the deletion of `appproject/stream-<stream>` and for `detached_prune_status` never end for `sleeping`, and the two waits below take their place). Step 5b reads the controller's log of the last 15 minutes only: run it within 15 minutes of the drain's merge, or with `--since` set to the time since that merge, else it misses the quiesce event and fails. Done when each Stream namespace has no pod `app=vcluster` and no pod `vcluster.loft.sh/managed-by` (B5 step 5's two waits). The installation's sleep does not wait for this; step 3 refuses until it holds.
2. **Plan both units**, with `bash infra/tunnel.sh "$INSTALLATION"` open: set `betrieb: schlaf` under `spec:` in `infra/installationen/$INSTALLATION.yaml`, then

   ```sh
   python3 infra/installationen/check.py
   TG_FILTER=./infra/cell-addons make ausrollen-plan INSTALLATION="$INSTALLATION"
   TG_FILTER=./infra/cell make ausrollen-plan INSTALLATION="$INSTALLATION"
   ```

   Expected for `infra/cell-addons`: `Plan: 0 to add, 1 to change, 0 to destroy.`, only `helm_release.host[0]` updated in place, its `values` with `betrieb: schlaf`. For `infra/cell`: `Plan: 0 to add, 3 to change, 0 to destroy.` with `aws_ec2_instance_state.nat[0]` (`running` to `stopped`), `aws_eks_node_group.steuerung` and `aws_eks_node_group.system` (`desired_size` and `min_size` to 0), and the outputs `betrieb` and `cell_identity` (the line seen on the running installation on 2026-11-26).
3. **Check, then take the pool away**, in one command, so nothing new starts between check and apply:

   ```sh
   date -u +%H:%M:%S; python3 infra/installationen/schlaf.py vorher "$INSTALLATION" "$stand" && TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION="$INSTALLATION"; date -u +%H:%M:%S
   ```

   Expected: `Schlaf frei: Stand mit … Streams in .artifacts/schlaf/<installation>.json`, then the apply of the plan of step 2. Argo CD prunes NodePool `shared` (and optional `normen-prover-amd64` when `spec.components.normen.governance.proverTools` is active on `bau`) within `spec.argocd.reconciliationTimeout` (default 60 s); Karpenter drains their nodes (including `normen-api` on `normen-prover-amd64`, detaching its EBS PVCs cleanly). The sync of `Application/host` stays `Running` for the whole drain and may end failed at Argo CD's ten-minute sync timeout once; the deletion goes on in the API server, and step 4 waits for the objects. No other base pod sits on a Karpenter node once the move of issue #102 is done ("Moving the base onto the system nodes" below). The rest of the installation's own workloads go Pending with the node groups in step 4; the tunnel stays, it runs over a system node.
4. **Wait for the pool to empty, then the node groups and the NAT instance**, in one command:

   ```sh
   python3 infra/installationen/schlaf.py leer "$INSTALLATION" && TG_FILTER=./infra/cell make ausrollen INSTALLATION="$INSTALLATION"; date -u +%H:%M:%S
   ```

   `leer` asks every 20 seconds and prints what still stands: `pool: NodePool shared besteht` (and `NodePool normen-prover-amd64 besteht` when present) until Argo CD prunes them, `wird gelöscht` while Karpenter drains, `nodeclaim: …` and `instanz: … Karpenter-Knoten des Pools …` until every Karpenter instance is terminated. A drain blocked by a PodDisruptionBudget ends after `terminationGracePeriod: 10m` of the pool. Its 45 minutes count from its own start: the same command again has its full time. Expected: `leer: keine Karpenter-Knoten mehr, …`, then the apply of `infra/cell`'s plan of step 2. The NAT instance stops first, then EKS drains the system and control-plane nodes; the tunnel breaks. A reduction of the desired count does not respect PodDisruptionBudgets: EKS tries to evict the pods and terminates the node after at most 15 minutes, whether they are gone or not (<https://docs.aws.amazon.com/eks/latest/userguide/managed-node-groups.html>, read 2026-11-26). The kernel, Keycloak and the workspace controller thus stop with both replicas, as sleep wants. Whether the apply returns before the instances end is *(unverified)*: step 5 may show a system node `shutting-down` for up to those 15 minutes; read it again until only the NAT instance is left.
5. **Readback**, AWS only:

   ```sh
   for group in system-ondemand steuerung-ondemand; do
     aws eks describe-nodegroup --region <region> --cluster-name "$INSTALLATION" --nodegroup-name "$group" \
       --query 'nodegroup.[nodegroupName,status,scalingConfig.desiredSize,scalingConfig.minSize,scalingConfig.maxSize]' --output text
   done
   aws ec2 describe-instances --region <region> --filters "Name=tag:fabrik.example.org/installation,Values=$INSTALLATION" \
     "Name=instance-state-name,Values=pending,running,stopping,stopped" --query 'Reservations[].Instances[].[InstanceId,State.Name]' --output text
   TG_FILTER=./infra/cell make ausrollen-plan INSTALLATION="$INSTALLATION"
   ```

   Expected: both node groups `ACTIVE` with `desiredSize` and `minSize` 0 and `maxSize` unchanged; one instance, the NAT instance, `stopped`; the plan shows no change.

**Wake up**

1. **Node groups and the NAT instance.** Set `betrieb: wach` (or remove the line), then

   ```sh
   python3 infra/installationen/check.py
   TG_FILTER=./infra/cell make ausrollen-plan INSTALLATION="$INSTALLATION"
   start=$(date -u +%s); TG_FILTER=./infra/cell make ausrollen INSTALLATION="$INSTALLATION"; date -u +%H:%M:%S
   ```

   Expected plan: the three addresses and two outputs of sleep step 2, back to `running` and the manifest's sizes. The NAT instance starts first, then the nodes.
2. **Tunnel**, in a second terminal, once a system node runs: `bash infra/tunnel.sh "$INSTALLATION"`. Argo CD, the ESO controller and Karpenter's controller carry `system-cluster-critical` and take a system node first; the rest of the base waits Pending for room on the two system nodes, the second replica of Keycloak, the entry proxy and the kernel until the second node is Ready (`docs/SPEC.md` 4.1); only Streams' workloads wait for `shared`. Once both `system-ondemand` nodes and `ds/cilium` are Ready, check for any non-hostNetwork pods on `system-ondemand` that started before Cilium chained `aws-cni` on the fresh nodes (`steuerung-ondemand` and Karpenter `NodePool/shared` hold pods via `node.cilium.io/agent-not-ready`, whereas `system-ondemand` stays untainted so fresh `infra/cell` bring-up never deadlocks) and restart any unmanaged pods using the read-back and delete loop of A2 Step 1 until `0` unmanaged pods remain.
3. **The pool.**

   ```sh
   TG_FILTER=./infra/cell-addons make ausrollen-plan INSTALLATION="$INSTALLATION"
   TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION="$INSTALLATION"
   ```

   Expected: `Plan: 0 to add, 1 to change, 0 to destroy.`, only `helm_release.host[0]`, its `values` with `betrieb: wach`, or, where step 1 removed the line, with the line `betrieb: schlaf` removed. Argo CD renders NodePool `shared` again; Karpenter starts a node for the pods that wait.
4. **Check after waking**, read-only; every 20 seconds, at the latest 45 minutes after `start`:

   ```sh
   python3 infra/installationen/schlaf.py wach "$INSTALLATION" "$stand" "$start"
   ```

   Its deadline counts from `start`: after a time-out, or after the remedy below, take a new `start=$(date -u +%s)` before running it again, else it reads once and exits 1. Expected: `wach: alles zurück, …`. Until then it names what is missing: `nat`, `knoten`, `kubectl` (no tunnel yet), `pool` (step 3 not applied or not synced), `datenbank`, `volume`, `workload` (a base pod until both system nodes are Ready, the second replica of a spread service among them: expected for the minutes until the second node registers; or a Stream's pod while a node of `shared` still starts), `argocd`, `stream`.
5. **Streams.** The members wake the Streams they want awake by pull request, `sleeping` to `active`.

**On a refusal or a line that stays**

| Line | Meaning | Do |
|---|---|---|
| `stream: <s> ist active` (or `draining`) | the Stream is awake | sleep step 1, then step 3 again. A namespace whose Stream file no longer exists in the declaration repository keeps its last label, which the layer makes `detached` (it removes a Stream only from `detached`); `active` there is a fault of the layer: stop and report it, never relabel the namespace |
| `stream: Pod stream-<s>/… läuft noch` | the Stream's control plane or workload still stops | wait, then step 3 again |
| `instanz: … Karpenter-Knoten des Pools workspace-own-…` | a Stream's own node; it goes once its pool consolidates | wait, then step 3 again |
| `instanz: … <other>` | an instance of another writer in the VPC; its tags name it | stop: that is another change |
| `pool: NodePool shared fehlt` (`vorher`) | `infra/cell-addons` already applied `schlaf` | if `$stand` was written by this sleep, go on with step 4; otherwise wake step 3, then sleep again from step 3 |
| `nodeclaim: … ohne terminationGracePeriod: auf den Drift-Ersatz warten` | a node of `shared` from before the grace; Karpenter replaces it by drift | wait until `kubectl --context "$INSTALLATION" get nodeclaims.karpenter.sh -o custom-columns=N:.metadata.name,G:.spec.terminationGracePeriod` shows `10m` for each, then step 3 again |
| `argocd: Application … synchronisiert gerade` | a sync runs | wait until it ends, then step 3 again |
| `pdb: … erlaubt keine Unterbrechung` | a workload is short of ready replicas | find why (`kubectl --context "$INSTALLATION" get pdb -A`); do not sleep a degraded installation, its stand would record less |
| `lesen: …` | a read failed (tunnel, login) | fix it, then the same command |
| `leer` at its deadline | a NodeClaim does not go | read `kubectl --context "$INSTALLATION" get nodeclaims.karpenter.sh -o wide`, the NodeClaim's events (`kubectl --context "$INSTALLATION" describe nodeclaims.karpenter.sh <name>`) and Karpenter's log (`kubectl --context "$INSTALLATION" -n karpenter logs deploy/karpenter --since=30m`); never end it by hand; run step 4 again (a new full 45 minutes). To give up the sleep: `betrieb: wach` and wake step 3 alone (the node groups still run): NodePool `shared` comes back, NodeClaims already deleting still end, Karpenter starts nodes for what waits |
| `wach`: `pool` stays | Argo CD does not sync, or gave up its retries | read `kubectl --context "$INSTALLATION" -n argocd get pods` and `kubectl --context "$INSTALLATION" -n argocd get application host -o jsonpath='{.status.sync.status} {.status.operationState.phase} {.status.operationState.message}'`; then the remedy below |
| `wach`: `workload` stays | a pod waits | `kubectl --context "$INSTALLATION" get pods -A --field-selector status.phase=Pending`, `kubectl --context "$INSTALLATION" get nodeclaims.karpenter.sh`; a pod of the base that the two system nodes cannot hold once both are Ready: the remedy below |
| `wach`: `volume` or `stream: <s> fehlt` | a claim bound to another volume, or a Stream namespace gone | stop; never delete or recreate a claim or namespace by hand |

**Remedy when the pool or a base pod stays away after the wake.** Through the writers only: never `argocd app sync`, and no pod deleted in its place (a deleted pod comes back with the same spec into the same lack of room). Argo CD does not try the same source again after a failed sync; a changed manifest is a new source, because `infra/cell-addons` passes all of it as the values of `Application/host`. Set `spec.systemKnoten` one higher (at most 3, "Change the system nodes" in `infra/installationen/README.md`) and `spec.knoten.shared.limits.cpu` 2 lower, so the sum in `spec.kapazitaet` stays: in the examples 2 to 3 nodes and `"8"` to `"6"`, 10 + 6 = 16 vCPU (one node more alone gives 18 > 16 and the plan of `infra/cell` fails), then:

```sh
python3 infra/installationen/check.py
TG_FILTER=./infra/cell make ausrollen-plan INSTALLATION="$INSTALLATION"
TG_FILTER=./infra/cell make ausrollen INSTALLATION="$INSTALLATION"
TG_FILTER=./infra/cell-addons make ausrollen-plan INSTALLATION="$INSTALLATION"
TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION="$INSTALLATION"
```

Expected: `infra/cell` `Plan: 0 to add, 1 to change, 0 to destroy.` with only `aws_eks_node_group.system` (`desired_size`, `min_size` and `max_size` one higher, 2 to 3 in the examples) and the output `cell_identity`; above `spec.kapazitaet` of the account file the plan fails at the precondition of the output `cluster`. `infra/cell-addons` `Plan: 0 to add, 1 to change, 0 to destroy.` with only `helm_release.host[0]`, its `values` with the new `systemKnoten` and `limits.cpu`; the apply starts a new sync. Then wake step 4 again, with `start=$(date -u +%s)` taken anew. Once `wach` passes, both values go back the same way: `infra/cell` first (EKS drains a node it chooses; its pods move to the other system nodes, never to `shared`, docs/SPEC.md 4.1), then `infra/cell-addons`, each `1 to change`.

## Moving the base onto the system nodes on a standing installation (issue #102)

The base moves off `shared` onto the node group `system-ondemand` (`docs/SPEC.md` 4.1, "Placement of the base"). Awake, with the tunnel open (`infra/tunnel.sh <installation>`), and only after the owner's yes for the second system node (one `t4g.large` more: 2 vCPU, 8 GiB). The expected plan lines are derived from the code *(unverified)*.

1. **Manifest.** `spec.systemKnoten: 2`; when `spec.kapazitaet.vcpuGesamt` of the account file is already reached, `spec.knoten.shared.limits.cpu` 2 lower, as in the examples. `make spiegel`, then the digests of host chart `0.1.32` (`>= 0.1.30` places `nexus-kernel` `>= 0.2.2` natively without the retired `1.36` `MutatingAdmissionPolicy` `basis-platz-core`, which was only needed on `0.1.28`–`0.1.29`) and observability chart `0.1.6` into `spec.host`. `python3 infra/installationen/check.py` passes.
2. **`infra/cell` first**, so the second node is there before any pod is pinned:

   ```sh
   export INSTALLATION=<installation>
   TG_FILTER=./infra/cell make ausrollen-plan INSTALLATION="$INSTALLATION"
   TG_FILTER=./infra/cell make ausrollen INSTALLATION="$INSTALLATION"
   ```

   Expected: `Plan: 0 to add, 5 to change, 0 to destroy.`: `aws_eks_node_group.system` (`desired_size`, `min_size` and `max_size` 1 to 2) and the `configuration_values` with `nodeSelector` of `aws_eks_addon.coredns`, `aws_eks_addon.ebs`, `aws_eks_addon.snapshot_controller` and `aws_eks_addon.cert_manager`, and the output `cell_identity`; above `spec.kapazitaet` the plan fails at the precondition of the output `cluster`. The add-ons depend on the node group, so the node group grows first. An add-on whose schema refuses `nodeSelector` fails its update with the add-on's message: stop and report it, the node group stays at 2. Restarts: CoreDNS (one replica: name lookups may fail for the seconds of its restart), the EBS CSI controller, the snapshot controller and cert-manager's three pods, each onto a system node.
3. **`infra/cell-addons`**:

   ```sh
   TG_FILTER=./infra/cell-addons make ausrollen-plan INSTALLATION="$INSTALLATION"
   TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION="$INSTALLATION"
   ```

   Expected: updates in place of `helm_release.cilium`, `helm_release.argocd`, `helm_release.external_secrets[0]`, `helm_release.host[0]` (values with `systemKnoten: 2` and the new chart pins), with `installationReady`, `helm_release.installation[0]` (`controller.nodeSelector`), and, with `spec.core`, `helm_release.project[0]` (keeps `MutatingAdmissionPolicy`/`MutatingAdmissionPolicyBinding` allow-listed during the `0.1.30`–`0.1.32` prune transition): `Plan: 0 to add, 6 to change, 0 to destroy.` with both `installationReady` and `spec.core` (5 with `installationReady` alone, 4 without either). Restarts, in this order: the Cilium operator (the agents stay, no traffic stops); Argo CD's pods and ESO's three, each by its Deployment; then Argo CD syncs host chart `0.1.32` (`>= 0.1.30` sets native `nexus-kernel` `>= 0.2.2` placement and prunes the retired `basis-platz-core` policy; on `0.1.28`–`0.1.29` `basis-platz-core` ran in wave −1 before every workload), then Karpenter's controller, the entry controller and its two proxies (one at a time; the spread puts one on each system node), the SPIRE server (one replica: no new SVID for the seconds of its restart, issued ones stay valid), the metrics stack, the core gateway's proxy, Valkey and rate limit. The workspace controller rolls with `maxUnavailable: 0`: a new replica is up before an old one goes.
4. **`infra/zentrale/wurzel`**:

   ```sh
   TG_FILTER=./infra/zentrale/wurzel make ausrollen-plan INSTALLATION="$INSTALLATION"
   TG_FILTER=./infra/zentrale/wurzel make ausrollen INSTALLATION="$INSTALLATION"
   ```

   Expected: `Plan: 0 to add, 1 to change, 0 to destroy.` with only `helm_release.zentrale` (its description carries the new chart hash); with `spec.core`, `Plan: 1 to add, 1 to change, 1 to destroy.` because `terraform_data.kern_db_secrets[0]` is replaced by design to re-check the kernel's database secrets before the Helm upgrade. Keycloak rolls with `maxSurge: 0` and `maxUnavailable: 1`: one replica serves while the other starts on a system node, then the second follows onto the other one. Forgejo restarts (`Recreate`, its volume moves with it): Git is away for its restart.
5. **The kernel**, with `spec.core`: its chart did not change, so its pods move only when they start again, and the policy places each new one. One replica at a time, the next only after the Deployment reaches `readyReplicas == 2` with two live Ready pods (excluding the deleted one), so one always serves — never `kubectl wait pods -l ... --for=condition=Ready`, which matches the still-ready sibling pod and returns 0 even if admission refuses to create the replacement, causing the loop to delete the second pod too. The loop deletes each node pod of the kernel once and waits until its replacement is Ready; it is no second writer: it changes no declared object, the Deployment and its ReplicaSet stay as Argo CD synced them and create the replacement, which the policy places when it is created. It is the one restart of this move; the sleep path's "never `kubectl delete`" stays, because there a deleted pod would come back unchanged.

   ```sh
   for p in $(kubectl --context "$INSTALLATION" -n core get pods -l app.kubernetes.io/name=nexus-kernel,app.kubernetes.io/component=node -o name); do
     kubectl --context "$INSTALLATION" -n core delete "$p" --wait=true || break
     end=$(( $(date +%s) + 300 ))
     ok=0
     while [ "$(date +%s)" -lt "$end" ]; do
       ready=$(kubectl --context "$INSTALLATION" -n core get deploy nexus-kernel-node -o jsonpath='{.status.readyReplicas}')
       live=$(kubectl --context "$INSTALLATION" -n core get pods -l app.kubernetes.io/name=nexus-kernel,app.kubernetes.io/component=node -o json \
         | jq --arg gone "${p#pod/}" '[.items[] | select(.metadata.name != $gone and .metadata.deletionTimestamp == null and any(.status.conditions[]?; .type == "Ready" and .status == "True"))] | length')
       if [ "$ready" = "2" ] && [ "$live" = "2" ]; then ok=1; break; fi
       sleep 5
     done
     [ "$ok" = "1" ] || { echo "replacement of $p not ready within 5m; stopping" >&2; break; }
   done
   ```

   A pod that stays Pending names its cause in its events (`kubectl --context "$INSTALLATION" -n core describe pod <pod>`); an admission refusal prevents pod creation and appears on the ReplicaSet (`kubectl --context "$INSTALLATION" -n core describe rs -l app.kubernetes.io/name=nexus-kernel,app.kubernetes.io/component=node`). In either case stop: the other replica still serves.
6. **Read-back** (the issue's third proof): the nodes with their group or pool, then every pod of the base that runs on a node that carries a Stream's workload. A Stream's workload is a pod in a namespace labelled `<labelPrefix>/stream`; DaemonSet pods run on every node by design and are left out.

   ```sh
   kubectl --context "$INSTALLATION" get nodes -L eks.amazonaws.com/nodegroup,karpenter.sh/nodepool
   streams=$(kubectl --context "$INSTALLATION" get ns -l '<labelPrefix>/stream' -o json | jq -c '[.items[].metadata.name]')
   kubectl --context "$INSTALLATION" get pods -A --field-selector=status.phase=Running -o json | jq -r --argjson s "$streams" '
     [.items[] | select(.spec.nodeName != null)] as $p
     | ([$p[] | select(.metadata.namespace as $n | $s | index($n)) | .spec.nodeName] | unique) as $streamNodes
     | $p[] | select((.metadata.namespace as $n | $s | index($n) | not)
                     and ([.metadata.ownerReferences[]?.kind] | index("DaemonSet") | not)
                     and (.spec.nodeName as $n | $streamNodes | index($n)))
     | "\(.metadata.namespace)/\(.metadata.name) \(.spec.nodeName)"'
   ```

   Expected: the system nodes with `system-ondemand`, the control-plane node with `steuerung-ondemand`, the nodes of `shared` with their NodePool; the last command prints nothing. A line names a base pod that still runs beside a Stream: its writer is its row in `docs/SPEC.md` 4.1.

## A1 · Host roots for an installation (issue #2)

What a person does by hand around `infra/cell`, in this order, before the first `TG_FILTER=./infra/cell make ausrollen-plan INSTALLATION=<installation>`. Each command reads only; `<minor>` is `spec.kubernetes.minor`, `<region>` is `spec.region`.

| # | Step | Who | Command | Result goes to |
|---|---|---|---|---|
| 1 | Add-on versions | Coordinator | once per add-on of `vpc-cni`, `kube-proxy`, `coredns`, `eks-pod-identity-agent`, `aws-ebs-csi-driver`, `snapshot-controller`, `cert-manager`: `aws eks describe-addon-versions --region <region> --kubernetes-version <minor> --addon-name <add-on> --query 'addons[0].addonVersions[].[addonVersion,compatibilities[0].defaultVersion]' --output text`; the line ending in `True` is AWS's default for the minor; take it when its upstream release is at least 7 days old, else the newest older build | `spec.kubernetes.addons.vpcCni`, `kubeProxy`, `coredns`, `podIdentity`, `ebsCsi`, `snapshotController`, `certManager` of the manifest; every key is required |
| 2 | Node image release | Coordinator | `aws ssm get-parameter --region <region> --name /aws/service/eks/optimized-ami/<minor>/amazon-linux-2023/arm64/standard/recommended/release_version --query Parameter.Value --output text` *(proposal: the parameter path is not yet read against AWS)*; a release younger than 7 days is replaced by the newest older one from the release notes of awslabs/amazon-eks-ami | `spec.kubernetes.nodeRelease` (required) |
| 3 | Spot role of the account | Coordinator | `aws iam get-role --role-name AWSServiceRoleForEC2Spot --query Role.Arn --output text`; `infra/cell` grants this role the use of the volume key, and the apply fails without it. A missing role is created by an admin, once per account: `aws iam create-service-linked-role --aws-service-name spot.amazonaws.com` | nothing; a precondition |
| 4 | Break-glass role | Admin | only with `spec.zugang.breakGlassRole`: `aws iam get-role --role-name <role> --query Role.Arn --output text`; the role exists before the apply, `infra/cell` only gives it the access entry | `spec.zugang.breakGlassRole` |
| 5 | Account file of an account with objects of another owner | Coordinator | `infra/konten/<account>.yaml` with `spec.kontoObjekte: vorhanden`, `spec.region`, `spec.stateBucket.name` (the existing bucket) and `spec.kapazitaet` (the capacity limit `infra/cell` checks), optionally `spec.quote`, nothing else; `python3 infra/konten/check.py infra/konten/<account>.yaml` | the backend of every root; `infra/konto` then runs for no installation of the account, unless the file also names `costAllocationTags` and `costAllocationTagsInstallation` (Issue #86) |
| 6 | Free registry path | Coordinator | only with `spec.registry.art: eigen`: ``aws ecr describe-repositories --region <region> --query 'length(repositories[?starts_with(repositoryName, `<pfad>`)])' --output text`` prints `0`; `<pfad>` is `spec.registry.pfad` | nothing; a precondition (another installation's repositories under the same path would stop the apply) |
| 7 | After the teardown of an installation with an end | Coordinator | the same command prints `0`: the teardown deleted the installation's repositories with their images | nothing; a check |
| 8 | A permanent installation retires a line of `infra/spiegel/images.txt` | Admin | only without an end (an installation with an end deletes the repository with its images in the apply, `force_delete`). AWS refuses to delete a repository that still holds images, so the admin removes each retired repository with its images, indexes included, by the one command AWS has for it, after checking that no workload still pulls them: `TG_FILTER=./infra/cell make ausrollen-plan INSTALLATION=<installation> >plan.txt`, then `for k in $(sed -n 's/.*aws_ecr_repository\.spiegel\["\([^"]*\)"\].*will be.*destroyed.*/\1/p' plan.txt); do aws ecr delete-repository --region <region> --repository-name "<pfad>$k" --force; done` (`<pfad>` is `spec.registry.pfad`), then `TG_FILTER=./infra/cell make ausrollen INSTALLATION=<installation>`. Its refresh drops each vanished repository and its lifecycle policy from the state (provider `hashicorp/aws` 6.69.1: both reads take `RepositoryNotFoundException` as gone, and the policy's delete ignores it), so the apply destroys nothing of them | nothing; the plan before shows the destroy, the apply after shows none |

## Issue #4: the host chart as an OCI chart

| Step | Who | When | Command |
|---|---|---|---|
| Push the two charts and pin their digests | Coordinator | once per chart version, after `TG_FILTER=./infra/cell make ausrollen INSTALLATION=<installation>` and before the first apply of `infra/cell-addons` | `make spiegel INSTALLATION=<installation>`; its lines `mirrored <registry>/paket/host-chart:<version>@sha256:…` and `mirrored <registry>/paket/observability:<version>@sha256:…` give the digests for `spec.host.chart.digest` and `spec.host.observability.digest` in `infra/installationen/<installation>.yaml` (commit them). A changed chart needs a new `version` in its `Chart.yaml` and in the manifest: the registry's tags are immutable. |
| Apply in this order | Coordinator | first rollout | `TG_FILTER=./infra/cell make ausrollen INSTALLATION=<installation>`; `make spiegel INSTALLATION=<installation>` and the two digests committed (above); `bash infra/tunnel.sh <installation>` running in a second terminal; `make ausrollen INSTALLATION=<installation>`: Terragrunt applies `infra/external-secrets` and `infra/spire/aws`, then `infra/cell-addons`, then the units that name it (`infra/datenbank`, `infra/zentrale/wurzel`, `infra/zentrale/keycloak`). |
| List the service accounts of the EKS add-ons | Coordinator | once per add-on version change, on the probe | `kubectl --context <installation> -n kube-system get pods -o custom-columns=NAME:.metadata.name,SA:.spec.serviceAccountName,IMAGE:.spec.containers[*].image` and the same with `-n cert-manager`; the list narrows the exemption of `images-aus-ecr` from the two namespaces to these accounts (its `shortcut:`). |
| Retire the mirror lines nothing runs (59 lines in 56 `spiegel/*` repositories to 33 lines in 32) | Admin | once, before the next apply of `infra/cell` on a permanent installation | An installation with an end needs nothing: its apply destroys the 24 `aws_ecr_repository.spiegel[...]` with their images and the 24 `aws_ecr_lifecycle_policy.history[...]`, 48 in all (26 lines go, but the two `golang` lines shared one repository, and `python:3.15.2` shares its repository with the kept `python:3.14.10`, whose image stays there). A permanent one runs A1 step 8, whose plan names those 24 repositories. |
| Delete the retained volumes of a removed installation | Coordinator | after `make abbauen` of an installation with an end | `aws ec2 describe-volumes --region <region> --filters Name=tag:fabrik.example.org/installation,Values=<installation> Name=status,Values=available --query 'Volumes[].VolumeId' --output text`, then for each id `aws ec2 delete-volume --region <region> --volume-id <id>`. These are the volumes of the class `gp3-retain` (SPIRE, telemetry including `mimir-data`, control planes); never run it for a permanent installation. |

No longer steps for an installation of this repository: the push of a Factory repository into the installation's Git service before the host is synced, and the read-back file under `infra/installationen/ruecklesung/`.

## A2 (issue 3): Cilium

Two steps stay outside OpenTofu. `<installation>` is the installation and its kubectl context; the tunnel is open.

**1. Restart the pods that started before Cilium**, once per new host, right after the first apply of `infra/cell-addons` and before any unit that follows it. The EKS add-ons of `infra/cell` start their pods before the Cilium release. Cilium enforces no policy on such a pod and no rule selects it by its labels, so a rule that names the CoreDNS pods opens nothing (<https://docs.cilium.io/en/v1.20/installation/cni-chaining-aws-cni/>, "Restart existing pods"). A restart is not a declared object, so no root writes it. The commands delete every pod that is not finished, has no host network and has no `CiliumEndpoint`; their controllers start them again. Only the last line reports success, and only when every `kubectl` call worked, every pod is Ready and none is left without an endpoint:

```sh
k() { kubectl --context <installation> "$@"; }
LIVE='--field-selector=status.phase!=Succeeded,status.phase!=Failed'
ohne() {   # fails when a kubectl call fails
  p=$(k get pods -A $LIVE --no-headers -o custom-columns=NS:.metadata.namespace,NAME:.metadata.name,HOST:.spec.hostNetwork) || return 1
  e=$(k get ciliumendpoints -A --no-headers -o custom-columns=NS:.metadata.namespace,NAME:.metadata.name) || return 1
  { printf '%s\n' "$e" | awk 'NF {print "e", $1, $2}'; printf '%s\n' "$p" | awk 'NF && $3 != "true" {print "p", $1, $2}'; } \
    | awk '$1 == "e" {e[$2 " " $3] = 1; next} !(($2 " " $3) in e) {print $2, $3}'
}
liste=$(ohne) || echo "kubectl failed: nothing restarted"
printf '%s\n' "$liste" | while read -r ns pod; do [ -n "$ns" ] && k -n "$ns" delete pod "$pod"; done
k wait pods -A --all $LIVE --for=condition=Ready --timeout=300s && rest=$(ohne) && [ -z "$rest" ] \
  && echo "every pod is under Cilium" || echo "not done: ${rest:-a kubectl call failed or a pod is not Ready}"
```

**2. The probe of the layer's two rule kinds**, once per Cilium version, on a probe installation, after step 1. The manifests are `infra/cell-addons/probe/`; nothing of it stays. `dns.yaml` holds the layer's two DNS rules as `nexus-workspaces` renders them at `818a588` (the boundary's and the controller's), `api.yaml` its API rule; nothing of this repository restricts CoreDNS for ingress, so the probe needs no rule there. Lines with the final dot send exactly that name (BusyBox `nslookup` never applies the search list to a name with a dot); lines without it go through musl's search list, as a layer client does. The release sets `dnsProxy.dnsRejectResponseCode: nameError`, so a denied name gets `NXDOMAIN`, not `REFUSED`: a denial shows as `NXDOMAIN` for a name that exists. The probe image is the catalog's Alpine 3.24 (BusyBox 1.37 `nslookup` and `wget`, musl 1.2.6 `getent`); each `nslookup` asks for A and AAAA, so a failed name prints its line twice.

```sh
k() { kubectl --context <installation> "$@"; }; p() { k -n cilium-probe exec probe -- "$@"; }
API='wget -T 5 -S -O- --no-check-certificate https://$KUBERNETES_SERVICE_HOST/readyz'
REGISTRY=$(cd infra/cell && INSTALLATION=<installation> terragrunt output -raw registry)
k -n kube-system get networkpolicy,ciliumnetworkpolicy -o name   # none selects CoreDNS (k8s-app: kube-dns) for ingress
sed "s#999988887777.dkr.ecr.eu-central-1.amazonaws.com/nordwind#$REGISTRY#" infra/cell-addons/probe/pod.yaml | k apply -f -
k -n cilium-probe wait --for=condition=Ready pod/probe --timeout=120s
p cat /etc/resolv.conf     # "search cilium-probe.svc.cluster.local svc.cluster.local cluster.local <region>.compute.internal" and "options ndots:5":
                           # the fourth domain comes from the VPC through the node; without it the last line of b) proves nothing

# a) default deny alone
p nslookup example.com.    # ";; connection timed out; no servers could be reached", exit 1
p sh -c "$API"             # "wget: download timed out", exit 1

# b) the DNS rules
k apply -f infra/cell-addons/probe/dns.yaml
p nslookup example.com.    # proves the exact name (boundary rule 10b, and the controller's name): "Name: example.com" and an address, exit 0
p nslookup example.org.    # proves a denial: the name exists, no rule allows it: "** server can't find example.org.: NXDOMAIN", exit 1
p nslookup kubernetes.default.svc.cluster.local.   # proves the controller's pattern "**.svc.cluster.local" (two labels before .svc):
                           # "Name: kubernetes.default.svc.cluster.local" and the service address, exit 0
p getent hosts kubernetes.default.svc   # proves the pattern covers the search path of the layer's host form <name>.<namespace>.svc:
                           # kubernetes.default.svc.cilium-probe.svc.cluster.local and .svc.svc.cluster.local get NXDOMAIN from CoreDNS,
                           # then kubernetes.default.svc.cluster.local answers: the service address and the name, exit 0
p getent hosts example.com # proves the reject code: the three cluster expansions are allowed exactly (NXDOMAIN from CoreDNS), the fourth,
                           # example.com.<region>.compute.internal, is denied. With nameError musl goes on to example.com: an address and
                           # "example.com", exit 0. With the default refused musl stops there: nothing printed, exit 2
p sh -c "$API"             # still "wget: download timed out": a DNS rule opens no address

# c) the API rule
k apply -f infra/cell-addons/probe/api.yaml
p sh -c "$API"             # "HTTP/1.1 200 OK" and "ok", exit 0; "wget: server returned error: HTTP/1.1 401" (or 403) also proves reach, exit 1
p wget -T 5 -O- http://example.com.   # "wget: download timed out": the entity opens the API server only

# d) who enforces
AGENT=$(k -n kube-system get pod -l k8s-app=cilium --field-selector spec.nodeName=$(k -n cilium-probe get pod probe -o jsonpath='{.spec.nodeName}') -o name)
k -n kube-system exec $AGENT -c cilium-agent -- cilium-dbg status          # "CNI Chaining: aws-cni"; "Proxy Status: OK, ..." with at least 1 redirect active
k -n kube-system exec $AGENT -c cilium-agent -- cilium-dbg endpoint list   # the row with k8s:app=probe: "Enabled" for ingress and for egress
k -n kube-system get cm cilium-config -o jsonpath='{.data.cni-chaining-mode} {.data.ipam} {.data.enable-l7-proxy} {.data.tofqdns-dns-reject-response-code}{"\n"}'   # "aws-cni cluster-pool true nameError"
k -n kube-system get ds aws-node -o jsonpath='{.spec.template.spec.containers[?(@.name=="aws-eks-nodeagent")].args}{"\n"}'   # holds "--enable-network-policy=false" (`infra/cell/eks.tf`)
k get policyendpoints.networking.k8s.aws -A   # "No resources found" (or the kind is unknown): the VPC CNI's agent holds no policy

# e) away
k delete -f infra/cell-addons/probe/ --ignore-not-found
```

Reading a failure, before the mode is blamed. The status of a `CiliumNetworkPolicy` is not written by default, so the checks read the agent:

| Seen | Check | Means |
|---|---|---|
| b) `example.com.` times out | `k -n kube-system get cep -l k8s-app=kube-dns` prints no row | the CoreDNS pods are not under Cilium: step 1 is missing |
| b) `example.com.` times out | `k -n kube-system exec $AGENT -c cilium-agent -- cilium-dbg policy get \| grep -c probe-dns` prints 0, or `k -n kube-system logs $AGENT -c cilium-agent \| grep probe-dns` names a rejection | the policy is not loaded: a mistake in the release's values (`enable-l7-proxy`), not the mode |
| b) `example.com.` times out | `cilium-dbg monitor --type drop` during the lookup prints `Policy denied` at a CoreDNS pod | a policy selects CoreDNS for ingress, which `render_check.py` forbids for this repository's charts: find its writer |
| b) `example.com.` times out, nothing denied, or `example.org.` gets an answer | `cilium-dbg monitor --type l7` during the lookup: no DNS record means the query never reaches the proxy; a request without a forwarded answer means the answer does not come back | in mode `chained`: the limit Cilium names for chaining (layer 7 through the proxy). Decision 2's alternative, ENI mode, is not built |
| b) `nslookup` lines answer, `getent hosts example.com` exits 2 | `cilium-config` above shows the reject code; `cilium-dbg monitor --type l7` during the lookup shows the denied name and the answer code | not `nameError`: the release's values. `nameError` and still exit 2: a fourth search domain is not the cause, read the monitor |
| c) the API call times out | `EP=$(k -n default get endpointslices -l kubernetes.io/service-name=kubernetes -o jsonpath='{.items[0].endpoints[0].addresses[0]}'); p wget -T 5 -S -O- --no-check-certificate https://$EP/readyz` answers | the policy sees the service address before kube-proxy translates it; report it |
| c) both calls time out | `cilium-dbg ip list` shows the endpoint addresses without `reserved:kube-apiserver` | the entity does not cover the EKS endpoint: `host.apiServerEgress: cidrs` |

## Issue #6 (A5): Zentrale for the layer

Steps outside OpenTofu for the database, the identity service and Git of an installation with `spec.git`. They replace the rows of the Zentrale above for such an installation (`keycloakBereit`, the runs 2 and 3 of the Zentrale); the order of the whole rollout is rewritten with the rollout itself.

| # | Step | Who | Command | Needs |
|---|---|---|---|---|
| A5.1 | rollout in two steps | Admin | with `bash infra/tunnel.sh <installation>` open in its own terminal: (1) `make ausrollen INSTALLATION=<installation>`; it applies `infra/cell-addons`, `infra/datenbank` and `infra/zentrale/wurzel` in that order and leaves `infra/zentrale/keycloak` out. (2) In a second terminal start `python3 infra/zentrale/wurzel/keycloak_proxy.py --context <installation>` (prints `<port>`; manages its own read-only `kubectl port-forward` to `service/keycloak` and reconnects automatically when Keycloak pods roll out; alternatively run `kubectl --context <installation> -n zentrale port-forward --address 127.0.0.1 service/keycloak <keycloakPort>:8443` and `python3 infra/zentrale/wurzel/keycloak_proxy.py <keycloakPort>` in two terminals, restarting the port-forward whenever Keycloak rolls), then `make ausrollen INSTALLATION=<installation> KEYCLOAK_PROXY=http://127.0.0.1:<port the proxy printed>`; only that unit goes through the proxy, its read-only `before_hook` (`infra/zentrale/keycloak/wait_ready.py`) waits for `Deployment/keycloak` rollout completion and verified `/realms/master/.well-known/openid-configuration` `200` before `provider "keycloak"` connects, and every other unit shows no change. The realm root reads the Keycloak login from `fabrik/<factory>/<installation>/zentrale/keycloak-bootstrap`, which the PushSecret `keycloak-bootstrap` of the host chart makes once from its Password generator and removes at the teardown of an installation with an end; check before (2): `aws secretsmanager describe-secret --secret-id fabrik/<factory>/<installation>/zentrale/keycloak-bootstrap --query Name`. Nobody creates it by hand | `infra/cell`, `make spiegel` |
| A5.2 | `forgejo-bootstrap` | Coordinator | `python3 infra/forgejo-bau/bootstrap.py <installation>`; it prints `done`. It creates the organisation and the private repository of `spec.git.declarationRepo` with the first commit `tombstones.yaml`, the team `deklaration` (and, on a throw-away installation whose `spec.identity.probeUser` includes `/forgejo`, creates that non-admin Forgejo user and adds it to `deklaration` for headless A6.3), then the rule of `main` (no push, admins included, merge restricted to `deklaration`), the accounts `argocd-deklaration` (read on that repository, token into `fabrik/<factory>/<installation>/argocd/argocd-deklaration`) and `workspace-controller-git` (write on that repository, scopes `write:repository` and `write:issue` — `write:issue` implies `read:issue` under Forgejo's `AccessTokenScope.Normalize()`, token into `fabrik/<factory>/<installation>/<controllerNs>/git-token`), and the webhook to `http://workspace-controller.<controllerNs>.svc.cluster.local:8080/webhooks/git`. A missing container or value in Secrets Manager fails it (exit 1). Note: the host chart renders `ExternalSecret/git-token` in `<controllerNs>` from the first sync before A5.2 writes its Secrets Manager value, so `Application/host` stays `Degraded` on `ExternalSecret/git-token` until A5.2 writes the value plus ESO's retry backoff; force an immediate refresh right after A5.2: `kubectl --context <installation> -n <controllerNs> annotate externalsecret git-token external-secrets.io/force-sync="$(date +%s)" --overwrite && kubectl --context <installation> -n argocd annotate externalsecret deklaration-repo external-secrets.io/force-sync="$(date +%s)" --overwrite && kubectl --context <installation> -n <controllerNs> wait externalsecret/git-token --for=condition=Ready=True --timeout=120s`. The first pull request of A6.3 (`installation.yaml`) merges by a member of `deklaration` while no status is required; after that merge run `bootstrap.py` again so it adds `<spec.git.statusContext>/check` to the rule. A run after that prints no write | A5.1 (1) with `forgejoAdmin: true`, `infra/external-secrets` (the containers `<controllerNs>/<webhookSecretName>`, `<controllerNs>/git-token`, and `argocd/argocd-deklaration`) |
| A5.3 | a person's access | Person | two port-forwards (`service/keycloak 8443:8443`, `service/forgejo 8444:8444`) and two hosts lines `127.0.0.1 keycloak.zentrale.svc.cluster.local forgejo.zentrale.svc.cluster.local` and `::1 keycloak.zentrale.svc.cluster.local forgejo.zentrale.svc.cluster.local` (both, so the `.local` lookup never leaves the machine); the browser trusts the CA of `terragrunt output -raw issuer_ca_pem` in `infra/zentrale/keycloak` | `infra/zentrale/keycloak` applied |
| A5.4 | memberships | Realm admin | the groups of the Streams (made by `infra/zentrale/keycloak`: for a Stream listed in `spec.identity.streams` at A5.1 (2), for one declared only by pull request at the unit's apply after its namespace exists, A6.6 step 2a) and `/forgejo` get their members in Keycloak's admin console; no root writes a membership but the probe user's. A member of `/forgejo` lands in the team `deklaration` at the next Forgejo login | A5.1 (2); for a Stream declared only by pull request A6.6 step 2a |

### Upgrading the static Keycloak login theme (`nexus`) on a standing installation

No manual step outside OpenTofu is required to deploy or update the static dark-mode `nexus` login theme (`infra/zentrale/themes/nexus/login/`), the realm's `access_code_lifespan_login`, or `keycloak_openid_client.connect`'s `base_url`:

1. Run A5.1 (1) (`TG_FILTER=./infra/zentrale/wurzel make ausrollen INSTALLATION=<installation>`): `local.chart_sha256` detects any change under `infra/zentrale/themes/` and runs a full `zentrale` Helm release upgrade (rerunning the idempotent pre-upgrade `datenbank-rollen` hook Job and any enabled `*_db_secrets` readiness waits), upgrades `ConfigMap/keycloak-login-theme`, updates `checksum/login-theme` on `Deployment/keycloak`, and rolls Keycloak one pod at a time (`maxSurge: 0, maxUnavailable: 1`) with `/opt/keycloak/themes/nexus/login` mounted read-only.
2. Run A5.1 (2) with `KEYCLOAK_PROXY` (`TG_FILTER=./infra/zentrale/keycloak make ausrollen INSTALLATION=<installation> KEYCLOAK_PROXY=http://127.0.0.1:<port>`): `wait_ready.py` waits until both Keycloak replicas finish rolling, then `keycloak_realm.realm` reconciles `login_theme = "nexus"` and `access_code_lifespan_login = "15m"` (900 s) and `keycloak_openid_client.connect` reconciles `base_url` in place (0 destroys; no-op on subsequent theme-only edits). Because `--import-realm` runs only at initial realm creation and `infra/zentrale/keycloak` deliberately leaves the imported `forgejo` client unmanaged to keep its secret out of OpenTofu state, existing installations keep `forgejo` without `baseUrl` unless a realm admin optionally sets `baseUrl` to `https://forgejo.zentrale.svc.cluster.local:8444/` in the Keycloak admin console.
3. Optional read-only check after rollout (with the tunnel open): `kubectl --context <installation> -n zentrale get configmap keycloak-login-theme -o jsonpath='{.data}' >/dev/null` and inspect the login page through the A5.3 port-forward in a private window or with browser cache disabled (Keycloak production mode caches static theme assets with `max-age=2592000` keyed on Keycloak's resource version rather than file hash) to confirm dark-mode Nexus branding and `resources/css/nexus.css` load with zero external requests.

## Issue #5: reaching a Stream through the entry (the people path)

The entry is the Service `entry` in `agentgateway-system`, a ClusterIP: no load balancer, no zone, no domain. A person reaches a Stream as the host is reached, and logs in at the identity service through a second port-forward. `<domain>` is `spec.eintritt.domain`; the identity host is Keycloak's Service name `keycloak.zentrale.svc.cluster.local`, port 8443, which its certificate names (`infra/zentrale/templates/tls.yaml`) and the pods reach without a rewrite; `<realm>` is `spec.identity.realm`. `<dir>` is an absolute directory of the person, for example `$HOME/.kube`.

Preconditions that this repository does not fulfil yet (issue #6 and the layer): the realm has a public login client `<login client>` that admits the redirect addresses `http://localhost:8000` and `http://localhost:18000`, a person's token carries the audience `stream-<stream>`, and the Stream's API server certificate names `<stream>.<domain>`. On the machine: kubelogin v1.36.4 as `kubectl oidc-login`.

| Step | When | Command |
|---|---|---|
| 1 Tunnel to the host | per session, terminal 1 | `bash infra/tunnel.sh <installation>` |
| 2 Port-forward to the entry | per session, terminal 2 | `kubectl --context <installation> -n agentgateway-system port-forward svc/entry 9443:443` for the Stream API (row 5a). A browser needs the local port its redirect address names, so add a pair `<local>:443` to the same command for each: the connect page on `<entryPort>` (`spec.workspaces.connect.entryPort`; unset is `443`), an application `https://<stream>.<appDomain>/` on `443` (its only redirect address has no port, layer `SPEC.md` 5.9). Without `entryPort` both share one pair: `port-forward svc/entry 9443:443 443:443`; with `entryPort: 8443`: `port-forward svc/entry 9443:443 8443:443 443:443` |
| 3 Port-forward to the identity service | per session, terminal 3 | `kubectl --context <installation> -n zentrale port-forward svc/keycloak 8443:8443` (listens on `127.0.0.1` and `::1`) |
| 3a Name of the identity service | once per machine | `printf '127.0.0.1 keycloak.zentrale.svc.cluster.local\n::1 keycloak.zentrale.svc.cluster.local\n' \| sudo tee -a /etc/hosts`; the issuer in a token is then the name both the pods and this machine reach |
| 4 CA of the installation (a public certificate) | once per installation, by an administrator of the host | `kubectl --context <installation> -n zentrale get secret zentrale-ca -o jsonpath='{.data.ca\.crt}' \| base64 -d > <dir>/<installation>-ca.pem` |
| 4a CA of the Stream (a public certificate) | once per Stream, by an administrator of the host | vCluster writes its API server's CA into the Secret `vc-<vCluster name>` of the Stream's namespace: `kubectl --context <installation> -n stream-<stream> get secret vc-<vCluster name> -o jsonpath='{.data.certificate-authority}' \| base64 -d > <dir>/<stream>-ca.pem`, handed to the person (the entry passes TLS through, the Stream ends it) |
| 5 Login | per session | `kubectl oidc-login get-token --oidc-issuer-url=https://keycloak.zentrale.svc.cluster.local:8443/realms/<realm> --oidc-client-id=<login client> --oidc-pkce-method=S256 --certificate-authority=<dir>/<installation>-ca.pem`; the browser must trust `<installation>-ca.pem` too, or the login page is refused |
| 5a Cluster entry of a Stream | once per Stream | `kubectl config set-cluster <stream> --server=https://127.0.0.1:9443 --tls-server-name=<stream>.<domain> --certificate-authority=<dir>/<stream>-ca.pem --embed-certs` |
| 5b User and context of a Stream | once per Stream | `kubectl config set-credentials <stream>-login --exec-api-version=client.authentication.k8s.io/v1 --exec-interactive-mode=IfAvailable --exec-command=kubectl --exec-arg=oidc-login --exec-arg=get-token --exec-arg=--oidc-issuer-url=https://keycloak.zentrale.svc.cluster.local:8443/realms/<realm> --exec-arg=--oidc-client-id=<login client> --exec-arg=--oidc-pkce-method=S256 --exec-arg=--certificate-authority=<dir>/<installation>-ca.pem`, then `kubectl config set-context <stream> --cluster=<stream> --user=<stream>-login` |
| 6 Connect page CA and host entry (optional, when `spec.workspaces.connect` is set, issue `#59`) | once per machine | `kubectl --context <installation> -n agentgateway-system get secret entry-ca -o jsonpath='{.data.ca\.crt}' \| base64 -d > <dir>/<installation>-entry-ca.pem` (import into browser trust store alongside `<installation>-ca.pem`; it permits only names under `<domain>` and `<appDomain>`, and after "Replacing the entry CA" below the old one is removed first), add `127.0.0.1 <connectHost>` and `::1 <connectHost>` to `/etc/hosts` (`<connectHost>` defaults to `connect.<domain>`), and open `https://<connectHost>:<entryPort>` (`https://<connectHost>/` without `entryPort`) through the pair of row 2 while steps 1–3 are running. Right after A5.1 (2) (`infra/zentrale/keycloak`) on initial bootstrap, force-sync `ExternalSecret/<credentialsSecretName>` (`kubectl --context <installation> -n <controllerNs> annotate externalsecret <credentialsSecretName> external-secrets.io/force-sync="$(date +%s)" --overwrite`) so `Deployment/workspace-controller` mounts the secret immediately instead of waiting for ESO retry backoff. Rotate `<credentialsSecretName>` (default `workspace-connect-oauth2`) by bumping `spec.workspaces.connect.secretVersion`, applying `infra/zentrale/keycloak`, force-syncing `ExternalSecret/<credentialsSecretName>`, and restarting `Deployment/workspace-controller` |

Nothing resolves `<stream>.<domain>`: the client connects to the local port and sends the name as the TLS server name.

### Replacing the entry CA (issue #96)

`entry-ca` is a root that people trust in the browser. From host chart `0.1.25` it permits only names under `spec.eintritt.domain` and `spec.eintritt.appDomain` and no IP address (`docs/SPEC.md` 4.4). cert-manager does not issue a CA again when only its constraints change, so this section runs **once** on an installation whose `entry-ca` was issued by host chart `0.1.24` or older, and **again** whenever `spec.eintritt.appDomain` is set, changed or removed while `entry-ca` exists. An installation that starts at `0.1.25` with its final `appDomain` needs nothing. Set a coming `appDomain` in the same manifest change as the chart, so one replacement covers both; the order of the two parts is in "Switching on the application entry on a standing installation".

**When clients break:** at step 3 only, never at an Argo CD sync. Step 2's sync and the yearly renewal keep the key and the Secret. Step 3 makes a new key: from then on every browser and every script that trusts the old `entry-ca` refuses the connect page and the applications until it trusts the new `ca.crt` (step 5). The old key is gone after step 3, so the old certificate in a trust store no longer covers anything new. That is the point of the step.

`I` is the installation; the tunnel of Issue #5 step 1 is open.

**1. The chart and the old CA.** `make spiegel INSTALLATION="$I"` pushes `host-chart:0.1.25` (Issue #4); set `spec.host.chart.version: 0.1.25` and the printed digest in `infra/installationen/$I.yaml` (and `spec.eintritt.appDomain` where it comes now); `python3 infra/installationen/check.py infra/installationen/$I.yaml` prints `0 finding(s)`. Record the old CA:

```sh
NS=agentgateway-system
kubectl --context "$I" -n "$NS" get secret entry-ca -o jsonpath='{.data.ca\.crt}' | base64 -d > /tmp/entry-ca-old.pem
OLD=$(openssl x509 -in /tmp/entry-ca-old.pem -noout -fingerprint -sha256); echo "$OLD"
```

`NS` and `OLD` live only in this shell, and the files of this section are fixed names under `/tmp`, which a reboot wipes; post the printed fingerprint at the issue now and keep the shell to step 5. In a new shell, rebuild both from the saved old PEM; the line must print the fingerprint posted:

```sh
NS=agentgateway-system
OLD=$(openssl x509 -in /tmp/entry-ca-old.pem -noout -fingerprint -sha256); echo "$OLD"
```

If `/tmp/entry-ca-old.pem` is gone before step 3, step 1's block records it again (the Secret is still the old CA); after step 3 the cluster no longer holds it, and step 5 tells the old one apart by the posted fingerprint.

**2. The sync.**

```sh
TG_FILTER=./infra/cell-addons make ausrollen-plan INSTALLATION="$I"
TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION="$I"
```

The plan shows `helm_release.host[0]` updated in place: the Application's `targetRevision` (the new digest) and, in its values, only `spec.host.chart` `{version, digest}` (and `spec.eintritt.appDomain` where it is set now; then also that input's own steps, issue #91), and `Plan: 0 to add, 1 to change, 0 to destroy.` Where the same manifest change raises the layer pins (issue #92), the plan is `Plan: 0 to add, 2 to change, 0 to destroy.`: `helm_release.host[0]`'s values carry the layer's pins as well (the installation chart `{commit, version, digest}`, the controller `{tag, digest}`, each raised ring's boundary chart `{version, digest}`), and `helm_release.installation[0]` changes the installation chart's digest and the controller's tag and digest; on the run of 2026-11-26 (host chart `0.1.25` with the layer raise) that was 20 changed value lines in the host release and 6 in the installation release, only pins. Anything else, stop. Then wait until `kubectl --context "$I" -n argocd get application host -o jsonpath='{.status.sync.status}/{.status.health.status}'` prints `Synced/Healthy` and `kubectl --context "$I" -n "$NS" get certificate entry-ca -o jsonpath='{.spec.nameConstraints}{"\n"}'` prints the constraint (`"critical":true`, the domains, the two IP ranges). The Secret is untouched, as on the run of 2026-11-26, where the sync declared `nameConstraints` and left Secret `entry-ca` (same fingerprint) and both leaf Secrets unchanged: `kubectl --context "$I" -n "$NS" get secret entry-ca -o jsonpath='{.data.ca\.crt}' | base64 -d | openssl x509 -noout -fingerprint -sha256` still prints `$OLD`, and `openssl x509 -in /tmp/entry-ca-old.pem -noout -text | grep -c 'Name Constraints'` prints `0` on the first run.

**3. A new CA, then the leaves.** Deleting the Secret makes cert-manager issue `Certificate/entry-ca` again with a new key and the declared constraints; the leaves follow from it:

```sh
(
  set -eu
  : "${I:?}" "${NS:?step 1 sets NS}" "${OLD:?step 1 sets OLD}"
  kubectl --context "$I" -n "$NS" delete secret entry-ca
  i=0; NEW=
  until NEW=$(kubectl --context "$I" -n "$NS" get secret entry-ca -o jsonpath='{.data.ca\.crt}' 2>/dev/null | base64 -d | openssl x509 -noout -fingerprint -sha256 2>/dev/null) && [ -n "$NEW" ] && [ "$NEW" != "$OLD" ]; do
    i=$((i + 1)); [ "$i" -lt 60 ] || { echo "STOP: entry-ca was not issued again; the leaves are left alone" >&2; exit 1; }; sleep 2; done
  echo "$NEW"
  kubectl --context "$I" -n "$NS" get secret entry-ca -o jsonpath='{.data.ca\.crt}' | base64 -d > /tmp/entry-ca.pem
  for c in entry-connect-tls entry-apps-tls; do
    kubectl --context "$I" -n "$NS" get certificate "$c" >/dev/null 2>&1 || continue
    kubectl --context "$I" -n "$NS" delete secret "$c"
    i=0; until kubectl --context "$I" -n "$NS" get secret "$c" -o jsonpath='{.data.tls\.crt}' 2>/dev/null | base64 -d > "/tmp/$c.pem" && openssl verify -CAfile /tmp/entry-ca.pem "/tmp/$c.pem"; do
      i=$((i + 1)); [ "$i" -lt 60 ] || { echo "STOP: $c was not issued from the new CA" >&2; exit 1; }; sleep 2; done
  done
)
```

The block stops at the first failed check: without `NS` and `OLD` from step 1 it deletes nothing, and when `entry-ca` is not issued again it deletes no leaf. Between deleting a leaf Secret and its re-issue, its listener (`connect` or `apps`) can be without a certificate, at most the loop's 2 minutes; on the run of 2026-11-26 the whole block took 17 s, and a 2-second poll never saw a Secret or a listener missing. Expected: a fingerprint other than `$OLD`, no `STOP` line, and `/tmp/entry-connect-tls.pem: OK` (with `spec.workspaces.connect`) and `/tmp/entry-apps-tls.pem: OK` (with `appDomain`). The listeners serve the new leaves without a restart: on that run a TLS handshake through the entry for the connect host and for `<stream>.<appDomain>` gave `Verify return code: 0 (ok)` against the new CA and `21 (unable to verify the first certificate)` against the old one. To see it, with the entry forwarded as in Issue #5 row 2:

```sh
openssl s_client -connect 127.0.0.1:<local port> -servername <connectHost> -CAfile /tmp/entry-ca.pem </dev/null 2>/dev/null | grep 'Verify return code'
```

**4. The constraint and a name outside it.**

```sh
(
  set -u
  : "${I:?}" "${NS:?step 1 sets NS}" "${OLD:?step 1 sets OLD}"
  kubectl --context "$I" -n "$NS" get secret entry-ca -o jsonpath='{.data.ca\.crt}' | base64 -d > /tmp/entry-ca.pem
  FP=$(openssl x509 -in /tmp/entry-ca.pem -noout -fingerprint -sha256 2>/dev/null)
  if [ -z "$FP" ] || [ "$FP" = "$OLD" ]; then echo "STOP: Secret entry-ca holds no new CA; run step 3 first" >&2; exit 1; fi
  openssl x509 -in /tmp/entry-ca.pem -noout -text | grep -A7 'X509v3 Name Constraints'
  kubectl --context "$I" -n "$NS" apply -f - <<'EOF'
apiVersion: cert-manager.io/v1
kind: Certificate
metadata: {name: entry-ca-probe, namespace: agentgateway-system}
spec:
  secretName: entry-ca-probe
  dnsNames: [outside.example.org]
  privateKey: {algorithm: ECDSA, size: 256}
  issuerRef: {name: entry-ca, kind: Issuer}
EOF
  if kubectl --context "$I" -n "$NS" wait certificate/entry-ca-probe --for=condition=Ready --timeout=120s; then
    kubectl --context "$I" -n "$NS" get secret entry-ca-probe -o jsonpath='{.data.tls\.crt}' | base64 -d > /tmp/entry-ca-probe.pem
    OUT=$(openssl verify -CAfile /tmp/entry-ca.pem /tmp/entry-ca-probe.pem 2>&1) && RC=0 || RC=$?
    printf '%s\nverify exit %s\n' "$OUT" "$RC"
    case "$RC:$OUT" in
      2:*"permitted subtree violation"*) echo "REFUSED by the constraint (the client)" ;;
      *) echo "STOP: the verify did not refuse the name for its constraint" ;;
    esac
  else
    CR=$(kubectl --context "$I" -n "$NS" get certificaterequest -o custom-columns='NAME:.metadata.name,DENIED:.status.conditions[?(@.type=="Denied")].status,READY:.status.conditions[?(@.type=="Ready")].reason' --no-headers | grep '^entry-ca-probe-')
    printf '%s\n' "$CR"
    case "$CR" in
      *" True "*|*" Denied"|*" Failed") echo "REFUSED at issuance (the CertificateRequest)" ;;
      *) echo "STOP: neither issued nor refused" ;;
    esac
  fi
  kubectl --context "$I" -n "$NS" delete certificate entry-ca-probe --ignore-not-found
  kubectl --context "$I" -n "$NS" delete secret entry-ca-probe --ignore-not-found
)
```

The block fetches the CA again, so a lost `/tmp/entry-ca.pem` cannot make a false pass: a missing or unreadable file also makes `openssl verify` exit 2 (`unable to load`), which is why the exit alone is not the proof and the text must name the constraint. It deletes the probe on every path. Expected, as on the run of 2026-11-26 (OpenSSL 1.1.1p): `X509v3 Name Constraints: critical`, under `Permitted:` the lines `DNS:<domain>` and (with `appDomain`) `DNS:<appDomain>`, under `Excluded:` `IP:0.0.0.0/0.0.0.0` and `IP:0:0:0:0:0:0:0:0/0:0:0:0:0:0:0:0` (the two ranges `0.0.0.0/0` and `::/0` as address/mask). cert-manager approves and issues the probe (its CA issuer does not check the constraint, `docs/SPEC.md` 4.4; on that run `Approved=True`, `Ready=True Issued`, SAN `DNS:outside.example.org`), and the client refuses it: `error 47 at 0 depth lookup: permitted subtree violation`, `verification failed`, `verify exit 2`, then `REFUSED by the constraint (the client)`. macOS's default `openssl` is LibreSSL, whose message text can differ *(unverified)*: use an OpenSSL build. `REFUSED at issuance` is the other accepted outcome; any `STOP` line is not.

**5. Each person, in the browser.** Remove the old `<installation>-entry-ca` from the trust store (same name as the new one: tell them apart by the SHA-256 fingerprint `$OLD`), fetch the new one by Issue #5 row 6 and trust it, then, with the entry forwarded as Issue #5 row 2 says, open the connect page and `https://<stream>.<appDomain>/`: both open without a certificate warning *(unverified in a person's browser and in Safari)*. Every script that pinned the old `ca.crt` fetches it again. Post the fingerprints, the `grep` output of step 4 and its `verify exit 2` at the issue.

## Issue #7 (A6): `installation.yaml`, declaration repository, layer, and live proof

Steps outside OpenTofu for publishing the workspace layer's OCI artifacts, delivering `installation.yaml` via a pull request to the declaration repository, enabling `Application/installation`, checking drift, and running the live proof and teardown of `docs/SPEC.md` section 9. Every command runs from the root of this repository with `bash infra/tunnel.sh <installation>` open in another terminal. Real installation manifests (`infra/installationen/<installation>.yaml`) stay outside Git (only the example `nordwind.yaml` is committed): steps below **set** values in the installation's manifest without committing them.

**Placeholders and their sources:**

| Placeholder | Source |
|---|---|
| `<installation>` | installation name, filename of `infra/installationen/<installation>.yaml` without `.yaml`, and `kubectl` context |
| `<region>`, `<factory>`, `<realm>`, `<domain>`, `<owner>/<repository>`, `<statusContext>`, `<labelPrefix>`, `<controllerNs>`, `<probeUser>` | fields of `infra/installationen/<installation>.yaml`: `spec.region`, `spec.factory`, `spec.identity.realm`, `spec.eintritt.domain`, `spec.git.declarationRepo`, `spec.git.statusContext`, `spec.workspaces.labelPrefix`, `spec.workspaces.controller.namespace`, `spec.identity.probeUser.name` |
| `<registry>` | `cd infra/cell && INSTALLATION=<installation> terragrunt output -raw registry` |
| `<layerDir>` | path to a local checkout of `nexus-workspaces` |
| `<layerCommit>` | `jq -r .commit infra/installation/schema/PIN.json` |
| `<decl>` | local clone of the declaration repository; default `.artifacts/ausrollen/<installation>/deklaration` (matched by `make installation-diff`) |
| `<proxyPort>` | local port printed by `python3 infra/zentrale/wurzel/keycloak_proxy.py --context <installation>` (or `<keycloakPort>`, A5.1) |
| `TOOLCHAIN` | `python3 tools/toolchain/fetch.py --dir` (contains pinned `crane`, `helm`, `jv`) |

### A6.1 · Build and push the workspace layer's OCI artifacts (`linux/arm64` and multi-arch workbench images)

Needs: `infra/cell` applied (`spiegel/nexus-workspaces/{charts/installation,charts/boundary,charts/terminal-workbench,workspace-controller,terminal-workbench,desktop-workbench,terminal-session-codex}` repositories exist in ECR, plus `spiegel/nexus-workspaces/{charts/adapter,charts/scheduler}` when `spec.core` is declared), and a multi-arch `docker buildx` builder (verify `docker buildx inspect --bootstrap` lists both `linux/amd64` and `linux/arm64` under `Platforms` before building workbench images). The layer's `deploy/throwaway-host/scripts/oci-push.py` is not reused because it only pushes unauthenticated to the local throwaway registry and does not cross-build `controller/Containerfile` for `linux/arm64`, build multi-arch workbench images for `linux/amd64,linux/arm64`, or authenticate to ECR. Host nodes are Graviton (`linux/arm64`), so `workspace-controller` is built with `docker buildx build --platform linux/arm64 --provenance=false --sbom=false` (before switching `DOCKER_CONFIG` so BuildKit keeps its configured builder), then pushed from its extracted OCI layout directory via toolchain `crane push`. When `$LAYER_DIR/charts/terminal-workbench/Chart.yaml` and the matching Containerfile exist (`$LAYER_DIR/tools/terminal-workbench/Containerfile` for `terminal-workbench`; `$LAYER_DIR/tools/desktop-workbench/Containerfile` or `$LAYER_DIR/tools/terminal-workbench/Containerfile.desktop` for `desktop-workbench`; `$LAYER_DIR/tools/terminal-session-codex/Containerfile` or `$LAYER_DIR/tools/terminal-workbench/Containerfile.codex` for `terminal-session-codex`) and their ECR repositories exist, each optional workbench image is built as a multi-arch (`--platform linux/amd64,linux/arm64`, covering Graviton `shared`/`steuerung` nodes and x86_64 `m7i` `sandboxed` Kata nodes) OCI image index and verified with `crane manifest` + `jq` *(live multi-arch build/push unverified)*; the charts (`installation`, `boundary`, and optionally `adapter`, `scheduler`, and `terminal-workbench` when present in `$LAYER_DIR` and their ECR repositories exist) are packaged and pushed via toolchain `helm` with an isolated `DOCKER_CONFIG`. The subshell keeps `set -euo pipefail`, `DOCKER_CONFIG`, and the `EXIT` trap isolated from your interactive shell. Every artifact is tagged `<Chart.yaml version>-<commit7>` of the pinned commit (the charts by `helm package --version`): the repositories are immutable and the layer keeps a chart's version while its content changes between commits, so a new pin always pushes new tags (`docs/SPEC.md` 4.6, "Tags of the layer's artifacts"), while reruns at the same pin skip tags already present in ECR.

```sh
(
  set -euo pipefail
  I=<installation>; R=<region>; LAYER_DIR=<layerDir>
  TOOLCHAIN=$(python3 tools/toolchain/fetch.py --dir)
  export PATH="$TOOLCHAIN/bin:$PATH"
  REGISTRY=$(cd infra/cell && INSTALLATION=$I terragrunt output -raw registry)
  LAYER_COMMIT=$(jq -r .commit infra/installation/schema/PIN.json)

  git -C "$LAYER_DIR" checkout --detach "$LAYER_COMMIT"
  C7=$(printf '%s' "$LAYER_COMMIT" | cut -c1-7)
  INST_VER="$(awk '$1 == "version:" {print $2}' "$LAYER_DIR/charts/installation/Chart.yaml")-$C7"
  BND_VER="$(awk '$1 == "version:" {print $2}' "$LAYER_DIR/charts/boundary/Chart.yaml")-$C7"
  CTRL_TAG="$INST_VER"
  SOURCE_DATE_EPOCH=$(git -C "$LAYER_DIR" show -s --format=%ct "$LAYER_COMMIT")

  WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT
  mkdir -p "$WORK/docker" "$WORK/charts" "$WORK/ctrl-oci" "$WORK/tw-oci" "$WORK/dw-oci" "$WORK/codex-oci"

  ecr_tag_present() {
    local repo="$1" tag="$2" err
    if err=$(aws ecr describe-images --region "$R" --repository-name "$repo" --image-ids "imageTag=$tag" 2>&1 >/dev/null); then
      return 0
    elif printf '%s\n' "$err" | grep -q 'ImageNotFoundException'; then
      return 1
    else
      printf 'A6.1 failed checking ECR tag %s:%s: %s\n' "$repo" "$tag" "$err" >&2; exit 1
    fi
  }

  ecr_repo_present() {
    local repo="$1" err
    if err=$(aws ecr describe-repositories --region "$R" --repository-names "$repo" 2>&1 >/dev/null); then
      return 0
    elif printf '%s\n' "$err" | grep -q 'RepositoryNotFoundException'; then
      return 1
    else
      printf 'A6.1 failed checking ECR repository %s: %s\n' "$repo" "$err" >&2; exit 1
    fi
  }

  # 1. Preflight optional ECR repositories before building images (distinguishing RepositoryNotFoundException from AWS errors).
  ADAPTER_REF="$REGISTRY/spiegel/nexus-workspaces/charts/adapter"
  ADAPTER_REPO="${ADAPTER_REF#*/}"
  PUSH_ADAPTER=0; ADP_VER=""; ADP_DIGEST=""
  if [ -f "$LAYER_DIR/charts/adapter/Chart.yaml" ] && ecr_repo_present "$ADAPTER_REPO"; then
    PUSH_ADAPTER=1
  fi

  SCHEDULER_REF="$REGISTRY/spiegel/nexus-workspaces/charts/scheduler"
  SCHEDULER_REPO="${SCHEDULER_REF#*/}"
  PUSH_SCHEDULER=0; SCH_VER=""; SCH_DIGEST=""
  if [ -f "$LAYER_DIR/charts/scheduler/Chart.yaml" ] && ecr_repo_present "$SCHEDULER_REPO"; then
    PUSH_SCHEDULER=1
  fi

  TW_VER=""
  if [ -f "$LAYER_DIR/charts/terminal-workbench/Chart.yaml" ]; then
    TW_VER="$(awk '$1 == "version:" {print $2}' "$LAYER_DIR/charts/terminal-workbench/Chart.yaml")-$C7"
  fi

  TW_IMG_REF="$REGISTRY/spiegel/nexus-workspaces/terminal-workbench"
  TW_IMG_REPO="${TW_IMG_REF#*/}"
  TW_CHART_REF="$REGISTRY/spiegel/nexus-workspaces/charts/terminal-workbench"
  TW_CHART_REPO="${TW_CHART_REF#*/}"
  PUSH_TW=0; TW_TAG=""; TW_IMG_DIGEST=""; TW_CHART_DIGEST=""; TW_PLATFORMS=""
  if [ -n "$TW_VER" ] && [ -f "$LAYER_DIR/tools/terminal-workbench/Containerfile" ]; then
    if ecr_repo_present "$TW_IMG_REPO" && ecr_repo_present "$TW_CHART_REPO"; then
      PUSH_TW=1
      TW_TAG="$TW_VER"
    fi
  fi

  DW_IMG_REF="$REGISTRY/spiegel/nexus-workspaces/desktop-workbench"
  DW_IMG_REPO="${DW_IMG_REF#*/}"
  PUSH_DW=0; DW_TAG=""; DW_CF=""; DW_CTX=""; DW_IMG_DIGEST=""; DW_PLATFORMS=""
  if [ -f "$LAYER_DIR/tools/desktop-workbench/Containerfile" ]; then
    DW_CF="$LAYER_DIR/tools/desktop-workbench/Containerfile"; DW_CTX="$LAYER_DIR/tools/desktop-workbench"
  elif [ -f "$LAYER_DIR/tools/terminal-workbench/Containerfile.desktop" ]; then
    DW_CF="$LAYER_DIR/tools/terminal-workbench/Containerfile.desktop"; DW_CTX="$LAYER_DIR/tools/terminal-workbench"
  fi
  if [ -n "$TW_VER" ] && [ -n "$DW_CF" ] && ecr_repo_present "$DW_IMG_REPO"; then
    PUSH_DW=1
    DW_TAG="$TW_VER"
  fi

  CODEX_IMG_REF="$REGISTRY/spiegel/nexus-workspaces/terminal-session-codex"
  CODEX_IMG_REPO="${CODEX_IMG_REF#*/}"
  PUSH_CODEX=0; CODEX_TAG=""; CODEX_CF=""; CODEX_CTX=""; CODEX_IMG_DIGEST=""; CODEX_PLATFORMS=""
  if [ -f "$LAYER_DIR/tools/terminal-session-codex/Containerfile" ]; then
    CODEX_CF="$LAYER_DIR/tools/terminal-session-codex/Containerfile"; CODEX_CTX="$LAYER_DIR/tools/terminal-session-codex"
  elif [ -f "$LAYER_DIR/tools/terminal-workbench/Containerfile.codex" ]; then
    CODEX_CF="$LAYER_DIR/tools/terminal-workbench/Containerfile.codex"; CODEX_CTX="$LAYER_DIR/tools/terminal-workbench"
  fi
  if [ -n "$TW_VER" ] && [ -n "$CODEX_CF" ] && ecr_repo_present "$CODEX_IMG_REPO"; then
    PUSH_CODEX=1
    CODEX_TAG="$TW_VER"
  fi

  # 2. Build missing OCI images using the host's configured buildx builder before isolating DOCKER_CONFIG.
  CTRL_REF="$REGISTRY/spiegel/nexus-workspaces/workspace-controller"
  CTRL_PRESENT=0
  if ecr_tag_present "${CTRL_REF#*/}" "$CTRL_TAG"; then
    CTRL_PRESENT=1
  else
    docker buildx build --platform linux/arm64 --provenance=false --sbom=false \
      --build-arg "SOURCE_DATE_EPOCH=$SOURCE_DATE_EPOCH" \
      -f "$LAYER_DIR/controller/Containerfile" \
      --output "type=oci,dest=$WORK/workspace-controller.oci.tar,rewrite-timestamp=true" "$LAYER_DIR/controller"
    tar -xf "$WORK/workspace-controller.oci.tar" -C "$WORK/ctrl-oci"
  fi

  TW_IMG_PRESENT=0
  if [ "$PUSH_TW" -eq 1 ]; then
    if ecr_tag_present "$TW_IMG_REPO" "$TW_TAG"; then
      TW_IMG_PRESENT=1
    else
      docker buildx build --platform linux/amd64,linux/arm64 --provenance=false --sbom=false \
        --build-arg "SOURCE_DATE_EPOCH=$SOURCE_DATE_EPOCH" \
        -f "$LAYER_DIR/tools/terminal-workbench/Containerfile" \
        --output "type=oci,dest=$WORK/terminal-workbench.oci.tar,rewrite-timestamp=true" "$LAYER_DIR/tools/terminal-workbench"
      tar -xf "$WORK/terminal-workbench.oci.tar" -C "$WORK/tw-oci"
    fi
  fi

  DW_IMG_PRESENT=0
  if [ "$PUSH_DW" -eq 1 ]; then
    if ecr_tag_present "$DW_IMG_REPO" "$DW_TAG"; then
      DW_IMG_PRESENT=1
    else
      docker buildx build --platform linux/amd64,linux/arm64 --provenance=false --sbom=false \
        --build-arg "SOURCE_DATE_EPOCH=$SOURCE_DATE_EPOCH" \
        -f "$DW_CF" \
        --output "type=oci,dest=$WORK/desktop-workbench.oci.tar,rewrite-timestamp=true" "$DW_CTX"
      tar -xf "$WORK/desktop-workbench.oci.tar" -C "$WORK/dw-oci"
    fi
  fi

  CODEX_IMG_PRESENT=0
  if [ "$PUSH_CODEX" -eq 1 ]; then
    if ecr_tag_present "$CODEX_IMG_REPO" "$CODEX_TAG"; then
      CODEX_IMG_PRESENT=1
    else
      docker buildx build --platform linux/amd64,linux/arm64 --provenance=false --sbom=false \
        --build-arg "SOURCE_DATE_EPOCH=$SOURCE_DATE_EPOCH" \
        -f "$CODEX_CF" \
        --output "type=oci,dest=$WORK/terminal-session-codex.oci.tar,rewrite-timestamp=true" "$CODEX_CTX"
      tar -xf "$WORK/terminal-session-codex.oci.tar" -C "$WORK/codex-oci"
    fi
  fi

  # 3. Authenticate to ECR in an isolated DOCKER_CONFIG and push any missing immutable tags.
  export DOCKER_CONFIG="$WORK/docker"
  aws ecr get-login-password --region "$R" | crane auth login "${REGISTRY%%/*}" -u AWS --password-stdin

  if [ "$CTRL_PRESENT" -eq 0 ]; then
    crane push "$WORK/ctrl-oci" "$CTRL_REF:$CTRL_TAG"
  fi

  INST_REF="$REGISTRY/spiegel/nexus-workspaces/charts/installation"
  helm package "$LAYER_DIR/charts/installation" --version "$INST_VER" --destination "$WORK/charts"
  if ! ecr_tag_present "${INST_REF#*/}" "$INST_VER"; then
    helm push --registry-config "$DOCKER_CONFIG/config.json" "$WORK/charts/installation-$INST_VER.tgz" "oci://$REGISTRY/spiegel/nexus-workspaces/charts"
  fi

  BND_REF="$REGISTRY/spiegel/nexus-workspaces/charts/boundary"
  helm package "$LAYER_DIR/charts/boundary" --version "$BND_VER" --destination "$WORK/charts"
  if ! ecr_tag_present "${BND_REF#*/}" "$BND_VER"; then
    helm push --registry-config "$DOCKER_CONFIG/config.json" "$WORK/charts/boundary-$BND_VER.tgz" "oci://$REGISTRY/spiegel/nexus-workspaces/charts"
  fi

  if [ "$PUSH_ADAPTER" -eq 1 ]; then
    ADP_VER="$(awk '$1 == "version:" {print $2}' "$LAYER_DIR/charts/adapter/Chart.yaml")-$C7"
    helm package "$LAYER_DIR/charts/adapter" --version "$ADP_VER" --destination "$WORK/charts"
    if ! ecr_tag_present "$ADAPTER_REPO" "$ADP_VER"; then
      helm push --registry-config "$DOCKER_CONFIG/config.json" "$WORK/charts/adapter-$ADP_VER.tgz" "oci://$REGISTRY/spiegel/nexus-workspaces/charts"
    fi
    ADP_DIGEST=$(crane digest "$ADAPTER_REF:$ADP_VER")
  fi

  if [ "$PUSH_SCHEDULER" -eq 1 ]; then
    SCH_VER="$(awk '$1 == "version:" {print $2}' "$LAYER_DIR/charts/scheduler/Chart.yaml")-$C7"
    helm package "$LAYER_DIR/charts/scheduler" --version "$SCH_VER" --destination "$WORK/charts"
    if ! ecr_tag_present "$SCHEDULER_REPO" "$SCH_VER"; then
      helm push --registry-config "$DOCKER_CONFIG/config.json" "$WORK/charts/scheduler-$SCH_VER.tgz" "oci://$REGISTRY/spiegel/nexus-workspaces/charts"
    fi
    SCH_DIGEST=$(crane digest "$SCHEDULER_REF:$SCH_VER")
  fi

  if [ "$PUSH_TW" -eq 1 ]; then
    if [ "$TW_IMG_PRESENT" -eq 0 ]; then
      if [ "$(jq '.manifests | length' "$WORK/tw-oci/index.json")" -gt 1 ]; then
        crane push --index "$WORK/tw-oci" "$TW_IMG_REF:$TW_TAG"
      else
        crane push "$WORK/tw-oci" "$TW_IMG_REF:$TW_TAG"
      fi
    fi
    helm package "$LAYER_DIR/charts/terminal-workbench" --version "$TW_VER" --destination "$WORK/charts"
    if ! ecr_tag_present "$TW_CHART_REPO" "$TW_VER"; then
      helm push --registry-config "$DOCKER_CONFIG/config.json" "$WORK/charts/terminal-workbench-$TW_VER.tgz" "oci://$REGISTRY/spiegel/nexus-workspaces/charts"
    fi
    TW_IMG_DIGEST=$(crane digest "$TW_IMG_REF:$TW_TAG")
    TW_PLATFORMS=$(crane manifest "$TW_IMG_REF@$TW_IMG_DIGEST" | jq -r '[.manifests[]? | select(.platform.os != null and .platform.architecture != null and .platform.os != "unknown") | "\(.platform.os)/\(.platform.architecture)"] | sort | join(",")')
    [ "$TW_PLATFORMS" = "linux/amd64,linux/arm64" ] || { printf 'A6.1 expected linux/amd64,linux/arm64 in %s@%s, got %s\n' "$TW_IMG_REF" "$TW_IMG_DIGEST" "$TW_PLATFORMS" >&2; exit 1; }
    TW_CHART_DIGEST=$(crane digest "$TW_CHART_REF:$TW_VER")
  fi

  if [ "$PUSH_DW" -eq 1 ]; then
    if [ "$DW_IMG_PRESENT" -eq 0 ]; then
      if [ "$(jq '.manifests | length' "$WORK/dw-oci/index.json")" -gt 1 ]; then
        crane push --index "$WORK/dw-oci" "$DW_IMG_REF:$DW_TAG"
      else
        crane push "$WORK/dw-oci" "$DW_IMG_REF:$DW_TAG"
      fi
    fi
    DW_IMG_DIGEST=$(crane digest "$DW_IMG_REF:$DW_TAG")
    DW_PLATFORMS=$(crane manifest "$DW_IMG_REF@$DW_IMG_DIGEST" | jq -r '[.manifests[]? | select(.platform.os != null and .platform.architecture != null and .platform.os != "unknown") | "\(.platform.os)/\(.platform.architecture)"] | sort | join(",")')
    [ "$DW_PLATFORMS" = "linux/amd64,linux/arm64" ] || { printf 'A6.1 expected linux/amd64,linux/arm64 in %s@%s, got %s\n' "$DW_IMG_REF" "$DW_IMG_DIGEST" "$DW_PLATFORMS" >&2; exit 1; }
  fi

  if [ "$PUSH_CODEX" -eq 1 ]; then
    if [ "$CODEX_IMG_PRESENT" -eq 0 ]; then
      if [ "$(jq '.manifests | length' "$WORK/codex-oci/index.json")" -gt 1 ]; then
        crane push --index "$WORK/codex-oci" "$CODEX_IMG_REF:$CODEX_TAG"
      else
        crane push "$WORK/codex-oci" "$CODEX_IMG_REF:$CODEX_TAG"
      fi
    fi
    CODEX_IMG_DIGEST=$(crane digest "$CODEX_IMG_REF:$CODEX_TAG")
    CODEX_PLATFORMS=$(crane manifest "$CODEX_IMG_REF@$CODEX_IMG_DIGEST" | jq -r '[.manifests[]? | select(.platform.os != null and .platform.architecture != null and .platform.os != "unknown") | "\(.platform.os)/\(.platform.architecture)"] | sort | join(",")')
    [ "$CODEX_PLATFORMS" = "linux/amd64,linux/arm64" ] || { printf 'A6.1 expected linux/amd64,linux/arm64 in %s@%s, got %s\n' "$CODEX_IMG_REF" "$CODEX_IMG_DIGEST" "$CODEX_PLATFORMS" >&2; exit 1; }
  fi

  # 4. Read back immutable digests and confirm target architectures.
  INST_DIGEST=$(crane digest "$REGISTRY/spiegel/nexus-workspaces/charts/installation:$INST_VER")
  BND_DIGEST=$(crane digest "$REGISTRY/spiegel/nexus-workspaces/charts/boundary:$BND_VER")
  CTRL_DIGEST=$(crane digest "$REGISTRY/spiegel/nexus-workspaces/workspace-controller:$CTRL_TAG")
  CTRL_ARCH=$(crane config --platform linux/arm64 "$REGISTRY/spiegel/nexus-workspaces/workspace-controller@$CTRL_DIGEST" | jq -r '"\(.os)/\(.architecture)"')
  printf 'commit: %s\ninstallationChart: %s@%s\nboundaryChart: %s@%s\ncontroller.image: %s@%s (%s)\n' \
    "$LAYER_COMMIT" "$INST_VER" "$INST_DIGEST" "$BND_VER" "$BND_DIGEST" "$CTRL_TAG" "$CTRL_DIGEST" "$CTRL_ARCH"
  if [ -n "$ADP_DIGEST" ]; then
    printf 'adapterChart: %s@%s\n' "$ADP_VER" "$ADP_DIGEST"
  fi
  if [ -n "$SCH_DIGEST" ]; then
    printf 'schedulerChart: %s@%s\n' "$SCH_VER" "$SCH_DIGEST"
  fi
  if [ -n "$TW_CHART_DIGEST" ]; then
    printf 'terminalWorkbenchChart: %s@%s\nterminalWorkbench.image: %s@%s (%s)\n' \
      "$TW_VER" "$TW_CHART_DIGEST" "$TW_TAG" "$TW_IMG_DIGEST" "$TW_PLATFORMS"
  fi
  if [ -n "$DW_IMG_DIGEST" ]; then
    printf 'desktopWorkbench.image: %s@%s (%s)\n' "$DW_TAG" "$DW_IMG_DIGEST" "$DW_PLATFORMS"
  fi
  if [ -n "$CODEX_IMG_DIGEST" ]; then
    printf 'terminalSessionCodex.image: %s@%s (%s)\n' "$CODEX_TAG" "$CODEX_IMG_DIGEST" "$CODEX_PLATFORMS"
  fi
)
```

Expected output: three `sha256:<64 hex>` digests, every version and tag ending in `-<commit7>` (the controller's tag equals the installation chart's version), and `(linux/arm64)` for `controller.image` (plus `adapterChart: <ver>@<digest>`, `schedulerChart: <ver>@<digest>`, `terminalWorkbenchChart: <ver>@<digest>` / `terminalWorkbench.image: <tag>@<digest> (linux/amd64,linux/arm64)`, `desktopWorkbench.image: <tag>@<digest> (linux/amd64,linux/arm64)`, and `terminalSessionCodex.image: <tag>@<digest> (linux/amd64,linux/arm64)` when their files exist in `$LAYER_DIR` and their ECR repositories exist). **Set** these values in `infra/installationen/<installation>.yaml` (do not commit a real installation's manifest):
- `spec.workspaces.installationChart`: `{commit: <LAYER_COMMIT>, version: <INST_VER>, digest: <INST_DIGEST>}`
- `spec.workspaces.controller.image`: `{tag: <CTRL_TAG>, digest: <CTRL_DIGEST>}`
- `spec.workspaces.rings."0".boundaryChart`: `{version: <BND_VER>, digest: <BND_DIGEST>}`
- `spec.core.adapterChart` (when `spec.core` uses W1 binding adapters): `{version: <ADP_VER>, digest: <ADP_DIGEST>}`
- `spec.core.schedulerChart` (when `spec.core` uses dedicated non-stream schedulers): `{version: <SCH_VER>, digest: <SCH_DIGEST>}`

`terminalWorkbenchChart`, `terminalWorkbench.image`, `desktopWorkbench.image`, and `terminalSessionCodex.image` are not keys of `infra/installationen/<installation>.yaml`; pass their tags and digests directly when installing `oci://<registry>/spiegel/nexus-workspaces/charts/terminal-workbench` at `<TW_VER>@<TW_CHART_DIGEST>` into a Stream declaring `stream.terminal` (for desktop-enabled Streams, pass `--set registry=<registry> --set image.repository=spiegel/nexus-workspaces/desktop-workbench --set image.tag=<DW_TAG> --set image.digest=<DW_IMG_DIGEST> --set desktop.enabled=true`) *(unverified live)*.

If upgrading an existing host to host chart `0.1.14` and observability chart `0.1.3`, follow the five-step order in `## B4 · Metrics and alerts (issue #11)` below (`TG_FILTER=./infra/cell make ausrollen`, `make spiegel`, set both chart versions and digests in `infra/installationen/<installation>.yaml`, `TG_FILTER=./infra/cell-addons make ausrollen` followed by a full `make ausrollen` so `infra/cell`'s `cell_identity.manifest_sha256` output updates, then sync `host` and `observability`).

### A6.2 · Generate and validate `installation.yaml`

Needs: A5.1 (2) (`KEYCLOAK_PROXY` running) and A6.1 pins set in the installation's manifest.

```sh
make ausrollen INSTALLATION=<installation> KEYCLOAK_PROXY=http://127.0.0.1:<proxyPort>
(cd infra/installation && INSTALLATION=<installation> terragrunt output -raw installation_yaml) > /tmp/installation.yaml
"$(python3 tools/toolchain/fetch.py --dir)/bin/jv" infra/installation/schema/installation.schema.json /tmp/installation.yaml
```

Expected output: `schema infra/installation/schema/installation.schema.json: ok` and `instance /tmp/installation.yaml: ok`.

### A6.3 · First PR (`installation.yaml`), local clone `<decl>`, and status requirement

Needs: A5.2 (`python3 infra/forgejo-bau/bootstrap.py <installation>` already ran) and A6.2. Open `kubectl --context <installation> -n zentrale port-forward --address 127.0.0.1 service/forgejo 8444:8444` in another terminal, then run this shared setup once in your working shell (used by both Form A and Form B as well as A6.4 and A6.6). Wait for `ConfigMap/<controllerNs>/git-ca` first (it appears ~1 min after the full apply once `Application/host` syncs `rueck.zentraleCa`) before opening the first pull request. `deploy/workspace-controller` does not exist yet: `Application/installation` makes it only after `installationReady: true`, so its wait is in A6.4 (B6.2 step 3 with `spec.core`):

```sh
I=<installation>; R=<region>; F=<factory>; REPO=<owner>/<repository>; CTRL_NS=<controllerNs>
i=0; until kubectl --context "$I" -n "$CTRL_NS" get configmap git-ca >/dev/null 2>&1; do i=$((i + 1)); [ "$i" -lt 150 ] || { echo "timed out waiting for ConfigMap/$CTRL_NS/git-ca" >&2; break; }; sleep 2; done
kubectl --context "$I" -n "$CTRL_NS" get configmap git-ca >/dev/null
CA=$(mktemp)
kubectl --context "$I" -n zentrale get secret forgejo-tls -o jsonpath='{.data.ca\.crt}' | base64 -d > "$CA"
RO_TOK=$(aws secretsmanager get-secret-value --region "$R" --secret-id "fabrik/$F/$I/argocd/argocd-deklaration" --query SecretString --output text | tr -d '\r\n')
```

Branch protection on `main` applies to admins and admits only team `deklaration`, so neither `bau-admin` nor `workspace-controller-git` can merge. Choose the form matching the installation:

- **Form A — Human (browser):** A member of Keycloak group `/forgejo` (mapped by Forgejo OIDC to team `deklaration` on login; A5.3/A5.4) opens `https://forgejo.zentrale.svc.cluster.local:8444/<owner>/<repository>` via the A5.3 port-forward, commits `/tmp/installation.yaml` as `installation.yaml` on a new branch, opens a pull request to `main`, and merges it.
- **Form B — Headless probe (`spec.identity.probeUser` with `/forgejo` in `groups`):** On a throw-away installation, A5.2 (`bootstrap.py`) already created the non-admin user `<probeUser>` in Forgejo and added it to team `deklaration` without a browser login. Mint a short-lived `write:repository` token for `<probeUser>` via Forgejo's CLI inside the pod (kept in `$TOK` only, never logged or written to disk) and run the three API calls (`POST /contents`, `POST /pulls`, `POST /pulls/{n}/merge`):

```sh
PROBE=<probeUser>
TOK=$(kubectl --context "$I" -n zentrale exec deploy/forgejo -c forgejo -- \
  /app/gitea/forgejo-cli --config /etc/forgejo/app.ini admin user generate-access-token \
  --username "$PROBE" --token-name "a6-init-$(date +%s)" --scopes write:repository,write:issue --raw | tr -d '\r\n')
fapi() { curl -sSf --cacert "$CA" --resolve forgejo.zentrale.svc.cluster.local:8444:127.0.0.1 \
  -H @<(printf 'Authorization: token %s\n' "$TOK") -H 'Content-Type: application/json' "$@"; }

CONTENT=$(base64 < /tmp/installation.yaml | tr -d '\n')
fapi -X POST -d "$(jq -nc --arg c "$CONTENT" '{branch:"main",new_branch:"a6-installation-yaml",message:"chore: add installation.yaml",content:$c}')" \
  "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/installation.yaml" | jq -r '.commit.sha'
PR=$(fapi -X POST -d '{"title":"Add installation.yaml","head":"a6-installation-yaml","base":"main"}' \
  "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls" | jq -er '.number')
fapi -X POST -d '{"Do":"merge","delete_branch_after_merge":true}' \
  "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls/$PR/merge"
echo "merged PR #$PR"
```

Expected output: a 40-hex commit SHA, then `merged PR #1`.

After either form merges `installation.yaml`, clone `<decl>` for `make installation-diff` (using the read-only `argocd-deklaration` token via environment variables only; nothing stored in `.git/config`) and re-run `bootstrap.py` so branch protection on `main` adds the required status `<statusContext>/check`:

```sh
DECL=".artifacts/ausrollen/$I/deklaration"
mkdir -p "$(dirname "$DECL")"
AUTH="Authorization: Basic $(printf 'argocd-deklaration:%s' "$RO_TOK" | base64 | tr -d '\n')"
GIT_CONFIG_COUNT=3 \
GIT_CONFIG_KEY_0=http.sslCAInfo GIT_CONFIG_VALUE_0="$CA" \
GIT_CONFIG_KEY_1=http.curloptResolve GIT_CONFIG_VALUE_1="forgejo.zentrale.svc.cluster.local:8444:127.0.0.1" \
GIT_CONFIG_KEY_2=http.extraHeader GIT_CONFIG_VALUE_2="$AUTH" \
git clone "https://forgejo.zentrale.svc.cluster.local:8444/$REPO.git" "$DECL"

python3 infra/forgejo-bau/bootstrap.py "$I"
```

Expected output: clone succeeds with `installation.yaml` and `tombstones.yaml`, and `bootstrap.py` prints `PATCH /repos/<owner>/<repository>/branch_protections/main` and `done`.

### A6.4 · Enable `Application/installation`

Needs: A6.3 merged. First confirm `installation.yaml` is on `main` of the declaration repository (with the port-forward to `service/forgejo 8444:8444` open, `$REPO`, `$CA`, and `$RO_TOK` from A6.3):

```sh
curl -s -o /dev/null -w '%{http_code}\n' --cacert "$CA" --resolve forgejo.zentrale.svc.cluster.local:8444:127.0.0.1 \
  -H @<(printf 'Authorization: token %s\n' "$RO_TOK") \
  "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/installation.yaml?ref=main"
```

Expected output: `200`. Only after `200`, **set** `spec.workspaces.installationReady: true` in `infra/installationen/<installation>.yaml` (do not commit a real installation's manifest), apply `infra/cell-addons`, and verify both Applications:

```sh
TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION=<installation>
i=0; until kubectl --context <installation> -n argocd get application host installation >/dev/null 2>&1; do i=$((i + 1)); [ "$i" -lt 150 ] || { echo "timed out waiting for Applications host/installation" >&2; break; }; sleep 2; done
kubectl --context <installation> -n argocd get application host installation \
  -o jsonpath='{range .items[*]}{.metadata.name}={.status.sync.status}/{.status.health.status}{"\n"}{end}'
i=0; until kubectl --context <installation> -n <controllerNs> get deploy workspace-controller >/dev/null 2>&1; do i=$((i + 1)); [ "$i" -lt 150 ] || { echo "timed out waiting for deploy/<controllerNs>/workspace-controller" >&2; break; }; sleep 2; done
kubectl --context <installation> -n <controllerNs> rollout status deploy/workspace-controller --timeout=300s
```

Expected output:
```text
host=Synced/Healthy
installation=Synced/Healthy
deployment "workspace-controller" successfully rolled out
```

(If `host` was just upgraded to `0.1.12` or later and `ExternalSecret/git-token` in `<controllerNs>` is still waiting on retry backoff, run the force-sync command in A5.2.) Because this step edits `infra/installationen/<installation>.yaml` and applies only `infra/cell-addons`, finish with a full `make ausrollen INSTALLATION=<installation>` (passing `KEYCLOAK_PROXY=http://127.0.0.1:<proxyPort>` if the Keycloak proxy is running) so `infra/cell`'s `cell_identity.manifest_sha256` output updates (`0` resource changes) and subsequent `make ausrollen-plan` is clean.

### A6.5 · Drift check

Needs: A6.3 (`<decl>` cloned at `.artifacts/ausrollen/<installation>/deklaration`; pass `DECL_REPO=<path>` only to override).

```sh
make installation-diff INSTALLATION=<installation>
```

Expected output: empty output, exit `0` (compares a fresh `tofu plan`/`show` render of `infra/installation`'s inputs against `origin/main:installation.yaml`; on any drift its recipe exits `1` after the unified diff; `make` itself then exits 2, as for any recipe that fails: a drift shows as `make: *** [installation-diff] Error 1` below a unified diff whose header is `--- origin/main:installation.yaml`; any other `Error <n>` without a diff (a missing clone or a wrong origin is `Error 2`) is a real error, not a drift). Subsequent changes to `installation.yaml` go through a pull request on the declaration repository.

Then fact 4 of "Installation ready" (`docs/SPEC.md` section 3): from a temporary pod in host namespace `zentrale` (admitted by `NetworkPolicy/zentrale-keycloak`), the realm's discovery document answers `200` under the installation CA, and its `issuer` equals `installation.identity.issuer` of `installation.yaml` on `main` (read from `<decl>`). The CA comes from public `ConfigMap/<controllerNs>/git-ca` over stdin; the `EXIT` trap removes the pod:

```sh
(
  set -eu
  I=<installation>
  WANT=$(awk -F'"' '$2 == "issuer" {print $4; exit}' ".artifacts/ausrollen/$I/deklaration/installation.yaml")
  ISSUER_CA=$(kubectl --context "$I" -n <controllerNs> get configmap git-ca -o jsonpath='{.data.ca\.crt}')
  test -n "$WANT" && test -n "$ISSUER_CA"
  REGISTRY=$(cd infra/cell && INSTALLATION=$I terragrunt output -raw registry)
  PY_IMG="$REGISTRY/spiegel/docker.io/library/python:3.14.10-alpine3.24@sha256:5862d971d1f0ae26b258cefa4e893556b1d3aba81bd2ff30888704ad378bab67"
  trap 'kubectl --context "$I" -n zentrale delete pod issuer-check --ignore-not-found >/dev/null || true' EXIT
  kubectl --context "$I" -n zentrale delete pod issuer-check --ignore-not-found >/dev/null
  kubectl --context "$I" -n zentrale run issuer-check --image="$PY_IMG" --restart=Never --overrides="$(jq -nc --arg img "$PY_IMG" '{
    spec:{automountServiceAccountToken:false,terminationGracePeriodSeconds:1,
    securityContext:{runAsNonRoot:true,runAsUser:1000,seccompProfile:{type:"RuntimeDefault"}},
    containers:[{name:"issuer-check",image:$img,command:["sleep","120"],
    securityContext:{allowPrivilegeEscalation:false,readOnlyRootFilesystem:true,capabilities:{drop:["ALL"]}}}]}}')" >/dev/null
  kubectl --context "$I" -n zentrale wait pod/issuer-check --for=condition=Ready --timeout=120s >/dev/null
  printf '%s\n' "$ISSUER_CA" | kubectl --context "$I" -n zentrale exec -i issuer-check -- python3 -B -c '
import json, ssl, sys, urllib.request
url, want = sys.argv[1], sys.argv[2]
ctx = ssl.create_default_context(cadata=sys.stdin.read())
with urllib.request.urlopen(url, context=ctx, timeout=15) as r:
    status, issuer = r.status, json.load(r).get("issuer", "")
print(f"discovery HTTP {status} issuer {issuer} matches={issuer == want}")
if status != 200 or issuer != want:
    raise SystemExit(1)
' "https://keycloak.zentrale.svc.cluster.local:8443/realms/<realm>/.well-known/openid-configuration" "$WANT"
)
```

Expected output: `discovery HTTP 200 issuer https://keycloak.zentrale.svc.cluster.local:8443/realms/<realm> matches=True`.

### A6.6 · Live proof and clean teardown (`docs/SPEC.md` section 9)

Needs: A6.4 (`host` and `installation` both `Synced/Healthy`), the logging-in user (`probeUser` with `/<factory>/probe/admin` among its groups, or a human a realm admin puts into that group after step 2a), `service/forgejo 8444:8444`, `service/entry 9443:443`, and `service/keycloak 8443:8443` port-forwards plus the `/etc/hosts` lines of Issue #5 step 3a, and `python3 infra/zentrale/wurzel/keycloak_proxy.py --context <installation>` running with its port `<port>` (A5.1 (2)). Reuse `$I`, `$R`, `$F`, `$REPO`, `$CA`, `$TOK`, and `fapi` from A6.3.

**1. Name the Stream's board item, open PR adding `streams/probe.yaml`, wait for `<statusContext>/check` (with `spec.core` also for the approval and `<statusContext>/gate`), and merge.** `ITEM` is an existing open issue of the declaration repository with the label `kind/task` or `kind/epic`, the work the Stream's cost belongs to. A Stream without `boardItem`, or naming a pull request, an unlabelled or a closed issue, is refused (layer `SPEC.md` 4.3). The first line checks it and prints `board item #<n> <title>`; anything else, choose another issue. Only where no such issue exists, make one: in Form A a member of `deklaration` opens it in the browser with the label `kind/task`; in Form B the two commented lines do the same with `<probeUser>`'s token. `CORE` is `yes` where the manifest has `spec.core`, else `no`.

```sh
U="https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO"; ITEM=<issue number>; CORE=<yes|no>
fapi "$U/issues/$ITEM" | jq -er 'select(.state == "open" and .pull_request == null and any(.labels[]; .name == "kind/task" or .name == "kind/epic")) | "board item #\(.number) \(.title)"'
# Fallback only: TASK_LABEL=$(fapi "$U/labels" | jq -er '.[] | select(.name == "kind/task") | .id')
# Fallback only: ITEM=$(fapi -X POST -d "$(jq -nc --argjson l "$TASK_LABEL" '{title:"Stream probe",labels:[$l]}')" "$U/issues" | jq -er '.number')
PROBE_YAML=$(cat <<'EOF'
schema: workspaces/v1
stream:
  name: probe
  lifecycle: active
  size: small
  pool: shared
  runtime: default
  access: admin
  usesKernel: false
  dataClass: normal
  modelTokensPerDay: 1000000
  offers: []
  reaches: []
  ring: 0
EOF
)
PROBE_YAML=$(printf '%s\n  boardItem: %s' "$PROBE_YAML" "$ITEM")
SHA=$(fapi -X POST -d "$(jq -nc --arg c "$(printf '%s\n' "$PROBE_YAML" | base64 | tr -d '\n')" \
  '{branch:"main",new_branch:"a6-add-probe",message:"feat: add stream probe",content:$c}')" \
  "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/streams/probe.yaml" | jq -er '.commit.sha')
PR=$(fapi -X POST -d '{"title":"Add stream probe","head":"a6-add-probe","base":"main"}' \
  "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls" | jq -er '.number')
st() { fapi "$U/commits/$SHA/status" | jq -r --arg ctx "$1" '([.statuses[]? | select(.context == $ctx) | (.status // .state)] | first) // "pending"'; }
for _ in $(seq 60); do STATE=$(st "<statusContext>/check"); [ "$STATE" = pending ] || break; sleep 5; done
echo "PR #$PR status=$STATE"
```

Expected output: `PR #2 status=success`. With `CORE=no`, merge at once. With `CORE=yes`, the merge is refused until the pull request has one approval (a Stream file is Class 2) and `<statusContext>/gate success`: one person of team `deklaration` other than the author approves it in Forgejo (on a probe, the B6.2 block "Probe reviewing accounts" with a single reviewer and `PR=$PR`). Then wait for both, up to 10 minutes, and merge only when both hold:

```sh
GATE=-; APPROVED=0
if [ "$CORE" = yes ]; then
  for _ in $(seq 60); do
    GATE=$(st "<statusContext>/gate")
    APPROVED=$(fapi "$U/pulls/$PR/reviews" | jq '[.[] | select(.state == "APPROVED" and .official and (.stale | not) and (.dismissed | not))] | length')
    [ "$GATE" = success ] && [ "$APPROVED" -ge 1 ] && break; sleep 10
  done
  echo "PR #$PR gate=$GATE approvals=$APPROVED"
fi
test "$STATE" = success && { [ "$CORE" = no ] || { [ "$GATE" = success ] && [ "$APPROVED" -ge 1 ]; }; } \
  && fapi -X POST -d '{"Do":"merge","delete_branch_after_merge":true}' "$U/pulls/$PR/merge"
```

Expected output with `CORE=yes`: `PR #2 gate=success approvals=1`; then HTTP 200 merge. Without that line no merge is sent: stop.

**2. Wait for the Stream control plane and verify Applications:**

```sh
streamapps() { kubectl --context "$I" -n argocd get application -l '<labelPrefix>/stream=probe' \
  -o jsonpath='{range .items[*]}{.metadata.name}={.status.sync.status}/{.status.health.status}{"\n"}{end}'; }
i=0; until [ "$(kubectl --context "$I" -n stream-probe get sts vc-probe -o jsonpath='{.status.readyReplicas}' 2>/dev/null)" = 1 ] \
  && streamapps | grep -qx 'stream-probe=Synced/Healthy'; do
  i=$((i + 1)); [ "$i" -lt 60 ] || { echo "stream-probe did not settle within 10 minutes" >&2; break; }; sleep 10; done
kubectl --context "$I" -n stream-probe get sts vc-probe -o jsonpath='{.status.readyReplicas}{"\n"}'
streamapps
```

The loop waits for both, because a single read can meet Argo CD mid-sync. Expected output: no `did not settle` line, `1`, and `stream-probe=Synced/Healthy` (plus `stream-probe-root=Synced/Healthy` when `stream.delivery` is declared). On the run of 2026-11-26 both held 3 min 20 s after the merge.

**2a. Make the Stream's groups:** the identity unit writes the groups of the Streams of `spec.identity.streams` and of the Streams it reads from their namespaces (`docs/SPEC.md` 4.7), so its apply after the merge makes `/<factory>/probe/{admin,gitops,lead}` and the lead group's permissions, and joins `probeUser` to the groups it names. No manifest edit. The first time this unit is applied after it began to read the namespaces, read its plan first: `infra/zentrale/keycloak/README.md`, "What a plan shows on an existing installation".

```sh
kubectl --context "$I" get namespace stream-probe -L '<labelPrefix>/stream' -L '<labelPrefix>/installation'
TG_FILTER=./infra/zentrale/keycloak make ausrollen-plan INSTALLATION="$I" KEYCLOAK_PROXY=http://127.0.0.1:<port>
TG_FILTER=./infra/zentrale/keycloak make ausrollen INSTALLATION="$I" KEYCLOAK_PROXY=http://127.0.0.1:<port>
TG_FILTER=./infra/zentrale/keycloak make ausrollen-plan INSTALLATION="$I" KEYCLOAK_PROXY=http://127.0.0.1:<port>
```

`KEYCLOAK_PROXY` must be set: without it the unit's `exclude` block (`infra/zentrale/keycloak/terragrunt.hcl`) leaves the unit out, Terragrunt reports it as `Excluded`, and the run still exits 0 having planned or applied nothing. A run whose output names no `keycloak_` address and no `No changes` did not reach the unit.

Expected output: the namespace with the labels `probe` and `$I`. For ONE new Stream of a Factory that already has a Stream, as on the run of 2026-11-26, the first plan creates `keycloak_group.ebene2["<factory>/probe"]`, `keycloak_group.blatt["<factory>/probe/admin"]`, `["<factory>/probe/gitops"]` and `["<factory>/probe/lead"]`, `keycloak_group_roles.stream_lead["probe"]`, `keycloak_openid_client_group_policy.stream_lead["probe"]` and `keycloak_group_admin_permissions.stream_lead["probe"]`, and updates `keycloak_openid_client_group_policy.factory_leads["<factory>"]` in place: `Plan: 7 to add, 1 to change, 0 to destroy.` For the first Stream of a Factory (`local.ebene1` and the `factory_*` objects are keyed by the Factories that have a Stream, `infra/zentrale/keycloak/main.tf`) the plan instead also creates `keycloak_group.ebene1["<factory>"]` and `keycloak_group_admin_permissions.factory_view["<factory>"]` and creates `factory_leads["<factory>"]` rather than updating it, and for the installation's first Stream at all also `keycloak_generic_role_mapper.admin_api_lead[0]`. On a throw-away installation whose `spec.identity.probeUser.groups` names the new groups, `keycloak_user_groups.probe[0]` changes in place too. When `probe` is listed in `spec.identity.streams` all of these exist since A5.1 (2) and the plan shows `No changes`. Apply only that plan; it ends `Apply complete! Resources: 7 added, 1 changed, 0 destroyed.` (the same counts as the plan), and the second plan shows `No changes.` To read the groups back, in a subshell of its own, so that nothing of it changes the `CA` and `fapi` of A6.3 (the B3 setup block sets `CA` to PEM text and `pipefail`):

```sh
(
  set -euo pipefail
  P=fabrik/<factory>/<installation>; REALM=<realm>; KC=https://keycloak.zentrale.svc.cluster.local:8443
  KCCA=$(cd infra/zentrale/keycloak && INSTALLATION=$I terragrunt output -raw issuer_ca_pem)
  kc() { curl -sSf --cacert <(printf '%s\n' "$KCCA") "$@"; }
  T=$(aws secretsmanager --region "$R" get-secret-value --secret-id "$P/zentrale/keycloak-bootstrap" --output json | jq -er '.SecretString // (.SecretBinary | @base64d)' \
    | jq -r '"grant_type=password&client_id=admin-cli&username=\(.username|@uri)&password=\(.password|@uri)"' \
    | kc -d @- "$KC/realms/master/protocol/openid-connect/token" | jq -er .access_token)
  for r in admin gitops lead; do kc -H @<(printf 'Authorization: Bearer %s\n' "$T") "$KC/admin/realms/$REALM/group-by-path/<factory>/probe/$r" | jq -er .path; done
)
```

It prints the three paths `/<factory>/probe/admin`, `/gitops` and `/lead` *(unverified: not run)*.

**3. Human login (`kubectl oidc-login`), `auth whoami`, and `get ns` through `svc/entry`:**

Read the installation CA from public `ConfigMap/<controllerNs>/git-ca` (the `zentrale-ca` certificate shared by Forgejo and Keycloak) and pin the Stream API server's live TLS serving certificate from the handshake through `svc/entry` instead of reading `Secret/zentrale-ca` or `Secret/vc-probe` (keeps private keys off the operator's machine; `kubectl` still enforces the pinned certificate's validity and `probe.<domain>` SAN; `$CA_DIR` is removed in step 6). Because virtual RBAC reconciliation on a new Stream can lag behind control-plane readiness by up to one controller resync cycle, the block polls `auth can-i` for up to 360 s (5 s sleep, failing closed on timeout) before listing namespaces and proceeding to step 4:

```sh
CA_DIR=$(mktemp -d)
kubectl --context "$I" -n <controllerNs> get configmap git-ca -o jsonpath='{.data.ca\.crt}' > "$CA_DIR/inst-ca.pem"
(openssl s_client -connect 127.0.0.1:9443 -servername "probe.<domain>" </dev/null 2>/dev/null || true) \
  | openssl x509 > "$CA_DIR/probe-ca.pem"
ID_TOK=$(kubectl oidc-login get-token \
  --oidc-issuer-url="https://keycloak.zentrale.svc.cluster.local:8443/realms/<realm>" \
  --oidc-client-id=stream-probe-login --oidc-pkce-method=S256 \
  --certificate-authority="$CA_DIR/inst-ca.pem" | jq -er '.status.token')
vk() { kubectl --server=https://127.0.0.1:9443 --tls-server-name="probe.<domain>" \
  --certificate-authority="$CA_DIR/probe-ca.pem" --token="$ID_TOK" "$@"; }
if [ -n "$ID_TOK" ] && vk auth whoami; then
  elapsed=0; CAN_I=no
  while :; do
    if [ "$(vk auth can-i create pods -n default --request-timeout=10s 2>/dev/null || true)" = "yes" ] \
      && [ "$(vk auth can-i delete pods -n default --request-timeout=10s 2>/dev/null || true)" = "yes" ]; then
      CAN_I=yes
      break
    fi
    [ "$elapsed" -ge 360 ] && break
    sleep 5
    elapsed=$((elapsed + 5))
  done
  if [ "$CAN_I" = "yes" ]; then
    vk get ns
  else
    echo "timed out after ${elapsed}s waiting for virtual RBAC (auth can-i create/delete pods -n default)" >&2
    false
  fi
else
  false
fi
```

Expected output: `auth whoami` prints the user's `sub` and its `/<factory>/probe/admin` group; `get ns` lists virtual namespaces (`default`, `kube-system`, `kube-public`, `kube-node-lease`).

To run the same login walk headlessly without `/etc/hosts` entries — covering a member (connect page, kubeconfig secret scan, PKCE S256 Stream login, virtual API namespaces), an outsider (404 kubeconfig, 403 virtual namespaces), and optionally a Stream lead (Keycloak admin console FGAP v2 read-only isolation) — use `tools/ausrollen/person_check.py` (Issue #111; offline self-test via `python3 -I tools/ausrollen/person_check.py --selftest`, in `make pre-ci`). Keep `svc/entry` (`127.0.0.1:9443`) and `svc/keycloak` (`127.0.0.1:8443`) forwarded, build a combined CA bundle from `ConfigMap/<controllerNs>/git-ca` and `Secret/agentgateway-system/entry-ca` (`ca.crt`), and export the synthetic persons' passwords in `PERSON_CHECK_MEMBER_PASSWORD`, `PERSON_CHECK_OUTSIDER_PASSWORD`, and (with `--lead`) `PERSON_CHECK_LEAD_PASSWORD`:

```sh
python3 -I tools/ausrollen/person_check.py \
  --entry 127.0.0.1:9443 --entry-port <entryPort, default 443> \
  --domain <domain> \
  --identity-url https://keycloak.zentrale.svc.cluster.local:8443 --realm <realm> \
  --resolve keycloak.zentrale.svc.cluster.local=127.0.0.1:8443 \
  --ca "$CA_DIR/bundle.pem" --stream <stream> \
  --connect-client <connectClientId> \
  --member <memberUser> --outsider <outsiderUser> \
  --lead <leadUser> --factory <factory> --other-stream <otherStream>
```

Expected output: `ok member/...`, `ok outsider/...`, `ok lead/...` lines and final `ok all steps` (exit 0); no password, cookie, authorization code, or token is printed. To walk a Stream's application behind `apps-login` (Issue #91) in the same run, add `--app-domain <appDomain> --app-path / --app-roles admin` (and optionally `--apply <copy of tools/ausrollen/person_check_app.yaml with <registry> filled>` so the member applies the minimal echo Deployment inside its Stream first). For a Stream that declares an interactive terminal workbench behind `apps-login` (`#139`), also add `--terminal-path /terminal/` (plus `--terminal-only` if no echo application runs at `--app-path`, and optionally `--terminal-peer <secondStreamUser>` with `PERSON_CHECK_TERMINAL_PEER_PASSWORD` to check per-owner isolation between two Stream members; live cluster execution *(unverified)*).

**4. Stream workload isolation negative checks:**

```sh
REGISTRY=$(cd infra/cell && INSTALLATION=$I terragrunt output -raw registry)
ALPINE="$REGISTRY/spiegel/mirror.gcr.io/library/alpine:3.24.2@sha256:294b683cb724975bec92580e1e685676bd4b50bda910ddb8c51d4cabeaec77e6"
HOST_API=$(kubectl --context "$I" -n default get service kubernetes -o jsonpath='{.spec.clusterIP}')
vk -n default run iso-check --image="$ALPINE" --restart=Never --overrides='{
  "spec":{"automountServiceAccountToken":false,"securityContext":{"runAsNonRoot":true,"runAsUser":1000,"seccompProfile":{"type":"RuntimeDefault"}},
  "containers":[{"name":"iso-check","image":"'"$ALPINE"'","command":["sleep","300"],
  "securityContext":{"allowPrivilegeEscalation":false,"capabilities":{"drop":["ALL"]}}}]}}'
vk -n default wait pod/iso-check --for=condition=Ready --timeout=120s
dns_rc=0; vk -n default exec iso-check -- getent hosts keycloak.zentrale.svc.cluster.local || dns_rc=$?; echo "dns_rc=$dns_rc"
api_rc=0; vk -n default exec iso-check -- wget -T 5 -O- --no-check-certificate "https://$HOST_API/readyz" || api_rc=$?; echo "api_rc=$api_rc"
vk -n default delete pod iso-check --ignore-not-found
```

Expected output: `dns_rc=2` (no IP printed) and `wget: download timed out` with `api_rc=1`.

**4a. Workload OIDC token exchange (`docs/SPEC.md` section 9 check 4):**

Create ServiceAccount `workload` in the virtual cluster's `default` namespace (if absent), mint a 600 s projected token with the realm issuer as `--audience` (note: issue #7 and `docs/SPEC.md` section 9 check 4 say `--audience <stream client>`, but the workspace layer configures Keycloak's per-Stream identity provider to expect the realm issuer), and post it as `client_assertion` from a temporary pod in host namespace `zentrale` (admitted by `NetworkPolicy/zentrale-keycloak`). The public CA comes from `ConfigMap/<controllerNs>/git-ca` (the `zentrale-ca` certificate shared by Forgejo and Keycloak, reading no Secret); both token and CA pass over stdin, never argv or stdout, and only the HTTP status and decoded `azp` claim are printed. The subshell `EXIT` trap removes `pod/oidc-check` and deletes `serviceaccount/workload` if this step created it:

```sh
(
  set -eu
  STREAM=probe
  ISSUER="https://keycloak.zentrale.svc.cluster.local:8443/realms/<realm>"
  REGISTRY=${REGISTRY:-$(cd infra/cell && INSTALLATION=$I terragrunt output -raw registry)}
  PY_IMG="$REGISTRY/spiegel/docker.io/library/python:3.14.10-alpine3.24@sha256:5862d971d1f0ae26b258cefa4e893556b1d3aba81bd2ff30888704ad378bab67"
  CREATED_SA=0
  cleanup() {
    kubectl --context "$I" -n zentrale delete pod oidc-check --ignore-not-found >/dev/null || true
    if [ "$CREATED_SA" -eq 1 ]; then
      vk -n default delete serviceaccount workload --ignore-not-found >/dev/null || true
    fi
  }
  trap cleanup EXIT

  if ! vk -n default get serviceaccount workload >/dev/null 2>&1; then
    vk -n default create serviceaccount workload >/dev/null
    CREATED_SA=1
  fi
  WT=$(vk -n default create token workload --audience "$ISSUER" --duration 600s)
  ISSUER_CA=$(kubectl --context "$I" -n <controllerNs> get configmap git-ca -o jsonpath='{.data.ca\.crt}')
  test -n "$WT" && test -n "$ISSUER_CA"

  kubectl --context "$I" -n zentrale delete pod oidc-check --ignore-not-found >/dev/null
  kubectl --context "$I" -n zentrale run oidc-check --image="$PY_IMG" --restart=Never --overrides="$(jq -nc --arg img "$PY_IMG" '{
    spec:{automountServiceAccountToken:false,terminationGracePeriodSeconds:1,
    securityContext:{runAsNonRoot:true,runAsUser:1000,seccompProfile:{type:"RuntimeDefault"}},
    containers:[{name:"oidc-check",image:$img,command:["sleep","300"],
    securityContext:{allowPrivilegeEscalation:false,readOnlyRootFilesystem:true,capabilities:{drop:["ALL"]}}}]}}')" >/dev/null
  kubectl --context "$I" -n zentrale wait pod/oidc-check --for=condition=Ready --timeout=120s >/dev/null

  printf '%s\n%s\n' "$WT" "$ISSUER_CA" | kubectl --context "$I" -n zentrale exec -i oidc-check -- \
    python3 -B -c '
import base64, json, ssl, sys, urllib.error, urllib.parse, urllib.request
issuer, client_id = sys.argv[1], sys.argv[2]
token, ca = sys.stdin.read().split("\n", 1)
token, ca = token.strip(), ca.strip()
if not token or not ca:
    raise SystemExit("missing workload token or issuer CA")
body = urllib.parse.urlencode({
    "grant_type": "client_credentials",
    "client_id": client_id,
    "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
    "client_assertion": token,
}).encode()
req = urllib.request.Request(
    issuer.rstrip("/") + "/protocol/openid-connect/token",
    data=body,
    headers={"Content-Type": "application/x-www-form-urlencoded"},
    method="POST",
)
ctx = ssl.create_default_context(cadata=ca)
try:
    with urllib.request.urlopen(req, context=ctx, timeout=15) as r:
        status, data = r.status, json.loads(r.read().decode("utf-8"))
except urllib.error.HTTPError as e:
    raw = e.read().decode("utf-8", "replace")
    try:
        err = json.loads(raw)
        detail = " ".join(x for x in (err.get("error", ""), err.get("error_description", "")) if x) if isinstance(err, dict) else e.reason
    except Exception:
        detail = e.reason
    print(f"HTTP {e.code} {detail}".strip())
    raise SystemExit(1)
parts = data.get("access_token", "").split(".")
if len(parts) < 2:
    raise SystemExit(f"HTTP {status} missing JWT access_token")
seg = parts[1] + "=" * (-len(parts[1]) % 4)
azp = json.loads(base64.urlsafe_b64decode(seg).decode("utf-8")).get("azp", "")
print(f"HTTP {status} azp: {azp}")
if status != 200 or azp != client_id:
    raise SystemExit(1)
' "$ISSUER" "stream-$STREAM"
)
```

Expected output: `HTTP 200 azp: stream-probe` (for another Stream `<name>`, set `STREAM=<name>` and expect `azp: stream-<name>`).

**5. Snapshot and restore drill:**

```sh
vk -n default create configmap probe-restore-check --from-literal=marker=before-snapshot
kubectl --context "$I" -n stream-probe create job --from=cronjob/vc-probe-snapshot probe-snap
kubectl --context "$I" -n stream-probe wait job/probe-snap --for=condition=Complete --timeout=300s
kubectl --context "$I" -n stream-probe get volumesnapshot -o jsonpath='{.items[-1].metadata.name} ready={.items[-1].status.readyToUse}{"\n"}'
vk -n default delete configmap probe-restore-check
# Run the layer's restore runbook: <layerDir>/docs/runbooks/restore-admin-stream.md (namespace stream-probe, vc-probe).
vk -n default get configmap probe-restore-check -o jsonpath='{.data.marker}{"\n"}'
```

Expected output: `ready=true`, then after the restore runbook `before-snapshot`.

**6. Layer preflight and drift check:**

```sh
python3 <layerDir>/harness/preflight.py --dry-run --profile throwaway-probe-host
KCFG=$(mktemp)
kubectl config view --raw --minify --context="$I" > "$KCFG"
KUBECONFIG="$KCFG" python3 <layerDir>/harness/preflight.py --check-k8s-version --check-gateway-api-crds
rm -f "$KCFG"
make installation-diff INSTALLATION="$I"
rm -rf "$CA_DIR"
```

Expected output: all three checks (`preflight --dry-run`, `preflight --check-k8s-version --check-gateway-api-crds`, and `make installation-diff`) exit `0`.

**7. Clean teardown (throw-away installation only):**

Non-kernel Streams (`usesKernel: false`, such as `probe`) go `active -> detached` directly (`SPEC 4.6`) using `(1a)` and `(1b)` below. Streams with `usesKernel: true` MUST drain first (`active -> draining -> detached -> tombstone`); follow the proven kernel-Stream removal sequence in B6.2 step 5 instead of skipping straight to `detached`.

(1a) Detach `probe` via PR, wait for `<statusContext>/check`, merge, and wait for `detached` sync (scales `vc-probe` to 0 and prunes `AppProject/stream-probe`, `TLSRoute`, and syncer RBAC while the controller removes Keycloak client `stream-probe-login`), then wait up to 90 s for the controller's `detached_prune_status` log for `probe` to report `"ready_for_deletion":true` so identity cleanup completes before (1b):

```sh
(
  set -eu
  FILE_SHA=$(fapi "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/streams/probe.yaml?ref=main" | jq -er '.sha')
  DETACH_YAML=$(printf '%s\n' "$PROBE_YAML" | sed 's/lifecycle: active/lifecycle: detached/')
  SHA=$(fapi -X PUT -d "$(jq -nc --arg sha "$FILE_SHA" --arg c "$(printf '%s\n' "$DETACH_YAML" | base64 | tr -d '\n')" \
    '{sha:$sha,branch:"main",new_branch:"a6-detach-probe",message:"chore: detach stream probe",content:$c}')" \
    "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/streams/probe.yaml" | jq -er '.commit.sha')
  PR=$(fapi -X POST -d '{"title":"Detach stream probe","head":"a6-detach-probe","base":"main"}' \
    "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls" | jq -er '.number')
  STATE=pending
  for _ in $(seq 30); do
    STATE=$(fapi "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/commits/$SHA/status" \
      | jq -r --arg ctx "<statusContext>/check" '([.statuses[]? | select(.context == $ctx) | (.status // .state)] | first) // "pending"')
    case "$STATE" in success|failure|error) break ;; esac
    sleep 5
  done
  echo "PR #$PR status=$STATE"
  test "$STATE" = "success"
  fapi -X POST -d '{"Do":"merge","delete_branch_after_merge":true}' \
    "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls/$PR/merge" >/dev/null
  kubectl --context "$I" -n argocd wait appproject/stream-probe --for=delete --timeout=300s
  kubectl --context "$I" -n stream-probe wait pod -l app=vcluster --for=delete --timeout=300s
  READY=false
  for _ in $(seq 18); do
    if kubectl --context "$I" -n <controllerNs> logs -l app.kubernetes.io/name=workspace-controller --all-containers=true --since=10m --tail=-1 \
      | jq -Rre 'sub("^\\[[^]]+\\] "; "") | fromjson? | objects | ((.fields | objects | select(has("event"))) // .) | select(.event == "detached_prune_status" and .stream == "probe" and .ready_for_deletion == true)' >/dev/null; then
      READY=true
      break
    fi
    sleep 5
  done
  echo "detached_prune_status ready_for_deletion=$READY"
  test "$READY" = "true"
)
```

Expected output: `PR #<n> status=success`, `appproject.argoproj.io/stream-probe condition met`, `pod/vc-probe-0 condition met`, and `detached_prune_status ready_for_deletion=true`.

(1b) Open and merge a second PR on one branch removing `streams/probe.yaml` and appending `probe` to `tombstones.yaml` (preserving any existing tombstones such as `alpha`) so `ApplicationSet/workspace-streams` deletes `Application/stream-probe` itself (preserving cluster resources via `preserveResourcesOnDeletion: true`) and does not recreate it, then delete the Stream's snapshots and namespace. Runs in a `set -eu` subshell so a failed `<statusContext>/check` stops immediately and never merges or deletes snapshots or `namespace/stream-probe`:

```sh
(
  set -eu
  FILE_SHA=$(fapi "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/streams/probe.yaml?ref=main" | jq -er '.sha')
  TOMB_JSON=$(fapi "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/tombstones.yaml?ref=main")
  TOMB_SHA=$(printf '%s' "$TOMB_JSON" | jq -er '.sha')
  TOMB_CUR=$(printf '%s' "$TOMB_JSON" | jq -er '.content' | tr -d '\r\n' | base64 -d)
  fapi -X DELETE -d "$(jq -nc --arg sha "$FILE_SHA" \
    '{sha:$sha,branch:"main",new_branch:"a6-delete-probe",message:"chore: remove detached stream probe"}')" \
    "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/streams/probe.yaml" | jq -er '.commit.sha' >/dev/null
  TOMB_NEW=$(printf '%s\n' "$TOMB_CUR" | python3 -c '
import re, sys
items = []
for line in sys.stdin:
    line = line.split("#", 1)[0].strip()
    m = re.match(r"^tombstones:\s*\[(.*)\]$", line)
    if m:
        items.extend(x.strip().strip("\"\x27") for x in m.group(1).split(",") if x.strip())
    elif line.startswith("- "):
        v = line[2:].strip().strip("\"\x27")
        if v:
            items.append(v)
if "probe" not in items:
    items.append("probe")
sys.stdout.write("schema: workspaces/v1\ntombstones:\n" + "".join(f"  - {x}\n" for x in dict.fromkeys(items)))
')
  TOMB_CONTENT=$(printf '%s\n' "$TOMB_NEW" | base64 | tr -d '\n')
  SHA=$(fapi -X PUT -d "$(jq -nc --arg sha "$TOMB_SHA" --arg c "$TOMB_CONTENT" \
    '{sha:$sha,branch:"a6-delete-probe",message:"chore: tombstone stream probe",content:$c}')" \
    "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/tombstones.yaml" | jq -er '.commit.sha')
  PR=$(fapi -X POST -d '{"title":"Remove and tombstone stream probe","head":"a6-delete-probe","base":"main"}' \
    "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls" | jq -er '.number')
  STATE=pending
  for _ in $(seq 30); do
    STATE=$(fapi "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/commits/$SHA/status" \
      | jq -r --arg ctx "<statusContext>/check" '([.statuses[]? | select(.context == $ctx) | (.status // .state)] | first) // "pending"')
    case "$STATE" in success|failure|error) break ;; esac
    sleep 5
  done
  echo "PR #$PR status=$STATE"
  test "$STATE" = "success"
  fapi -X POST -d '{"Do":"merge","delete_branch_after_merge":true}' \
    "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls/$PR/merge" >/dev/null

  kubectl --context "$I" -n argocd wait application/stream-probe --for=delete --timeout=300s
  kubectl --context "$I" -n stream-probe delete volumesnapshot --all --ignore-not-found
  kubectl --context "$I" label namespace stream-probe <labelPrefix>/deletion-approved=true --overwrite
  kubectl --context "$I" delete namespace stream-probe
  rm -f "$CA"
)
```

Expected output: `application.argoproj.io/stream-probe condition met`, then `namespace "stream-probe" deleted`.

(2) Destroy the installation directly with `make abbauen` (do not set `installationReady: false` in a normal `make ausrollen`, where `prevent_destroy = true` holds; `make abbauen` generates `abbau_override.tf` and destroys `helm_release.installation` before `helm_release.host`):

```sh
make abbauen INSTALLATION=<installation> KEYCLOAK_PROXY=http://127.0.0.1:<proxyPort>
```

(3) Delete retained `gp3-retain` EBS volumes (Issue #4 step above) and DLM snapshots (`Teardown of an installation` step `4`), verify `Teardown of an installation` step `6` counts `0` for instances, volumes, snapshots, ENIs, VPCs, and Secrets Manager secrets, and schedule KMS key deletion (`Teardown of an installation` step `7`).

### A6.7 · Removing a deleted Stream's groups (installation without an end)

A Stream's groups go only once it is off `spec.identity.streams` and its namespace is gone (`infra/zentrale/keycloak/README.md`, "Removing a Stream's groups"). In an installation with an end the next `make ausrollen` removes them. In one without an end `prevent_destroy` refuses that plan and every later plan of the unit, so a realm admin removes the objects by hand. Needs: the Stream's deletion done (the layer's `SPEC.md` 4.6: tombstone merged, `namespace "stream-<stream>" deleted`), `<stream>` removed from `spec.identity.streams` if it was listed, and `keycloak_proxy.py` running with its port `<port>`.

| # | Step | Who | Command | Needs |
|---|---|---|---|---|
| A6.7 (1) | the plan names the objects | Coordinator | `make ausrollen-plan INSTALLATION=<installation> KEYCLOAK_PROXY=http://127.0.0.1:<port>`; it stops in `infra/zentrale/keycloak` with `Instance cannot be destroyed` for `keycloak_group.ebene2["<factory>/<stream>"]`, the three `keycloak_group.blatt["<factory>/<stream>/<role>"]`, `keycloak_group_roles.stream_lead["<stream>"]`, `keycloak_openid_client_group_policy.stream_lead["<stream>"]`, `keycloak_openid_client_aggregate_policy.stream_ebene2_view["<stream>"]`, and the four per-Stream `keycloak_group_admin_permissions` (`stream_lead`, `stream_ebene2_view`, `stream_lead_members`, `stream_controller_manage`), with the last Stream also `keycloak_group.ebene1["<factory>"]`, `keycloak_openid_client_service_account_role.controller["query-groups"]`, `keycloak_generic_role_mapper.admin_api_lead[0]`, `keycloak_openid_client_user_policy.controller_sa[0]`, `factory_leads`, `keycloak_openid_client_aggregate_policy.factory_view`, and `keycloak_group_admin_permissions.factory_view` | the Stream's deletion |
| A6.7 (2) | delete in Keycloak (permissions → policies → groups) | Realm admin | admin console, realm `<realm>` (delete permissions before policies before groups as defense-in-depth): Permissions → delete `stream-ebene2-view-<stream>`, `stream-ebene2-members-<stream>`, `stream-controller-manage-<stream>`, `stream-lead-read-<stream>`; Permissions → Policies → delete `stream-agg-view-<stream>`, `stream-lead-<stream>`; Groups → `/<factory>/<stream>` → Delete (its platform and controller-created role subgroups and memberships go with it); with the last Stream also delete permission `factory-view-<factory>`, policies `factory-agg-view-<factory>`, `factory-leads-<factory>`, `workspace-controller-sa`, remove `realm-management` `query-groups` from `<controllerClientId>`'s service account roles and from Client scopes → `kc-admin-api` → Scope, then delete group `/<factory>` | A6.7 (1) names exactly these |
| A6.7 (3) | state follows | Coordinator | the plan of A6.7 (1) again: its refresh drops the deleted objects from state; no `state rm` | `infra/zentrale/keycloak` plans no change |

## B1 (issue #8): Zentrale data, backups and restore drills

Backups are declared (RDS automated backups from `spec.datenbank.sicherungTage`, `infra/datenbank`; the DLM policy of `infra/forgejo-sicherung`); every restore is a step here. The drill runs on a probe with the layer on top (A6), with `bash infra/tunnel.sh <installation>` open. Placeholders: `<installation>`, `<region>`, `<factory>` (`spec.factory`), `<realm>` (`spec.identity.realm`), `<probe user>` (`spec.identity.probeUser.name`), `<owner>/<repository>` (`spec.git.declarationRepo`, lower case), `<registry>` (`cd infra/cell && INSTALLATION=<installation> terragrunt output -raw registry`), `<major>` (of `spec.datenbank.version`), `<klasse>` (`spec.datenbank.klasse`), `<sicherungTage>` (`spec.datenbank.sicherungTage`, without the key 7), `<controller namespace>` and `<controller service account>` (`spec.workspaces.controller.namespace`, `.serviceAccount`), `<controller client>` (`spec.identity.controllerClientId`). Shorthand: `k() { kubectl --context <installation> -n zentrale "$@"; }`.

The login pod (B1.2, B1.5, B1.6) asks the token endpoint `<n>` times, once a second, as the synthetic user with the realm's `admin-cli` client *(proposal: Keycloak gives every new realm `admin-cli` with direct access grants)*, from a pod in `zentrale`, which `zentrale-keycloak` admits. Its password comes from Secrets Manager into a Secret through stdin, never an argument:

```sh
k delete secret b1-login --ignore-not-found
aws secretsmanager get-secret-value --region <region> --secret-id fabrik/<factory>/<installation>/zentrale/probe-user --query SecretString --output text \
  | jq -j .password | k create secret generic b1-login --from-file=password=/dev/stdin
k delete pod b1-login --ignore-not-found
k apply -f - <<'POD'
apiVersion: v1
kind: Pod
metadata: {name: b1-login, namespace: zentrale}
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  securityContext: {runAsNonRoot: true, runAsUser: 1000, seccompProfile: {type: RuntimeDefault}}
  containers:
    - name: login
      image: <registry>/spiegel/codeberg.org/forgejo/forgejo:15.0.11-rootless@sha256:3cd6bc2b74c87cbde0a0fd527c9665cb416f5a0540dee54fe5afb3fa2df9f40c
      command: [/bin/sh, -c]
      args:
        - |
          ok=0; failed=0
          for i in $(seq <n>); do
            if curl -sf -m 5 -o /dev/null --cacert /ca/ca.crt -d grant_type=password -d client_id=admin-cli \
                -d username=<probe user> --data-urlencode password@/login/password \
                https://keycloak.zentrale.svc.cluster.local:8443/realms/<realm>/protocol/openid-connect/token
            then ok=$((ok+1)); else failed=$((failed+1)); echo "failed at $(date -u +%T)"; fi
            sleep 1
          done
          echo "ok=$ok failed=$failed"
      securityContext: {allowPrivilegeEscalation: false, capabilities: {drop: [ALL]}}
      volumeMounts:
        - {name: login, mountPath: /login, readOnly: true}
        - {name: ca, mountPath: /ca, readOnly: true}
  volumes:
    - {name: login, secret: {secretName: b1-login}}
    - {name: ca, secret: {secretName: keycloak-tls, items: [{key: ca.crt, path: ca.crt}]}}
POD
k wait pod/b1-login --for=jsonpath='{.status.phase}'=Succeeded --timeout=10m; k logs b1-login | tail -1
```

| # | Step | Who | Command | Expected |
|---|---|---|---|---|
| B1.1 | backups exist | Coordinator | `aws dlm get-lifecycle-policies --region <region> --resource-types VOLUME --tags-to-add "kubernetes.io/created-for/pvc/name=forgejo-data" --query "Policies[?Tags.\"fabrik.example.org/installation\"=='<installation>'].State"` (narrows to Forgejo's policy; without `--tags-to-add`, an installation with SPIRE's DLM policy on the same installation tag prints `["ENABLED","ENABLED"]`); `aws ec2 describe-snapshots --region <region> --owner-ids self --filters Name=tag:kubernetes.io/created-for/pvc/name,Values=forgejo-data Name=tag:fabrik.example.org/installation,Values=<installation> --query 'length(Snapshots)'` (DLM's first run comes up to two hours after the apply); `aws rds describe-db-instances --region <region> --db-instance-identifier <installation>-zentrale --query 'DBInstances[0].[BackupRetentionPeriod,LatestRestorableTime]'` | `["ENABLED"]`; at least `1`; `7` (or `sicherungTage`) and a time a few minutes old |
| B1.2 | a Keycloak pod goes during logins | Coordinator | `k get pdb keycloak`; the login pod with `<n>` = 120; about 30 seconds after it starts: `k delete pod "$(k get pod -l app.kubernetes.io/name=keycloak -o jsonpath='{.items[0].metadata.name}')"`; then `k get deploy keycloak` | `ALLOWED DISRUPTIONS 1`; the pod `Succeeded` with `ok=120 failed=0`; `2/2` again |
| B1.3 | note the state, then change it after a snapshot | Coordinator | `k exec deploy/forgejo -c forgejo -- git -C /var/lib/gitea/git/repositories/<owner>/<repository>.git rev-parse main` (call it `<commit>`); wait for a snapshot newer than now (B1.1 command with `--query 'reverse(sort_by(Snapshots,&StartTime))[0].[SnapshotId,StartTime]' --output text` and `Name=status,Values=completed`: `<snapshot id>`, `<time>`; `<minute>` is `<time>` as `YYYYMMDDHHMM`); after `<time>`, a branch through Forgejo's API, the token through stdin: `k get secret forgejo-bau-admin -o jsonpath='{.data.token}' \| base64 -d \| k exec -i deploy/forgejo -c forgejo -- sh -c 'read -r t; curl -sf -o /dev/null -w "%{http_code}\n" --resolve forgejo.zentrale.svc.cluster.local:8444:127.0.0.1 --cacert /var/run/tls/ca.crt -H "Authorization: token $t" -H "Content-Type: application/json" -d "{\"new_branch_name\":\"b1-after\",\"old_branch_name\":\"main\"}" https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/<owner>/<repository>/branches'` | `<commit>`; a snapshot started after it; `201` |
| B1.4 | RDS to `<time>` into a new instance, Forgejo's volume from `<snapshot id>` into a new claim, the applications on both | Admin | (1) once `LatestRestorableTime` (B1.1) is later than `<time>`: `aws rds restore-db-instance-to-point-in-time --region <region> --source-db-instance-identifier <installation>-zentrale --target-db-instance-identifier <installation>-zentrale-<minute> --restore-time <time> --db-instance-class <klasse> --db-subnet-group-name <installation>-zentrale --vpc-security-group-ids "$(aws ec2 describe-security-groups --region <region> --filters Name=group-name,Values=<installation>-zentrale-rds --query 'SecurityGroups[0].GroupId' --output text)" --db-parameter-group-name <installation>-zentrale-pg<major> --no-multi-az --no-publicly-accessible --copy-tags-to-snapshot --no-deletion-protection --tags "$(aws rds describe-db-instances --region <region> --db-instance-identifier <installation>-zentrale --query 'DBInstances[0].TagList' --output json)"` (the tags of the original; a real restore: `--deletion-protection`); `aws rds wait db-instance-available --region <region> --db-instance-identifier <installation>-zentrale-<minute>`; `aws rds modify-db-instance --region <region> --db-instance-identifier <installation>-zentrale-<minute> --manage-master-user-password --backup-retention-period <sicherungTage> --apply-immediately` (the restore takes a managed password only for Oracle); then until the secret is there: `until aws rds describe-db-instances --region <region> --db-instance-identifier <installation>-zentrale-<minute> --query 'DBInstances[0].[DBInstanceStatus,MasterUserSecret.SecretStatus]' --output text | grep -qx 'available[[:space:]]active'; do sleep 30; done`; `aws rds describe-db-instances --region <region> --db-instance-identifier <installation>-zentrale-<minute> --query 'DBInstances[0].DBParameterGroups[0].ParameterApplyStatus' --output text`, on `pending-reboot`: `aws rds reboot-db-instance --region <region> --db-instance-identifier <installation>-zentrale-<minute>` and the `until` line again. (2) The volume: `PV=$(k get pvc forgejo-data -o jsonpath='{.spec.volumeName}')`; `kubectl --context <installation> patch pv "$PV" -p '{"spec":{"persistentVolumeReclaimPolicy":"Retain"}}'` (keeps the original when its claim goes); `k scale deploy/forgejo --replicas=0 && k wait --for=delete pod -l app.kubernetes.io/name=forgejo --timeout=5m`; `k delete pvc forgejo-data`; then the snapshot and the claim below (SNAP, the wait, CLAIM). Only the volume, the database unchanged: `k scale deploy/forgejo --replicas=1 && k rollout status deploy/forgejo --timeout=5m`, then (3) without `endpunkt`, since no changed value makes the release scale Forgejo up again; with the database, (3)'s release does it before `infra/forgejo-sicherung` runs, and no `make ausrollen-plan` runs between (2) and (3): with Forgejo at 0 no volume is in use, and that unit's plan stops. (3) `endpunkt: <installation>-zentrale-<minute>` under `spec.datenbank` of `infra/installationen/<installation>.yaml`; with `python3 infra/zentrale/wurzel/keycloak_proxy.py --context <installation>` running (or, if using a manual single-shot `kubectl port-forward`, restarting it once Keycloak rolls), `make ausrollen INSTALLATION=<installation> KEYCLOAK_PROXY=http://127.0.0.1:<proxyPort>` (or without `KEYCLOAK_PROXY` to skip `infra/zentrale/keycloak`; with `KEYCLOAK_PROXY` set, `infra/zentrale/keycloak`'s `before_hook` waits for `Deployment/keycloak` rollout completion and a verified OIDC discovery `200` before `provider "keycloak"` connects); `k rollout status deploy/keycloak`, `k rollout status deploy/forgejo` | (1) the instance `available`, its `MasterUserSecret` `active`, the parameter group `in-sync`; (2) the wait prints `condition met`; (3) every unit applies cleanly (exit `0`, including `infra/zentrale/keycloak` when `KEYCLOAK_PROXY` is set; the role `zentrale` of `infra/external-secrets` reads the master secret of `<installation>-zentrale-<minute>` too); `infra/forgejo-sicherung` moves its tag and policy to the restored volume |
| B1.5 | the restore holds | Coordinator | the login pod with `<n>` = 5; `git ls-remote` through Forgejo with its admin token, which the restored database must know: `k get secret forgejo-bau-admin -o jsonpath='{.data.token}' \| base64 -d \| k exec -i deploy/forgejo -c forgejo -- sh -c 'read -r t; git -c http.sslCAInfo=/var/run/tls/ca.crt -c http.curloptResolve=forgejo.zentrale.svc.cluster.local:8444:127.0.0.1 -c http.extraHeader="Authorization: Basic $(printf "b1:%s" "$t" \| base64 \| tr -d "\n")" ls-remote --heads https://forgejo.zentrale.svc.cluster.local:8444/<owner>/<repository>.git'`; the controller's client assertion: `kubectl --context <installation> -n <controller namespace> create token <controller service account> --audience https://keycloak.zentrale.svc.cluster.local:8443/realms/<realm> \| k exec -i deploy/forgejo -c forgejo -- sh -c 'read -r a; curl -s -o /dev/null -w "%{http_code}\n" --cacert /var/run/issuer-ca/ca.crt -d grant_type=client_credentials -d client_id=<controller client> -d client_assertion_type=urn:ietf:params:oauth:client-assertion-type:jwt-bearer --data-urlencode "client_assertion=$a" https://keycloak.zentrale.svc.cluster.local:8443/realms/<realm>/protocol/openid-connect/token'` (the audience as in `docs/verified.md`, open point 9, *(proposal)*); `k exec deploy/forgejo -c forgejo -- /app/gitea/forgejo-cli --config /etc/forgejo/app.ini doctor check --run paths --run check-db-version --run check-db-consistency --run synchronize-repo-heads --run hooks --run storages` (`--all` is not used because `gc-lfs` errors whenever `LFS_START_SERVER` is disabled) | `ok=5 failed=0`; `<commit>` and `refs/heads/main` on one line, no `refs/heads/b1-after`; `200`; all six `doctor check` checks print `OK` with no line marked as an error |
| B1.6 | switch back and remove the restored objects | Admin | (1) the line `endpunkt` out of the manifest. (2) `R=$(k get pvc forgejo-data -o jsonpath='{.spec.volumeName}')`; `RVOL=$(kubectl --context <installation> get pv "$R" -o jsonpath='{.spec.csi.volumeHandle}')`; `k scale deploy/forgejo --replicas=0 && k wait --for=delete pod -l app.kubernetes.io/name=forgejo --timeout=5m`; `kubectl --context <installation> patch pv "$R" -p '{"spec":{"persistentVolumeReclaimPolicy":"Delete"}}'`; `k delete pvc forgejo-data` (the restored volume goes with it); `kubectl --context <installation> patch pv "$PV" --type json -p '[{"op":"remove","path":"/spec/claimRef"}]'`; CLAIM below with `volumeName: <PV>` in place of `dataSource`; `k wait pvc/forgejo-data --for=jsonpath='{.status.phase}'=Bound --timeout=2m`; `kubectl --context <installation> patch pv "$PV" -p '{"spec":{"persistentVolumeReclaimPolicy":"<Delete with an end, Retain without>"}}'`; `k delete volumesnapshot forgejo-<minute>`; `kubectl --context <installation> delete volumesnapshotcontent forgejo-<minute>` (the DLM snapshot stays); `aws ec2 wait volume-deleted --region <region> --volume-ids "$RVOL"`, so the apply finds no tag on a volume half gone. (3) with `keycloak_proxy.py --context <installation>` running (or restarting a manual `port-forward` once Keycloak rolls), `make ausrollen INSTALLATION=<installation> KEYCLOAK_PROXY=http://127.0.0.1:<proxyPort>` (or without `KEYCLOAK_PROXY`); the login pod with `<n>` = 5; the `git ls-remote` line of B1.5. (4) After the owner's go: `aws rds delete-db-instance --region <region> --db-instance-identifier <installation>-zentrale-<minute> --skip-final-snapshot --delete-automated-backups`, `aws rds wait db-instance-deleted --region <region> --db-instance-identifier <installation>-zentrale-<minute>`; the snapshots DLM took of the restored volume, which left its retention when the policy moved back: `for s in $(aws ec2 describe-snapshots --region <region> --owner-ids self --filters Name=tag:fabrik:forgejo-sicherung-quelle,Values="$RVOL" --query 'Snapshots[].SnapshotId' --output text); do aws ec2 delete-snapshot --region <region> --snapshot-id "$s"; done`; `k delete pod b1-login`; `k delete secret b1-login` | every unit applies cleanly (exit `0`); `ok=5 failed=0`; `refs/heads/b1-after` back; `aws rds describe-db-instances --region <region> --query "DBInstances[?starts_with(DBInstanceIdentifier, '<installation>-zentrale-')] \| length(@)"` is `0` |

The claim from a DLM snapshot (B1.4) imports the snapshot as a `VolumeSnapshotContent` that keeps it (`Retain`), so deleting the objects never deletes the backup; the claim comes only once the snapshot is ready. The Helm metadata lets the release `zentrale` keep the claim as its own; `helm.sh/resource-policy: keep` only in an installation without an end, as the chart writes it:

```sh
kubectl --context <installation> apply -f - <<'SNAP'
apiVersion: snapshot.storage.k8s.io/v1
kind: VolumeSnapshotContent
metadata: {name: forgejo-<minute>}
spec:
  deletionPolicy: Retain
  driver: ebs.csi.aws.com
  source: {snapshotHandle: <snapshot id>}
  volumeSnapshotRef: {name: forgejo-<minute>, namespace: zentrale}
---
apiVersion: snapshot.storage.k8s.io/v1
kind: VolumeSnapshot
metadata: {name: forgejo-<minute>, namespace: zentrale}
spec:
  source: {volumeSnapshotContentName: forgejo-<minute>}
SNAP
kubectl --context <installation> -n zentrale wait volumesnapshot/forgejo-<minute> --for=jsonpath='{.status.readyToUse}'=true --timeout=2m
kubectl --context <installation> apply -f - <<'CLAIM'
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: forgejo-data
  namespace: zentrale
  labels: {app.kubernetes.io/managed-by: Helm}
  annotations: {meta.helm.sh/release-name: zentrale, meta.helm.sh/release-namespace: zentrale}
spec:
  accessModes: [ReadWriteOnce]
  storageClassName: gp3
  resources: {requests: {storage: 5Gi}}
  dataSource: {apiGroup: snapshot.storage.k8s.io, kind: VolumeSnapshot, name: forgejo-<minute>}
CLAIM
```

After a real restore (no switch back): the restored instance keeps its deletion protection and stays outside OpenTofu until its adoption is decided; the original instance and the original volume stay until the owner's go and cost as before; snapshots of the original volume leave DLM's retention when the policy moves and are deleted by hand after the owner's go.

## Issue #10 (B3): rotation of the secrets

The rotation of `docs/SPEC.md` 6.8, every 90 days *(proposal)*, by the Admin with `AWS_PROFILE` of an admin, `bash infra/tunnel.sh <installation>` open, and the two port-forwards and hosts lines of A5.3. Each new value goes from its maker to Secrets Manager through a pipe or a shell variable; none reaches a terminal, an argument or a file, and an empty value is never written (`put` refuses empty input). The ExternalSecrets read it back, then one apply restarts what reads it. Every step can run again after a failure and ends in the same state. The hand copy of the Keycloak admin login (step 7 of the order above) is gone: the `PushSecret` `keycloak-bootstrap` writes the entry. Run every step in one `bash` that first ran these lines:

```sh
set -o pipefail
I=<installation>; R=<region>; P=fabrik/<factory>/<installation>; REALM=<realm>; KC=https://keycloak.zentrale.svc.cluster.local:8443
ES="keycloak-db forgejo-db forgejo-security forgejo-oidc keycloak-bootstrap"
k() { kubectl --context "$I" "$@"; }
sm() { aws secretsmanager --region "$R" "$@"; }
# A new value of 43 letters and digits, without a newline, or nothing and exit 1.
neu() { local v; v=$(sm get-random-password --password-length 43 --exclude-punctuation --query RandomPassword --output text) && [ ${#v} -eq 43 ] && printf '%s' "$v"; }
# The value of entry $1 in stage $2 (AWSCURRENT without it); a PushSecret writes binary, a person a string.
wert() { sm get-secret-value --secret-id "$1" ${2:+--version-stage "$2"} --output json | jq -er '.SecretString // (.SecretBinary | @base64d)'; }
# Writes stdin as a new version of entry $1 (further arguments go to put-secret-value) and prints its id; empty input writes nothing.
put() { local d; d=$(cat) && [ -n "$d" ] && printf '%s' "$d" | sm put-secret-value --secret-id "$1" --secret-string file:///dev/stdin "${@:2}" --query VersionId --output text; }
# The version id of entry $1 that holds stage $2, or nothing.
stufe() { sm describe-secret --secret-id "$1" --output json | jq -r --arg s "$2" '.VersionIdsToStages | to_entries[] | select(.value | index($s)) | .key'; }
CA=$(cd infra/zentrale/keycloak && INSTALLATION=$I terragrunt output -raw issuer_ca_pem)
kc() { curl -sSf --cacert <(printf '%s\n' "$CA") "$@"; }
# An admin token of the bootstrap login in stage $1 (AWSCURRENT without it), or nothing and a non-zero exit.
token() { wert "$P/zentrale/keycloak-bootstrap" $1 | jq -r '"grant_type=password&client_id=admin-cli&username=\(.username|@uri)&password=\(.password|@uri)"' | kc -d @- "$KC/realms/master/protocol/openid-connect/token" | jq -er '.access_token // empty'; }
auth() { printf 'Authorization: Bearer %s\n' "$T"; }
hashes() { local s; for s in $ES; do k -n zentrale get secret "$s" -o jsonpath='{.metadata.annotations.reconcile\.external-secrets\.io/data-hash}{"\n"}' || return 1; done; }
# B3.4: a pending value of an earlier run stays, since Keycloak may hold it already; the run that set it is not repeated.
b34() {
  local S=$P/zentrale/keycloak-bootstrap alt neuv uid
  alt=$(stufe "$S" AWSCURRENT) && [ -n "$alt" ] || return 1
  neuv=$(stufe "$S" AWSPENDING) || return 1
  if [ "$neuv" = "$alt" ]; then  # an earlier run stopped after the move: only the label is left
    sm update-secret-version-stage --secret-id "$S" --version-stage AWSPENDING --remove-from-version-id "$neuv" >/dev/null && T=$(token) && echo 'login ok'
    return
  fi
  if [ -z "$neuv" ]; then
    neuv=$(neu | jq -Rc '{username: "bootstrap", password: .}' | put "$S" --version-stages AWSPENDING) && [ -n "$neuv" ] || return 1
  fi
  if ! T=$(token AWSPENDING); then  # Keycloak does not hold the pending value yet: the current login sets it
    T=$(token) && uid=$(kc -H @<(auth) "$KC/admin/realms/master/users?username=bootstrap&exact=true" | jq -er '.[0].id') \
      && wert "$S" AWSPENDING | jq -ce 'select((.password | length) == 43) | {type: "password", temporary: false, value: .password}' \
      | kc -X PUT -H @<(auth) -H 'Content-Type: application/json' --data-binary @- "$KC/admin/realms/master/users/$uid/reset-password" \
      && T=$(token AWSPENDING) || return 1
  fi
  sm update-secret-version-stage --secret-id "$S" --version-stage AWSCURRENT --move-to-version-id "$neuv" --remove-from-version-id "$alt" >/dev/null \
    && sm update-secret-version-stage --secret-id "$S" --version-stage AWSPENDING --remove-from-version-id "$neuv" >/dev/null \
    && T=$(token) && echo 'login ok'
}
# B3.5: waits up to 5 minutes until each of the five Secrets carries a new hash; a failed read counts as unchanged.
warten() {
  local i n=0
  [ "$(printf '%s\n' "$vorher" | grep -c .)" -eq 5 ] || { echo 'B3.1 read no five hashes'; return 1; }
  for i in $(seq 60); do
    n=$(paste <(printf '%s\n' "$vorher") <(hashes) | awk -F'\t' 'NF == 2 && $2 != "" && $1 != $2' | wc -l | tr -d ' ')
    [ "$n" -eq 5 ] && echo 'all five changed' && return 0
    sleep 5
  done
  echo "only $n changed"; return 1
}
```

| # | Step | Who | Command | Expected |
|---|---|---|---|---|
| B3.1 | hashes before | Admin | `vorher=$(hashes); printf '%s\n' "$vorher" \| grep -c .`; when `kind: schema-pg-rds` is declared (`ADP_NS=adapter-<name>`), also capture all three prior non-empty hashes: `adp_vorher=$(for s in enterprise-owner-db enterprise-api-db catalog-writer-db; do k -n "$ADP_NS" get secret "$s" -o jsonpath='{.metadata.annotations.reconcile\.external-secrets\.io/data-hash}{"\n"}' \|\| break; done); [ "$(printf '%s\n' "$adp_vorher" \| grep -c .)" -eq 3 ]` | `5` (plus `3` non-empty hashes for `schema-pg-rds`) |
| B3.2 | database roles and Forgejo keys: new values | Admin | `for u in keycloak forgejo; do neu \| jq -Rc --arg u "$u" '{username: $u, password: .}' \| put "$P/zentrale/$u-db" \|\| break; done; wert "$P/zentrale/forgejo-security" \| jq -ce --rawfile a <(neu) --rawfile b <(neu) 'select(($a \| length) == 43 and ($b \| length) == 43) \| .["internal-token"] = $a \| .["jwt-secret"] = $b' \| put "$P/zentrale/forgejo-security"` (`secret-key` stays: 6.2). When a `spec.core.adapters[]` entry declares `kind: schema-pg-rds` (namespace `ADP_NS=adapter-<name>`, issue `#119`), rotate all three enterprise DB role passwords in the same pass: `for pair in enterprise-owner-db:enterprise_owner enterprise-api-db:enterprise_api catalog-writer-db:catalog_writer; do s=${pair%%:*}; u=${pair#*:}; neu \| jq -Rc --arg u "$u" '{username: $u, password: .}' \| put "$P/$ADP_NS/$s" \|\| break; done` (`siegel_eigner` is `NOLOGIN` with zero credentials) | three version ids (plus three more for `schema-pg-rds`); fewer: run the line again |
| B3.3 | Forgejo's client secret: Keycloak makes it | Admin | `T=$(token) && id=$(kc -H @<(auth) "$KC/admin/realms/$REALM/clients?clientId=forgejo" \| jq -er '.[0].id') && kc -X POST -H @<(auth) "$KC/admin/realms/$REALM/clients/$id/client-secret" \| jq -ce 'select((.value \| length) > 0) \| {"client-secret": .value}' \| put "$P/zentrale/forgejo-oidc"`. From here until B3.6 a login to Forgejo fails | a version id; none: run the line again, Keycloak makes another |
| B3.4 | Keycloak's bootstrap admin: staged, set, then current | Admin | `b34` | `login ok`; after any failure run `b34` again: it finishes the pending value of the earlier run and never locks the login out |
| B3.5 | read back | Admin | `for s in $ES; do k -n zentrale annotate externalsecret "$s" external-secrets.io/force-sync="$(date +%s)" --overwrite >/dev/null \|\| break; done; warten`; when `kind: schema-pg-rds` is declared (`ADP_NS=adapter-<name>`), force-sync and wait until all three non-empty `data-hash` annotations change: `for s in enterprise-owner-db enterprise-api-db catalog-writer-db; do k -n "$ADP_NS" annotate externalsecret "$s" external-secrets.io/force-sync="$(date +%s)" --overwrite >/dev/null \|\| break; done; { ok=0; for i in $(seq 60); do cur=$(for s in enterprise-owner-db enterprise-api-db catalog-writer-db; do k -n "$ADP_NS" get secret "$s" -o jsonpath='{.metadata.annotations.reconcile\.external-secrets\.io/data-hash}{"\n"}'; done); n=$(paste <(printf '%s\n' "$adp_vorher") <(printf '%s\n' "$cur") \| awk -F'\t' 'NF == 2 && $2 != "" && $1 != $2' \| wc -l \| tr -d ' '); [ "$n" -eq 3 ] && echo 'all three enterprise changed' && ok=1 && break; sleep 5; done; [ "$ok" -eq 1 ]; }` | `all five changed` (and `all three enterprise changed`). Go on at once: a pod that restarts now takes a database password the database does not hold yet |
| B3.6 | apply: roles first, then the restarts | Admin | `rotation: <n + 1>` in `infra/zentrale/eingabe/<installation>.yaml` (absent means 0), commit; `TG_FILTER=./infra/zentrale/wurzel make ausrollen INSTALLATION=$I`; then `k -n zentrale rollout status deploy/keycloak --timeout=600s && k -n zentrale rollout status deploy/forgejo --timeout=600s`; when `kind: schema-pg-rds` is declared (`ADP_NS=adapter-<name>`), roll the adapter pods so they pick up the rotated `enterprise_api` password: `k -n "$ADP_NS" rollout restart deploy -l app.kubernetes.io/name=binding-adapter && k -n "$ADP_NS" rollout status deploy -l app.kubernetes.io/name=binding-adapter --timeout=300s` | the plan changes only `helm_release.zentrale` (in place) — and when `spec.core` is declared, also replaces `terraform_data.kern_db_secrets[0]` (plus `terraform_data.enterprise_db_secrets[0]` with `kind: schema-pg-rds`, both metadata-only readiness checks before the hook); the Job `datenbank-rollen-<new hash>` succeeds before the pods roll; all rollouts end with `successfully rolled out`. From the Job until the rollouts end, Keycloak, Forgejo, and the `schema-pg-rds` adapter can refuse logins or new DB connections for minutes: an old pod that opens a new database connection fails with the replaced password, and Forgejo's init container restarts until Keycloak is ready (`docs/SPEC.md` 6.8). The rollouts end both port-forwards of A5.3: start them again, then a person's Forgejo login through Keycloak works |
| B3.7 | Argo CD's token, the controller's token (issue #7) and the webhook key | Coordinator | (1) with issue #7 (`workspace-controller` deployed), record the current webhook Secret hash first: `NS=<controller namespace>; WS=<webhookSecretName>; wh=$(k -n "$NS" get secret "$WS" -o jsonpath='{.metadata.annotations.reconcile\.external-secrets\.io/data-hash}')`; bump `version: <n + 1>` (absent means 1) under `erzeugen.<controller namespace>.<webhookSecretName>` in `infra/external-secrets/eingabe/<installation>.yaml`, commit, and apply `TG_FILTER=./infra/external-secrets make ausrollen INSTALLATION=$I`; (2) with issue #7, force-sync the webhook ExternalSecret and wait for its Secret hash to change: `k -n "$NS" annotate externalsecret "$WS" external-secrets.io/force-sync="$(date +%s)" --overwrite && { i=0; ok=0; while [ "$i" -lt 30 ]; do [ "$(k -n "$NS" get secret "$WS" -o jsonpath='{.metadata.annotations.reconcile\.external-secrets\.io/data-hash}')" != "$wh" ] && ok=1 && break; sleep 2; i=$((i + 1)); done; [ "$ok" -eq 1 ]; }`; (3) with issue #7, restart `workspace-controller` and wait for rollout so every Ready pod holds the new key as `current`: `k -n "$NS" rollout restart deploy/workspace-controller && k -n "$NS" rollout status deploy/workspace-controller --timeout=300s`; (4) with issue #7, record `git-token`'s hash (`gh=$(k -n "$NS" get secret git-token -o jsonpath='{.metadata.annotations.reconcile\.external-secrets\.io/data-hash}')`), then run `python3 infra/forgejo-bau/bootstrap.py --rotate $I`; (5) sync the rotated technical-account tokens: `k -n argocd annotate externalsecret deklaration-repo external-secrets.io/force-sync="$(date +%s)" --overwrite`; with issue #7: `k -n "$NS" annotate externalsecret git-token external-secrets.io/force-sync="$(date +%s)" --overwrite && { i=0; ok=0; while [ "$i" -lt 30 ]; do [ "$(k -n "$NS" get secret git-token -o jsonpath='{.metadata.annotations.reconcile\.external-secrets\.io/data-hash}')" != "$gh" ] && ok=1 && break; sleep 2; i=$((i + 1)); done; [ "$ok" -eq 1 ]; } && k -n "$NS" rollout restart deploy/workspace-controller && k -n "$NS" rollout status deploy/workspace-controller --timeout=300s`; with `spec.core`: `k -n core annotate externalsecret forge-token external-secrets.io/force-sync="$(date +%s)" --overwrite` | the plan prints `aws_secretsmanager_secret_version.erzeugt["<controller namespace>/<webhookSecretName>"] must be replaced` (`1 added, 1 destroyed`); after force-sync and `rollout restart deploy/workspace-controller`, every Ready pod holds the new key as `current`; `bootstrap.py --rotate $I` first replaces the webhook (`POST`, strictly verifies `webhook_authenticated` with `secret_slot: current` via `POST .../tests` against the running `workspace-controller` pods, then `DELETE` of the old hook; if the Secret still holds the old key or any Ready pod started at or before the Secret update, it fails closed before writing anything and prints the force-sync and rollout-restart commands to run first), then prints `issued: token argocd-deklaration-…` (plus `workspace-controller-git-…` and, with `spec.core`, `nexus-kernel-git-…`) and `done`; after syncing the token ExternalSecrets (and rolling `deploy/workspace-controller` for `git-token`), Argo CD's Applications stay `Synced`. **Brief refusal window (decision 17, single key with no overlap):** from `rollout restart deploy/workspace-controller` until `bootstrap.py --rotate $I` finishes replacing the hook, deliveries signed with the old key are refused (`webhook_hmac_rejected`); run B3.7 when no pull-request merge is expected. A failed bootstrap run: re-run `python3 infra/forgejo-bau/bootstrap.py --rotate $I` to finish both webhook and token rotation (a plain rerun without `--rotate` only repairs a dead token or a missing, drifted, or duplicate hook) |
| B3.8 | the RDS master | nobody | RDS rotates it every 7 days; check `sm describe-secret --secret-id "$(aws rds describe-db-instances --region $R --db-instance-identifier $I-zentrale --query 'DBInstances[0].MasterUserSecret.SecretArn' --output text)" --query '[RotationEnabled, RotationRules.AutomaticallyAfterDays]' --output text` | `True	7` |
| B3.9 | kernel views cursor key (`core/kern-views-key`, only with `spec.core`, issue `#71`) | Coordinator | (1) Record the current Secret hash: `vh=$(k -n core get secret kern-views-key -o jsonpath='{.metadata.annotations.reconcile\.external-secrets\.io/data-hash}')`; (2) bump `spec.core.viewsKeyVersion: <n + 1>` (absent means `1`) in `infra/installationen/<installation>.yaml` and apply `TG_FILTER=./infra/external-secrets make ausrollen INSTALLATION=$I` (finish with a full `make ausrollen` when ready so `infra/cell`'s `manifest_sha256` updates); (3) force-sync `ExternalSecret/kern-views-key` and wait for its Secret hash to change: `k -n core annotate externalsecret kern-views-key external-secrets.io/force-sync="$(date +%s)" --overwrite && { i=0; ok=0; while [ "$i" -lt 30 ]; do [ "$(k -n core get secret kern-views-key -o jsonpath='{.metadata.annotations.reconcile\.external-secrets\.io/data-hash}')" != "$vh" ] && ok=1 && break; sleep 2; i=$((i + 1)); done; [ "$ok" -eq 1 ]; }`; (4) roll `Deployment/nexus-kernel-node` so every replica loads the new key at start and verify: `k -n core rollout restart deploy/nexus-kernel-node && k -n core rollout status deploy/nexus-kernel-node --timeout=300s && k -n core exec deploy/nexus-kernel-node -c node -- /usr/local/bin/kernel-node check` | the plan replaces only `aws_secretsmanager_secret_version.kern_views_key[0]` (`1 added, 1 destroyed`; `aws_secretsmanager_secret.kern_views_key[0]` stays encrypted under the installation's KMS key `ebs_key_arn` and zero key value enters state or plan); rollout finishes cleanly and `kernel-node check` exits `0`. **Effect on open cursors (`nexus_v2` `view.rs`):** `kernel-node` reads `/var/run/nexus/views-key/key` once at startup and seals cursors with a single AES-256-GCM-SIV key (no key overlap). During the rolling restart, old and new replicas briefly reject each other's cursors; once all replicas have rolled, every cursor issued before rotation fails closed with refusal code `view-cursor` (identical to expiry after the 5 min / `300_000` ms cursor TTL). No data is lost: callers restart from page 1 by calling `POST /v1/views` without `cursor` |
| B3.10 | enterprise adapter transaction seal key (`adapter-<name>/enterprise-seal-key`, only with `kind: schema-pg-rds`, issue `#119`) | Coordinator | (1) Record the non-empty current Secret hash and `migration-revision` annotation (`ADP_NAME=<name>; ADP_NS=adapter-$ADP_NAME`): `sh=$(k -n "$ADP_NS" get secret enterprise-seal-key -o jsonpath='{.metadata.annotations.reconcile\.external-secrets\.io/data-hash}') && [ -n "$sh" ] && mr=$(k -n "$ADP_NS" get cm enterprise-rds-ca -o jsonpath='{.metadata.annotations.fabrik\.example\.org/migration-revision}') && [ -n "$mr" ]`; (2) bump `spec.core.adapters[].rds.sealKeyVersion: <n + 1>` (absent means `1`) in `infra/installationen/<installation>.yaml` and apply `TG_FILTER=./infra/external-secrets make ausrollen INSTALLATION=$I` (writes the new write-only version in Secrets Manager); (3) force-sync `ExternalSecret/enterprise-seal-key` and wait until the new non-empty `data-hash` differs from `$sh` **before** running `schema-migrate`: `k -n "$ADP_NS" annotate externalsecret enterprise-seal-key external-secrets.io/force-sync="$(date +%s)" --overwrite && { i=0; ok=0; while [ "$i" -lt 30 ]; do cur=$(k -n "$ADP_NS" get secret enterprise-seal-key -o jsonpath='{.metadata.annotations.reconcile\.external-secrets\.io/data-hash}'); [ -n "$cur" ] && [ "$cur" != "$sh" ] && ok=1 && break; sleep 2; i=$((i + 1)); done; [ "$ok" -eq 1 ]; }`; (4) apply `TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION=$I`, then wait up to 600 s until `ConfigMap/enterprise-rds-ca` updates `fabrik.example.org/migration-revision`, `Job/$ADP_NAME-schema-migrate` itself carries the matching updated `fabrik.example.org/migration-revision` and reaches `Complete=True`, and `Application/host` reaches `Synced/Healthy` with `operationState.phase=Succeeded` (preventing restarts against a stale previous Job before wave 1 installs the new seal key into `siegel.schluessel`): `{ i=0; ok=0; while [ "$i" -lt 120 ]; do cur_mr=$(k -n "$ADP_NS" get cm enterprise-rds-ca -o jsonpath='{.metadata.annotations.fabrik\.example\.org/migration-revision}'); job_mr=$(k -n "$ADP_NS" get job "$ADP_NAME-schema-migrate" -o jsonpath='{.metadata.annotations.fabrik\.example\.org/migration-revision}' 2>/dev/null); done_mig=$(k -n "$ADP_NS" get job "$ADP_NAME-schema-migrate" -o jsonpath='{.status.conditions[?(@.type=="Complete")].status}' 2>/dev/null); st=$(k -n argocd get application host -o jsonpath='{.status.sync.status}/{.status.health.status}/{.status.operationState.phase}'); [ -n "$cur_mr" ] && [ "$cur_mr" != "$mr" ] && [ "$job_mr" = "$cur_mr" ] && [ "$done_mig" = "True" ] && [ "$st" = "Synced/Healthy/Succeeded" ] && ok=1 && break; sleep 5; i=$((i + 1)); done; [ "$ok" -eq 1 ]; }`; (5) roll `binding-adapter` so every replica mounts the rotated key: `k -n "$ADP_NS" rollout restart deploy -l app.kubernetes.io/name=binding-adapter && k -n "$ADP_NS" rollout status deploy -l app.kubernetes.io/name=binding-adapter --timeout=300s` | the `infra/external-secrets` plan replaces only `aws_secretsmanager_secret_version.enterprise_seal_key[0]` (`1 added, 1 destroyed`; zero key literal in state or plan); `ExternalSecret/enterprise-seal-key` updates before `schema-migrate` runs; `ConfigMap/enterprise-rds-ca` and `Job/<name>-schema-migrate` carry the same updated `migration-revision`, `Job/<name>-schema-migrate` completes `Complete=True`, `Application/host` finishes `Synced/Healthy/Succeeded`, and `binding-adapter` finishes rolling cleanly. Once every `binding-adapter` replica has rolled onto the new key, retire the previous key entry in `siegel.schluessel` via the adapter's key-retirement path so revoked keys can no longer seal new contexts. **Day-2 enablement and retirement (`#119`, `#134`, `#174`):** `kind: schema-pg-rds` requires `spec.workspaces.installationReady: true` (refused fail-closed across `installation.schema.json`, `infra/installationen/check.py`, `infra/external-secrets/main.tf`, `infra/cell-addons/host.tf`, `infra/zentrale/wurzel/main.tf`, `values.schema.json`, and `enterprise-rds-eso.yaml` while `installationReady: false`) **and** an active live `Namespace/adapter-<name>` labeled `<labelPrefix>/adapter-kind=schema-pg-rds` (verified by `data.kubernetes_resources.enterprise_adapter_ns` / `enterprise_adapter_ns_ready` in `infra/cell-addons/host.tf`), because `Application/host` emits Wave-0 objects into `Namespace/adapter-<name>`, which is owned solely by `charts/adapter` under `Application/installation` and otherwise deadlocks sync, while A9 (`workspace-admission-a9-adapter-namespaces`) makes `<labelPrefix>/adapter-kind` immutable on `Namespace` `UPDATE` and blocks `DELETE` without `deletion-approved=true`. Enable `kind: schema-pg-rds` strictly in five steps after Pass 2 (`spec.workspaces.installationReady: true` and `spec.core.kernelReady: true` already synced) — (a) create `Namespace/adapter-<name>` with `adapter-kind=schema-pg-rds` **from birth** via `charts/adapter` (`NW-1`, sole writer) in exact order: (a1) declare `spec.core.adapterChart` (`>= 0.2.0-<pin7>`) and the adapter directly with `kind: schema-pg-rds` (`rds.ready: false`) in `infra/installationen/<installation>.yaml` (never start with `schema-pg` or `reference-pg`, which permanently locks the Namespace under A9) together with `namensraeume.<ADP_NS>: []` and `uebernahme.<ADP_NS>: [enterprise-owner-db, enterprise-api-db, catalog-writer-db]` in `infra/external-secrets/eingabe/<installation>.yaml`, (a2) run `TG_FILTER=./infra/installation make ausrollen INSTALLATION="$I" KEYCLOAK_PROXY="http://127.0.0.1:<proxyPort>"` (output-only unit — skips `infra/cell-addons` and its `enterprise_adapter_ns` check), export `installation.yaml` (`declared[].kind: schema-pg-rds`), and merge the Forgejo PR updating `installation.yaml` alongside `adapters/<name>/{adapter.yaml,binding.json,keys.json}` (`kind: schema-pg-rds`) onto `main` of `spec.git.declarationRepo` (A6.2/A6.3), (a3) wait for `Application/installation` -> `ApplicationSet/workspace-adapters` -> `Application/adapter-<name>` (`charts/adapter`) to create active `Namespace/adapter-<name>` labeled `<labelPrefix>/adapter-kind=schema-pg-rds` (`k get ns "adapter-$ADP_NAME" --show-labels`), (a4) run full `make ausrollen INSTALLATION="$I" KEYCLOAK_PROXY="http://127.0.0.1:<proxyPort>"` (or staged `(b)` + `(c)` below: `infra/external-secrets` -> `infra/cell-addons`, now passing `enterprise_adapter_ns_ready` -> `infra/datenbank` -> `infra/zentrale/wurzel`), (b) once `infra/external-secrets` + `infra/cell-addons` sync Wave-0 ESO/PushSecrets/CA into `$ADP_NS`, verify non-leaking `sha256` parity of `.data.keys\.json` between `core/kern-adapter-assertion-keys` and `$ADP_NS/enterprise-assertion-keys`: `ADP_NS=adapter-<name>; kd=$(k -n core get secret kern-adapter-assertion-keys -o jsonpath='{.data.keys\.json}') && [ -n "$kd" ] && kh_sha=$(printf %s "$kd" | base64 -d | sha256sum | awk '{print $1}') && ad=$(k -n "$ADP_NS" get secret enterprise-assertion-keys -o jsonpath='{.data.keys\.json}') && [ -n "$ad" ] && ah_sha=$(printf %s "$ad" | base64 -d | sha256sum | awk '{print $1}') && unset kd ad && [ "$kh_sha" = "$ah_sha" ]` (note that enabling or disabling `kind: schema-pg-rds` changes `Application/kernel` `valuesObject` `secrets.adapterAssertionKeys`, rolling `Deployment/core/nexus-kernel-node` via `checksum/input` and requiring a refreshed step-4d `valuesObject` export for `bind` check 9), (c) ensure `infra/datenbank` + `infra/zentrale/wurzel` have run so `datenbank-rollen` bootstraps database `enterprise`, (c.5) stage the compiled non-secret `schemaConfigMap` and (unless 0-dataset minimal fixture) `catalogConfigMap` in `adapter-<name>` as operator-owned runbook ConfigMaps using Server-Side Apply via the context-bound `k` helper (never plain `kubectl apply -f -`, which fails above 256 KiB on `last-applied-configuration` and ignores `--context "$I"`): set `ADP_NAME=<name>; ADP_NS=adapter-$ADP_NAME; BUNDLE_DIR=<path to adapters/$ADP_NAME>; SCHEMA_CM=<schemaConfigMap>; CAT_CM=<catalogConfigMap-or-empty>` — keep explicit `rds.catalogFile` until `infra/host/chart/ci/kernel-contract/PIN.json` sets `adapterSyncBundles: true`, or omit `rds.catalogFile` once unlocked so wave-2 runs domain-neutral `sync-bundles /etc/adapter-schema/<schemaFile> /etc/adapter-catalog` (omit `catalogConfigMap` on 0-dataset minimal fixtures) — then render/verify, apply, and verify exact `bundle-digest` parity against `--json-summary`: `want_bd=$(python3 tools/ausrollen/stage_enterprise_bundles.py --bundle-dir "$BUNDLE_DIR" --manifest infra/installationen/<installation>.yaml --verify-manifest --json-summary | jq -r .bundleDigest) && python3 tools/ausrollen/stage_enterprise_bundles.py --bundle-dir "$BUNDLE_DIR" --manifest infra/installationen/<installation>.yaml --verify-manifest | k apply --server-side --field-manager=stage-enterprise-bundles -f - && for cm in "$SCHEMA_CM" ${CAT_CM:+"$CAT_CM"}; do got_bd=$(k -n "$ADP_NS" get cm "$cm" -o jsonpath='{.metadata.annotations.fabrik\.example\.org/bundle-digest}'); [ -n "$want_bd" ] && [ "$got_bd" = "$want_bd" ] || exit 1; done` (required by `infra/cell-addons/host.tf` preconditions before flipping `rds.ready: true`), and (d) set `rds.ready: true` and apply `infra/cell-addons` so `schema-migrate` (wave 1) and `catalog-sync` (wave 2) execute, then roll `binding-adapter` so every replica mounts the refreshed schema ConfigMap (`k -n "$ADP_NS" rollout restart deploy -l app.kubernetes.io/name=binding-adapter && k -n "$ADP_NS" rollout status deploy -l app.kubernetes.io/name=binding-adapter --timeout=300s`). Because `Application/host` uses `Prune=false` on permanent installations, retiring `kind: schema-pg-rds` on a standing permanent installation requires either rebuilding the installation (`aenderbar: mit-neuaufbau`) or explicitly revoking `LOGIN` on `enterprise_owner`, `enterprise_api`, and `catalog_writer` in RDS after draining `Application/adapter-<name>` |
| B3.11 | shared N21b adapter request-assertion HMAC keyring (`core/adapter-assertion-keys` + `adapter-<name>/enterprise-assertion-keys`, only with `kind: schema-pg-rds`, issue `#134`) | Coordinator | (1) Record both non-empty current Secret hashes (`ADP_NS=adapter-<name>`): `kh=$(k -n core get secret kern-adapter-assertion-keys -o jsonpath='{.metadata.annotations.reconcile\.external-secrets\.io/data-hash}') && [ -n "$kh" ] && ah=$(k -n "$ADP_NS" get secret enterprise-assertion-keys -o jsonpath='{.metadata.annotations.reconcile\.external-secrets\.io/data-hash}') && [ -n "$ah" ]`; (2) bump `spec.core.adapters[].rds.assertionKeyVersion: <n + 1>` (absent means `1`) in `infra/installationen/<installation>.yaml` and apply `TG_FILTER=./infra/external-secrets make ausrollen INSTALLATION=$I` (both `kern_adapter_assertion_keys[0]` and `enterprise_assertion_keys[0]` are written from one ephemeral password within a single `tofu apply`, never `-target` only one; because Secrets Manager has no cross-secret transaction, repair any partial/interrupted apply by bumping `assertionKeyVersion` again and re-applying); (3) force-sync BOTH `ExternalSecret`s, wait until both `data-hash` values change, and verify non-leaking `sha256` payload parity of `.data.keys\.json` across both namespaces: `k -n core annotate externalsecret kern-adapter-assertion-keys external-secrets.io/force-sync="$(date +%s)" --overwrite && k -n "$ADP_NS" annotate externalsecret enterprise-assertion-keys external-secrets.io/force-sync="$(date +%s)" --overwrite && { i=0; ok=0; while [ "$i" -lt 30 ]; do ck=$(k -n core get secret kern-adapter-assertion-keys -o jsonpath='{.metadata.annotations.reconcile\.external-secrets\.io/data-hash}'); ca=$(k -n "$ADP_NS" get secret enterprise-assertion-keys -o jsonpath='{.metadata.annotations.reconcile\.external-secrets\.io/data-hash}'); [ -n "$ck" ] && [ "$ck" != "$kh" ] && [ -n "$ca" ] && [ "$ca" != "$ah" ] && ok=1 && break; sleep 2; i=$((i + 1)); done; [ "$ok" -eq 1 ]; } && kd=$(k -n core get secret kern-adapter-assertion-keys -o jsonpath='{.data.keys\.json}') && [ -n "$kd" ] && kh_sha=$(printf %s "$kd" | base64 -d | sha256sum | awk '{print $1}') && ad=$(k -n "$ADP_NS" get secret enterprise-assertion-keys -o jsonpath='{.data.keys\.json}') && [ -n "$ad" ] && ah_sha=$(printf %s "$ad" | base64 -d | sha256sum | awk '{print $1}') && unset kd ad && [ "$kh_sha" = "$ah_sha" ]`; (4) trigger BOTH rolling restarts back-to-back before awaiting both rollouts so the mismatch window stays bounded, verify `kernel-node check`, and finish with a full `make ausrollen INSTALLATION=$I` when ready so `infra/cell`'s `manifest_sha256` updates: `k -n "$ADP_NS" rollout restart deploy -l app.kubernetes.io/name=binding-adapter && k -n core rollout restart deploy/nexus-kernel-node && k -n "$ADP_NS" rollout status deploy -l app.kubernetes.io/name=binding-adapter --timeout=300s && k -n core rollout status deploy/nexus-kernel-node --timeout=300s && k -n core exec deploy/nexus-kernel-node -c node -- /usr/local/bin/kernel-node check` | the `infra/external-secrets` plan replaces exactly `aws_secretsmanager_secret_version.kern_adapter_assertion_keys[0]` and `aws_secretsmanager_secret_version.enterprise_assertion_keys[0]` (`2 added, 2 destroyed`; zero key literal in state or plan); both `ExternalSecret`s sync cleanly with identical `sha256(keys.json)`, both rollouts finish, and `kernel-node check` exits `0`. **Brief refusal window (single active `kid` without `previous` overlap):** because the rotated keyring carries only the new `active` `kid` (`k<n + 1>`), while `binding-adapter` and `nexus-kernel-node` roll concurrently, any adapter request crossing an old/new replica pair fails closed with `403 assertion-key-unknown` until both Deployments finish rolling |
| B3.12 | kernel N11c subject HMAC keyring (`core/kern-subject-hmac-keys`, only with `spec.core`, `D-11`, Issue `#188`) | Coordinator | **Rotation continuity (`D-11`):** version `1` stays immutably at `core/kern-subject-hmac-keys` (`kid: k1`, protected with `lifecycle { ignore_changes = [secret_string_wo_version] }` so pre-`0.1.56` in-place rotated secrets are never overwritten on upgrade); every version `N >= 2` lives in its own immutable KMS-encrypted secret `core/kern-subject-hmac-keys-v<N>`. Always start fresh installations at `subjectHmacKeyVersion: 1` (starting at `>= 2` with omitted `subjectHmacPreviousKeyVersions` would mint an unused previous key). Bumping `spec.core.subjectHmacKeyVersion: <n + 1>` with `subjectHmacPreviousKeyVersions` omitted retains **only** `[n]` (note: bumping `v2 -> v3` with `subjectHmacPreviousKeyVersions` omitted drops `v1` and schedules `core/kern-subject-hmac-keys` for deletion — declare `subjectHmacPreviousKeyVersions: [2, 1]` explicitly whenever older versions must stay retained, up to `16` unique versions `< active`, or `[]` strictly for an owner-approved emergency compromise purge). **Never re-list a previously dropped/purged version** (on permanent installations AWS's 7-day recovery window rejects re-creation, and re-creating would mint a fresh random key under an old `kid`). **Two-step apply order:** **(a) Adding / rotating a new key version** (apply `infra/external-secrets` **FIRST**, then `infra/cell-addons`): (1) record the non-empty current Secret hash: `hh=$(k -n core get secret kern-subject-hmac-keys -o jsonpath='{.metadata.annotations.reconcile\.external-secrets\.io/data-hash}') && [ -n "$hh" ]`; (2) bump `spec.core.subjectHmacKeyVersion: <n + 1>` (and optional `spec.core.subjectHmacPreviousKeyVersions`) in `infra/installationen/<installation>.yaml`, apply `TG_FILTER=./infra/external-secrets make ausrollen INSTALLATION=$I` **first** so `core/kern-subject-hmac-keys-v<n+1>` and its `DecryptKernSubjectHmacKeys` ARN grant exist, then apply `TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION=$I` so `ExternalSecret/core/kern-subject-hmac-keys` composes `{"active":...,"previous":[...]}`; **(b) Purging / dropping an old previous version** (reverse order — apply `infra/cell-addons` **FIRST**, then `infra/external-secrets`): (1) remove the retired version from `spec.core.subjectHmacPreviousKeyVersions` (or set `[]` for compromise purge), apply `TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION=$I` and wait for `Application/host` `Synced/Healthy` + `ExternalSecret/kern-subject-hmac-keys` force-sync so ESO stops referencing the dropped secret, (2) then apply `TG_FILTER=./infra/external-secrets make ausrollen INSTALLATION=$I` to revoke its KMS decrypt grant and schedule deletion (avoids ESO `SecretSyncedError` while `deletionPolicy: Retain` keeps the kernel running). In both (a) and (b), finish with: (3) force-sync and wait for `data-hash` change: `k -n core annotate externalsecret kern-subject-hmac-keys external-secrets.io/force-sync="$(date +%s)" --overwrite && { i=0; ok=0; while [ "$i" -lt 30 ]; do cur=$(k -n core get secret kern-subject-hmac-keys -o jsonpath='{.metadata.annotations.reconcile\.external-secrets\.io/data-hash}'); [ -n "$cur" ] && [ "$cur" != "$hh" ] && ok=1 && break; sleep 2; i=$((i + 1)); done; [ "$ok" -eq 1 ]; }`; (4) roll `Deployment/nexus-kernel-node` and verify: `k -n core rollout restart deploy/nexus-kernel-node && k -n core rollout status deploy/nexus-kernel-node --timeout=300s && k -n core exec deploy/nexus-kernel-node -c node -- /usr/local/bin/kernel-node check` (finish with full `make ausrollen` when ready so `infra/cell`'s `manifest_sha256` updates). **Pre-`0.1.56` in-place rotated installations:** see the mandatory `active.kid` gate and `N -> N + 1` with `subjectHmacPreviousKeyVersions: [1]` migration in the `Host chart 0.1.56` upgrade notes below | the `infra/external-secrets` plan creates `aws_secretsmanager_secret.kern_subject_hmac_key_version["<n+1>"]` + its write-only version without overwriting `v1` or prior retained secrets and updates `DecryptKernSubjectHmacKeys` strictly to the active + retained ARNs (zero key material in state or plan); `ExternalSecret/core/kern-subject-hmac-keys` renders valid `AssertionKeyring` JSON (`active` + `previous[]`), rollout finishes cleanly, and `kernel-node check` exits `0`. **Effect on open Holds (`nexus_v2` `AssertionKeyring`):** retaining previous key version(s) keeps open `v2:<old-kid>` Holds and historical HMAC lookups valid across the rolling restart and afterwards; only an explicit compromise purge (`subjectHmacPreviousKeyVersions: []`) or dropping an old version invalidates digests under that retired `kid` |

**The drill on a probe installation** (issue #10, run by the Coordinator on the owner's yes; it adds no AWS object beyond the Secrets Manager entries of the probe):

1. `k get externalsecret,pushsecret -A`: every ExternalSecret `SecretSynced` and `True`, every PushSecret `Synced`: in `zentrale` five of each, in `observability` one of each, in `argocd` `deklaration-repo` and the repository credentials of `infra/cell-addons`, and when `spec.core` is declared (with `kernelReady: true`), in `core` five ExternalSecrets (`kern-migration-db`, `kern-node-db`, `forge-token` — omitted when `spec.core.forge.oidc` is enabled — `kern-views-key`, `kern-subject-hmac-keys`) and two PushSecrets (`kern-migration-db`, `kern-node-db`).
2. The bootstrap admin from Secrets Manager logs in: `T=$(token) && echo 'login ok'` prints `login ok`.
3. Argo CD's token works: `fca() { k -n zentrale get secret forgejo-tls -o jsonpath='{.data.ca\.crt}' | base64 -d; }; gt() { wert "$P/argocd/argocd-deklaration" $1 | curl -s -o /dev/null -w '%{http_code}\n' --cacert <(fca) -H @<(printf 'Authorization: token %s\n' "$(cat)") https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/<declarationRepo>; }; gt` prints `200`.
4. B3.1 to B3.8 once (plus B3.9 and B3.12 when `spec.core` is declared), with their expected output. Then the RDS master once by hand; the rotation is asynchronous, so the line waits up to 10 minutes until the new version is current: `m=$(aws rds describe-db-instances --region $R --db-instance-identifier $I-zentrale --query 'DBInstances[0].MasterUserSecret.SecretArn' --output text) && v=$(sm rotate-secret --secret-id "$m" --query VersionId --output text) && for i in $(seq 60); do [ "$(stufe "$m" AWSCURRENT)" = "$v" ] && echo 'master rotated' && break; sleep 10; done` prints `master rotated`; then B3.6 once more: the Job logs in with the rotated master.
5. After it, with the port-forwards of A5.3 started again: run the checks below (`T=$(token) && echo 'login ok'` prints `login ok` with the new value; `gt` prints `200`, `gt AWSPREVIOUS` prints `401` because the old token went with its account; Argo CD Applications print `Synced`; and with issue #7, the single replacement hook for `workspace-controller` answers `204` on `POST .../tests` and `workspace-controller` logs `webhook_authenticated` with `secret_slot: current`):

   ```sh
   T=$(token) && echo 'login ok'
   gt
   gt AWSPREVIOUS
   k -n argocd get applications -o jsonpath='{range .items[*]}{.status.sync.status}{"\n"}{end}' | sort -u
   # With issue #7 (workspace-controller deployed): verify the single replacement hook delivers positively.
   NS=<controller namespace>
   REPO=<declarationRepo>
   URL="http://workspace-controller.$NS.svc.cluster.local:8080/webhooks/git"
   FT=$(k -n zentrale get secret forgejo-bau-admin -o jsonpath='{.data.token}' | base64 -d)
   ids=$(curl -sSf --cacert <(fca) -H @<(printf 'Authorization: token %s\n' "$FT") \
     "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/hooks" \
     | jq -r --arg u "$URL" '.[] | select(.config.url == $u) | .id')
   [ "$(printf '%s\n' "$ids" | grep -c .)" -eq 1 ] && id="$ids" || { echo "expected 1 hook for $URL, got: $ids" >&2; false; }
   before=$(k -n "$NS" logs -l app.kubernetes.io/name=workspace-controller -c workspace-controller --prefix=true --timestamps=true --tail=200)
   code=$(curl -s -o /dev/null -w '%{http_code}' --cacert <(fca) -X POST -H @<(printf 'Authorization: token %s\n' "$FT") \
     "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/hooks/$id/tests")
   printf 'hook %s test -> %s\n' "$id" "$code"
   [ "$code" = 204 ]
   i=0; ok=0
   while [ "$i" -lt 15 ]; do
     after=$(k -n "$NS" logs -l app.kubernetes.io/name=workspace-controller -c workspace-controller --prefix=true --timestamps=true --tail=200) || break
     hit=$(awk 'NR==FNR{b[$0]=1; next} !($0 in b) {sub(/^(\[[^]]+\] +)?[0-9T:.-]+Z +(\[[^]]+\] +)?/, ""); print}' \
       <(printf '%s\n' "$before") <(printf '%s\n' "$after") \
       | jq -Rc 'fromjson? | select(.event == "webhook_authenticated" and .secret_slot == "current")')
     if [ -n "$hit" ]; then printf '%s\n' "$hit"; ok=1; break; fi
     sleep 1; i=$((i + 1))
   done
   [ "$ok" -eq 1 ]
   ```
6. No secret value in any state. `werte` prints every value of 16 characters or more of every entry under `$P/` (including `$P/core/kern-views-key` and `$P/core/kern-subject-hmac-keys` when `spec.core` is declared, checked explicitly whenever those Secrets exist, recursing into nested JSON strings such as `keyring` so bare 64-hex keys are checked directly), of the RDS master and of `zentrale/forgejo-bau-admin`, and fails when one of them gives none; `staat` requires `KEYCLOAK_PROXY` (without it `infra/zentrale/keycloak` and `infra/installation` are excluded from `terragrunt run --all`), clears any ambient `TG_FILTER`, pulls states serially (`--parallelism 1`) so state outputs never interleave, compares the number of pulled states against the unit count from `terragrunt find --queue-construct-as state`, and fails when reading values, pulling states, the unit-count check, or the hit count fails:

   ```sh
   werte() {
     k -n zentrale get secret forgejo-bau-admin -o jsonpath='{.data.token}' | base64 -d | grep -E '.{16}' || return 1
     { sm list-secrets --filters Key=name,Values=$P/ --query 'SecretList[].Name' --output text | tr '\t' '\n'
       if k -n core get secret kern-views-key >/dev/null 2>&1; then printf '%s\n' "$P/core/kern-views-key"; fi
       if k -n core get secret kern-subject-hmac-keys >/dev/null 2>&1; then printf '%s\n' "$P/core/kern-subject-hmac-keys"; fi
       aws rds describe-db-instances --region $R --db-instance-identifier $I-zentrale --query 'DBInstances[0].MasterUserSecret.SecretArn' --output text; } \
     | awk 'NF && !seen[$0]++' \
     | while read -r s; do
         v=$(wert "$s" | jq -Rrs 'def leaves: if type == "string" then (., (fromjson? | select(type == "object" or type == "array") | leaves)) elif type == "object" or type == "array" then (.[] | leaves) else empty end; . as $r | (($r | fromjson? | select(type == "object" or type == "array") | leaves) // ($r | rtrimstr("\n"))) | select(length >= 16)') && [ -n "$v" ] || { echo "no value: $s" >&2; exit 1; }
         printf '%s\n' "$v"
       done
   }
   staat() {
     local w z u s h rc
     [ -n "${KEYCLOAK_PROXY:-}" ] || { echo 'KEYCLOAK_PROXY not set (needed for infra/zentrale/keycloak and infra/installation)' >&2; return 1; }
     w=$(werte) || { echo 'values not read' >&2; return 1; }
     u=$(TG_FILTER= INSTALLATION="$I" KEYCLOAK_PROXY="$KEYCLOAK_PROXY" terragrunt find --no-tips --log-level error --queue-construct-as state | grep -c .) || { echo 'unit count failed' >&2; return 1; }
     z=$(TG_FILTER= INSTALLATION="$I" KEYCLOAK_PROXY="$KEYCLOAK_PROXY" terragrunt run --all --non-interactive --parallelism 1 --log-level error --tf-forward-stdout -- state pull) || { echo 'a state pull failed' >&2; return 1; }
     rc=0; s=$(printf '%s\n' "$z" | grep -c -E '^\{"version":[0-9]+,"terraform_version":') || rc=$?
     [ "$rc" -le 1 ] || { echo 'state count failed' >&2; return 1; }
     rc=0; h=$(printf '%s\n' "$z" | grep -c -F -f <(printf '%s\n' "$w")) || rc=$?
     [ "$rc" -le 1 ] || { echo 'grep failed' >&2; return 1; }
     printf 'values %s, states %s/%s, hits %s\n' "$(printf '%s\n' "$w" | grep -c .)" "$s" "$u" "$h"
     [ "$s" -eq "$u" ] || { echo "scanned $s of $u states" >&2; return 1; }
     [ "$h" -eq 0 ] || { echo "found $h secret hits in state" >&2; return 1; }
   }
   KEYCLOAK_PROXY=http://127.0.0.1:<proxyPort> staat
   ```

   prints `values <n>, states <m>/<m>, hits 0`, with `<m>` matching every Terragrunt unit active for `$I` (including `infra/zentrale/keycloak` and `infra/installation`; `state pull` talks only to S3 through `NO_PROXY=amazonaws.com`). `jq -R` reads Argo CD's token, which is no JSON document, as it is; the values stay in shell variables and pipes; the length filter leaves out the user names.
7. Teardown right after: `make abbauen INSTALLATION=$I` exits 0; `sm list-secrets --filters Key=name,Values=$P/ --query 'length(SecretList)'` prints `0`; OpenTofu state and KMS keys stay.

## B2 · SPIRE backup and restore (issue #9)

Exact commands to tag a pre-existing SPIRE volume and to restore `spire-server-0` from its newest hourly DLM snapshot while keeping the same trust root (`docs/SPEC.md` 6.5). Run with `infra/tunnel.sh <installation>` open in a second terminal; `<region>` is `spec.region`. Deleting a removed throw-away installation's DLM snapshots is covered by `Teardown of an installation` step `4` above (every SPIRE DLM snapshot carries `fabrik.example.org/installation = <installation>`).

| # | Step | Who | Command |
|---|---|---|---|
| 0 | Tag a pre-existing SPIRE volume (only if created before `gp3-retain` carried `tagSpecification_1`) | Coordinator | Find the attached SPIRE server volume by its claim tags and the installation's cluster tag, verify exactly one volume matched, and add the DLM target tag: `SPIRE_VOL=$(aws ec2 describe-volumes --region <region> --filters Name=tag:kubernetes.io/created-for/pvc/namespace,Values=spire Name=tag:kubernetes.io/created-for/pvc/name,Values=spire-data-spire-server-0 Name=tag:kubernetes.io/cluster/<installation>,Values=owned Name=status,Values=in-use --query 'Volumes[].VolumeId' --output text)`; `test "$(printf '%s' "$SPIRE_VOL" \| wc -w)" -eq 1 && aws ec2 create-tags --region <region> --resources "$SPIRE_VOL" --tags Key=fabrik.example.org/installation-pvc,Value=<installation>/spire/spire-data-spire-server-0`; verify DLM lists an enabled policy targeting that tag and EC2 resolves only `$SPIRE_VOL` for it: `aws dlm get-lifecycle-policies --region <region> --state ENABLED --target-tags "fabrik.example.org/installation-pvc=<installation>/spire/spire-data-spire-server-0" --query 'Policies[].[PolicyId,State]' --output text`; `aws ec2 describe-volumes --region <region> --filters Name=tag:fabrik.example.org/installation-pvc,Values=<installation>/spire/spire-data-spire-server-0 --query 'Volumes[].[VolumeId,State]' --output text` |
| 1 | Record bundle fingerprint, start temporary probe, record SVID `SVID Valid After`, and find newest snapshot | Coordinator | `kubectl --context <installation> -n spire get cm spire-bundle -o jsonpath='{.data.bundle\.crt}' \| openssl x509 -noout -fingerprint -sha256` (and `kubectl --context <installation> -n spire get cm spire-bundle -o jsonpath='{.data.bundle\.crt}' \| sha256sum` to cover all PEM certs during CA rotation); for a live renewal drill without waiting 2 h (half of the 4 h default X.509 SVID TTL), apply a temporary `ClusterSPIFFEID` (`spec.ttl: 2m`) and probe Pod (`csi.spiffe.io` ephemeral volume, mirrored `spire-agent` image from `ds/spire-agent`, `FROM scratch` so no shell): `AGENT_IMG=$(kubectl --context <installation> -n spire get ds spire-agent -o jsonpath='{.spec.template.spec.containers[0].image}')`; `printf 'apiVersion: spire.spiffe.io/v1alpha1\nkind: ClusterSPIFFEID\nmetadata:\n  name: spire-probe\nspec:\n  spiffeIDTemplate: "spiffe://{{ .TrustDomain }}/probe/spire-probe"\n  namespaceSelector:\n    matchLabels:\n      kubernetes.io/metadata.name: spire\n  podSelector:\n    matchLabels:\n      app: spire-probe\n  ttl: 2m\n---\napiVersion: v1\nkind: Pod\nmetadata:\n  name: spire-probe\n  namespace: spire\n  labels:\n    app: spire-probe\nspec:\n  automountServiceAccountToken: false\n  securityContext:\n    runAsNonRoot: true\n    runAsUser: 1000\n    seccompProfile:\n      type: RuntimeDefault\n  containers:\n    - name: probe\n      image: %s\n      command: ["/opt/spire/bin/spire-agent", "api", "watch", "-socketPath", "/run/spire/sockets/spire-agent.sock"]\n      securityContext:\n        allowPrivilegeEscalation: false\n        readOnlyRootFilesystem: true\n        capabilities:\n          drop: [ALL]\n      volumeMounts:\n        - name: spiffe-workload-api\n          mountPath: /run/spire/sockets\n          readOnly: true\n  volumes:\n    - name: spiffe-workload-api\n      csi:\n        driver: csi.spiffe.io\n        readOnly: true\n' "$AGENT_IMG" \| kubectl --context <installation> apply -f -`; `kubectl --context <installation> -n spire wait pod/spire-probe --for=condition=Ready --timeout=120s`; read its current SVID timestamp (retry after ~10 s if `spire-controller-manager` has not reconciled the entry yet): `kubectl --context <installation> -n spire exec spire-probe -- /opt/spire/bin/spire-agent api fetch x509 -socketPath /run/spire/sockets/spire-agent.sock \| grep "SVID Valid After"`; find the newest completed DLM snapshot: `POLICY_ID=$(INSTALLATION=<installation> terragrunt run --working-dir infra/spire/aws --non-interactive --tf-forward-stdout --log-level error -- output -raw dlm_policy_id)`; `SNAP_ID=$(aws ec2 describe-snapshots --region <region> --owner-ids self --filters Name=tag:fabrik.example.org/installation,Values=<installation> Name=tag:aws:dlm:lifecycle-policy-id,Values="$POLICY_ID" Name=status,Values=completed --query 'sort_by(Snapshots, &StartTime)[-1].SnapshotId' --output text)` (confirm `SNAP_ID` starts with `snap-`) |
| 2 | Pause Argo CD auto-sync, remove pod and PVC, and untag retired volume | Coordinator | `kubectl --context <installation> -n argocd patch application host --type=merge -p='{"spec":{"syncPolicy":{"automated":null}}}'`; `kubectl --context <installation> -n argocd patch application spire --type=merge -p='{"spec":{"syncPolicy":{"automated":null}}}'`; `OLD_PV=$(kubectl --context <installation> -n spire get pvc spire-data-spire-server-0 -o jsonpath='{.spec.volumeName}')`; `OLD_VOL=$(kubectl --context <installation> get pv "$OLD_PV" -o jsonpath='{.spec.csi.volumeHandle}')`; `kubectl --context <installation> -n spire scale statefulset/spire-server --replicas=0`; `kubectl --context <installation> -n spire wait pod/spire-server-0 --for=delete --timeout=120s`; `kubectl --context <installation> -n spire delete pvc spire-data-spire-server-0`; remove the DLM target tags from `$OLD_VOL` immediately so no hourly tick snapshots the retired volume while keeping `$OLD_VOL` intact for audit: `aws ec2 delete-tags --region <region> --resources "$OLD_VOL" --tags Key=fabrik.example.org/installation-pvc Key=kubernetes.io/created-for/pvc/name` |
| 3 | Import snapshot (`Retain`) and create restored PVC | Coordinator | Apply pre-provisioned `VolumeSnapshotContent`/`VolumeSnapshot` (`deletionPolicy: Retain` so cleanup never deletes the DLM snapshot in AWS) and wait until ready: `printf 'apiVersion: snapshot.storage.k8s.io/v1\nkind: VolumeSnapshotContent\nmetadata:\n  name: spire-restore\nspec:\n  driver: ebs.csi.aws.com\n  deletionPolicy: Retain\n  source:\n    snapshotHandle: %s\n  volumeSnapshotRef:\n    name: spire-restore\n    namespace: spire\n---\napiVersion: snapshot.storage.k8s.io/v1\nkind: VolumeSnapshot\nmetadata:\n  name: spire-restore\n  namespace: spire\nspec:\n  source:\n    volumeSnapshotContentName: spire-restore\n' "$SNAP_ID" \| kubectl --context <installation> apply -f -`; `kubectl --context <installation> -n spire wait volumesnapshot/spire-restore --for=jsonpath='{.status.readyToUse}'=true --timeout=120s`; create the claim from the snapshot: `printf 'apiVersion: v1\nkind: PersistentVolumeClaim\nmetadata:\n  name: spire-data-spire-server-0\n  namespace: spire\nspec:\n  accessModes: [ReadWriteOnce]\n  storageClassName: gp3-retain\n  resources:\n    requests:\n      storage: 1Gi\n  dataSource:\n    apiGroup: snapshot.storage.k8s.io\n    kind: VolumeSnapshot\n    name: spire-restore\n' \| kubectl --context <installation> apply -f -` |
| 4 | Start server, restart agents, re-enable sync, verify root and renewal | Coordinator | `kubectl --context <installation> -n spire scale statefulset/spire-server --replicas=1`; `kubectl --context <installation> -n spire wait pod/spire-server-0 --for=condition=Ready --timeout=300s`; restart `spire-agent` so every agent drops its `emptyDir` data directory and re-attests cleanly against the restored server under `rebootstrap_mode: never`: `kubectl --context <installation> -n spire rollout restart ds/spire-agent && kubectl --context <installation> -n spire rollout status ds/spire-agent --timeout=180s`; re-enable Argo CD sync: `kubectl --context <installation> -n argocd patch application spire --type=merge -p='{"spec":{"syncPolicy":{"automated":{"prune":false,"selfHeal":true}}}}'`; `kubectl --context <installation> -n argocd patch application host --type=merge -p='{"spec":{"syncPolicy":{"automated":{"prune":true,"selfHeal":true}}}}'`; verify identical root fingerprint: `kubectl --context <installation> -n spire get cm spire-bundle -o jsonpath='{.data.bundle\.crt}' \| openssl x509 -noout -fingerprint -sha256` (and full `sha256sum`); wait for `spire-probe` Ready and after >1 min (>50% of the 2 m probe SVID TTL) confirm a later `SVID Valid After` timestamp than step 1: `kubectl --context <installation> -n spire wait pod/spire-probe --for=condition=Ready --timeout=120s`; `kubectl --context <installation> -n spire exec spire-probe -- /opt/spire/bin/spire-agent api fetch x509 -socketPath /run/spire/sockets/spire-agent.sock \| grep "SVID Valid After"` |
| 5 | Clean up probe, restore objects, and retired volume | Coordinator | `kubectl --context <installation> -n spire delete pod spire-probe --ignore-not-found`; `kubectl --context <installation> delete clusterspiffeid spire-probe --ignore-not-found`; `kubectl --context <installation> -n spire delete volumesnapshot spire-restore`; `kubectl --context <installation> delete volumesnapshotcontent spire-restore`; once the restore is verified and `$OLD_VOL` is no longer needed for audit, remove the retired `Released` PV and volume: `kubectl --context <installation> delete pv "$OLD_PV"`; `aws ec2 delete-volume --region <region> --volume-id "$OLD_VOL"` |

## B4 · Metrics and alerts (issue #11)

Upgrade order on a running installation when rolling out `host-chart` `0.1.14`, `observability` `0.1.3`, `kube-state-metrics` `v2.20.0`, Argo CD controller metrics + strict ingress NetworkPolicy, and `otel-node-host-egress` (`docs/SPEC.md` 4.10, 6.10). Run with `infra/tunnel.sh <installation>` open in a second terminal.

| # | Step | Who | Command |
|---|---|---|---|
| 1 | Create the new mirror ECR repository | Coordinator | `TG_FILTER=./infra/cell make ausrollen INSTALLATION=<installation>` (creates `spiegel/registry.k8s.io/kube-state-metrics/kube-state-metrics` before `make spiegel` pushes to it) |
| 2 | Mirror the new image and push both charts | Coordinator | `make spiegel INSTALLATION=<installation>` (mirrors `kube-state-metrics:v2.20.0`, pushes `paket/observability:0.1.3` and `paket/host-chart:0.1.14`, and prints both immutable digests) |
| 3 | Pin both chart versions and digests in the manifest | Coordinator | Set `spec.host.chart` (`version: 0.1.14` and its printed digest) and `spec.host.observability` (`version: 0.1.3` and its printed digest) in `infra/installationen/<installation>.yaml` (do not commit a real installation's manifest) |
| 4 | Apply `infra/cell-addons` | Coordinator | `TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION=<installation>` (enables Argo CD `controller.metrics`, applies `argocd-default-deny-ingress` + strict ingress policies, and updates `Application/host` to `0.1.14`); then finish with a full `make ausrollen INSTALLATION=<installation>` (passing `KEYCLOAK_PROXY=http://127.0.0.1:<proxyPort>` if the Keycloak proxy is running) so `infra/cell`'s `cell_identity.manifest_sha256` output updates (`0` resource changes) and subsequent `make ausrollen-plan` is clean |
| 5 | Sync and verify live signals | Coordinator | Wait for `Application/host` and `Application/observability` to report `Synced/Healthy`; confirm `otel-node` logs zero `/stats/summary` timeouts, query all six ceiling signal groups through `<metrics_query_url>/api/v1/query`, and with at least one Stream active confirm `<metrics_query_url>/api/v1/rules` lists `workspace.host.ceilings` (10 rules) with `WorkspaceHostCeilingMetricsAbsent` `inactive` |

## B5 · Kata, the sandboxed class and own pools (issue #12)

Live AWS proof of Kata Containers (`kata-clh-runtime-rs`), `EC2NodeClass/sandboxed` (nested virtualization on `m7i`), per-Stream own-pool `NodePool` provisioning, kernel separation, `shared`-pool isolation, and scale-to-zero on `sleeping` (`docs/SPEC.md` 4.1, issue #12).

Needs: a throw-away installation with A6.4 complete (`host` and `installation` both `Synced/Healthy`, `installation.yaml` on `main` carrying `pools.own.sandboxedNestedVirtualization: true` and `pools.own.sandboxedInstanceFamilies: [m7i]`), the logging-in user (`probeUser` or human) a member of `/<factory>/kata-probe/admin` after step 1a, `bash infra/tunnel.sh <installation>` running, the port-forwards (`service/forgejo 8444:8444`, `service/entry 9443:443`, `service/keycloak 8443:8443`) plus the `/etc/hosts` lines of Issue #5 step 3a, and `$I`, `$R`, `$F`, `$REPO`, `$CA`, `$TOK`, and `fapi` from A6.3.

**1. Declare `kata-probe` (`pool: own`, `runtime: sandboxed`, `size: small`, `usesKernel: false`) via PR naming its task as `boardItem`, merge, and verify `vc-kata-probe` and `NodePool/workspace-own-kata-probe`.** Making the task is a person's step as in A6.6 step 1 (Form A in the browser with label `kind/task`; Form B the first two lines of the subshell):

```sh
(
  set -eu
  TASK_LABEL=$(fapi "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/labels" | jq -er '.[] | select(.name == "kind/task") | .id')
  ITEM=$(fapi -X POST -d "$(jq -nc --argjson l "$TASK_LABEL" '{title:"Stream kata-probe",labels:[$l]}')" "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/issues" | jq -er '.number')
  KATA_YAML=$(cat <<'EOF'
schema: workspaces/v1
stream:
  name: kata-probe
  lifecycle: active
  size: small
  pool: own
  runtime: sandboxed
  access: admin
  usesKernel: false
  dataClass: normal
  modelTokensPerDay: 1000000
  offers: []
  reaches: []
  ring: 0
EOF
  )
  KATA_YAML=$(printf '%s\n  boardItem: %s' "$KATA_YAML" "$ITEM")
  SHA=$(fapi -X POST -d "$(jq -nc --arg c "$(printf '%s\n' "$KATA_YAML" | base64 | tr -d '\n')" \
    '{branch:"main",new_branch:"b5-add-kata-probe",message:"feat: add stream kata-probe",content:$c}')" \
    "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/streams/kata-probe.yaml" | jq -er '.commit.sha')
  PR=$(fapi -X POST -d '{"title":"Add stream kata-probe","head":"b5-add-kata-probe","base":"main"}' \
    "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls" | jq -er '.number')
  STATE=pending
  for _ in $(seq 30); do
    STATE=$(fapi "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/commits/$SHA/status" \
      | jq -r --arg ctx "<statusContext>/check" '([.statuses[]? | select(.context == $ctx) | (.status // .state)] | first) // "pending"')
    case "$STATE" in success|failure|error) break ;; esac
    sleep 5
  done
  echo "PR #$PR status=$STATE"
  test "$STATE" = "success"
  fapi -X POST -d '{"Do":"merge","delete_branch_after_merge":true}' \
    "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls/$PR/merge" >/dev/null

  i=0; until kubectl --context "$I" -n stream-kata-probe get sts vc-kata-probe >/dev/null 2>&1; do i=$((i + 1)); [ "$i" -lt 150 ] || { echo "timed out waiting for sts/vc-kata-probe" >&2; exit 1; }; sleep 2; done
  kubectl --context "$I" -n stream-kata-probe wait sts/vc-kata-probe --for=jsonpath='{.status.readyReplicas}'=1 --timeout=600s
  i=0; until kubectl --context "$I" get nodepool.karpenter.sh workspace-own-kata-probe >/dev/null 2>&1; do i=$((i + 1)); [ "$i" -lt 150 ] || { echo "timed out waiting for NodePool/workspace-own-kata-probe" >&2; exit 1; }; sleep 2; done
  kubectl --context "$I" -n argocd get application -l <labelPrefix>/stream=kata-probe \
    -o jsonpath='{range .items[*]}{.metadata.name}={.status.sync.status}/{.status.health.status}{"\n"}{end}'
  NP_JSON=$(kubectl --context "$I" get nodepool.karpenter.sh workspace-own-kata-probe -o json)
  printf '%s\n' "$NP_JSON" | jq -er '
    {
      limits: .spec.limits,
      nodeClass: .spec.template.spec.nodeClassRef.name,
      runtimeLabel: .spec.template.metadata.labels["<labelPrefix>/runtime"],
      instanceFamilies: ([.spec.template.spec.requirements[] | select(.key == "karpenter.k8s.aws/instance-family") | .values] | first)
    }
    | . as $o
    | if ($o.limits.cpu == "4" and $o.limits.memory == "16Gi" and $o.nodeClass == "sandboxed"
          and $o.runtimeLabel == "sandboxed" and $o.instanceFamilies == ["m7i"])
      then $o else error("unexpected NodePool spec: \($o)") end'
)
```

Expected output: `PR #<n> status=success`, `statefulset.apps/vc-kata-probe condition met`, `stream-kata-probe=Synced/Healthy`, and the `NodePool` summary showing `limits: {"cpu": "4", "memory": "16Gi"}`, `nodeClass: "sandboxed"`, `runtimeLabel: "sandboxed"`, `instanceFamilies: ["m7i"]`.

**1a. Make the Stream's groups** (as A6.6 step 2a; `keycloak_proxy.py` running with its port `<port>`):

```sh
kubectl --context "$I" get namespace stream-kata-probe -L '<labelPrefix>/stream' -L '<labelPrefix>/installation'
make ausrollen INSTALLATION="$I" KEYCLOAK_PROXY=http://127.0.0.1:<port>
(cd infra/zentrale/keycloak && INSTALLATION="$I" KEYCLOAK_PROXY=http://127.0.0.1:<port> terragrunt state list) | grep -F '/kata-probe/'
```

Expected output: the namespace with the labels `kata-probe` and `$I`; the list shows `keycloak_group.blatt["<factory>/kata-probe/admin"]`, `["<factory>/kata-probe/gitops"]` and `["<factory>/kata-probe/lead"]`, and `probeUser` is in the groups it names.

**2. Run a `restricted` workload pod inside `vc-kata-probe` and verify Kata scheduling on `EC2NodeClass/sandboxed` (`m7i`):**

Log in to `vc-kata-probe` via `svc/entry` (pinning the live TLS serving certificate as in A6.6 step 3; `$KATA_CA_DIR` is removed in step 6; if `oidc-login` returns `invalid_client` immediately after step 1, wait one `workspace-controller` resync cycle for `stream-kata-probe-login` to appear in Keycloak and retry), wait for virtual RBAC readiness (`auth can-i create/delete pods -n default`, up to 360 s with 5 s sleep, failing closed on timeout), create pod `kata-check` using the mirrored Alpine digest (`infra/spiegel/images.txt`), and verify the synced host pod schedules with `runtimeClassName: kata-clh-runtime-rs` onto a `sandboxed` `m7i` node. While `kata-check` waits for `Ready`, inspect `kubectl --context "$I" -n kata-system get pods -o wide` and `kubectl --context "$I" -n stream-kata-probe get events --sort-by=.lastTimestamp` if needed to confirm `kata-deploy` connects to the API server and any pod attempt before the shim is installed records `FailedCreatePodSandBox` without falling back to `runc` (`docs/SPEC.md` §8 B5):

```sh
KATA_CA_DIR=$(mktemp -d)
kubectl --context "$I" -n <controllerNs> get configmap git-ca -o jsonpath='{.data.ca\.crt}' > "$KATA_CA_DIR/inst-ca.pem"
(openssl s_client -connect 127.0.0.1:9443 -servername "kata-probe.<domain>" </dev/null 2>/dev/null || true) \
  | openssl x509 > "$KATA_CA_DIR/kata-probe-ca.pem"
KATA_TOK=$(kubectl oidc-login get-token \
  --oidc-issuer-url="https://keycloak.zentrale.svc.cluster.local:8443/realms/<realm>" \
  --oidc-client-id=stream-kata-probe-login --oidc-pkce-method=S256 \
  --certificate-authority="$KATA_CA_DIR/inst-ca.pem" | jq -er '.status.token')
kvk() { kubectl --server=https://127.0.0.1:9443 --tls-server-name="kata-probe.<domain>" \
  --certificate-authority="$KATA_CA_DIR/kata-probe-ca.pem" --token="$KATA_TOK" "$@"; }

if [ -n "$KATA_TOK" ] && kvk auth whoami >/dev/null; then
  elapsed=0; CAN_I=no
  while :; do
    if [ "$(kvk auth can-i create pods -n default --request-timeout=10s 2>/dev/null || true)" = "yes" ] \
      && [ "$(kvk auth can-i delete pods -n default --request-timeout=10s 2>/dev/null || true)" = "yes" ]; then
      CAN_I=yes
      break
    fi
    [ "$elapsed" -ge 360 ] && break
    sleep 5
    elapsed=$((elapsed + 5))
  done
  if [ "$CAN_I" = "yes" ]; then
    REGISTRY=$(cd infra/cell && INSTALLATION=$I terragrunt output -raw registry) \
      && ALPINE="$REGISTRY/spiegel/mirror.gcr.io/library/alpine:3.24.2@sha256:294b683cb724975bec92580e1e685676bd4b50bda910ddb8c51d4cabeaec77e6" \
      && kvk -n default delete pod kata-check --ignore-not-found \
      && kvk -n default run kata-check --image="$ALPINE" --restart=Never --overrides="$(jq -nc --arg img "$ALPINE" '{
        spec:{automountServiceAccountToken:false,terminationGracePeriodSeconds:10,
        securityContext:{runAsNonRoot:true,runAsUser:1000,seccompProfile:{type:"RuntimeDefault"}},
        containers:[{name:"kata-check",image:$img,command:["sleep","1800"],
        securityContext:{allowPrivilegeEscalation:false,readOnlyRootFilesystem:true,capabilities:{drop:["ALL"]}}}]}}')" \
      && kvk -n default wait pod/kata-check --for=condition=Ready --timeout=600s \
      && HOST_POD=$(kubectl --context "$I" -n stream-kata-probe get pod kata-check-x-default-x-vc-kata-probe -o jsonpath='{.metadata.name}') \
      && test "$HOST_POD" = "kata-check-x-default-x-vc-kata-probe" \
      && RC=$(kubectl --context "$I" -n stream-kata-probe get pod "$HOST_POD" -o jsonpath='{.spec.runtimeClassName}') \
      && NODE=$(kubectl --context "$I" -n stream-kata-probe get pod "$HOST_POD" -o jsonpath='{.spec.nodeName}') \
      && NODE_CLASS=$(kubectl --context "$I" get node "$NODE" -o jsonpath='{.metadata.labels.karpenter\.k8s\.aws/ec2nodeclass}') \
      && INST_TYPE=$(kubectl --context "$I" get node "$NODE" -o jsonpath='{.metadata.labels.node\.kubernetes\.io/instance-type}') \
      && printf 'pod=%s runtimeClass=%s node=%s nodeClass=%s instanceType=%s\n' "$HOST_POD" "$RC" "$NODE" "$NODE_CLASS" "$INST_TYPE" \
      && test "$RC" = "kata-clh-runtime-rs" \
      && test "$NODE_CLASS" = "sandboxed" \
      && case "$INST_TYPE" in m7i.*) true ;; *) echo "unexpected instance type: $INST_TYPE" >&2; false ;; esac
  else
    echo "timed out after ${elapsed}s waiting for virtual RBAC (auth can-i create/delete pods -n default)" >&2
    false
  fi
else
  false
fi
```

Expected output: `pod/kata-check condition met`, followed by `pod=kata-check-x-default-x-vc-kata-probe runtimeClass=kata-clh-runtime-rs node=<node> nodeClass=sandboxed instanceType=<m7i-type>`, where `<m7i-type>` is an `m7i` type within the pool's 4 vCPU (for example `m7i.large` or `m7i.xlarge`, under the `4 CPU / 16Gi` pool ceiling).

**3. Confirm micro-VM guest kernel differs from host node kernel:**

```sh
POD_KERNEL=$(kvk -n default exec kata-check -- uname -r)
HOST_KERNEL=$(kubectl --context "$I" get node "$NODE" -o jsonpath='{.status.nodeInfo.kernelVersion}')
printf 'pod_kernel=%s\nhost_kernel=%s\n' "$POD_KERNEL" "$HOST_KERNEL"
test -n "$POD_KERNEL" && test -n "$HOST_KERNEL" && test "$POD_KERNEL" != "$HOST_KERNEL"
```

Expected output: two distinct kernel strings (`pod_kernel` is the Kata micro-VM guest kernel, `host_kernel` is the host AL2023 kernel).

**4. Negative check: Kata pod on `shared` stays `Pending`:**

Create a temporary `restricted` pod requesting `runtimeClassName: kata-clh-runtime-rs` with `nodeSelector: {<labelPrefix>/pool: shared}` in temporary namespace `kata-shared-neg` (removed on `EXIT`), confirming kube-apiserver merges `<labelPrefix>/runtime: sandboxed` from the `RuntimeClass` and the pod stays `Pending` (`Unschedulable`) because no `shared` node carries that label. (If `stream-probe` from A6.6 is still active, a pod created inside `vc-probe` with `runtimeClassName: kata-clh-runtime-rs` hits the same `Pending` state because A2 admits `kata-clh-runtime-rs` on `shared` while `NodePool/shared` omits `<labelPrefix>/runtime: sandboxed`.)

```sh
(
  set -eu
  REGISTRY=${REGISTRY:-$(cd infra/cell && INSTALLATION=$I terragrunt output -raw registry)}
  ALPINE="$REGISTRY/spiegel/mirror.gcr.io/library/alpine:3.24.2@sha256:294b683cb724975bec92580e1e685676bd4b50bda910ddb8c51d4cabeaec77e6"
  cleanup() {
    kubectl --context "$I" delete namespace kata-shared-neg --ignore-not-found >/dev/null || true
  }
  trap cleanup EXIT

  kubectl --context "$I" apply -f - <<EOF
apiVersion: v1
kind: Namespace
metadata:
  name: kata-shared-neg
  labels:
    pod-security.kubernetes.io/enforce: restricted
    pod-security.kubernetes.io/audit: restricted
    pod-security.kubernetes.io/warn: restricted
---
apiVersion: v1
kind: ServiceAccount
metadata:
  name: default
  namespace: kata-shared-neg
---
apiVersion: v1
kind: Pod
metadata:
  name: kata-on-shared
  namespace: kata-shared-neg
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  runtimeClassName: kata-clh-runtime-rs
  nodeSelector:
    <labelPrefix>/pool: shared
  securityContext:
    runAsNonRoot: true
    runAsUser: 1000
    seccompProfile:
      type: RuntimeDefault
  containers:
    - name: check
      image: $ALPINE
      command: ["sleep", "60"]
      securityContext:
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities:
          drop: [ALL]
EOF

  kubectl --context "$I" -n kata-shared-neg wait pod/kata-on-shared --for=condition=PodScheduled=False --timeout=60s
  sleep 15
  kubectl --context "$I" -n kata-shared-neg get pod kata-on-shared -o json \
    | jq -er '
        ([.status.conditions[]? | select(.type == "PodScheduled")] | first) as $c
        | {
            phase: .status.phase,
            nodeName: (.spec.nodeName // ""),
            runtimeSelector: (.spec.nodeSelector["<labelPrefix>/runtime"] // ""),
            poolSelector: (.spec.nodeSelector["<labelPrefix>/pool"] // ""),
            scheduledStatus: ($c.status // ""),
            reason: ($c.reason // "")
          }
        | . as $o
        | if ($o.phase == "Pending" and $o.nodeName == "" and $o.runtimeSelector == "sandboxed"
              and $o.poolSelector == "shared" and $o.scheduledStatus == "False" and $o.reason == "Unschedulable")
          then $o else error("expected Pending/Unschedulable pod on shared: \($o)") end'
)
```

Expected output: `pod/kata-on-shared condition met`, followed by JSON showing `phase: "Pending"`, `nodeName: ""`, `runtimeSelector: "sandboxed"`, `poolSelector: "shared"`, `scheduledStatus: "False"`, `reason: "Unschedulable"`.

**5. Sleep `kata-probe` via PR and verify own-pool scale-to-zero:**

Transition `streams/kata-probe.yaml` from `lifecycle: active` to `lifecycle: sleeping` via PR and merge. Argo CD scales `vc-kata-probe` to `0`, `workspace-controller` evicts the synced workload pod once the control plane stops, and Karpenter terminates the `NodeClaim` after `consolidateAfter: 1m` + drain:

```sh
(
  set -eu
  CUR_JSON=$(fapi "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/streams/kata-probe.yaml?ref=main")
  FILE_SHA=$(printf '%s' "$CUR_JSON" | jq -er '.sha')
  SLEEP_YAML=$(printf '%s' "$CUR_JSON" | jq -er '.content' | tr -d '\r\n' | base64 -d | sed 's/^  lifecycle: active$/  lifecycle: sleeping/')
  printf '%s\n' "$SLEEP_YAML" | grep -q '^  lifecycle: sleeping$'
  SHA=$(fapi -X PUT -d "$(jq -nc --arg sha "$FILE_SHA" --arg c "$(printf '%s\n' "$SLEEP_YAML" | base64 | tr -d '\n')" \
    '{sha:$sha,branch:"main",new_branch:"b5-sleep-kata-probe",message:"chore: sleep stream kata-probe",content:$c}')" \
    "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/streams/kata-probe.yaml" | jq -er '.commit.sha')
  PR=$(fapi -X POST -d '{"title":"Sleep stream kata-probe","head":"b5-sleep-kata-probe","base":"main"}' \
    "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls" | jq -er '.number')
  STATE=pending
  for _ in $(seq 30); do
    STATE=$(fapi "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/commits/$SHA/status" \
      | jq -r --arg ctx "<statusContext>/check" '([.statuses[]? | select(.context == $ctx) | (.status // .state)] | first) // "pending"')
    case "$STATE" in success|failure|error) break ;; esac
    sleep 5
  done
  echo "PR #$PR status=$STATE"
  test "$STATE" = "success"
  fapi -X POST -d '{"Do":"merge","delete_branch_after_merge":true}' \
    "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls/$PR/merge" >/dev/null

  kubectl --context "$I" -n stream-kata-probe wait pod -l app=vcluster --for=delete --timeout=300s
  kubectl --context "$I" -n stream-kata-probe wait pod -l vcluster.loft.sh/managed-by=vc-kata-probe --for=delete --timeout=300s
  CLAIMS=pending
  for _ in $(seq 60); do
    CLAIMS=$(kubectl --context "$I" get nodeclaims.karpenter.sh -l karpenter.sh/nodepool=workspace-own-kata-probe -o jsonpath='{.items[*].metadata.name}')
    [ -z "$CLAIMS" ] && break
    sleep 5
  done
  echo "remaining_nodeclaims=${CLAIMS:-none}"
  test -z "$CLAIMS"
)
```

Expected output: `PR #<n> status=success`, `vc-kata-probe` and synced workload pods deleted, and `remaining_nodeclaims=none` within the pool's consolidation window (`consolidateAfter: 1m` + drain).

**6. Clean up `kata-probe` (`detached` -> tombstone PR -> delete namespace):**

(6a) Detach `kata-probe` via PR, merge, and wait for `AppProject/stream-kata-probe`, `NodePool/workspace-own-kata-probe`, and controller `detached_prune_status` (`ready_for_deletion=true`):

```sh
(
  set -eu
  CUR_JSON=$(fapi "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/streams/kata-probe.yaml?ref=main")
  FILE_SHA=$(printf '%s' "$CUR_JSON" | jq -er '.sha')
  DETACH_YAML=$(printf '%s' "$CUR_JSON" | jq -er '.content' | tr -d '\r\n' | base64 -d | sed 's/^  lifecycle: .*/  lifecycle: detached/')
  printf '%s\n' "$DETACH_YAML" | grep -q '^  lifecycle: detached$'
  SHA=$(fapi -X PUT -d "$(jq -nc --arg sha "$FILE_SHA" --arg c "$(printf '%s\n' "$DETACH_YAML" | base64 | tr -d '\n')" \
    '{sha:$sha,branch:"main",new_branch:"b5-detach-kata-probe",message:"chore: detach stream kata-probe",content:$c}')" \
    "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/streams/kata-probe.yaml" | jq -er '.commit.sha')
  PR=$(fapi -X POST -d '{"title":"Detach stream kata-probe","head":"b5-detach-kata-probe","base":"main"}' \
    "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls" | jq -er '.number')
  STATE=pending
  for _ in $(seq 30); do
    STATE=$(fapi "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/commits/$SHA/status" \
      | jq -r --arg ctx "<statusContext>/check" '([.statuses[]? | select(.context == $ctx) | (.status // .state)] | first) // "pending"')
    case "$STATE" in success|failure|error) break ;; esac
    sleep 5
  done
  echo "PR #$PR status=$STATE"
  test "$STATE" = "success"
  fapi -X POST -d '{"Do":"merge","delete_branch_after_merge":true}' \
    "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls/$PR/merge" >/dev/null

  kubectl --context "$I" -n argocd wait appproject/stream-kata-probe --for=delete --timeout=300s
  kubectl --context "$I" wait nodepool.karpenter.sh/workspace-own-kata-probe --for=delete --timeout=300s
  kubectl --context "$I" -n stream-kata-probe wait pod -l app=vcluster --for=delete --timeout=300s
  READY=false
  for _ in $(seq 18); do
    if kubectl --context "$I" -n <controllerNs> logs -l app.kubernetes.io/name=workspace-controller --all-containers=true --since=10m --tail=-1 \
      | jq -Rre 'sub("^\\[[^]]+\\] "; "") | fromjson? | objects | ((.fields | objects | select(has("event"))) // .) | select(.event == "detached_prune_status" and .stream == "kata-probe" and .ready_for_deletion == true)' >/dev/null; then
      READY=true
      break
    fi
    sleep 5
  done
  echo "detached_prune_status ready_for_deletion=$READY"
  test "$READY" = "true"
)
```

(6b) Remove `streams/kata-probe.yaml` and append `kata-probe` to `tombstones.yaml` (preserving any existing tombstones) on one branch, merge, then delete snapshots, `namespace/stream-kata-probe`, and `$KATA_CA_DIR`:

```sh
(
  set -eu
  FILE_SHA=$(fapi "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/streams/kata-probe.yaml?ref=main" | jq -er '.sha')
  TOMB_JSON=$(fapi "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/tombstones.yaml?ref=main")
  TOMB_SHA=$(printf '%s' "$TOMB_JSON" | jq -er '.sha')
  TOMB_CUR=$(printf '%s' "$TOMB_JSON" | jq -er '.content' | tr -d '\r\n' | base64 -d)
  fapi -X DELETE -d "$(jq -nc --arg sha "$FILE_SHA" \
    '{sha:$sha,branch:"main",new_branch:"b5-delete-kata-probe",message:"chore: remove detached stream kata-probe"}')" \
    "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/streams/kata-probe.yaml" | jq -er '.commit.sha' >/dev/null
  TOMB_NEW=$(printf '%s\n' "$TOMB_CUR" | python3 -c '
import re, sys
items = []
for line in sys.stdin:
    line = line.split("#", 1)[0].strip()
    m = re.match(r"^tombstones:\s*\[(.*)\]$", line)
    if m:
        items.extend(x.strip().strip("\"\x27") for x in m.group(1).split(",") if x.strip())
    elif line.startswith("- "):
        v = line[2:].strip().strip("\"\x27")
        if v:
            items.append(v)
if "kata-probe" not in items:
    items.append("kata-probe")
sys.stdout.write("schema: workspaces/v1\ntombstones:\n" + "".join(f"  - {x}\n" for x in dict.fromkeys(items)))
')
  TOMB_CONTENT=$(printf '%s\n' "$TOMB_NEW" | base64 | tr -d '\n')
  SHA=$(fapi -X PUT -d "$(jq -nc --arg sha "$TOMB_SHA" --arg c "$TOMB_CONTENT" \
    '{sha:$sha,branch:"b5-delete-kata-probe",message:"chore: tombstone stream kata-probe",content:$c}')" \
    "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/tombstones.yaml" | jq -er '.commit.sha')
  PR=$(fapi -X POST -d '{"title":"Remove and tombstone stream kata-probe","head":"b5-delete-kata-probe","base":"main"}' \
    "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls" | jq -er '.number')
  STATE=pending
  for _ in $(seq 30); do
    STATE=$(fapi "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/commits/$SHA/status" \
      | jq -r --arg ctx "<statusContext>/check" '([.statuses[]? | select(.context == $ctx) | (.status // .state)] | first) // "pending"')
    case "$STATE" in success|failure|error) break ;; esac
    sleep 5
  done
  echo "PR #$PR status=$STATE"
  test "$STATE" = "success"
  fapi -X POST -d '{"Do":"merge","delete_branch_after_merge":true}' \
    "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls/$PR/merge" >/dev/null

  kubectl --context "$I" -n argocd wait application/stream-kata-probe --for=delete --timeout=300s
  kubectl --context "$I" -n stream-kata-probe delete volumesnapshot --all --ignore-not-found
  kubectl --context "$I" label namespace stream-kata-probe <labelPrefix>/deletion-approved=true --overwrite
  kubectl --context "$I" delete namespace stream-kata-probe --timeout=600s
  if [ -n "${KATA_CA_DIR:-}" ]; then rm -rf "$KATA_CA_DIR"; fi
)
```

Expected output: `application.argoproj.io/stream-kata-probe condition met`, then `namespace "stream-kata-probe" deleted`. For full throw-away installation teardown right after, run A6.6 step 7 (2)-(3) (`make abbauen INSTALLATION=<installation> KEYCLOAK_PROXY=http://127.0.0.1:<proxyPort>`, remove retained volumes and DLM snapshots, confirm `Teardown of an installation` step `6` counts `0` instances and volumes, and keep OpenTofu state and KMS keys / schedule key deletion per `Teardown of an installation` step `7`).

## B6 · Core gateway and kernel (issue #13)

Steps outside OpenTofu for publishing the unpublished `nexus_v2` kernel OCI artifacts, enabling `spec.core.kernelReady`, proving the live core gateway + kernel + EKS Pod Identity S3 blob write/read-back + Mimir TLS trust + OTLP Stream enrichment on a throw-away installation, and tearing it down cleanly (`docs/SPEC.md` 4.11, 6.10, 6.11, 8). Run with `bash infra/tunnel.sh <installation>` open in another terminal.

**Upgrade note for existing standalone installations (without `spec.core`):** rendered manifests (`infra/host/chart/ci/nordwind-golden.yaml`, `infra/installation/golden/nordwind.installation.yaml`) are byte-identical (`0` bytes diff) when `spec.core` is omitted. However, `make ausrollen-plan` on an existing standalone installation is **not** zero-diff: because files inside `infra/zentrale` changed (`values.yaml`, `values.schema.json`, `templates/grundlage-netz.yaml`, `templates/datenbank-rollen.yaml`), `local.chart_sha256` in `infra/zentrale/wurzel/main.tf` changes and plans an in-place update of `helm_release.zentrale` (`description`), which reruns its idempotent `pre-upgrade` `datenbank-rollen` Job (executing the same standalone `keycloak`/`forgejo` SQL).

**Signing mode (`#45`, `nexus_v2@1dc0962`+ N60):**
- **AWS KMS Ed25519 (production / `#45`):** set `spec.core.signer: {kms: true, key: <non-example-id>}` (optional `kinds` defaults to `[gate, checkpoint]`; optional `from` defaults to `"1970-01-01T00:00:00Z"`) and omit `spec.core.keyList` (unless merging extra rotated/historical verification keys). `infra/datenbank` creates `aws_kms_key.kern_signer` (`ECC_NIST_EDWARDS25519`, `SIGN_VERIFY`, `prevent_destroy = true`, excluded from teardown), attaches `aws_kms_key_policy.kern_signer` (`prevent_destroy = true`, excluded from teardown alongside the key; keeping account root for management, admitting `local.kern_blobs_role_arn` for `kms:Sign` via `:root` + `ArnEquals aws:PrincipalArn`, explicitly denying `kms:Sign` to all other principals via `ArnNotEquals aws:PrincipalArn`, and denying `kms:CreateGrant` unconditionally) + least-privilege `kms:Sign` (`ED25519_SHA_512`) on the kernel Pod Identity role, decodes the last 32 bytes of `aws_kms_public_key.kern_signer` into `output "kern_signer"`, and `infra/cell-addons` + the host chart feed both `Application/kernel` (`signer: {endpoint: "", region, serviceKey, key}`, `egress.keyService` admitting public TCP 443 outside link-local/IMDS, VPC, and Service CIDRs matching `egress.objectStore`, zero Secrets) and `ConfigMap/nexus-cell-key-list` (`WORKSPACE_CONTROLLER_KERNEL_KEY_LIST_FILE`) automatically with zero manual key copying.
- **Signing off (`bau`/`exp` non-prod probes only; refused fail-closed on `spec.typ: prod`):** set `spec.core.signer: {endpoint: signer-unconfigured.core.invalid:8080, key: <non-example-id>}` with explicit `spec.core.keyList` (whose signer entry carries both `gate` and `checkpoint` kinds); renders a fail-closed zero-match `egress.keyService` rule with no stand-in deployed.

**Key rotation and replacement (`#45`):** When replacing or rotating `aws_kms_key.kern_signer`, assign a new `spec.core.signer.key` `id` to the new KMS key and move the previous key's public entry into `spec.core.keyList` with an `until` timestamp (the host chart's `kern.keyListJson` template merges the active KMS key ahead of historical entries in `spec.core.keyList` for both `Application/kernel` and `ConfigMap/nexus-cell-key-list`). Never rebuild an installation name on a KMS key that was scheduled for deletion without first preserving the old key's public entry in `spec.core.keyList`: without it, historical records signed by the old key stop verifying — which the verifier reports as a loss of proof, not a forgery.

### B6.1 · Push the `nexus_v2` kernel OCI artifacts (pinned commit `f029db9fb24acba94939d5f102b5b64f750a9443`, chart `0.2.17`)

**Host chart version compatibility (`#46`, `#49`, `#71`, `#131`, `#133`, `#134`, `#136`, `#137`, `#174`, `#175`):** host chart `0.1.53` passes `installationCalls` (including Factory-scoped N11d `staging` and `staging-read` via `spec.core.operatorCalls`), `installationAuthority.{start,stockView}`, `forge.declarations`, empty `forge.oidc`, `trustKeys: {configMap: nexus-kernel-trust-keys, digest: ""}` (mutually exclusive with `declarations.keys`, decoupled from `$declaration/kernel/enterprise.generated.yaml` and guarded by `ValidatingAdmissionPolicy/nexus-kernel-trust-keys-owner`), `secrets.viewsKey: kern-views-key` (synced by `ExternalSecret/kern-views-key` in `core`), `secrets.subjectHmacKeys: kern-subject-hmac-keys` (synced by `ExternalSecret/kern-subject-hmac-keys` in `core`), `secrets.adapterAssertionKeys` (`"kern-adapter-assertion-keys"` when a `kind: schema-pg-rds` adapter is declared per `#134`, `""` otherwise), `egress.advisor: []`, `tokens: "token"` in `installation.usageKinds`, hardened key hygiene refusing synthetic/test IDs and denylisted RFC 8032 / fixture public keys while supporting scoped `key:<scope>/<name>` IDs, disjoint `ownerTeam` custody on `rule-release` keys, `revokedAfter` KRL cutoffs, and dedicated `witness` keys (`#131`, `#136`; note that `ownerTeam` is stripped from wire JSON, so `spec.core.keyList.digest` hashes the raw manifest list while the rendered ConfigMap `digest` hashes the stripped wire JSON), `spec.typ: prod` + `kernelReady: true` S3 Object Lock (`x-amz-checksum-sha256`), attested `installation.{typ,clockMode,generation}` (via `derived.kernelSupportsClockMode: true` and `derived.kernelSupportsGeneration: true`), optional Layer-2 `modules.configMaps` read-only projected mount at `/var/run/nexus/modules`, W1 binding-adapter `egress.adapters`, default D21+W2+W1 `declarations.gate`, and native pod placement (`nodeSelector`, `tolerations`, `affinity`, `topologySpreadConstraints`, retiring `MutatingAdmissionPolicy/basis-platz-core`) in `Application/kernel` `valuesObject` and pins the **exact** `nexus_v2` commit `f029db9fb24acba94939d5f102b5b64f750a9443` (chart `0.2.17`, image `0.2.17-f029db9` index digest `sha256:7dc24950de5310f086519646c7d29163df42903143c5ae09e4258fd37f25d07e`, with `adapterSyncBundles: true` and `kernelGeneration: true`) recorded in `infra/host/chart/ci/kernel-contract/PIN.json` and `Chart.yaml.pinned` (`spec.core.kernelChart.{commit,version}` are checked against `PIN.json` and `Chart.yaml.pinned` in `infra/installationen/check.py` and as preconditions on `helm_release.host` in `infra/cell-addons/host.tf`; moving to a newer kernel commit requires a pin-update PR updating `PIN.json` and passing the `values.schema.json` walk guard).

Needs: `infra/cell` applied (`spiegel/nexus-v2/{charts/nexus-kernel,kernel-node}` repositories exist in ECR), a local checkout `<kernelDir>` of `nexus_v2` at exact pinned commit `f029db9fb24acba94939d5f102b5b64f750a9443`, and the matching build server handover artifacts under `/opt/nexus-kernel/f029db9fb24acba94939d5f102b5b64f750a9443/` (`SHA256SUMS`) and `/opt/nexus-kernel-image/f029db9fb24acba94939d5f102b5b64f750a9443/` (or reproducible `make -C kernel image` tarball confirming index digest `sha256:7dc24950de5310f086519646c7d29163df42903143c5ae09e4258fd37f25d07e`).

Verify the handover checksums on the build server (`(cd /opt/nexus-kernel/f029db9fb24acba94939d5f102b5b64f750a9443 && sha256sum -c SHA256SUMS)` and the verified image handover directory's `sha256sum -c SHA256SUMS`), copy its `kernel.tar` locally as `<kernelImageTar>` (confirming its manifest digest equals `sha256:7dc24950de5310f086519646c7d29163df42903143c5ae09e4258fd37f25d07e`), then push both OCI artifacts to ECR (on a reused ECR repository with immutable tags, re-pushing a second commit at the same `Chart.yaml` version requires a fresh installation prefix or a bumped chart version):

```sh
(
  set -euo pipefail
  I="<installation>"; R="<region>"; KERNEL_DIR="<kernelDir>"
  KERNEL_COMMIT="f029db9fb24acba94939d5f102b5b64f750a9443"   # exact commit pinned in infra/host/chart/ci/kernel-contract/PIN.json
  KERNEL_IMAGE_TAR="<kernelImageTar>"   # copied from handover kernel.tar, or leave empty to retag existing verified ECR digest
  KERNEL_IMAGE_DIGEST="sha256:7dc24950de5310f086519646c7d29163df42903143c5ae09e4258fd37f25d07e"
  TOOLCHAIN=$(python3 tools/toolchain/fetch.py --dir)
  export PATH="$TOOLCHAIN/bin:$PATH"
  REGISTRY=$(cd infra/cell && INSTALLATION=$I terragrunt output -raw registry)

  git -C "$KERNEL_DIR" checkout --detach "$KERNEL_COMMIT"
  CHART_VER=$(awk '$1 == "version:" {print $2}' "$KERNEL_DIR/kernel/deploy/Chart.yaml")
  IMG_TAG="${CHART_VER}-$(printf '%s' "$KERNEL_COMMIT" | cut -c1-7)"

  WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT
  mkdir -p "$WORK/docker" "$WORK/charts" "$WORK/node-oci"

  export DOCKER_CONFIG="$WORK/docker"
  aws ecr get-login-password --region "$R" | crane auth login "${REGISTRY%%/*}" -u AWS --password-stdin
  if [ -n "$KERNEL_IMAGE_TAR" ]; then
    tar -xf "$KERNEL_IMAGE_TAR" -C "$WORK/node-oci"
    crane push "$WORK/node-oci" "$REGISTRY/spiegel/nexus-v2/kernel-node:$IMG_TAG"
  else
    crane copy "$REGISTRY/spiegel/nexus-v2/kernel-node@$KERNEL_IMAGE_DIGEST" "$REGISTRY/spiegel/nexus-v2/kernel-node:$IMG_TAG"
  fi

  # Optional (with kind: schema-pg-rds, issue #119): push the digest-pinned schema-pg-adapter OCI tarball
  # under its own immutable ADAPTER_IMG_TAG (distinct from the kernel tag), verify against ADAPTER_IMAGE_DIGEST,
  # and record tag + digest in spec.core.adapters[].rds.image.
  ADAPTER_IMAGE_TAR="${ADAPTER_IMAGE_TAR:-}"
  if [ -n "$ADAPTER_IMAGE_TAR" ]; then
    ADAPTER_IMG_TAG="${ADAPTER_IMG_TAG:?set unique immutable ADAPTER_IMG_TAG when ADAPTER_IMAGE_TAR is provided}"
    ADAPTER_IMAGE_DIGEST="${ADAPTER_IMAGE_DIGEST:?set expected sha256 ADAPTER_IMAGE_DIGEST from handover SHA256SUMS/DIGESTS}"
    mkdir -p "$WORK/adapter-oci"
    tar -xf "$ADAPTER_IMAGE_TAR" -C "$WORK/adapter-oci"
    # Verify local OCI digest and manifest blob BEFORE crane push so an unexpected tarball never burns an immutable ECR tag.
    if [ "$(jq -r '.manifests | length' "$WORK/adapter-oci/index.json")" -eq 1 ]; then
      LOCAL_ADP_DIGEST=$(jq -er '.manifests[0].digest' "$WORK/adapter-oci/index.json")
      [ "$LOCAL_ADP_DIGEST" = "$ADAPTER_IMAGE_DIGEST" ] || { echo "local schema-pg-adapter OCI digest mismatch: got $LOCAL_ADP_DIGEST, expected $ADAPTER_IMAGE_DIGEST" >&2; exit 1; }
      case "$LOCAL_ADP_DIGEST" in sha256:[0-9a-f]*) ;; *) echo "invalid local OCI digest: $LOCAL_ADP_DIGEST" >&2; exit 1 ;; esac
      LOCAL_BLOB_HASH="sha256:$(sha256sum "$WORK/adapter-oci/blobs/sha256/${LOCAL_ADP_DIGEST#sha256:}" | awk '{print $1}')"
      [ "$LOCAL_BLOB_HASH" = "$LOCAL_ADP_DIGEST" ] || { echo "corrupt local OCI manifest blob: $LOCAL_BLOB_HASH != $LOCAL_ADP_DIGEST" >&2; exit 1; }
    else
      LOCAL_ADP_DIGEST="sha256:$(sha256sum "$WORK/adapter-oci/index.json" | awk '{print $1}')"
      [ "$LOCAL_ADP_DIGEST" = "$ADAPTER_IMAGE_DIGEST" ] || { echo "local schema-pg-adapter OCI index digest mismatch: got $LOCAL_ADP_DIGEST, expected $ADAPTER_IMAGE_DIGEST" >&2; exit 1; }
    fi
    crane push "$WORK/adapter-oci" "$REGISTRY/spiegel/nexus-v2/schema-pg-adapter:$ADAPTER_IMG_TAG"
    ADP_IMG_DIGEST=$(crane digest "$REGISTRY/spiegel/nexus-v2/schema-pg-adapter:$ADAPTER_IMG_TAG")
    [ "$ADP_IMG_DIGEST" = "$ADAPTER_IMAGE_DIGEST" ] || { echo "schema-pg-adapter digest mismatch: got $ADP_IMG_DIGEST, expected $ADAPTER_IMAGE_DIGEST" >&2; exit 1; }
    printf 'schemaPgAdapter: tag=%s digest=%s\n' "$ADAPTER_IMG_TAG" "$ADP_IMG_DIGEST"
  fi

  helm package "$KERNEL_DIR/kernel/deploy" --destination "$WORK/charts"
  helm push --registry-config "$DOCKER_CONFIG/config.json" "$WORK/charts/nexus-kernel-$CHART_VER.tgz" "oci://$REGISTRY/spiegel/nexus-v2/charts"

  CHART_DIGEST=$(crane digest "$REGISTRY/spiegel/nexus-v2/charts/nexus-kernel:$CHART_VER")
  IMG_DIGEST=$(crane digest "$REGISTRY/spiegel/nexus-v2/kernel-node:$IMG_TAG")
  printf 'kernelChart: commit=%s version=%s digest=%s\nkernelImage: tag=%s digest=%s\n' "$KERNEL_COMMIT" "$CHART_VER" "$CHART_DIGEST" "$IMG_TAG" "$IMG_DIGEST"
)
```

Confirm `IMG_DIGEST` matches the handover `DIGESTS` entry and `infra/host/chart/ci/kernel-contract/PIN.json` `.imageDigest` (`sha256:7dc24950de5310f086519646c7d29163df42903143c5ae09e4258fd37f25d07e`) for `$KERNEL_COMMIT`. Set `spec.core.kernelChart` (`{commit: f029db9fb24acba94939d5f102b5b64f750a9443, version: 0.2.17, digest}` matching `infra/host/chart/ci/kernel-contract/PIN.json`), `spec.core.kernelImage` (`{tag: 0.2.17-f029db9, digest}`), and `spec.core.signer` in `infra/installationen/<installation>.yaml`: for AWS KMS signing (`#45`, `#73`), set `spec.core.signer: {kms: true, key: <non-example-id>}` (default `kinds: [gate, checkpoint, report]`; omit `spec.core.keyList` so the declared KMS public key flows automatically from `infra/datenbank`); for a non-prod (`bau`/`exp`) signing-off probe (refused on `spec.typ: prod`), set `spec.core.keyList` (active key with kinds `gate`, `checkpoint`, and `report`) and `spec.core.signer: {endpoint: signer-unconfigured.core.invalid:8080, key: <non-example-id>}` (never an `example-*` key ID, which `nexus_v2` and the schemas refuse). For the B6.2 step 4b S3 write/read-back proof, also set `spec.core.publish` (`chain: authority/blobs`, `task: betrieb/authority`, `max: 786423`, `subjects: ["spiffe://<trustDomain>/core/b6-publish-probe"]`); for the B6.2 step 4c live KMS receipt verification proof (`#45`) and step 4f archive/verify/restore proof (`#73`), also grant `spiffe://<trustDomain>/core/b6-kms-probe` `{call: gate, objectType: pin}`, `{call: checkpoint}`, and `{call: archive}` under `spec.core.operatorCalls`. Keep `spec.core.kernelReady: false` and `spec.workspaces.installationReady: false` during pass 1 until after `infra/datenbank`, `infra/zentrale/wurzel`, and `forgejo-bau/bootstrap.py` run. Add `core: [forge-token]` to `namensraeume` and `core: [kern-migration-db, kern-node-db]` to `uebernahme` in `infra/external-secrets/eingabe/<installation>.yaml` so ESO creates the `forge-token` Secrets Manager container (filled by `infra/forgejo-bau/bootstrap.py` for account `nexus-kernel-git`) and allows the `core` `PushSecret`s for `kern_owner`/`kern_node` (namespace `core` is never granted `rds!db-*`; do **not** list `kern-views-key` in `eingabe/<installation>.yaml` — `infra/external-secrets` creates `core/kern-views-key` write-only under `ebs_key_arn` automatically whenever `spec.core` is declared).

### B6.2 · Enable `kernelReady`, deliver `installation.yaml`, and verify core gateway, kernel, S3 Pod Identity, and Mimir TLS

1. Pass 1 (`spec.core.kernelReady: false`, `spec.workspaces.installationReady: false`; do **not** declare `kind: schema-pg-rds` in `spec.core.adapters` during Pass 1 — refused across all six validation locks because `Application/host` emits Wave-0 objects into `Namespace/adapter-<name>`, owned solely by `charts/adapter` under `Application/installation`; defer `kind: schema-pg-rds` to Day-2/Pass-3 `B3.10`): apply `infra/external-secrets`, `infra/cell-addons`, `infra/datenbank`, `infra/zentrale/wurzel` (whose existing `zentrale` `datenbank-rollen` `pre-install,pre-upgrade` hook Job creates RDS database `kern` and roles `kern_owner`/`kern_node` alongside `keycloak`/`forgejo` using `zentrale`'s RDS master login; namespace `core` never holds `rds!db-*`), `infra/zentrale/keycloak`, and run `python3 infra/forgejo-bau/bootstrap.py <installation>` (which creates the read-only `nexus-kernel-git` account and writes its token to `fabrik/<factory>/<installation>/core/forge-token`). **Pass-order guarantee:** `infra/external-secrets` must be applied **after** `spec.core` is added to `infra/installationen/<installation>.yaml` (if applied before `spec.core` is present, the `zentrale` ESO role lacks `ReadKernDbRoles` and the `datenbank-rollen` Job runs into its deadline); and with `spec.core` declared, `infra/zentrale/wurzel` must run **after** `infra/cell-addons` (`terragrunt.hcl` enforces this in `make ausrollen`, and manual `TG_FILTER` runs must keep the same order). **Upgrade-order guarantee (`Secret/core/kern-views-key`, `#71`):** on host chart `>= 0.1.22` with `spec.core` declared, `Deployment/nexus-kernel-node` mounts `Secret/core/kern-views-key` at every pod start. Full `make ausrollen INSTALLATION=<installation>` enforces `infra/external-secrets` before `infra/cell-addons` automatically via `infra/cell-addons/terragrunt.hcl` (`dependencies { paths = ["../cell", "../external-secrets", "../spire/aws"] }`); any targeted `TG_FILTER` upgrade of an existing `spec.core` installation **must** apply `TG_FILTER=./infra/external-secrets make ausrollen INSTALLATION=<installation>` **before** `TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION=<installation>`, or `ExternalSecret/core/kern-views-key` cannot sync the missing Secrets Manager entry and new `nexus-kernel-node` pods stay in `ContainerCreating`. Before `helm_release.zentrale` installs or upgrades, `terraform_data.kern_db_secrets` (`depends_on`) polls Secrets Manager metadata (`describe-secret`, never `get-secret-value`) every 5 s for up to 5 min (`KERN_DB_WAIT_TIMEOUT`, `KERN_DB_WAIT_INTERVAL`) until `Application/host`'s `PushSecret/kern-migration-db` and `PushSecret/kern-node-db` in namespace `core` have created active `AWSCURRENT` versions (with `DeletedDate` unset) for `fabrik/<factory>/<installation>/core/kern-migration-db` and `fabrik/<factory>/<installation>/core/kern-node-db`. This holds both on the first core-enabled install and on every subsequent Zentrale chart, values, or `rotation` upgrade: if either entry is missing, lacks `AWSCURRENT`, or is pending deletion, `infra/zentrale/wurzel` fails before `helm_release.zentrale` starts its `datenbank-rollen` hook instead of hanging until Helm's timeout (to force a re-check on a retry after an unrelated Helm failure without input changes, pass `-replace='terraform_data.kern_db_secrets[0]'`). On standalone installations (without `spec.core`), `terraform_data.kern_db_secrets` is absent (`count = 0`); on a no-op `make ausrollen-plan`, it produces zero diff.
2. Generate `installation.yaml` (now carrying `installation.core` and `identity.tokenProxyPath`) via `infra/installation` (A6.2) and merge its pull request onto `main` of `spec.git.declarationRepo` (A6.3) **before** flipping `spec.workspaces.installationReady: true` (because `infra/cell-addons/installation.tf` sets `controller.caBundles.metricsConfigMap` and `controller.networkPolicy.metricsQueryEgress`, which `charts/installation` validates against `installation.core` on `main`).
3. Pass 2: once `Certificate/observability/mimir-tls` and `Certificate/zentrale/forgejo-tls` are both `Ready=True` and `installation.yaml` with `core` is on `main`, set `spec.core.kernelReady: true` and `spec.workspaces.installationReady: true` in `infra/installationen/<installation>.yaml`, then apply `infra/cell-addons` (finish with a full `make ausrollen INSTALLATION=<installation>`, passing `KEYCLOAK_PROXY=http://127.0.0.1:<proxyPort>` if the Keycloak proxy is running, so `infra/cell`'s `cell_identity.manifest_sha256` output updates with `0` resource changes and subsequent `make ausrollen-plan` is clean). Prove kernel `/readyz` 200 via Deployment `Available` and pod `Ready` (the kubelet's HTTPS readiness probe against `/readyz` **is** the `/readyz` call; `/readyz` reads only the PostgreSQL journal, never S3 blobs; do **not** use `kubectl get --raw …/services/nexus-kernel-node:8443/proxy/readyz` because control-plane interfaces are intentionally denied by `nexus-kernel-node`'s NetworkPolicy, and do **not** widen `core` ingress):

```sh
I="<installation>"
TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION="$I"
i=0; until kubectl --context "$I" -n argocd get application host kernel installation >/dev/null 2>&1; do i=$((i + 1)); [ "$i" -lt 150 ] || { echo "timed out waiting for Applications host/kernel/installation" >&2; break; }; sleep 2; done
kubectl --context "$I" -n argocd get application host kernel installation \
  -o jsonpath='{range .items[*]}{.metadata.name}={.status.sync.status}/{.status.health.status}{"\n"}{end}'
kubectl --context "$I" -n core-gateway get gateway model-gateway model-gateway-internal \
  -o jsonpath='{range .items[*]}{.metadata.name}={.status.conditions[?(@.type=="Programmed")].status}{"\n"}{end}'
i=0; until kubectl --context "$I" -n core get deploy nexus-kernel-node >/dev/null 2>&1; do i=$((i + 1)); [ "$i" -lt 150 ] || { echo "timed out waiting for deploy/nexus-kernel-node" >&2; break; }; sleep 2; done
kubectl --context "$I" -n core wait deploy/nexus-kernel-node --for=condition=Available --timeout=300s
i=0; until [ -n "$(kubectl --context "$I" -n core get pod -l app.kubernetes.io/name=nexus-kernel,app.kubernetes.io/component=node -o name 2>/dev/null)" ]; do i=$((i + 1)); [ "$i" -lt 150 ] || { echo "timed out waiting for nexus-kernel-node pod" >&2; break; }; sleep 2; done
kubectl --context "$I" -n core wait pod -l app.kubernetes.io/name=nexus-kernel,app.kubernetes.io/component=node --for=condition=Ready --timeout=300s
i=0; until kubectl --context "$I" -n "<controllerNs>" get deploy workspace-controller >/dev/null 2>&1; do i=$((i + 1)); [ "$i" -lt 150 ] || { echo "timed out waiting for deploy/workspace-controller" >&2; break; }; sleep 2; done
kubectl --context "$I" -n "<controllerNs>" rollout status deploy/workspace-controller --timeout=300s
```

Expected output: `host=Synced/Healthy`, `kernel=Synced/Healthy`, `installation=Synced/Healthy`, `model-gateway=True`, `model-gateway-internal=True`, `condition met` for the Deployment and the pod, then `deployment "workspace-controller" successfully rolled out`.

4a. Verify the rendered node input with `kernel-node check` (N59b; prints `{"loaded":"/etc/nexus/input/input.json","skipped":["database","listen"]}` using `NEXUS_NODE_INPUT` from the pod environment, and can also be run offline against any rendered input via `NEXUS_NODE_INPUT=<input.json> kernel-node check`), the EKS Pod Identity association and Cilium rule, and Mimir TLS trust (`ConfigMap/metrics-ca`) + `ConfigMap/nexus-cell-key-list` in `<controllerNs>`:

```sh
kubectl --context "<installation>" -n core get ciliumnetworkpolicy nexus-kernel-pod-identity
kubectl --context "<installation>" -n "<controllerNs>" get configmap metrics-ca nexus-cell-key-list
kubectl --context "<installation>" -n core exec deploy/nexus-kernel-node -c node -- /usr/local/bin/kernel-node check
aws eks list-pod-identity-associations --region "<region>" --cluster-name "<installation>" \
  --query "associations[?namespace=='core' && serviceAccount=='nexus-kernel-node'].[namespace,serviceAccount]" --output text
```

Then run the **live Stream SPIFFE mTLS positive and negative proof (`#13`)** against two active Streams on the installation — `<usesKernel-true-stream>` (`usesKernel: true`, e.g. `pool: shared`, `runtime: default`, `size: small`) and `<usesKernel-false-stream>` (`usesKernel: false`, such as `probe` from A6.6). The subshell opens ephemeral local port-forwards to `service/vc-<stream>` using temporary `0600` kubeconfigs in a `0700` temp directory (unlinked on `EXIT`), schedules a `restricted` virtual workload pod (`b6-mtls-probe` with read-only `csi.spiffe.io` + mirrored `spiffe-helper` and `python` digests) in each Stream's virtual `default` namespace so vCluster's real syncer and host `A1`–`A8` admission policies sync it to `stream-<stream>`, and verifies:
- **Positive (`usesKernel: true`):** the synced pod holds X.509-SVID `spiffe://<trustDomain>/stream/<usesKernel-true-stream>`, reaches `core-gateway/model-gateway` (`stream-mtls` at `https://gateway.workspace.svc:8443<tokenProxyPath>`) with verified response header `x-agw-verified-stream: <usesKernel-true-stream>`, reaches `core/nexus-kernel-node` (`GET https://kernel.workspace.svc:8443/readyz` -> `200 {}`), proves unauthenticated `POST /v1/publish` without a client SVID returns `401`, and proves authenticated `POST /v1/publish` with the Stream SVID passes `node.verify()` to authorization (`403` `publish-denied`).
- **Negative (`usesKernel: false`):** the sibling synced pod holds its own healthy SVID `spiffe://<trustDomain>/stream/<usesKernel-false-stream>` (verified against `core-gateway/model-gateway`), fails to resolve `kernel.workspace.svc` (`workspace/kernel` is not replicated), and is refused by NetworkPolicy when connecting directly to `core/nexus-kernel-node`'s ClusterIP on TCP `8443` (bounded 5 s timeout).

```sh
(
  set -euo pipefail
  I="<installation>"
  STREAM_KERN="<usesKernel-true-stream>"
  STREAM_NO_KERN="<usesKernel-false-stream>"
  test "$STREAM_KERN" != "$STREAM_NO_KERN"

  REGISTRY=$(cd infra/cell && INSTALLATION=$I terragrunt output -raw registry)
  HELPER_IMG=$(kubectl --context "$I" -n core get deploy nexus-kernel-node -o jsonpath='{.spec.template.spec.initContainers[?(@.name=="svid-first")].image}')
  test -n "$HELPER_IMG"
  PY_IMG="$REGISTRY/spiegel/docker.io/library/python:3.14.10-alpine3.24@sha256:5862d971d1f0ae26b258cefa4e893556b1d3aba81bd2ff30888704ad378bab67"

  TRUST_DOMAIN=$(kubectl --context "$I" -n core get cm nexus-kernel-input -o jsonpath='{.data.input\.json}' | jq -er '.workloads.trust_domain')
  LABEL_PREFIX=$(kubectl --context "$I" get ns "stream-$STREAM_KERN" -o json \
    | jq -er '[.metadata.labels | keys[] | select(endswith("/uses-kernel")) | sub("/uses-kernel$"; "")] | first')
  KERN_FLAG=$(kubectl --context "$I" get ns "stream-$STREAM_KERN" -o json | jq -er --arg k "$LABEL_PREFIX/uses-kernel" '.metadata.labels[$k]')
  NO_KERN_FLAG=$(kubectl --context "$I" get ns "stream-$STREAM_NO_KERN" -o json | jq -er --arg k "$LABEL_PREFIX/uses-kernel" '.metadata.labels[$k]')
  test "$KERN_FLAG" = "true"
  test "$NO_KERN_FLAG" = "false"
  kubectl --context "$I" get clusterspiffeid "workspace-stream-$STREAM_KERN" "workspace-stream-$STREAM_NO_KERN" >/dev/null
  KERNEL_IP=$(kubectl --context "$I" -n core get svc nexus-kernel-node -o jsonpath='{.spec.clusterIP}')
  TOKEN_PROXY_PATH=$(kubectl --context "$I" -n core-gateway get httproute workspace-identity-token-proxy -o jsonpath='{.spec.rules[0].matches[0].path.value}')
  test -n "$KERNEL_IP" && test -n "$TOKEN_PROXY_PATH"

  WORK=$(mktemp -d)
  chmod 700 "$WORK"
  KC_KERN="$WORK/kc-$STREAM_KERN.yaml"
  KC_NO_KERN="$WORK/kc-$STREAM_NO_KERN.yaml"
  PF_KERN_PID=""
  PF_NO_KERN_PID=""
  cleanup() {
    rc=$?
    if [ -s "$KC_KERN" ]; then
      kubectl --kubeconfig="$KC_KERN" -n default delete pod b6-mtls-probe --ignore-not-found --request-timeout=15s >/dev/null 2>&1 || true
      kubectl --kubeconfig="$KC_KERN" -n default delete configmap b6-mtls-helper --ignore-not-found --request-timeout=15s >/dev/null 2>&1 || true
    fi
    if [ -s "$KC_NO_KERN" ]; then
      kubectl --kubeconfig="$KC_NO_KERN" -n default delete pod b6-mtls-probe --ignore-not-found --request-timeout=15s >/dev/null 2>&1 || true
      kubectl --kubeconfig="$KC_NO_KERN" -n default delete configmap b6-mtls-helper --ignore-not-found --request-timeout=15s >/dev/null 2>&1 || true
    fi
    [ -n "$PF_KERN_PID" ] && kill "$PF_KERN_PID" 2>/dev/null || true
    [ -n "$PF_NO_KERN_PID" ] && kill "$PF_NO_KERN_PID" 2>/dev/null || true
    rm -rf "$WORK"
    exit "$rc"
  }
  trap cleanup EXIT

  open_vc() {
    local stream="$1" out_kc="$2" pid_var="$3" port pid cname
    port=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')
    kubectl --context "$I" -n "stream-$stream" port-forward --address 127.0.0.1 "service/vc-$stream" "$port:443" >"$WORK/pf-$stream.log" 2>&1 &
    pid=$!
    eval "$pid_var=$pid"
    python3 - "$port" <<'PY' || { cat "$WORK/pf-$stream.log" >&2; return 1; }
import socket, sys, time
port = int(sys.argv[1])
end = time.time() + 20
while time.time() < end:
    try:
        with socket.create_connection(("127.0.0.1", port), 0.25):
            sys.exit(0)
    except OSError:
        time.sleep(0.2)
sys.exit(1)
PY
    (
      umask 077
      kubectl --context "$I" -n "stream-$stream" get secret "vc-$stream-access" -o jsonpath='{.data.config}' | base64 -d > "$out_kc"
    )
    cname=$(kubectl --kubeconfig="$out_kc" config view -o jsonpath='{.clusters[0].name}')
    kubectl --kubeconfig="$out_kc" config set-cluster "$cname" --server="https://127.0.0.1:$port" --tls-server-name="vc-$stream.stream-$stream.svc" >/dev/null
  }

  run_stream_probe() {
    local kc="$1" stream="$2" expect_kernel="$3" phase="" i=0
    kubectl --kubeconfig="$kc" -n default delete pod b6-mtls-probe --ignore-not-found >/dev/null
    cat <<'YAML' | sed \
      "s#__HELPER_IMG__#$HELPER_IMG#g; s#__PY_IMG__#$PY_IMG#g; s#__LABEL_PREFIX__#$LABEL_PREFIX#g; s#__STREAM__#$stream#g; s#__TRUST_DOMAIN__#$TRUST_DOMAIN#g; s#__KERNEL_IP__#$KERNEL_IP#g; s#__TOKEN_PROXY_PATH__#$TOKEN_PROXY_PATH#g; s#__EXPECT_KERNEL__#$expect_kernel#g" \
      | kubectl --kubeconfig="$kc" -n default apply -f - >/dev/null
apiVersion: v1
kind: ConfigMap
metadata:
  name: b6-mtls-helper
  namespace: default
data:
  helper.conf: |
    agent_address = "/spiffe-workload-api/spire-agent.sock"
    cert_dir = "/var/run/svid"
    svid_file_name = "svid.pem"
    svid_key_file_name = "svid_key.pem"
    svid_bundle_file_name = "svid_bundle.pem"
---
apiVersion: v1
kind: Pod
metadata:
  name: b6-mtls-probe
  namespace: default
  labels:
    __LABEL_PREFIX__/task: b6-mtls-probe
spec:
  restartPolicy: Never
  terminationGracePeriodSeconds: 10
  automountServiceAccountToken: false
  securityContext:
    runAsNonRoot: true
    runAsUser: 65532
    runAsGroup: 65532
    fsGroup: 65532
    seccompProfile:
      type: RuntimeDefault
  initContainers:
    - name: svid-first
      image: __HELPER_IMG__
      command: ["/spiffe-helper", "-config", "/etc/spiffe-helper/helper.conf", "-daemon-mode=false"]
      resources:
        requests: {cpu: 20m, memory: 32Mi, ephemeral-storage: 32Mi}
        limits: {cpu: 100m, memory: 64Mi, ephemeral-storage: 64Mi}
      securityContext:
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        runAsNonRoot: true
        runAsUser: 65532
        capabilities: {drop: [ALL]}
        seccompProfile: {type: RuntimeDefault}
      volumeMounts:
        - {name: workload-api, mountPath: /spiffe-workload-api, readOnly: true}
        - {name: helper-cfg, mountPath: /etc/spiffe-helper, readOnly: true}
        - {name: svid, mountPath: /var/run/svid}
  containers:
    - name: probe
      image: __PY_IMG__
      env:
        - {name: STREAM_NAME, value: "__STREAM__"}
        - {name: TRUST_DOMAIN, value: "__TRUST_DOMAIN__"}
        - {name: KERNEL_IP, value: "__KERNEL_IP__"}
        - {name: TOKEN_PROXY_PATH, value: "__TOKEN_PROXY_PATH__"}
        - {name: EXPECT_KERNEL, value: "__EXPECT_KERNEL__"}
      command:
        - python3
        - -B
        - -c
        - |
          import json, os, socket, ssl, urllib.error, urllib.request

          stream = os.environ["STREAM_NAME"]
          td = os.environ["TRUST_DOMAIN"]
          kernel_ip = os.environ["KERNEL_IP"]
          token_path = os.environ["TOKEN_PROXY_PATH"]
          expect_kernel = os.environ["EXPECT_KERNEL"] == "true"
          want_svid = f"spiffe://{td}/stream/{stream}"

          def read_tlv(buf, pos):
              tag = buf[pos]; pos += 1
              length = buf[pos]; pos += 1
              if length & 0x80:
                  n = length & 0x7F
                  length = int.from_bytes(buf[pos:pos + n], "big"); pos += n
              return tag, buf[pos:pos + length], pos + length

          raw_pem = open("/var/run/svid/svid.pem", encoding="ascii").read()
          begin = raw_pem.index("-----BEGIN CERTIFICATE-----")
          end_marker = "-----END CERTIFICATE-----"
          leaf_pem = raw_pem[begin:raw_pem.index(end_marker, begin) + len(end_marker)]
          der = ssl.PEM_cert_to_DER_cert(leaf_pem)
          oid = b"\x06\x03\x55\x1d\x11"
          idx = der.find(oid)
          assert idx >= 0, "X.509-SVID missing subjectAltName extension"
          pos = idx + len(oid)
          tag, val, pos = read_tlv(der, pos)
          if tag == 0x01:
              tag, val, pos = read_tlv(der, pos)
          assert tag == 0x04
          gtag, gval, _ = read_tlv(val, 0)
          assert gtag == 0x30
          uris, p2 = [], 0
          while p2 < len(gval):
              et, ev, p2 = read_tlv(gval, p2)
              if et == 0x86:
                  uris.append(ev.decode("ascii"))
          assert uris == [want_svid], f"unexpected SVID SAN URIs {uris!r}, want [{want_svid!r}]"

          mtls = ssl.create_default_context(cafile="/var/run/svid/svid_bundle.pem")
          mtls.minimum_version = ssl.TLSVersion.TLSv1_3
          mtls.load_cert_chain("/var/run/svid/svid.pem", "/var/run/svid/svid_key.pem")

          no_client = ssl.create_default_context(cafile="/var/run/svid/svid_bundle.pem")
          no_client.minimum_version = ssl.TLSVersion.TLSv1_3

          gw_req = urllib.request.Request(
              f"https://gateway.workspace.svc:8443{token_path}",
              data=b"grant_type=client_credentials",
              headers={"Content-Type": "application/x-www-form-urlencoded"},
              method="POST",
          )
          try:
              with urllib.request.urlopen(gw_req, context=mtls, timeout=10) as r:
                  gw_status, gw_hdr, gw_body = r.status, r.headers.get("x-agw-verified-stream", ""), r.read().decode("utf-8", "replace")
          except urllib.error.HTTPError as e:
              gw_status, gw_hdr, gw_body = e.code, e.headers.get("x-agw-verified-stream", ""), e.read().decode("utf-8", "replace")
          try:
              gw_err = json.loads(gw_body).get("error", "")
          except Exception:
              gw_err = ""
          assert gw_status == 401 and gw_err == "invalid_client" and gw_hdr == stream, (
              f"gateway stream-mtls mismatch: status={gw_status} error={gw_err!r} x-agw-verified-stream={gw_hdr!r}"
          )

          if expect_kernel:
              with urllib.request.urlopen("https://kernel.workspace.svc:8443/readyz", context=mtls, timeout=10) as r:
                  readyz_status = r.status
                  readyz_body = json.loads(r.read().decode("utf-8"))
              assert readyz_status == 200 and readyz_body == {}, (readyz_status, readyz_body)

              unauth_req = urllib.request.Request(
                  "https://kernel.workspace.svc:8443/v1/publish",
                  data=b"{}",
                  headers={"Content-Type": "application/json"},
                  method="POST",
              )
              try:
                  urllib.request.urlopen(unauth_req, context=no_client, timeout=10)
                  raise AssertionError("unauthenticated POST /v1/publish unexpectedly succeeded")
              except urllib.error.HTTPError as e:
                  unauth_status = e.code
              assert unauth_status == 401, f"expected 401 without client SVID, got {unauth_status}"

              auth_req = urllib.request.Request(
                  "https://kernel.workspace.svc:8443/v1/publish",
                  data=b"{}",
                  headers={"Content-Type": "application/json"},
                  method="POST",
              )
              try:
                  urllib.request.urlopen(auth_req, context=mtls, timeout=10)
                  raise AssertionError("Stream POST /v1/publish unexpectedly returned 200")
              except urllib.error.HTTPError as e:
                  auth_status = e.code
                  auth_refused = json.loads(e.read().decode("utf-8")).get("refused", "")
              assert auth_status == 403 and auth_refused in ("publish-denied", "stream-denied"), (auth_status, auth_refused)
              print(f"svid={want_svid} readyz={readyz_status} unauth_post={unauth_status} auth_post={auth_status}({auth_refused}) gateway_verified_stream={gw_hdr}")
          else:
              try:
                  addrs = socket.getaddrinfo("kernel.workspace.svc", 8443)
                  raise AssertionError(f"usesKernel=false Stream unexpectedly resolved kernel.workspace.svc: {addrs}")
              except socket.gaierror:
                  pass
              try:
                  with socket.create_connection((kernel_ip, 8443), timeout=5) as raw_sock:
                      with mtls.wrap_socket(raw_sock, server_hostname="nexus-kernel-node.core.svc.cluster.local") as tls_sock:
                          tls_sock.settimeout(5)
                          tls_sock.sendall(b"GET /readyz HTTP/1.1\r\nHost: nexus-kernel-node.core.svc.cluster.local:8443\r\nConnection: close\r\n\r\n")
                          reply = tls_sock.recv(128)
                  raise AssertionError(f"usesKernel=false Stream unexpectedly reached kernel IP {kernel_ip}:8443: {reply!r}")
              except (OSError, ssl.SSLError):
                  pass
              print(f"non_kern_svid={want_svid} non_kern_gateway={gw_hdr} non_kern_dns=refused non_kern_tcp=refused")
      resources:
        requests: {cpu: 20m, memory: 64Mi, ephemeral-storage: 32Mi}
        limits: {cpu: 100m, memory: 128Mi, ephemeral-storage: 64Mi}
      securityContext:
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        runAsNonRoot: true
        runAsUser: 65532
        capabilities: {drop: [ALL]}
        seccompProfile: {type: RuntimeDefault}
      volumeMounts:
        - {name: svid, mountPath: /var/run/svid, readOnly: true}
  volumes:
    - {name: workload-api, csi: {driver: csi.spiffe.io, readOnly: true}}
    - {name: helper-cfg, configMap: {name: b6-mtls-helper}}
    - {name: svid, emptyDir: {medium: Memory, sizeLimit: 1Mi}}
YAML
    while [ "$i" -lt 90 ]; do
      phase=$(kubectl --kubeconfig="$kc" -n default get pod b6-mtls-probe -o jsonpath='{.status.phase}' 2>/dev/null || true)
      case "$phase" in
        Succeeded) return 0 ;;
        Failed) break ;;
      esac
      sleep 2
      i=$((i + 1))
    done
    printf 'b6-mtls-probe in stream-%s ended with phase=%s\n' "$stream" "${phase:-unknown}" >&2
    kubectl --context "$I" -n "stream-$stream" get pod -l "vcluster.loft.sh/managed-by=vc-$stream" -o wide >&2 || true
    kubectl --kubeconfig="$kc" -n default describe pod b6-mtls-probe >&2 || true
    kubectl --kubeconfig="$kc" -n default logs b6-mtls-probe -c svid-first --tail=50 >&2 || true
    kubectl --kubeconfig="$kc" -n default logs b6-mtls-probe -c probe --tail=50 >&2 || true
    return 1
  }

  open_vc "$STREAM_KERN" "$KC_KERN" PF_KERN_PID
  open_vc "$STREAM_NO_KERN" "$KC_NO_KERN" PF_NO_KERN_PID

  run_stream_probe "$KC_KERN" "$STREAM_KERN" "true"
  POS_OUT=$(kubectl --kubeconfig="$KC_KERN" -n default logs b6-mtls-probe -c probe | tr -d '\r\n')
  test -n "$POS_OUT"

  run_stream_probe "$KC_NO_KERN" "$STREAM_NO_KERN" "false"
  NEG_OUT=$(kubectl --kubeconfig="$KC_NO_KERN" -n default logs b6-mtls-probe -c probe | tr -d '\r\n')
  test -n "$NEG_OUT"

  printf 'stream_mtls_ok kern_stream=%s %s non_kern_stream=%s %s\n' "$STREAM_KERN" "$POS_OUT" "$STREAM_NO_KERN" "$NEG_OUT"
)
```

Expected output (the single summary line is the success signal): `stream_mtls_ok kern_stream=<usesKernel-true-stream> svid=spiffe://<trustDomain>/stream/<usesKernel-true-stream> readyz=200 unauth_post=401 auth_post=403(publish-denied) gateway_verified_stream=<usesKernel-true-stream> non_kern_stream=<usesKernel-false-stream> non_kern_svid=spiffe://<trustDomain>/stream/<usesKernel-false-stream> non_kern_gateway=<usesKernel-false-stream> non_kern_dns=refused non_kern_tcp=refused`.

4b. **Live S3 blob write and read-back proof (`POST /v1/publish`, N58a):** because `/readyz` reads only the PostgreSQL journal, prove EKS Pod Identity (`169.254.170.23:80` under Cilium `toEntities: [host]` TCP `80`), S3 Amazon Root CA TLS verification (`ConfigMap/kern-s3-roots`), `s3:PutObject` + KMS `GenerateDataKey*`, and `s3:GetObject` + KMS `Decrypt` by sending two identical `POST /v1/publish` calls from a temporary `restricted` probe pod (`b6-publish-probe` in `core`, holding `spiffe://<trustDomain>/core/b6-publish-probe` declared in `spec.core.publish.subjects`). The first call executes `S3Blobs::put` (`PUT` with `If-None-Match: *` -> `200`) and appends a `blob.veroeffentlicht` journal entry; the second call with identical bytes receives S3 `412 Precondition Failed` and forces `S3Blobs::put` to execute `S3Blobs::get` (`GET` + KMS `Decrypt` + SHA-256 verification of the read-back bytes inside `kernel-node`). The subshell `EXIT` trap removes all temporary probe objects (never widening the chart's standing policies):

```sh
(
  set -euo pipefail
  I="<installation>"; R="<region>"
  BUCKET=$(cd infra/datenbank && INSTALLATION=$I terragrunt output -json kern_blobs | jq -er '.bucket')
  REGISTRY=$(cd infra/cell && INSTALLATION=$I terragrunt output -raw registry)
  HELPER_IMG=$(kubectl --context "$I" -n core get deploy nexus-kernel-node -o jsonpath='{.spec.template.spec.initContainers[?(@.name=="svid-first")].image}')
  test -n "$HELPER_IMG"
  PY_IMG="$REGISTRY/spiegel/docker.io/library/python:3.14.10-alpine3.24@sha256:5862d971d1f0ae26b258cefa4e893556b1d3aba81bd2ff30888704ad378bab67"
  cleanup() {
    rc=$?
    kubectl --context "$I" -n core delete pod b6-publish-probe --ignore-not-found >/dev/null || true
    kubectl --context "$I" -n core delete configmap b6-publish-probe-helper --ignore-not-found >/dev/null || true
    kubectl --context "$I" -n core delete networkpolicy b6-publish-probe-egress b6-publish-probe-ingress --ignore-not-found >/dev/null || true
    kubectl --context "$I" delete clusterspiffeid b6-publish-probe --ignore-not-found >/dev/null || true
    exit "$rc"
  }
  trap cleanup EXIT

  BEFORE=$(aws s3api list-objects-v2 --region "$R" --bucket "$BUCKET" --query 'length(Contents || `[]`)' --output text)
  case "$BEFORE" in ""|*[!0-9]*) printf 'unexpected S3 BEFORE count: %s\n' "$BEFORE" >&2; exit 1 ;; esac
  cat <<'YAML' | sed "s#__HELPER_IMG__#$HELPER_IMG#g; s#__PY_IMG__#$PY_IMG#g" | kubectl --context "$I" apply -f -
apiVersion: spire.spiffe.io/v1alpha1
kind: ClusterSPIFFEID
metadata:
  name: b6-publish-probe
spec:
  spiffeIDTemplate: "spiffe://{{ .TrustDomain }}/core/b6-publish-probe"
  namespaceSelector:
    matchLabels: {kubernetes.io/metadata.name: core}
  podSelector:
    matchLabels: {app: b6-publish-probe}
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: b6-publish-probe-helper
  namespace: core
data:
  helper.conf: |
    agent_address = "/spiffe-workload-api/spire-agent.sock"
    cert_dir = "/var/run/svid"
    svid_file_name = "svid.pem"
    svid_key_file_name = "svid_key.pem"
    svid_bundle_file_name = "svid_bundle.pem"
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: b6-publish-probe-egress
  namespace: core
spec:
  podSelector: {matchLabels: {app: b6-publish-probe}}
  policyTypes: [Egress]
  egress:
    - to: [{podSelector: {matchLabels: {app.kubernetes.io/name: nexus-kernel, app.kubernetes.io/component: node}}}]
      ports: [{protocol: TCP, port: 8443}]
    - to: [{namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: kube-system}}, podSelector: {matchLabels: {k8s-app: kube-dns}}}]
      ports: [{protocol: UDP, port: 53}, {protocol: TCP, port: 53}]
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: b6-publish-probe-ingress
  namespace: core
spec:
  podSelector: {matchLabels: {app.kubernetes.io/name: nexus-kernel, app.kubernetes.io/component: node}}
  policyTypes: [Ingress]
  ingress:
    - from: [{podSelector: {matchLabels: {app: b6-publish-probe}}}]
      ports: [{protocol: TCP, port: 8443}]
---
apiVersion: v1
kind: Pod
metadata:
  name: b6-publish-probe
  namespace: core
  labels: {app: b6-publish-probe}
spec:
  restartPolicy: OnFailure
  automountServiceAccountToken: false
  securityContext: {runAsNonRoot: true, runAsUser: 65532, runAsGroup: 65532, fsGroup: 65532, seccompProfile: {type: RuntimeDefault}}
  initContainers:
    - name: svid-first
      image: __HELPER_IMG__
      command: ["/spiffe-helper", "-config", "/etc/spiffe-helper/helper.conf", "-daemon-mode=false"]
      securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: [ALL]}}
      volumeMounts:
        - {name: workload-api, mountPath: /spiffe-workload-api, readOnly: true}
        - {name: helper-cfg, mountPath: /etc/spiffe-helper, readOnly: true}
        - {name: svid, mountPath: /var/run/svid}
  containers:
    - name: probe
      image: __PY_IMG__
      command:
        - python3
        - -c
        - |
          import base64, hashlib, json, ssl, time, urllib.request
          payload = f"b6-s3-probe-{int(time.time())}\n".encode()
          want_hex = hashlib.sha256(payload).hexdigest()
          want = f"sha256:{want_hex}"
          body = json.dumps({"bytes": base64.b64encode(payload).decode()}).encode()
          ctx = ssl.create_default_context(cafile="/var/run/svid/svid_bundle.pem")
          ctx.minimum_version = ssl.TLSVersion.TLSv1_3
          ctx.load_cert_chain("/var/run/svid/svid.pem", "/var/run/svid/svid_key.pem")
          url = "https://nexus-kernel-node.core.svc.cluster.local:8443/v1/publish"
          for attempt in (1, 2):
              req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
              with urllib.request.urlopen(req, context=ctx, timeout=15) as resp:
                  assert resp.status == 200, (attempt, resp.status)
                  got = json.loads(resp.read().decode())["digest"]
                  assert got == want, (attempt, got, want)
          print(want_hex, len(payload))
      securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: [ALL]}}
      volumeMounts:
        - {name: svid, mountPath: /var/run/svid, readOnly: true}
  volumes:
    - {name: workload-api, csi: {driver: csi.spiffe.io, readOnly: true}}
    - {name: helper-cfg, configMap: {name: b6-publish-probe-helper}}
    - {name: svid, emptyDir: {medium: Memory, sizeLimit: 1Mi}}
YAML

  if ! kubectl --context "$I" -n core wait pod/b6-publish-probe --for=jsonpath='{.status.phase}'=Succeeded --timeout=180s; then
    kubectl --context "$I" -n core get pod b6-publish-probe -o wide >&2 || true
    kubectl --context "$I" -n core logs b6-publish-probe -c svid-first --tail=50 >&2 || true
    kubectl --context "$I" -n core logs b6-publish-probe -c probe --tail=50 >&2 || true
    exit 1
  fi
  OUT=$(kubectl --context "$I" -n core logs b6-publish-probe -c probe)
  read -r HEX LEN <<< "$OUT"
  test -n "$HEX" && test -n "$LEN"
  AFTER=$(aws s3api list-objects-v2 --region "$R" --bucket "$BUCKET" --query 'length(Contents || `[]`)' --output text)
  case "$AFTER" in ""|*[!0-9]*) printf 'unexpected S3 AFTER count: %s\n' "$AFTER" >&2; exit 1 ;; esac
  test "$AFTER" -eq "$((BEFORE + 1))"
  aws s3api head-object --region "$R" --bucket "$BUCKET" --key "$HEX" --query '[ServerSideEncryption,ContentLength]' --output text
  printf 'publish_ok count=%s->%s key=%s bytes=%s\n' "$BEFORE" "$AFTER" "$HEX" "$LEN"
)
```

Expected output (the last line `publish_ok …` is the only success signal): `aws:kms <bytes>` followed by `publish_ok count=<N>-><N+1> key=<64-hex> bytes=<bytes>` (the bucket may already hold objects before the test publish; `0->1` is an example on an empty bucket).

**Probe reviewing accounts (required for `4c` and `4d` under host chart `>= 0.1.18` default Gate bundle):** on a headless probe, create two invented non-admin reviewing accounts (`pruefer-eins`, `pruefer-zwei`, emails `@example.invalid`, random unused passwords via `openssl rand`) using the probe's `zentrale/forgejo-bau-admin` token and grant each `write` collaborator access on `<owner>/<repository>` (required by Forgejo for official `APPROVED` reviews; they are not added to team `deklaration`, so they cannot merge to `main`; requires the A6.3 port-forward `kubectl --context "$I" -n zentrale port-forward --address 127.0.0.1 service/forgejo 8444:8444`):

```sh
(
  set -euo pipefail
  I="<installation>"; REPO="<owner>/<repository>"
  WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT
  CA="$WORK/forgejo-ca.crt"
  kubectl --context "$I" -n zentrale get secret forgejo-tls -o jsonpath='{.data.ca\.crt}' | base64 -d > "$CA"
  umask 077
  printf 'Authorization: token %s\n' \
    "$(kubectl --context "$I" -n zentrale get secret forgejo-bau-admin -o jsonpath='{.data.token}' | base64 -d | tr -d '\r\n')" \
    > "$WORK/admin.hdr"
  fadmin() {
    curl -sSf --cacert "$CA" --resolve forgejo.zentrale.svc.cluster.local:8444:127.0.0.1 \
      -H "@$WORK/admin.hdr" -H 'Content-Type: application/json' "$@"
  }
  for u in pruefer-eins pruefer-zwei; do
    code=$(curl -s -o /dev/null -w '%{http_code}' --cacert "$CA" \
      --resolve forgejo.zentrale.svc.cluster.local:8444:127.0.0.1 \
      -H "@$WORK/admin.hdr" "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/users/$u")
    if [ "$code" = "404" ]; then
      PW=$(openssl rand -base64 24)
      fadmin -X POST \
        -d "$(jq -nc --arg u "$u" --arg e "${u}@example.invalid" --arg p "$PW" \
          '{username:$u,email:$e,password:$p,must_change_password:false,visibility:"private",send_notify:false}')" \
        "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/admin/users" >/dev/null
    elif [ "$code" != "200" ]; then
      printf 'unexpected HTTP %s checking user %s\n' "$code" "$u" >&2; exit 1
    fi
    fadmin -X PUT -d '{"permission":"write"}' \
      "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/collaborators/$u" >/dev/null
    printf 'reviewer_ready user=%s repo=%s permission=write\n' "$u" "$REPO"
  done
)
```

Expected output: two `reviewer_ready user=pruefer-eins|pruefer-zwei repo=<owner>/<repository> permission=write` lines. To submit official non-author `APPROVED` reviews on a declaration-repo PR (`PR="<prNumber>"`, authored by `<probeUser>`) — because Forgejo disables HTTP Basic Auth (`ENABLE_BASIC_AUTHENTICATION = false`) — mint a short-lived `write:repository` token per reviewer via Forgejo's pod CLI (matching A6.3 Form B; tokens live only inside `$WORK` with `umask 077` and are removed on exit):

```sh
(
  set -euo pipefail
  I="<installation>"; REPO="<owner>/<repository>"; PR="<prNumber>"
  WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT
  CA="$WORK/forgejo-ca.crt"
  kubectl --context "$I" -n zentrale get secret forgejo-tls -o jsonpath='{.data.ca\.crt}' | base64 -d > "$CA"
  umask 077
  for u in pruefer-eins pruefer-zwei; do
    TOK=$(kubectl --context "$I" -n zentrale exec deploy/forgejo -c forgejo -- \
      /app/gitea/forgejo-cli --config /etc/forgejo/app.ini admin user generate-access-token \
      --username "$u" --token-name "b6-review-$(openssl rand -hex 4)" --scopes write:repository --raw | tr -d '\r\n')
    printf 'Authorization: token %s\n' "$TOK" > "$WORK/$u.hdr"
    RESULT=$(curl -sSf --cacert "$CA" --resolve forgejo.zentrale.svc.cluster.local:8444:127.0.0.1 \
      -H "@$WORK/$u.hdr" -H 'Content-Type: application/json' -X POST \
      -d '{"event":"APPROVED","body":"probe peer review"}' \
      "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls/$PR/reviews" \
      | jq -er '"\(.state) official=\(.official)"')
    printf 'review_submitted pr=%s user=%s %s\n' "$PR" "$u" "$RESULT"
  done
)
```

Expected output: two `review_submitted pr=<prNumber> user=pruefer-eins|pruefer-zwei APPROVED official=true` lines (use a single reviewer for Class 0–2 PRs or both for Class 3 PRs).

4c. **Live AWS KMS Ed25519 signing proof (`#45`, requires pinned `nexus_v2@f029db9fb24acba94939d5f102b5b64f750a9443` on host chart `>= 0.1.42`, current `0.1.53`, or earlier `>= 1dc0962` on its matching host chart, and `spec.core.signer.kms: true`):** verify that `infra/datenbank` output `kern_signer.public_key_hex` equals the declared key in both `ConfigMap/nexus-cell-key-list` and `ConfigMap/core/nexus-kernel-trust-keys`, confirm `kernel-node` passes `/readyz` 200 and `kernel-node check`, and exercise both a real `POST /v1/gate` (`aenderung.entschieden`) signature and a real `POST /v1/checkpoint` (`note`) signature verified strictly against the raw 32-byte Ed25519 public key from `ConfigMap/<controllerNs>/nexus-cell-key-list` (requires Python `cryptography` locally):

```sh
(
  set -euo pipefail
  I="<installation>"; R="<region>"; CTRL_NS="<controllerNs>"
  SIGNER=$(cd infra/datenbank && INSTALLATION=$I terragrunt output -json kern_signer)
  KEY_ARN=$(printf '%s' "$SIGNER" | jq -er '.key_arn')
  PUB_HEX=$(printf '%s' "$SIGNER" | jq -er '.public_key_hex')
  # Confirm declared active signing key reached BOTH workspace-controller's key list and kernel-node's input.json identically.
  NODE_INPUT=$(kubectl --context "$I" -n core get cm nexus-kernel-input -o jsonpath='{.data.input\.json}')
  NODE_KEY_ID=$(printf '%s' "$NODE_INPUT" | jq -er '.key_service.key')
  CTRL_PUB=$(kubectl --context "$I" -n "$CTRL_NS" get cm nexus-cell-key-list -o jsonpath='{.data.key-list\.json}' \
    | jq -er --arg id "$NODE_KEY_ID" '.keys[] | select(.id == $id) | .public')
  NODE_PUB=$(printf '%s' "$NODE_INPUT" | jq -er --arg id "$NODE_KEY_ID" '.keys.list.keys[] | select(.id == $id) | .public')
  NODE_SVC_KEY=$(printf '%s' "$NODE_INPUT" | jq -er '.key_service.service_key')
  test "$PUB_HEX" = "$CTRL_PUB"
  test "$PUB_HEX" = "$NODE_PUB"
  test "$KEY_ARN" = "$NODE_SVC_KEY"
  # Confirm KMS key spec, usage, and state (the Pod Identity kms:Sign grant is proven by the live gate/checkpoint calls below).
  KMS_META=$(aws kms describe-key --region "$R" --key-id "$KEY_ARN" \
    --query '[KeyMetadata.KeySpec,KeyMetadata.KeyUsage,KeyMetadata.KeyState]' --output text)
  read -r KMS_SPEC KMS_USAGE KMS_STATE <<< "$KMS_META"
  test "$KMS_SPEC" = "ECC_NIST_EDWARDS25519"
  test "$KMS_USAGE" = "SIGN_VERIFY"
  test "$KMS_STATE" = "Enabled"
  i=0; until kubectl --context "$I" -n core get deploy nexus-kernel-node >/dev/null 2>&1; do i=$((i + 1)); [ "$i" -lt 150 ] || { echo "timed out waiting for deploy/nexus-kernel-node" >&2; exit 1; }; sleep 2; done
  kubectl --context "$I" -n core wait deploy/nexus-kernel-node --for=condition=Available --timeout=300s
  kubectl --context "$I" -n core exec deploy/nexus-kernel-node -c node -- /usr/local/bin/kernel-node check
  printf 'kms_signer_wired key_id=%s key_arn=%s public=%s\n' "$NODE_KEY_ID" "$KEY_ARN" "$PUB_HEX"
)
```

Next, capture and strictly verify a live KMS-signed `POST /v1/gate` (`aenderung.entschieden`, Ed25519 signature over the raw 32-byte `digest`) receipt AND a live KMS-signed `POST /v1/checkpoint` (`note`, C2SP signed note carrying the 4-byte key hash `sha256(origin + "\n\x01" + pub_bytes)[:4]` and 64-byte Ed25519 signature over the 4-line note body) receipt against `ConfigMap/<controllerNs>/nexus-cell-key-list`. The block below grants temporary `restricted` pod `b6-kms-probe` in `core` its SPIFFE SVID (`spiffe://<trustDomain>/core/b6-kms-probe`, declared under `spec.core.operatorCalls` with `{call: gate, objectType: pin}` and `{call: checkpoint}`), captures both JSON receipts, cleans up all temporary cluster objects on `EXIT`, and verifies both signatures strictly against the full key list (matching `ed25519`, `kinds`, `from`/`until` validity window, canonical `y < p` and non-small-order `A`/`R` points, and RFC 8032 §5.1.7 canonical `S < L`). To verify pre-captured JSON files instead of launching `b6-kms-probe`, export **both** `GATE_RECEIPT_FILE` and `CHECKPOINT_RECEIPT_FILE` (and optionally `GATE_TIME_MS` in epoch milliseconds to enforce `from`/`until` on the gate receipt as well) before running the subshell:

```sh
(
  set -euo pipefail
  I="<installation>"; CTRL_NS="<controllerNs>"
  if [ "${GATE_RECEIPT_FILE:+1}" != "${CHECKPOINT_RECEIPT_FILE:+1}" ]; then
    echo "set both GATE_RECEIPT_FILE and CHECKPOINT_RECEIPT_FILE, or neither" >&2
    exit 1
  fi

  WORK=$(mktemp -d)
  chmod 700 "$WORK"
  SPAWNED_PROBE=0
  cleanup() {
    rc=$?
    if [ "$SPAWNED_PROBE" -eq 1 ]; then
      kubectl --context "$I" -n core delete pod b6-kms-probe --ignore-not-found >/dev/null || true
      kubectl --context "$I" -n core delete configmap b6-kms-probe-helper --ignore-not-found >/dev/null || true
      kubectl --context "$I" -n core delete networkpolicy b6-kms-probe-egress b6-kms-probe-ingress --ignore-not-found >/dev/null || true
      kubectl --context "$I" delete clusterspiffeid b6-kms-probe --ignore-not-found >/dev/null || true
    fi
    rm -rf "$WORK"
    exit "$rc"
  }
  trap cleanup EXIT

  kubectl --context "$I" -n "$CTRL_NS" get cm nexus-cell-key-list -o jsonpath='{.data.key-list\.json}' > "$WORK/key-list.json"
  test -s "$WORK/key-list.json"

  GATE_JSON="${GATE_RECEIPT_FILE:-$WORK/gate.json}"
  CKPT_JSON="${CHECKPOINT_RECEIPT_FILE:-$WORK/checkpoint.json}"
  ACTIVE_KEY_ID=""
  GATE_AT_MS="${GATE_TIME_MS:-}"

  if [ -z "${GATE_RECEIPT_FILE:-}" ]; then
    SPAWNED_PROBE=1
    NODE_INPUT=$(kubectl --context "$I" -n core get cm nexus-kernel-input -o jsonpath='{.data.input\.json}')
    ACTIVE_KEY_ID=$(printf '%s' "$NODE_INPUT" | jq -er '.key_service.key')
    FACTORY=$(printf '%s' "$NODE_INPUT" | jq -er '.origin | split("/")[1]')
    REGISTRY=$(cd infra/cell && INSTALLATION=$I terragrunt output -raw registry)
    HELPER_IMG=$(kubectl --context "$I" -n core get deploy nexus-kernel-node -o jsonpath='{.spec.template.spec.initContainers[?(@.name=="svid-first")].image}')
    test -n "$HELPER_IMG"
    PY_IMG="$REGISTRY/spiegel/docker.io/library/python:3.14.10-alpine3.24@sha256:5862d971d1f0ae26b258cefa4e893556b1d3aba81bd2ff30888704ad378bab67"
    cat <<'YAML' | sed "s#__HELPER_IMG__#$HELPER_IMG#g; s#__PY_IMG__#$PY_IMG#g; s#__FACTORY__#$FACTORY#g" | kubectl --context "$I" apply -f - >/dev/null
apiVersion: spire.spiffe.io/v1alpha1
kind: ClusterSPIFFEID
metadata:
  name: b6-kms-probe
spec:
  spiffeIDTemplate: "spiffe://{{ .TrustDomain }}/core/b6-kms-probe"
  namespaceSelector:
    matchLabels: {kubernetes.io/metadata.name: core}
  podSelector:
    matchLabels: {app: b6-kms-probe}
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: b6-kms-probe-helper
  namespace: core
data:
  helper.conf: |
    agent_address = "/spiffe-workload-api/spire-agent.sock"
    cert_dir = "/var/run/svid"
    svid_file_name = "svid.pem"
    svid_key_file_name = "svid_key.pem"
    svid_bundle_file_name = "svid_bundle.pem"
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: b6-kms-probe-egress
  namespace: core
spec:
  podSelector: {matchLabels: {app: b6-kms-probe}}
  policyTypes: [Egress]
  egress:
    - to: [{podSelector: {matchLabels: {app.kubernetes.io/name: nexus-kernel, app.kubernetes.io/component: node}}}]
      ports: [{protocol: TCP, port: 8443}]
    - to: [{namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: kube-system}}, podSelector: {matchLabels: {k8s-app: kube-dns}}}]
      ports: [{protocol: UDP, port: 53}, {protocol: TCP, port: 53}]
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: b6-kms-probe-ingress
  namespace: core
spec:
  podSelector: {matchLabels: {app.kubernetes.io/name: nexus-kernel, app.kubernetes.io/component: node}}
  policyTypes: [Ingress]
  ingress:
    - from: [{podSelector: {matchLabels: {app: b6-kms-probe}}}]
      ports: [{protocol: TCP, port: 8443}]
---
apiVersion: v1
kind: Pod
metadata:
  name: b6-kms-probe
  namespace: core
  labels: {app: b6-kms-probe}
spec:
  restartPolicy: OnFailure
  automountServiceAccountToken: false
  securityContext: {runAsNonRoot: true, runAsUser: 65532, runAsGroup: 65532, fsGroup: 65532, seccompProfile: {type: RuntimeDefault}}
  initContainers:
    - name: svid-first
      image: __HELPER_IMG__
      command: ["/spiffe-helper", "-config", "/etc/spiffe-helper/helper.conf", "-daemon-mode=false"]
      securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: [ALL]}}
      volumeMounts:
        - {name: workload-api, mountPath: /spiffe-workload-api, readOnly: true}
        - {name: helper-cfg, mountPath: /etc/spiffe-helper, readOnly: true}
        - {name: svid, mountPath: /var/run/svid}
  containers:
    - name: probe
      image: __PY_IMG__
      env:
        - {name: FACTORY, value: "__FACTORY__"}
      command:
        - python3
        - -B
        - -c
        - |
          import json, os, ssl, time, urllib.request
          ctx = ssl.create_default_context(cafile="/var/run/svid/svid_bundle.pem")
          ctx.minimum_version = ssl.TLSVersion.TLSv1_3
          ctx.load_cert_chain("/var/run/svid/svid.pem", "/var/run/svid/svid_key.pem")
          base = "https://nexus-kernel-node.core.svc.cluster.local:8443"
          def post(path, payload):
              req = urllib.request.Request(base + path, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
              with urllib.request.urlopen(req, context=ctx, timeout=15) as r:
                  assert r.status == 200, (path, r.status)
                  return json.loads(r.read().decode("utf-8"))
          now_ms = int(time.time() * 1000)
          gate = post("/v1/gate", {
              "kind": "pin",
              "factory": os.environ["FACTORY"],
              "stream": "probe",
              "task": "betrieb/kms-probe",
              "objects": ["probe/kms-verify"],
              "body": {"probe": "kms-verify"},
              "time": now_ms,
          })
          ckpt = post("/v1/checkpoint", {})
          print(json.dumps({"gate_time_ms": now_ms, "gate": gate, "checkpoint": ckpt}))
      securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: [ALL]}}
      volumeMounts:
        - {name: svid, mountPath: /var/run/svid, readOnly: true}
  volumes:
    - {name: workload-api, csi: {driver: csi.spiffe.io, readOnly: true}}
    - {name: helper-cfg, configMap: {name: b6-kms-probe-helper}}
    - {name: svid, emptyDir: {medium: Memory, sizeLimit: 1Mi}}
YAML
    i=0; until kubectl --context "$I" -n core get pod b6-kms-probe >/dev/null 2>&1; do i=$((i + 1)); [ "$i" -lt 60 ] || { echo "timed out waiting for pod/b6-kms-probe" >&2; exit 1; }; sleep 2; done
    if ! kubectl --context "$I" -n core wait pod/b6-kms-probe --for=jsonpath='{.status.phase}'=Succeeded --timeout=180s; then
      kubectl --context "$I" -n core get pod b6-kms-probe -o wide >&2 || true
      kubectl --context "$I" -n core logs b6-kms-probe -c svid-first --tail=50 >&2 || true
      kubectl --context "$I" -n core logs b6-kms-probe -c probe --tail=50 >&2 || true
      exit 1
    fi
    kubectl --context "$I" -n core logs b6-kms-probe -c probe > "$WORK/receipts.json"
    GATE_AT_MS=$(jq -er '.gate_time_ms' "$WORK/receipts.json")
    jq -e '.gate' "$WORK/receipts.json" > "$GATE_JSON"
    jq -e '.checkpoint' "$WORK/receipts.json" > "$CKPT_JSON"
  fi

  python3 - "$WORK/key-list.json" "$ACTIVE_KEY_ID" "$GATE_AT_MS" "$GATE_JSON" "$CKPT_JSON" <<'PY'
import base64, datetime, hashlib, json, re, sys
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

ED25519_P = (1 << 255) - 19
ED25519_L = 2**252 + 27742317777372353535851937790883648493
# All 8 Ed25519 torsion points share exactly these 5 y coordinates (order 1, 2, 4, 8).
Y8 = int.from_bytes(bytes.fromhex("26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05"), "little")
SMALL_ORDER_Y = {0, 1, ED25519_P - 1, Y8, ED25519_P - Y8}

def parse_rfc3339_ms(s, label):
    if not isinstance(s, str) or not s.endswith("Z"):
        raise SystemExit(f"{label}: expected RFC 3339 Z timestamp, got {s!r}")
    dt = datetime.datetime.fromisoformat(s[:-1] + "+00:00")
    return int(round(dt.timestamp() * 1000))

def check_point(pt, label):
    y = int.from_bytes(pt, "little") & ((1 << 255) - 1)
    if y >= ED25519_P or y in SMALL_ORDER_Y:
        raise SystemExit(f"{label}: non-canonical or small-order Ed25519 point")

def check_sig_shape(sig_bytes, label):
    if len(sig_bytes) != 64:
        raise SystemExit(f"{label}: expected 64-byte Ed25519 signature, got {len(sig_bytes)}")
    check_point(sig_bytes[:32], f"{label} R")
    if int.from_bytes(sig_bytes[32:], "little") >= ED25519_L:
        raise SystemExit(f"{label}: non-canonical Ed25519 S scalar")

def verify_with_key(k, sig_bytes, msg_bytes):
    try:
        k["pub_key"].verify(sig_bytes, msg_bytes)
        return True
    except InvalidSignature:
        return False

def counts_at(k, at_ms):
    return k["from_ms"] <= at_ms and (k["until_ms"] is None or at_ms < k["until_ms"])

key_list_path, active_key_id, gate_at_s, gate_path, ckpt_path = sys.argv[1:6]
gate_at_ms = int(gate_at_s) if gate_at_s else None

raw_keys = json.load(open(key_list_path, encoding="utf-8")).get("keys")
if not isinstance(raw_keys, list) or not raw_keys:
    raise SystemExit("nexus-cell-key-list contains no keys")
keys, seen_ids = [], set()
for entry in raw_keys:
    kid = entry.get("id", "")
    if not isinstance(kid, str) or not kid or kid in seen_ids:
        raise SystemExit(f"invalid or duplicate key id: {kid!r}")
    seen_ids.add(kid)
    if entry.get("scheme") != "ed25519":
        continue
    pub_hex = entry.get("public", "")
    if not (isinstance(pub_hex, str) and re.fullmatch(r"[0-9a-f]{64}", pub_hex)):
        raise SystemExit(f"key {kid!r}: invalid public key hex: {pub_hex!r}")
    pub_bytes = bytes.fromhex(pub_hex)
    check_point(pub_bytes, f"key {kid!r} public")
    from_ms = parse_rfc3339_ms(entry.get("from"), f"key {kid!r} from")
    until_ms = parse_rfc3339_ms(entry["until"], f"key {kid!r} until") if "until" in entry else None
    if until_ms is not None and until_ms <= from_ms:
        raise SystemExit(f"key {kid!r}: until <= from")
    keys.append({
        "id": kid,
        "public": pub_hex,
        "pub_bytes": pub_bytes,
        "pub_key": Ed25519PublicKey.from_public_bytes(pub_bytes),
        "kinds": set(entry.get("kinds") or []),
        "from_ms": from_ms,
        "until_ms": until_ms,
    })

if active_key_id:
    active = [k for k in keys if k["id"] == active_key_id]
    if len(active) != 1:
        raise SystemExit(f"active signing key {active_key_id!r} not found in nexus-cell-key-list")
    candidates = active
else:
    candidates = keys

# 1. POST /v1/gate (aenderung.entschieden): Ed25519 over raw 32-byte digest.
gate = json.load(open(gate_path, encoding="utf-8"))
gate_digest = gate.get("digest", "")
gate_sig_hex = gate.get("sig", "")
if not (isinstance(gate_digest, str) and gate_digest.startswith("sha256:") and re.fullmatch(r"[0-9a-f]{64}", gate_digest[7:])):
    raise SystemExit(f"gate receipt missing sha256:<64-hex> digest: {gate_digest!r}")
if not (isinstance(gate_sig_hex, str) and re.fullmatch(r"[0-9a-f]{128}", gate_sig_hex)):
    raise SystemExit(f"gate receipt missing 128-hex Ed25519 sig: {gate_sig_hex!r}")
gate_sig = bytes.fromhex(gate_sig_hex)
check_sig_shape(gate_sig, "gate")
gate_msg = bytes.fromhex(gate_digest[7:])
gate_key = next((
    k for k in candidates
    if "gate" in k["kinds"]
    and (gate_at_ms is None or counts_at(k, gate_at_ms))
    and verify_with_key(k, gate_sig, gate_msg)
), None)
if gate_key is None:
    raise SystemExit("gate signature did not verify under any eligible ed25519 gate key in nexus-cell-key-list")

# 2. POST /v1/checkpoint (C2SP signed-note): 4-line body + "\n\n— <origin> <b64(4-byte hash || 64-byte sig)>\n".
ckpt = json.load(open(ckpt_path, encoding="utf-8"))
note = ckpt.get("note", "")
if not isinstance(note, str) or "\n\n" not in note:
    raise SystemExit("checkpoint receipt missing C2SP signed note")
body_part, sig_part = note.split("\n\n", 1)
body_lines = body_part.split("\n")
if len(body_lines) != 4:
    raise SystemExit(f"expected 4-line checkpoint body, got {len(body_lines)}")
origin, size_s, root_b64, time_s = body_lines
if not (size_s.isdigit() and time_s.isdigit()):
    raise SystemExit(f"invalid checkpoint size/time: {size_s!r}, {time_s!r}")
ckpt_time_ms = int(time_s)
if len(base64.b64decode(root_b64, validate=True)) != 32:
    raise SystemExit("checkpoint Merkle root is not 32 bytes")
if not sig_part.endswith("\n") or "\n" in sig_part[:-1]:
    raise SystemExit(f"unexpected checkpoint signature section: {sig_part!r}")
sig_line = sig_part[:-1]
prefix = f"\u2014 {origin} "
if not sig_line.startswith(prefix):
    raise SystemExit(f"checkpoint signature line missing prefix {prefix!r}: {sig_line!r}")
sig_raw = base64.b64decode(sig_line[len(prefix):], validate=True)
if len(sig_raw) != 68:
    raise SystemExit(f"expected 68-byte C2SP signature payload (4-byte hash + 64-byte sig), got {len(sig_raw)}")
ckpt_sig = sig_raw[4:]
check_sig_shape(ckpt_sig, "checkpoint")
ckpt_msg = (body_part + "\n").encode("utf-8")
ckpt_key = next((
    k for k in candidates
    if "checkpoint" in k["kinds"]
    and counts_at(k, ckpt_time_ms)
    and hashlib.sha256(origin.encode("utf-8") + b"\n\x01" + k["pub_bytes"]).digest()[:4] == sig_raw[:4]
    and verify_with_key(k, ckpt_sig, ckpt_msg)
), None)
if ckpt_key is None:
    raise SystemExit("checkpoint C2SP signature did not verify under any eligible ed25519 checkpoint key in nexus-cell-key-list")

print(f"kms_receipts_verified gate_key={gate_key['id']} checkpoint_key={ckpt_key['id']} public={ckpt_key['public']} gate_digest={gate_digest} checkpoint_origin={origin} checkpoint_size={size_s}")
PY
)
```

Expected output: `kms_receipts_verified gate_key=<id> checkpoint_key=<id> public=<64-hex> gate_digest=sha256:<64-hex> checkpoint_origin=<trustDomain>/<factory>/journal checkpoint_size=<n>`, and zero Secrets in `core` hold a signing key (`kubectl --context <installation> -n core get secret -o name` lists only `kern-db-ca`, `kern-migration-db`, `kern-node-db`, `forge-token`, `kern-views-key`, `kern-subject-hmac-keys` (plus `kern-adapter-assertion-keys` when `kind: schema-pg-rds` is declared)). **Default Gate bundle note (host chart `>= 0.1.18`):** `Application/kernel` renders the default D21 + W2 + W1 Gate bundle instead of `rules: []` — enforcing `code-peer-approvals` (**1 non-author approval** for Class 0–2 PRs such as `streams/<name>.yaml` or `kernel/enterprise.generated.yaml`, and **2 non-author approvals from two distinct reviewing accounts** for Class 3 PRs touching `installation.yaml`, `tombstones.yaml`, or `enterprise/*`) plus `authority-no-grant` (`evidenz.befugnis.principle == 0 && (evidenz.befugnis.grant == 0 || evidenz.code.approved >= 2)` — principle violations never pass, and authority grants require at least two non-author approvals, nexus-workspaces issue 119). A declaration-repo PR evaluated by `workspace-controller` that changes `installation.yaml` therefore needs **two distinct non-author reviewing accounts** to pass (`open: true`), whereas a Stream PR (`streams/<name>.yaml`) needs **one non-author reviewing account** (both passing and refused `POST /v1/gate` decisions return a KMS-signed `aenderung.entschieden` receipt).

4d. **Exporting `valuesObject` for `bind` check 9 / E2E Property 6 and live multi-source `kernel/enterprise.generated.yaml` proof (`#46`, requires pinned `nexus_v2@f029db9fb24acba94939d5f102b5b64f750a9443` chart `0.2.17` / image `0.2.17-f029db9`):** `Application/kernel` reads optional `$declaration/kernel/enterprise.generated.yaml` from `spec.sources[0]` (`git.declarationRepo` at `main`, `ignoreMissingValueFiles: true`) beneath `spec.sources[1].helm.valuesObject`. Export the live installation `valuesObject` (strictly non-secret values; Secrets are named only) to a standalone file outside `git.declarationRepo` for offline `bind` check 9 and E2E Property 6 `checksum/input` recomputation:

```sh
# Live cluster export (outside git.declarationRepo):
kubectl --context "<installation>" -n argocd get application kernel \
  -o jsonpath='{.spec.sources[1].helm.valuesObject}' | jq -S . > /tmp/kernel-values-object.json
```

To prove `#46` live on AWS: merge a PR updating `kernel/enterprise.generated.yaml` (paired with `enterprise/<enterprise>.yaml` — note that under host chart `>= 0.1.18`'s default Gate bundle, `enterprise/*` is Class 3 and requires two distinct non-author approvals, while a `kernel/enterprise.generated.yaml`-only change is Class 2 and requires one) onto `main` of `git.declarationRepo`, wait for `Application/kernel` to reconcile `status.sync.revisions[0]` to the merged commit and roll `Deployment/nexus-kernel-node` to `Available` (`/readyz` 200), then verify that `ConfigMap/nexus-kernel-input` carries `authority_repository == <declarationRepo>`, the merged enterprise `declarations.calls`, AND the installation `installationCalls` (zero clobber), and that recomputing `helm template` of the pinned `nexus-kernel` chart at `core.kernelChart.digest` with `-f <checked-out>/kernel/enterprise.generated.yaml -f /tmp/kernel-values-object.json` yields an `input.json` whose SHA-256 equals the running `nexus-kernel-node` pod's `checksum/input` annotation (`E2E` Property 6):

```sh
(
  set -euo pipefail
  I="<installation>"; EXPECTED_DECL_REPO="<owner/repo>"; EXPECTED_REV="<merged-commit-sha>"
  KERNEL_CHART_DIR="<kernelDir>/kernel/deploy"   # checked out at exact pinned commit f029db9fb24acba94939d5f102b5b64f750a9443
  DECL_REPO_DIR="<declRepoClone>"                # local clone with $EXPECTED_REV fetched
  TOOLCHAIN=$(python3 tools/toolchain/fetch.py --dir)
  export PATH="$TOOLCHAIN/bin:$PATH"
  WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT

  REV0=$(kubectl --context "$I" -n argocd get application kernel -o jsonpath='{.status.sync.revisions[0]}')
  STATUS=$(kubectl --context "$I" -n argocd get application kernel -o jsonpath='{.status.sync.status}/{.status.health.status}')
  test "$REV0" = "$EXPECTED_REV"
  test "$STATUS" = "Synced/Healthy"
  kubectl --context "$I" -n core rollout status deploy/nexus-kernel-node --timeout=300s
  kubectl --context "$I" -n core exec deploy/nexus-kernel-node -c node -- /usr/local/bin/kernel-node check

  # Export live Layer-2 valuesObject and check out Layer-1 kernel/enterprise.generated.yaml at $REV0.
  kubectl --context "$I" -n argocd get application kernel \
    -o jsonpath='{.spec.sources[1].helm.valuesObject}' | jq -S . > "$WORK/valuesObject.json"
  git -C "$DECL_REPO_DIR" show "$REV0:kernel/enterprise.generated.yaml" > "$WORK/enterprise.generated.yaml"

  # E2E Property 6 recomputation: helm template with Layer 1 before Layer 2 must reproduce pod checksum/input byte-for-byte.
  RECOMPUTED_SUM=$(helm template nexus-kernel --namespace core "$KERNEL_CHART_DIR" \
    -f "$WORK/enterprise.generated.yaml" -f "$WORK/valuesObject.json" \
    | python3 -c 'import hashlib, sys, yaml; docs = [d for d in yaml.safe_load_all(sys.stdin) if isinstance(d, dict) and d.get("kind") == "ConfigMap" and d["metadata"]["name"] == "nexus-kernel-input"]; assert len(docs) == 1; print(hashlib.sha256(docs[0]["data"]["input.json"].encode("utf-8")).hexdigest())')
  POD_SUM=$(kubectl --context "$I" -n core get pod -l app.kubernetes.io/name=nexus-kernel,app.kubernetes.io/component=node \
    -o jsonpath='{.items[0].metadata.annotations.checksum/input}')
  test "$RECOMPUTED_SUM" = "$POD_SUM"

  # Verify merged input.json carries authority_repository, enterprise declarations.calls, and installation installationCalls.
  INPUT_JSON=$(kubectl --context "$I" -n core get cm nexus-kernel-input -o jsonpath='{.data.input\.json}')
  AUTH_REPO=$(printf '%s' "$INPUT_JSON" | jq -er '.authority_repository')
  test "$AUTH_REPO" = "$EXPECTED_DECL_REPO"
  python3 - "$WORK/enterprise.generated.yaml" "$WORK/valuesObject.json" "$INPUT_JSON" <<'PY'
import json, sys, yaml
ent_calls = (yaml.safe_load(open(sys.argv[1])) or {}).get("declarations", {}).get("calls", [])
inst_calls = json.load(open(sys.argv[2])).get("installationCalls", [])
live_calls = json.loads(sys.argv[3])["calls"]
for expected in ent_calls:
    assert expected in live_calls, f"missing enterprise call in live input.json: {expected}"
for expected in inst_calls:
    assert expected in live_calls, f"missing installation call in live input.json: {expected}"
assert len(live_calls) >= 7 + len(ent_calls) + len(inst_calls), len(live_calls)
PY
  printf 'kernel_enterprise_slot_ok rev=%s authority_repository=%s checksum=%s calls=%s\n' \
    "$REV0" "$AUTH_REPO" "$POD_SUM" "$(printf '%s' "$INPUT_JSON" | jq -er '.calls | length')"
)
```

**Live view-paging proof (`#71`, when `kernel/enterprise.generated.yaml` declares `declarations.views`):** verify `ConfigMap/core/nexus-kernel-input` carries `views_key == "/var/run/nexus/views-key/key"` and the declared view (`<viewName>`, e.g. `runs`), then run a temporary `restricted` pod (`b6-views-probe`) inside an active `usesKernel: true` Stream's virtual `default` namespace (matching the `4a` vCluster port-forward pattern so the synced pod holds `spiffe://<trustDomain>/stream/<stream>` at `/var/run/svid/`). The Stream must have `project` on a declared capability (via `streams.reads` or `declarations.calls`); if fewer than two visible runs exist yet in `<stream>`, pass `CAP_NAME="<capability>"` (and optional `BEGIN_INPUT_JSON='{}'` or explicit `CAP_VERSION="sha256:..."`) with a declared `start` row for `spiffe://<trustDomain>/stream/<stream>` in `declarations.authority.rows` so the probe opens the missing runs via `POST https://kernel.workspace.svc:8443/v1/begin` before paging `POST https://kernel.workspace.svc:8443/v1/views` with `limit: 1` (page 1 sealed `next` cursor -> page 2):

```sh
(
  set -euo pipefail
  I="<installation>"; STREAM="<usesKernel-true-stream>"; VIEW_NAME="<viewName>"
  # Optional when < 2 runs exist yet in $STREAM (requires a start row for spiffe://<trustDomain>/stream/$STREAM):
  CAP_NAME="${CAP_NAME:-}"; CAP_VERSION="${CAP_VERSION:-}"; BEGIN_INPUT_JSON="${BEGIN_INPUT_JSON:-{}}"

  INPUT_JSON=$(kubectl --context "$I" -n core get cm nexus-kernel-input -o jsonpath='{.data.input\.json}')
  printf '%s' "$INPUT_JSON" | jq -e --arg v "$VIEW_NAME" \
    '.views_key == "/var/run/nexus/views-key/key" and any(.views[]?; .view == $v)' >/dev/null
  FACTORY=$(printf '%s' "$INPUT_JSON" | jq -er '.factory // empty')
  if [ -z "$FACTORY" ]; then
    FACTORY=$(kubectl --context "$I" -n argocd get application kernel -o jsonpath='{.spec.sources[1].helm.valuesObject.factory}')
  fi
  test -n "$FACTORY"
  if [ -z "$CAP_VERSION" ]; then
    CAP_VERSION=$(printf '%s' "$INPUT_JSON" | python3 -c '
import hashlib, json, sys
inp = json.load(sys.stdin)
cap_name = sys.argv[1]
caps = inp.get("capabilities") or []
new_runs = inp.get("new_runs") or {}
if not cap_name and caps:
    cap_name = caps[0].get("name", "")
matches = [c for c in caps if c.get("name") == cap_name]
if len(matches) > 1 and cap_name in new_runs:
    matches = [c for c in matches if c.get("version") == new_runs[cap_name]]
if len(matches) == 1 and isinstance(matches[0].get("declaration"), dict):
    canon = json.dumps(matches[0]["declaration"], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    print("sha256:" + hashlib.sha256(canon).hexdigest())
' "$CAP_NAME")
  fi

  REGISTRY=$(cd infra/cell && INSTALLATION=$I terragrunt output -raw registry)
  HELPER_IMG=$(kubectl --context "$I" -n core get deploy nexus-kernel-node -o jsonpath='{.spec.template.spec.initContainers[?(@.name=="svid-first")].image}')
  test -n "$HELPER_IMG"
  PY_IMG="$REGISTRY/spiegel/docker.io/library/python:3.14.10-alpine3.24@sha256:5862d971d1f0ae26b258cefa4e893556b1d3aba81bd2ff30888704ad378bab67"
  LABEL_PREFIX=$(kubectl --context "$I" get ns "stream-$STREAM" -o json \
    | jq -er '[.metadata.labels | keys[] | select(endswith("/uses-kernel")) | sub("/uses-kernel$"; "")] | first')
  test "$(kubectl --context "$I" get ns "stream-$STREAM" -o json | jq -er --arg k "$LABEL_PREFIX/uses-kernel" '.metadata.labels[$k]')" = "true"

  WORK=$(mktemp -d); chmod 700 "$WORK"
  KC="$WORK/kc-$STREAM.yaml"; PF_PID=""
  cleanup() {
    rc=$?
    if [ -s "$KC" ]; then
      kubectl --kubeconfig="$KC" -n default delete pod b6-views-probe --ignore-not-found --request-timeout=15s >/dev/null 2>&1 || true
      kubectl --kubeconfig="$KC" -n default delete configmap b6-views-helper --ignore-not-found --request-timeout=15s >/dev/null 2>&1 || true
    fi
    [ -n "$PF_PID" ] && kill "$PF_PID" 2>/dev/null || true
    rm -rf "$WORK"
    exit "$rc"
  }
  trap cleanup EXIT

  PORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')
  kubectl --context "$I" -n "stream-$STREAM" port-forward --address 127.0.0.1 "service/vc-$STREAM" "$PORT:443" >"$WORK/pf.log" 2>&1 &
  PF_PID=$!
  python3 - "$PORT" <<'PY' || { cat "$WORK/pf.log" >&2; exit 1; }
import socket, sys, time
port = int(sys.argv[1])
end = time.time() + 20
while time.time() < end:
    try:
        with socket.create_connection(("127.0.0.1", port), 0.25):
            sys.exit(0)
    except OSError:
        time.sleep(0.2)
sys.exit(1)
PY
  (umask 077; kubectl --context "$I" -n "stream-$STREAM" get secret "vc-$STREAM-access" -o jsonpath='{.data.config}' | base64 -d > "$KC")
  CNAME=$(kubectl --kubeconfig="$KC" config view -o jsonpath='{.clusters[0].name}')
  kubectl --kubeconfig="$KC" config set-cluster "$CNAME" --server="https://127.0.0.1:$PORT" --tls-server-name="vc-$STREAM.stream-$STREAM.svc" >/dev/null

  kubectl --kubeconfig="$KC" -n default delete pod b6-views-probe --ignore-not-found >/dev/null
  python3 - "$HELPER_IMG" "$PY_IMG" "$LABEL_PREFIX" "$FACTORY" "$STREAM" "$VIEW_NAME" "$CAP_VERSION" "$BEGIN_INPUT_JSON" <<'PY' | kubectl --kubeconfig="$KC" -n default apply -f - >/dev/null
import json, sys
helper_img, py_img, label_prefix, factory, stream, view_name, cap_version, begin_input = sys.argv[1:9]
cm = {
    "apiVersion": "v1",
    "kind": "ConfigMap",
    "metadata": {"name": "b6-views-helper", "namespace": "default"},
    "data": {
        "helper.conf": (
            'agent_address = "/spiffe-workload-api/spire-agent.sock"\n'
            'cert_dir = "/var/run/svid"\n'
            'svid_file_name = "svid.pem"\n'
            'svid_key_file_name = "svid_key.pem"\n'
            'svid_bundle_file_name = "svid_bundle.pem"\n'
        )
    },
}
script = """
import json, os, ssl, time, urllib.request
view = os.environ["VIEW_NAME"]
factory = os.environ["FACTORY"]
stream = os.environ["STREAM_NAME"]
cap_version = os.environ["CAP_VERSION"]
begin_input = json.loads(os.environ["BEGIN_INPUT_JSON"])
ctx = ssl.create_default_context(cafile="/var/run/svid/svid_bundle.pem")
ctx.minimum_version = ssl.TLSVersion.TLSv1_3
ctx.load_cert_chain("/var/run/svid/svid.pem", "/var/run/svid/svid_key.pem")
def post(path, body):
    req = urllib.request.Request(
        f"https://kernel.workspace.svc:8443{path}",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, context=ctx, timeout=15) as r:
        assert r.status == 200, (path, r.status)
        return json.loads(r.read().decode("utf-8"))
existing = post("/v1/views", {"view": view, "limit": 2})
need = max(0, 2 - len(existing["items"]))
if need > 0:
    assert cap_version, f"fewer than 2 runs visible in view {view!r} and CAP_VERSION is empty"
    ts = int(time.time())
    for idx in range(1, need + 1):
        post("/v1/begin", {
            "factory": factory,
            "stream": stream,
            "run": f"b6-views-{ts}-{idx}",
            "capability_version": cap_version,
            "input": begin_input,
        })
p1 = post("/v1/views", {"view": view, "limit": 1})
assert len(p1["items"]) == 1 and isinstance(p1.get("next"), str) and p1["next"], p1
p2 = post("/v1/views", {"view": view, "limit": 1, "cursor": p1["next"]})
assert len(p2["items"]) == 1 and p2["items"][0] != p1["items"][0], (p1, p2)
c1, c2, ttl = p1["items"][0].get("chain"), p2["items"][0].get("chain"), p1["ttlMs"]
print(f"views_paging_ok view={view} page1={c1} page2={c2} ttlMs={ttl}")
""".strip()
pod = {
    "apiVersion": "v1",
    "kind": "Pod",
    "metadata": {"name": "b6-views-probe", "namespace": "default", "labels": {f"{label_prefix}/task": "b6-views-probe"}},
    "spec": {
        "restartPolicy": "Never",
        "terminationGracePeriodSeconds": 10,
        "automountServiceAccountToken": False,
        "securityContext": {"runAsNonRoot": True, "runAsUser": 65532, "runAsGroup": 65532, "fsGroup": 65532, "seccompProfile": {"type": "RuntimeDefault"}},
        "initContainers": [{
            "name": "svid-first",
            "image": helper_img,
            "command": ["/spiffe-helper", "-config", "/etc/spiffe-helper/helper.conf", "-daemon-mode=false"],
            "resources": {"requests": {"cpu": "20m", "memory": "32Mi", "ephemeral-storage": "32Mi"}, "limits": {"cpu": "100m", "memory": "64Mi", "ephemeral-storage": "64Mi"}},
            "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "runAsNonRoot": True, "runAsUser": 65532, "capabilities": {"drop": ["ALL"]}, "seccompProfile": {"type": "RuntimeDefault"}},
            "volumeMounts": [
                {"name": "workload-api", "mountPath": "/spiffe-workload-api", "readOnly": True},
                {"name": "helper-cfg", "mountPath": "/etc/spiffe-helper", "readOnly": True},
                {"name": "svid", "mountPath": "/var/run/svid"},
            ],
        }],
        "containers": [{
            "name": "probe",
            "image": py_img,
            "env": [
                {"name": "FACTORY", "value": factory},
                {"name": "STREAM_NAME", "value": stream},
                {"name": "VIEW_NAME", "value": view_name},
                {"name": "CAP_VERSION", "value": cap_version},
                {"name": "BEGIN_INPUT_JSON", "value": begin_input},
            ],
            "command": ["python3", "-B", "-c", script],
            "resources": {"requests": {"cpu": "20m", "memory": "64Mi", "ephemeral-storage": "32Mi"}, "limits": {"cpu": "200m", "memory": "128Mi", "ephemeral-storage": "64Mi"}},
            "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "runAsNonRoot": True, "runAsUser": 65532, "capabilities": {"drop": ["ALL"]}, "seccompProfile": {"type": "RuntimeDefault"}},
            "volumeMounts": [{"name": "svid", "mountPath": "/var/run/svid", "readOnly": True}],
        }],
        "volumes": [
            {"name": "workload-api", "csi": {"driver": "csi.spiffe.io", "readOnly": True}},
            {"name": "helper-cfg", "configMap": {"name": "b6-views-helper"}},
            {"name": "svid", "emptyDir": {"medium": "Memory", "sizeLimit": "1Mi"}},
        ],
    },
}
print(json.dumps({"apiVersion": "v1", "kind": "List", "items": [cm, pod]}))
PY

  i=0; until kubectl --kubeconfig="$KC" -n default get pod b6-views-probe >/dev/null 2>&1; do i=$((i + 1)); [ "$i" -lt 60 ] || { echo "timed out waiting for pod/b6-views-probe" >&2; exit 1; }; sleep 2; done
  if ! kubectl --kubeconfig="$KC" -n default wait pod/b6-views-probe --for=jsonpath='{.status.phase}'=Succeeded --timeout=180s; then
    kubectl --kubeconfig="$KC" -n default get pod b6-views-probe -o wide >&2 || true
    kubectl --kubeconfig="$KC" -n default logs b6-views-probe -c svid-first --tail=50 >&2 || true
    kubectl --kubeconfig="$KC" -n default logs b6-views-probe -c probe --tail=50 >&2 || true
    exit 1
  fi
  kubectl --kubeconfig="$KC" -n default logs b6-views-probe -c probe
)
```

Expected output: `views_paging_ok view=<viewName> page1=<chain1> page2=<chain2> ttlMs=300000`.

**Enterprise Gate additions (`spec.core.gate`):** an enterprise's Gate additions file (matching the shape consumed by `throwaway-host`'s `THROWAWAY_GATE_RULES_FILE`: `{rules, required, names, nullable?, classes}`, carrying only the enterprise's own additions such as `enterprise-freigabe` and capability classes) is **not** loaded from Layer-1 `kernel/enterprise.generated.yaml` — `declarations.gate` stays Layer-2 installation-owned. To activate it on an AWS installation, merge those additions into `spec.core.gate.rules` in `infra/installationen/<installation>.yaml` while preserving every built-in installation rule (`code-peer-approvals`, `authority-no-grant`), `names`/`required` entries, and D21/W2/W1 class floors (`installation.yaml: 3`, `tombstones.yaml: 3`, `enterprise/*: 3`, `kernel/enterprise.generated.yaml: 2`, `budgets.yaml: 3`, plus `adapters/*/adapter.yaml: 3`, `adapters/*/binding.json: 2`, `adapters/*/keys.json: 2` when W1 adapters are enabled) without overwriting existing installation rule names, and set `spec.core.gate.digest` to `sha256:<hex>` of the canonical JSON of `spec.core.gate.rules` (`infra/host/chart/vorlagen/core/application.yaml` checks the digest, duplicate rule names, non-empty `required.code`/`required.authority`, and all class floors fail-closed on `make ausrollen-plan`).

**Recovery when a broken `kernel/enterprise.generated.yaml` freezes `Application/kernel`:** if a commit on `main` of `git.declarationRepo` leaves `kernel/enterprise.generated.yaml` invalid (failing Helm rendering, schema validation, or `kernel-node` load), `Application/kernel` stops syncing (`ComparisonError` / `Degraded`) and **installation-side updates and revocations (including `declarations.keys`, `declarations.gate`, and `installationCalls`) are frozen** until `Application/kernel` syncs cleanly again; normal authority-gated PRs also close with `gate-authority-behind` while `main` diverges from the running node's loaded authority digest. Recover by granting a temporary break-glass branch-protection override for the incident, reverting the broken commit on `main` of `git.declarationRepo`, immediately revoking the override, and confirming `Application/kernel` returns to `Synced/Healthy`:

```sh
(
  set -euo pipefail
  I="<installation>"; DECL_REPO_DIR="<declRepoClone>"; BROKEN_COMMIT="<broken-commit-sha>"
  # After granting temporary break-glass branch-protection override on main for this incident:
  git -C "$DECL_REPO_DIR" fetch origin main
  git -C "$DECL_REPO_DIR" checkout -B recovery-revert origin/main
  git -C "$DECL_REPO_DIR" revert --no-edit "$BROKEN_COMMIT"
  git -C "$DECL_REPO_DIR" push origin HEAD:main
  # Immediately revoke the temporary branch-protection override, then verify Application/kernel and node recovery:
  i=0; until kubectl --context "$I" -n argocd get application kernel >/dev/null 2>&1; do i=$((i + 1)); [ "$i" -lt 150 ] || { echo "timed out waiting for Application/kernel" >&2; exit 1; }; sleep 2; done
  kubectl --context "$I" -n argocd wait application/kernel --for=jsonpath='{.status.sync.status}'=Synced --timeout=300s
  kubectl --context "$I" -n argocd wait application/kernel --for=jsonpath='{.status.health.status}'=Healthy --timeout=300s
  kubectl --context "$I" -n core rollout status deploy/nexus-kernel-node --timeout=300s
)
```

4e. **Live `core-*` preflight proof (`#13`):** `<layerDir>/harness/preflight.py` today executes `--dry-run`, `--check-k8s-version`, and `--check-gateway-api-crds` live (exiting `2` for `--profile` without `--dry-run`). Run those three checks plus all eight read-only `core-*` catalog checks from `<layerDir>/harness/preflight-checks.yaml` directly against the live AWS installation (`core-spire-server-and-agent`, `core-spire-csi-driver`, `core-spire-controller-manager-crd`, `core-gateway-service`, `core-otel-collector-service`, `core-host-ceiling-alerts`, `core-kernel-node-deployment`, and `core-kernel-node-readyz`; for `core-host-ceiling-alerts`, the block port-forwards `observability/service/mimir` locally using public `ConfigMap/<controllerNs>/metrics-ca` and queries `/prometheus/api/v1/rules`, stripping `/api/v1/query` from `installation.core.metricsQuery`; for `core-kernel-node-readyz`, kubelet's HTTPS `/readyz` probe is verified here via Deployment probe spec + every pod `Ready=True`, paired with the direct SPIFFE mTLS `GET https://kernel.workspace.svc:8443/readyz` -> `200` call in step 4a):

```sh
(
  set -euo pipefail
  I="<installation>"; CTRL_NS="<controllerNs>"; LAYER_DIR="<layerDir>"
  WORK=$(mktemp -d)
  chmod 700 "$WORK"
  PF_MIMIR_PID=""
  cleanup() {
    rc=$?
    [ -n "$PF_MIMIR_PID" ] && kill "$PF_MIMIR_PID" 2>/dev/null || true
    rm -rf "$WORK"
    exit "$rc"
  }
  trap cleanup EXIT

  python3 "$LAYER_DIR/harness/preflight.py" --dry-run --profile throwaway-probe-host
  (
    umask 077
    kubectl config view --raw --minify --context="$I" > "$WORK/kubeconfig"
  )
  KUBECONFIG="$WORK/kubeconfig" python3 "$LAYER_DIR/harness/preflight.py" --check-k8s-version --check-gateway-api-crds

  # 1. core-spire-server-and-agent
  kubectl --context "$I" -n spire get sts spire-server -o json \
    | jq -e '(.spec.replicas // 0) >= 1 and (.status.readyReplicas // 0) == .spec.replicas' >/dev/null
  kubectl --context "$I" -n spire get ds spire-agent -o json \
    | jq -e '(.status.desiredNumberScheduled // 0) >= 1 and (.status.numberReady // 0) == .status.desiredNumberScheduled' >/dev/null
  kubectl --context "$I" -n spire get cm spire-bundle -o json \
    | jq -e '(.data["bundle.crt"] // "") | contains("BEGIN CERTIFICATE")' >/dev/null
  echo "PASS core-spire-server-and-agent"

  # 2. core-spire-csi-driver
  kubectl --context "$I" get csidriver csi.spiffe.io -o json \
    | jq -e '((.spec.volumeLifecycleModes // []) | index("Ephemeral") != null) and .spec.podInfoOnMount == true' >/dev/null
  kubectl --context "$I" -n spire get ds spire-spiffe-csi-driver -o json \
    | jq -e '(.status.desiredNumberScheduled // 0) >= 1 and (.status.numberReady // 0) == .status.desiredNumberScheduled' >/dev/null
  echo "PASS core-spire-csi-driver"

  # 3. core-spire-controller-manager-crd
  kubectl --context "$I" get crd clusterspiffeids.spire.spiffe.io -o json \
    | jq -e 'any(.status.conditions[]?; .type == "Established" and .status == "True")' >/dev/null
  kubectl --context "$I" -n spire get pod spire-server-0 -o json \
    | jq -e 'any(.status.containerStatuses[]?; .name == "spire-controller-manager" and .ready == true)' >/dev/null
  echo "PASS core-spire-controller-manager-crd"

  # 4. core-gateway-service
  kubectl --context "$I" -n core-gateway get svc model-gateway -o json \
    | jq -e '((.spec.clusterIP // "") | length > 0 and . != "None") and any(.spec.ports[]?; .port == 8443)' >/dev/null
  kubectl --context "$I" -n core-gateway get endpointslices -l kubernetes.io/service-name=model-gateway -o json \
    | jq -e 'any(.items[]?.endpoints[]?; (.conditions.ready // false) == true)' >/dev/null
  for gw in model-gateway model-gateway-internal; do
    kubectl --context "$I" -n core-gateway get gateway "$gw" -o json \
      | jq -e 'any(.status.conditions[]?; .type == "Programmed" and .status == "True")' >/dev/null
  done
  for dep in gateway-ratelimit gateway-valkey; do
    kubectl --context "$I" -n core-gateway get deploy "$dep" -o json \
      | jq -e 'any(.status.conditions[]?; .type == "Available" and .status == "True")' >/dev/null
  done
  echo "PASS core-gateway-service"

  # 5. core-otel-collector-service
  kubectl --context "$I" -n observability get svc otel-collector -o json \
    | jq -e '((.spec.clusterIP // "") | length > 0 and . != "None") and any(.spec.ports[]?; .port == 4320)' >/dev/null
  kubectl --context "$I" -n observability get endpointslices -l kubernetes.io/service-name=otel-collector -o json \
    | jq -e 'any(.items[]?.endpoints[]?; (.conditions.ready // false) == true)' >/dev/null
  kubectl --context "$I" -n observability get deploy otel-collector -o json \
    | jq -e 'any(.status.conditions[]?; .type == "Available" and .status == "True")' >/dev/null
  kubectl --context "$I" -n observability get svc mimir -o json \
    | jq -e 'any(.spec.ports[]?; .port == 9009)' >/dev/null
  kubectl --context "$I" -n observability get deploy mimir -o json \
    | jq -e 'any(.status.conditions[]?; .type == "Available" and .status == "True")' >/dev/null
  echo "PASS core-otel-collector-service"

  # 6. core-host-ceiling-alerts
  kubectl --context "$I" -n observability get prometheusrule workspace-host-ceiling-alerts >/dev/null
  kubectl --context "$I" -n "$CTRL_NS" get cm metrics-ca -o jsonpath='{.data.ca\.crt}' > "$WORK/metrics-ca.pem"
  test -s "$WORK/metrics-ca.pem"
  MIMIR_PORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')
  kubectl --context "$I" -n observability port-forward --address 127.0.0.1 service/mimir "$MIMIR_PORT:9009" >"$WORK/pf-mimir.log" 2>&1 &
  PF_MIMIR_PID=$!
  python3 - "$MIMIR_PORT" <<'PY' || { cat "$WORK/pf-mimir.log" >&2; exit 1; }
import socket, sys, time
port = int(sys.argv[1])
end = time.time() + 20
while time.time() < end:
    try:
        with socket.create_connection(("127.0.0.1", port), 0.25):
            sys.exit(0)
    except OSError:
        time.sleep(0.2)
sys.exit(1)
PY
  RULES_OK=0
  i=0
  while [ "$i" -lt 12 ]; do
    RULES_JSON=$(curl -fsS --max-time 10 --cacert "$WORK/metrics-ca.pem" \
      --resolve "mimir.observability.svc.cluster.local:$MIMIR_PORT:127.0.0.1" \
      "https://mimir.observability.svc.cluster.local:$MIMIR_PORT/prometheus/api/v1/rules" || true)
    if printf '%s' "$RULES_JSON" | jq -e '
      .status == "success"
      and ([.data.groups[]? | select(.name == "workspace.host.ceilings") | .rules[]] as $r
        | ($r | length) == 10
        and (all($r[]; (.health // "") != "err" and ((.lastError // "") == "")))
        and (["ceiling-1-delivery-controller","ceiling-2-host-apiserver-watch-latency","ceiling-3-control-plane-capacity-share","ceiling-4-host-node-pod-ips","ceiling-5-own-node-pools","ceiling-6-active-streams"]
          | all(. as $cid | any($r[]; .labels.ceiling_id == $cid))))' >/dev/null 2>&1; then
      RULES_OK=1
      break
    fi
    sleep 5
    i=$((i + 1))
  done
  if [ "$RULES_OK" -ne 1 ]; then
    printf 'core-host-ceiling-alerts failed; last /prometheus/api/v1/rules payload:\n%s\n' "${RULES_JSON:-<empty>}" >&2
    exit 1
  fi
  echo "PASS core-host-ceiling-alerts"

  # 7. core-kernel-node-deployment
  KDEP_JSON=$(kubectl --context "$I" -n core get deploy nexus-kernel-node -o json)
  printf '%s' "$KDEP_JSON" | jq -e '
    any(.status.conditions[]?; .type == "Available" and .status == "True")
    and (.spec.replicas // 0) >= 1
    and (.status.readyReplicas // 0) == .spec.replicas
    and ([.spec.template.spec.containers[] | select(.name == "node")] | length == 1)
    and ([.spec.template.spec.containers[] | select(.name == "node")][0] as $c
      | ($c.image | test("@sha256:[0-9a-f]{64}$"))
      and any($c.env[]?; .name == "NEXUS_NODE_DATABASE_CA" and ((.value // "") | length > 0))
      and any($c.env[]?; .name == "NEXUS_OTEL_EXPORTER_OTLP_ENDPOINT" and ((.value // "") | length > 0)))
    and any(.spec.template.spec.volumes[]?; (.csi.driver // "") == "csi.spiffe.io" and .csi.readOnly == true)' >/dev/null
  echo "PASS core-kernel-node-deployment"

  # 8. core-kernel-node-readyz
  WANT_REPLICAS=$(printf '%s' "$KDEP_JSON" | jq -er '.spec.replicas')
  printf '%s' "$KDEP_JSON" | jq -e '
    [.spec.template.spec.containers[] | select(.name == "node")][0].readinessProbe.httpGet
    | .path == "/readyz" and .scheme == "HTTPS"' >/dev/null
  kubectl --context "$I" -n core get pods -l app.kubernetes.io/name=nexus-kernel,app.kubernetes.io/component=node -o json \
    | jq -e --argjson want "$WANT_REPLICAS" '
      (.items | length) == $want
      and all(.items[]; any(.status.conditions[]?; .type == "Ready" and .status == "True"))' >/dev/null
  echo "PASS core-kernel-node-readyz"

  echo "core_preflight_ok passed=8/8"
)
```

Expected output: `preflight --dry-run: OK profile=throwaway-probe-host …`, `[PASS]` lines for host Kubernetes version and Gateway API CRDs, eight `PASS core-*` lines (`core-spire-server-and-agent`, `core-spire-csi-driver`, `core-spire-controller-manager-crd`, `core-gateway-service`, `core-otel-collector-service`, `core-host-ceiling-alerts`, `core-kernel-node-deployment`, `core-kernel-node-readyz`), and `core_preflight_ok passed=8/8`.

4f. **Live kernel archive, verify, and scratch-database restore proof (`#73`, `nexus_v2 #197`, `#201`, `#208`):** proves on AWS EKS with Pod Identity (`core/nexus-kernel-node`) and KMS Ed25519 signing (`kinds: [gate, checkpoint, report]`) that `nexus-kernel-node` rolls out cleanly with zero signer/config errors, signs a `POST /v1/gate` passage (`4c`), writes an archive to S3 via `POST /v1/archive` (`200`), verifies that archive from S3 inside the node container (`kernel-node verify sha256:<M>`), and restores + re-verifies it into an empty scratch database on RDS (`kernel-node restore sha256:<M>` and `kernel-node verify sha256:<M>`) with identical `projections` digest.

**What lets `nexus-kernel-node` reach KMS and the object store:**
- `infra/datenbank` attaches EKS Pod Identity to `ServiceAccount/core/nexus-kernel-node` with `s3:GetObject`, `s3:PutObject`, `s3:ListBucket` on `<installation>-<account>-kern-blobs` and `kms:Sign` on `aws_kms_key.kern_signer` (admitted by `aws_kms_key_policy.kern_signer`).
- `infra/host/chart/vorlagen/core/namespace.yaml` renders `CiliumNetworkPolicy/core/nexus-kernel-pod-identity` opening TCP `80` to Cilium entity `host` for the EKS Pod Identity agent (`169.254.170.23:80`), because Cilium does not match Kubernetes `ipBlock` rules for link-local host traffic.
- `infra/host/chart/vorlagen/core/application.yaml` passes `egress.objectStore` and `egress.keyService` (`0.0.0.0/0` excluding RFC 1918, link-local/IMDS, VPC, and Service CIDRs on TCP `443`) for public S3 and KMS endpoints; on installations routing S3/KMS through VPC interface/gateway endpoints or enforcing FQDN egress under Cilium, allow those VPC endpoint CIDRs or `s3.<region>.amazonaws.com` / `kms.<region>.amazonaws.com` on TCP `443` via `CiliumNetworkPolicy`.
- `spec.core.operatorCalls` must grant `spiffe://<trustDomain>/core/b6-kms-probe` `{call: gate, objectType: pin}`, `{call: checkpoint}`, and `{call: archive}`.

The subshell below runs steps 1–5 end-to-end: (1) confirms `deploy/nexus-kernel-node` rollout and zero `node-config-invalid|key-service-|signer-credentials-failed` log lines; (2–3) launches temporary `restricted` pod `b6-archive-probe` (`spiffe://<trustDomain>/core/b6-kms-probe`) to execute `POST /v1/gate` (`200`) and `POST /v1/archive` (`200` `{"manifest":"sha256:<M>","note":"…"}`); (4) runs `kernel-node verify sha256:<M>` inside `deploy/nexus-kernel-node`; (5) creates an empty scratch database `kern_restore_probe` owned by `kern_owner` via a short-lived `psql` pod in `zentrale` (keeping RDS master credentials strictly out of `core`), creates temporary `Secret/core/b6-restore-db` pointing `kern_owner` at `kern_restore_probe`, constructs a `restartPolicy: Never` pod directly from `deploy/nexus-kernel-node`'s `.spec.template` (preserving labels, `serviceAccountName`, volumes, and env so Pod Identity and NetworkPolicies apply, while dropping `restartPolicy: Always` sidecar initContainers and probes) to run `kernel-node restore sha256:<M>` and then `kernel-node verify sha256:<M>`, verifies `after == 0` and identical `projections` digest `<P>`, and drops the scratch database plus all temporary objects on `EXIT`:

```sh
(
  set -euo pipefail
  I="<installation>"; R="<region>"; F="<factory>"
  VPC_CIDR=$(python3 -c 'import sys, yaml; print(yaml.safe_load(open(sys.argv[1]))["spec"]["netz"]["cidr"])' "infra/installationen/$I.yaml")
  REGISTRY=$(cd infra/cell && INSTALLATION=$I terragrunt output -raw registry)
  RDS_HOST=$(cd infra/datenbank && INSTALLATION=$I terragrunt output -json database | jq -er '.address')
  MASTER_ARN=$(cd infra/datenbank && INSTALLATION=$I terragrunt output -json database | jq -er '.master_secret')
  HELPER_IMG=$(kubectl --context "$I" -n core get deploy nexus-kernel-node -o jsonpath='{.spec.template.spec.initContainers[?(@.name=="svid-first")].image}')
  PY_IMG="$REGISTRY/spiegel/docker.io/library/python:3.14.10-alpine3.24@sha256:5862d971d1f0ae26b258cefa4e893556b1d3aba81bd2ff30888704ad378bab67"
  PG_REF=$(grep -m1 '^ghcr\.io/cloudnative-pg/postgresql:' infra/spiegel/images.txt)
  test -n "$PG_REF"
  PG_IMG="$REGISTRY/spiegel/$PG_REF"
  TRUST_DOMAIN=$(kubectl --context "$I" -n core get cm nexus-kernel-input -o jsonpath='{.data.input\.json}' | jq -er '.workloads.trust_domain')
  SCRATCH_DB="kern_restore_probe"

  WORK=$(mktemp -d); chmod 700 "$WORK"
  run_scratch_sql() {
    local sql="$1"
    kubectl --context "$I" -n zentrale delete pod b6-restore-db-admin --ignore-not-found >/dev/null 2>&1 || true
    python3 - "$PG_IMG" "$RDS_HOST" "$sql" <<'PY' | kubectl --context "$I" -n zentrale apply -f - >/dev/null
import json, sys
pg_img, rds_host, sql = sys.argv[1:4]
pod = {
    "apiVersion": "v1",
    "kind": "Pod",
    "metadata": {"name": "b6-restore-db-admin", "namespace": "zentrale", "labels": {"app": "b6-restore-db-admin"}},
    "spec": {
        "automountServiceAccountToken": False,
        "enableServiceLinks": False,
        "restartPolicy": "Never",
        "securityContext": {"runAsNonRoot": True, "runAsUser": 26, "runAsGroup": 26, "fsGroup": 26, "seccompProfile": {"type": "RuntimeDefault"}},
        "containers": [{
            "name": "psql",
            "image": pg_img,
            "env": [
                {"name": "PGHOST", "value": rds_host},
                {"name": "PGPORT", "value": "5432"},
                {"name": "PGDATABASE", "value": "postgres"},
                {"name": "PGSSLMODE", "value": "verify-full"},
                {"name": "PGSSLROOTCERT", "value": "/run/rds/ca.crt"},
            ],
            "command": ["/bin/bash", "-euo", "pipefail", "-c",
                        'export PGUSER="$(cat /run/master/username)" PGPASSWORD="$(cat /run/master/password)"; psql -v ON_ERROR_STOP=1 -c "$1"',
                        "--", sql],
            "resources": {"requests": {"cpu": "10m", "memory": "32Mi"}, "limits": {"memory": "64Mi"}},
            "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}},
            "volumeMounts": [
                {"name": "master", "mountPath": "/run/master", "readOnly": True},
                {"name": "rds-ca", "mountPath": "/run/rds", "readOnly": True},
                {"name": "tmp", "mountPath": "/tmp"},
            ],
        }],
        "volumes": [
            {"name": "master", "secret": {"secretName": "b6-restore-master", "defaultMode": 0o440}},
            {"name": "rds-ca", "configMap": {"name": "b6-restore-rds-ca", "defaultMode": 0o444}},
            {"name": "tmp", "emptyDir": {"medium": "Memory", "sizeLimit": "1Mi"}},
        ],
    },
}
print(json.dumps(pod))
PY
    i=0; until kubectl --context "$I" -n zentrale get pod b6-restore-db-admin >/dev/null 2>&1; do i=$((i + 1)); [ "$i" -lt 60 ] || { echo "timed out waiting for pod/b6-restore-db-admin" >&2; return 1; }; sleep 2; done
    if ! kubectl --context "$I" -n zentrale wait pod/b6-restore-db-admin --for=jsonpath='{.status.phase}'=Succeeded --timeout=180s >/dev/null; then
      kubectl --context "$I" -n zentrale logs b6-restore-db-admin --tail=50 >&2 || true
      return 1
    fi
    kubectl --context "$I" -n zentrale delete pod b6-restore-db-admin --ignore-not-found >/dev/null 2>&1 || true
  }
  cleanup() {
    rc=$?
    if kubectl --context "$I" -n zentrale get secret b6-restore-master >/dev/null 2>&1; then
      run_scratch_sql "DROP DATABASE IF EXISTS $SCRATCH_DB WITH (FORCE);" >/dev/null 2>&1 || true
    fi
    kubectl --context "$I" -n core delete pod b6-archive-probe b6-restore-probe b6-restore-verify --ignore-not-found --request-timeout=15s >/dev/null 2>&1 || true
    kubectl --context "$I" -n core delete cm b6-archive-probe-helper --ignore-not-found --request-timeout=15s >/dev/null 2>&1 || true
    kubectl --context "$I" -n core delete networkpolicy b6-archive-probe-egress b6-archive-probe-ingress --ignore-not-found --request-timeout=15s >/dev/null 2>&1 || true
    kubectl --context "$I" -n core delete secret b6-restore-db --ignore-not-found --request-timeout=15s >/dev/null 2>&1 || true
    kubectl --context "$I" delete clusterspiffeid b6-archive-probe --ignore-not-found --request-timeout=15s >/dev/null 2>&1 || true
    kubectl --context "$I" -n zentrale delete pod b6-restore-db-admin --ignore-not-found --request-timeout=15s >/dev/null 2>&1 || true
    kubectl --context "$I" -n zentrale delete netpol b6-restore-db-admin --ignore-not-found --request-timeout=15s >/dev/null 2>&1 || true
    kubectl --context "$I" -n zentrale delete secret b6-restore-master --ignore-not-found --request-timeout=15s >/dev/null 2>&1 || true
    kubectl --context "$I" -n zentrale delete cm b6-restore-rds-ca --ignore-not-found --request-timeout=15s >/dev/null 2>&1 || true
    rm -rf "$WORK"
    exit "$rc"
  }
  trap cleanup EXIT

  # 1. Node rollout and clean signer/config logs (#197)
  kubectl --context "$I" -n core rollout status deploy/nexus-kernel-node --timeout=300s
  ERR_COUNT=$(kubectl --context "$I" -n core logs deploy/nexus-kernel-node -c node | grep -cE 'node-config-invalid|key-service-|signer-credentials-failed' || true)
  echo "node_signer_errors=$ERR_COUNT"
  test "$ERR_COUNT" = "0"

  # 2-3. One Gate passage (#201) + Archive to S3 via Pod Identity & KMS (#197)
  kubectl --context "$I" -n core delete pod b6-archive-probe --ignore-not-found >/dev/null
  cat <<'YAML' | sed "s#__TRUST_DOMAIN__#$TRUST_DOMAIN#g; s#__HELPER_IMG__#$HELPER_IMG#g; s#__PY_IMG__#$PY_IMG#g; s#__FACTORY__#$F#g" | kubectl --context "$I" apply -f - >/dev/null
apiVersion: spire.spiffe.io/v1alpha1
kind: ClusterSPIFFEID
metadata:
  name: b6-archive-probe
spec:
  className: spire-spire
  spiffeIDTemplate: "spiffe://__TRUST_DOMAIN__/core/b6-kms-probe"
  namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: core}}
  podSelector: {matchLabels: {app: b6-archive-probe}}
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: b6-archive-probe-helper
  namespace: core
data:
  helper.conf: |
    agent_address = "/spiffe-workload-api/spire-agent.sock"
    cert_dir = "/var/run/svid"
    svid_file_name = "svid.pem"
    svid_key_file_name = "svid_key.pem"
    svid_bundle_file_name = "svid_bundle.pem"
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: b6-archive-probe-egress
  namespace: core
spec:
  podSelector: {matchLabels: {app: b6-archive-probe}}
  policyTypes: [Egress]
  egress:
    - to: [{podSelector: {matchLabels: {app.kubernetes.io/name: nexus-kernel, app.kubernetes.io/component: node}}}]
      ports: [{protocol: TCP, port: 8443}]
    - to: [{namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: kube-system}}, podSelector: {matchLabels: {k8s-app: kube-dns}}}]
      ports: [{protocol: UDP, port: 53}, {protocol: TCP, port: 53}]
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: b6-archive-probe-ingress
  namespace: core
spec:
  podSelector: {matchLabels: {app.kubernetes.io/name: nexus-kernel, app.kubernetes.io/component: node}}
  policyTypes: [Ingress]
  ingress:
    - from: [{podSelector: {matchLabels: {app: b6-archive-probe}}}]
      ports: [{protocol: TCP, port: 8443}]
---
apiVersion: v1
kind: Pod
metadata:
  name: b6-archive-probe
  namespace: core
  labels: {app: b6-archive-probe}
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  securityContext: {runAsNonRoot: true, runAsUser: 65532, runAsGroup: 65532, fsGroup: 65532, seccompProfile: {type: RuntimeDefault}}
  initContainers:
    - name: svid-first
      image: __HELPER_IMG__
      command: ["/spiffe-helper", "-config", "/etc/spiffe-helper/helper.conf", "-daemon-mode=false"]
      securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: [ALL]}}
      volumeMounts:
        - {name: workload-api, mountPath: /spiffe-workload-api, readOnly: true}
        - {name: helper-cfg, mountPath: /etc/spiffe-helper, readOnly: true}
        - {name: svid, mountPath: /var/run/svid}
  containers:
    - name: probe
      image: __PY_IMG__
      env: [{name: FACTORY, value: "__FACTORY__"}]
      command:
        - python3
        - -B
        - -c
        - |
          import json, os, ssl, time, urllib.request
          ctx = ssl.create_default_context(cafile="/var/run/svid/svid_bundle.pem")
          ctx.minimum_version = ssl.TLSVersion.TLSv1_3
          ctx.load_cert_chain("/var/run/svid/svid.pem", "/var/run/svid/svid_key.pem")
          def post(path, body):
              req = urllib.request.Request(
                  f"https://nexus-kernel-node.core.svc.cluster.local:8443{path}",
                  data=json.dumps(body).encode("utf-8"),
                  headers={"Content-Type": "application/json"},
                  method="POST",
              )
              with urllib.request.urlopen(req, context=ctx, timeout=30) as r:
                  assert r.status == 200, (path, r.status)
                  return json.loads(r.read().decode("utf-8"))
          gate = post("/v1/gate", {
              "kind": "pin",
              "factory": os.environ["FACTORY"],
              "stream": "probe",
              "task": "betrieb/archive-probe",
              "objects": ["probe/archive-verify"],
              "body": {"probe": "archive-verify"},
              "time": int(time.time() * 1000),
          })
          arch = post("/v1/archive", {})
          assert isinstance(arch.get("manifest"), str) and arch["manifest"].startswith("sha256:"), arch
          assert isinstance(arch.get("note"), str) and "\n\n" in arch["note"], arch
          print(json.dumps({"gate": gate, "archive": arch}))
      securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: [ALL]}}
      volumeMounts: [{name: svid, mountPath: /var/run/svid, readOnly: true}]
  volumes:
    - {name: workload-api, csi: {driver: csi.spiffe.io, readOnly: true}}
    - {name: helper-cfg, configMap: {name: b6-archive-probe-helper}}
    - {name: svid, emptyDir: {medium: Memory, sizeLimit: 1Mi}}
YAML
  i=0; until kubectl --context "$I" -n core get pod b6-archive-probe >/dev/null 2>&1; do i=$((i + 1)); [ "$i" -lt 60 ] || { echo "timed out waiting for pod/b6-archive-probe" >&2; exit 1; }; sleep 2; done
  if ! kubectl --context "$I" -n core wait pod/b6-archive-probe --for=jsonpath='{.status.phase}'=Succeeded --timeout=180s; then
    kubectl --context "$I" -n core logs b6-archive-probe -c svid-first --tail=50 >&2 || true
    kubectl --context "$I" -n core logs b6-archive-probe -c probe --tail=50 >&2 || true
    exit 1
  fi
  MANIFEST=$(kubectl --context "$I" -n core logs b6-archive-probe -c probe | jq -er '.archive.manifest')
  echo "archive_ok manifest=$MANIFEST"

  # 4. Verify in the running node container (reads S3 via Pod Identity, checks KMS checkpoint + gate signatures under key list)
  VERIFY_LIVE=$(kubectl --context "$I" -n core exec deploy/nexus-kernel-node -c node -- /usr/local/bin/kernel-node verify "$MANIFEST")
  echo "verify_live=$VERIFY_LIVE"
  PROJ_LIVE=$(printf '%s' "$VERIFY_LIVE" | jq -er '.projections')
  test -n "$PROJ_LIVE"

  # 5. Create empty scratch database owned by kern_owner (master login stays strictly in namespace zentrale)
  umask 077
  kubectl --context "$I" -n core get secret kern-db-ca -o jsonpath='{.data.ca\.pem}' | base64 -d > "$WORK/rds-ca.crt"
  grep -q 'BEGIN CERTIFICATE' "$WORK/rds-ca.crt"
  kubectl --context "$I" -n zentrale create configmap b6-restore-rds-ca --from-file=ca.crt="$WORK/rds-ca.crt" --dry-run=client -o yaml | kubectl --context "$I" apply -f - >/dev/null
  MASTER_JSON=$(aws secretsmanager get-secret-value --region "$R" --secret-id "$MASTER_ARN" --query SecretString --output text)
  printf '%s' "$MASTER_JSON" | jq -jr '.username' > "$WORK/m-user"
  printf '%s' "$MASTER_JSON" | jq -jr '.password' > "$WORK/m-pass"
  kubectl --context "$I" -n zentrale create secret generic b6-restore-master \
    --from-file=username="$WORK/m-user" --from-file=password="$WORK/m-pass" \
    --dry-run=client -o yaml | kubectl --context "$I" apply -f - >/dev/null
  cat <<YAML | kubectl --context "$I" apply -f - >/dev/null
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: b6-restore-db-admin
  namespace: zentrale
spec:
  podSelector: {matchLabels: {app: b6-restore-db-admin}}
  policyTypes: [Ingress, Egress]
  ingress: []
  egress:
    - to: [{ipBlock: {cidr: $VPC_CIDR}}]
      ports: [{protocol: TCP, port: 5432}]
    - to:
        - namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: kube-system}}
          podSelector: {matchLabels: {k8s-app: kube-dns}}
      ports: [{protocol: UDP, port: 53}, {protocol: TCP, port: 53}]
YAML
  run_scratch_sql "DROP DATABASE IF EXISTS $SCRATCH_DB WITH (FORCE);"
  run_scratch_sql "CREATE DATABASE $SCRATCH_DB OWNER kern_owner;"

  # Derive scratch DB URL in core strictly from existing core/kern-migration-db (kern_owner)
  kubectl --context "$I" -n core get secret kern-migration-db -o jsonpath='{.data.url}' | base64 -d \
    | sed "s#/kern\$#/$SCRATCH_DB#" > "$WORK/scratch-url"
  grep -q "/$SCRATCH_DB\$" "$WORK/scratch-url"
  kubectl --context "$I" -n core create secret generic b6-restore-db \
    --from-file=url="$WORK/scratch-url" --dry-run=client -o yaml | kubectl --context "$I" apply -f - >/dev/null

  # Build one-shot restore and verify pods directly from deploy/nexus-kernel-node's pod template
  run_from_node_template() {
    local pod_name="$1" subcmd="$2"
    kubectl --context "$I" -n core delete pod "$pod_name" --ignore-not-found >/dev/null
    kubectl --context "$I" -n core get deploy nexus-kernel-node -o json > "$WORK/node-deploy.json" || return 1
    python3 - "$pod_name" "$subcmd" "$MANIFEST" "$WORK/node-deploy.json" <<'PY' | kubectl --context "$I" -n core apply -f - >/dev/null
import json, sys
pod_name, subcmd, manifest, dep_file = sys.argv[1:5]
dep = json.load(open(dep_file))
tmpl = dep["spec"]["template"]
spec = tmpl["spec"]
spec["restartPolicy"] = "Never"
spec.pop("affinity", None)
# Keep only one-shot initContainers (drop restartPolicy: Always sidecars so pod terminates cleanly on completion).
spec["initContainers"] = [c for c in spec.get("initContainers", []) if c.get("restartPolicy") != "Always"]
node = next(c for c in spec["containers"] if c["name"] == "node")
for k in ("livenessProbe", "readinessProbe", "startupProbe", "lifecycle", "ports"):
    node.pop(k, None)
node["command"] = ["/usr/local/bin/kernel-node", subcmd, manifest]
node.pop("args", None)
new_env = []
found_db = False
for e in node.get("env", []):
    if e.get("name") == "NEXUS_NODE_ARCHIVE":
        continue
    if e.get("name") == "NEXUS_NODE_DATABASE":
        new_env.append({"name": "NEXUS_NODE_DATABASE", "valueFrom": {"secretKeyRef": {"name": "b6-restore-db", "key": "url"}}})
        found_db = True
    else:
        new_env.append(e)
assert found_db, "NEXUS_NODE_DATABASE not found in node container env"
node["env"] = new_env
spec["containers"] = [node]
pod = {
    "apiVersion": "v1",
    "kind": "Pod",
    "metadata": {
        "name": pod_name,
        "namespace": "core",
        "labels": dict(tmpl["metadata"].get("labels", {}), **{"app.kubernetes.io/part-of": "b6-restore-drill"}),
    },
    "spec": spec,
}
print(json.dumps(pod))
PY
    i=0; until kubectl --context "$I" -n core get pod "$pod_name" >/dev/null 2>&1; do i=$((i + 1)); [ "$i" -lt 60 ] || { echo "timed out waiting for pod/$pod_name" >&2; return 1; }; sleep 2; done
    if ! kubectl --context "$I" -n core wait "pod/$pod_name" --for=jsonpath='{.status.phase}'=Succeeded --timeout=300s >/dev/null; then
      kubectl --context "$I" -n core get pod "$pod_name" -o wide >&2 || true
      kubectl --context "$I" -n core logs "$pod_name" -c node --tail=50 >&2 || true
      return 1
    fi
    kubectl --context "$I" -n core logs "$pod_name" -c node | grep '"projections":' | tail -n 1
  }

  RESTORE_OUT=$(run_from_node_template b6-restore-probe restore)
  echo "restore_scratch=$RESTORE_OUT"
  printf '%s' "$RESTORE_OUT" | jq -e --arg p "$PROJ_LIVE" '.after == 0 and .projections == $p' >/dev/null

  VERIFY_SCRATCH=$(run_from_node_template b6-restore-verify verify)
  echo "verify_scratch=$VERIFY_SCRATCH"
  printf '%s' "$VERIFY_SCRATCH" | jq -e --arg p "$PROJ_LIVE" '.after == 0 and .projections == $p' >/dev/null

  printf 'archive_verify_restore_ok manifest=%s projections=%s\n' "$MANIFEST" "$PROJ_LIVE"
)
```

Expected output: `deployment "nexus-kernel-node" successfully rolled out`, `node_signer_errors=0`, `archive_ok manifest=sha256:<M>`, `verify_live={"after":<n>,"note":"…","projections":"<P>"}`, `restore_scratch={"after":0,"note":"…","open":0,"projections":"<P>","reconciled":0}`, `verify_scratch={"after":0,"note":"…","projections":"<P>"}`, and `archive_verify_restore_ok manifest=sha256:<M> projections=<P>`.

5. **Removing a Stream with `usesKernel: true` and throw-away teardown:** non-kernel Streams (`usesKernel: false`) still go `active -> detached` directly (`SPEC 4.6`, A6.6 step 7 `(1a)` -> `(1b)`). A Stream with `usesKernel: true` MUST drain through the kernel before detaching (`active -> draining -> detached -> tombstone`). Requires the A6.3 Forgejo port-forward (`kubectl --context <installation> -n zentrale port-forward --address 127.0.0.1 service/forgejo 8444:8444`) and the probe reviewing accounts (`pruefer-eins`, `pruefer-zwei`) created above:
   - **(5a) Drain PR (`1` non-author approval under the default Gate bundle):** change `lifecycle: active` to `lifecycle: draining` in `streams/<stream>.yaml`, open the PR as `<probeUser>`, submit 1 official non-author `APPROVED` review (`pruefer-eins`), wait for both `<statusContext>/check` and `<statusContext>/gate` to report `success`, and merge:

   ```sh
   (
     set -euo pipefail
     I="<installation>"; REPO="<owner>/<repository>"; PROBE="<probeUser>"
     STREAM="<usesKernel-true-stream>"; STATUS_CTX="<statusContext>"
     WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT
     CA="$WORK/forgejo-ca.crt"
     kubectl --context "$I" -n zentrale get secret forgejo-tls -o jsonpath='{.data.ca\.crt}' | base64 -d > "$CA"
     umask 077
     TOK=$(kubectl --context "$I" -n zentrale exec deploy/forgejo -c forgejo -- \
       /app/gitea/forgejo-cli --config /etc/forgejo/app.ini admin user generate-access-token \
       --username "$PROBE" --token-name "b6-drain-$(openssl rand -hex 4)" --scopes write:repository --raw | tr -d '\r\n')
     printf 'Authorization: token %s\n' "$TOK" > "$WORK/probe.hdr"
     fapi() {
       curl -sSf --cacert "$CA" --resolve forgejo.zentrale.svc.cluster.local:8444:127.0.0.1 \
         -H "@$WORK/probe.hdr" -H 'Content-Type: application/json' "$@"
     }

     FILE_JSON=$(fapi "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/streams/$STREAM.yaml?ref=main")
     FILE_SHA=$(printf '%s' "$FILE_JSON" | jq -er '.sha')
     CUR_YAML=$(printf '%s' "$FILE_JSON" | jq -er '.content' | tr -d '\r\n' | base64 -d)
     NEXT_YAML=$(printf '%s\n' "$CUR_YAML" | sed 's/^\([[:space:]]*lifecycle:[[:space:]]*\)active[[:space:]]*$/\1draining/')
     test "$NEXT_YAML" != "$CUR_YAML"
     BRANCH="b6-drain-$STREAM-$(openssl rand -hex 3)"
     SHA=$(fapi -X PUT -d "$(jq -nc --arg sha "$FILE_SHA" --arg br "$BRANCH" --arg msg "chore: drain stream $STREAM" \
       --arg c "$(printf '%s\n' "$NEXT_YAML" | base64 | tr -d '\n')" \
       '{sha:$sha,branch:"main",new_branch:$br,message:$msg,content:$c}')" \
       "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/streams/$STREAM.yaml" | jq -er '.commit.sha')
     PR=$(fapi -X POST -d "$(jq -nc --arg t "Drain stream $STREAM" --arg br "$BRANCH" '{title:$t,head:$br,base:"main"}')" \
       "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls" | jq -er '.number')

     REV_TOK=$(kubectl --context "$I" -n zentrale exec deploy/forgejo -c forgejo -- \
       /app/gitea/forgejo-cli --config /etc/forgejo/app.ini admin user generate-access-token \
       --username pruefer-eins --token-name "b6-rev-$(openssl rand -hex 4)" --scopes write:repository --raw | tr -d '\r\n')
     printf 'Authorization: token %s\n' "$REV_TOK" > "$WORK/pruefer-eins.hdr"
     curl -sSf --cacert "$CA" --resolve forgejo.zentrale.svc.cluster.local:8444:127.0.0.1 \
       -H "@$WORK/pruefer-eins.hdr" -H 'Content-Type: application/json' -X POST \
       -d '{"event":"APPROVED","body":"probe peer review (drain)"}' \
       "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls/$PR/reviews" >/dev/null

     CHECK_STATE=pending; GATE_STATE=pending
     for _ in $(seq 36); do
       STATUS_JSON=$(fapi "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/commits/$SHA/status")
       CHECK_STATE=$(printf '%s' "$STATUS_JSON" | jq -r --arg ctx "$STATUS_CTX/check" '([.statuses[]? | select(.context == $ctx) | (.status // .state)] | first) // "pending"')
       GATE_STATE=$(printf '%s' "$STATUS_JSON" | jq -r --arg ctx "$STATUS_CTX/gate" '([.statuses[]? | select(.context == $ctx) | (.status // .state)] | first) // "pending"')
       case "$CHECK_STATE" in failure|error) break ;; esac
       if [ "$CHECK_STATE" = "success" ] && [ "$GATE_STATE" = "success" ]; then break; fi
       sleep 5
     done
     echo "drain PR #$PR check=$CHECK_STATE gate=$GATE_STATE"
     test "$CHECK_STATE" = "success" && test "$GATE_STATE" = "success"
     fapi -X POST -d '{"Do":"merge","delete_branch_after_merge":true}' \
       "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls/$PR/merge" >/dev/null
   )
   ```

   - **(5b) Wait for kernel quiesce (~90 s after merge; opening the `detached` PR earlier fails closed and `workspace-controller` does not recompute PR status without a new push):**

   ```sh
   (
     set -euo pipefail
     I="<installation>"; CTRL_NS="<controllerNs>"; STREAM="<usesKernel-true-stream>"
     QUIESCED=false
     for _ in $(seq 48); do
       if kubectl --context "$I" -n "$CTRL_NS" logs -l app.kubernetes.io/name=workspace-controller --all-containers=true --since=15m --tail=-1 \
         | jq -Rre --arg s "$STREAM" 'sub("^\\[[^]]+\\] "; "") | fromjson? | objects | ((.fields | objects | select(has("event"))) // .) | select(.event == "quiesce_stream_quiesced" and .stream == $s and .lifecycle == "draining" and .quiesced == true)' >/dev/null; then
         QUIESCED=true
         break
       fi
       sleep 5
     done
     echo "quiesce_stream_quiesced stream=$STREAM quiesced=$QUIESCED"
     test "$QUIESCED" = "true"
   )
   ```

   - **(5c) Detach PR (`1` non-author approval):** only after `quiesced=true`, change `lifecycle: draining` to `lifecycle: detached` in `streams/<stream>.yaml`, submit 1 official non-author `APPROVED` review (`pruefer-eins`), wait for `<statusContext>/check` and `<statusContext>/gate` = `success`, merge, and wait for `appproject`, `vcluster`, and `detached_prune_status` (`ready_for_deletion=true`):

   ```sh
   (
     set -euo pipefail
     I="<installation>"; CTRL_NS="<controllerNs>"; REPO="<owner>/<repository>"; PROBE="<probeUser>"
     STREAM="<usesKernel-true-stream>"; STATUS_CTX="<statusContext>"
     WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT
     CA="$WORK/forgejo-ca.crt"
     kubectl --context "$I" -n zentrale get secret forgejo-tls -o jsonpath='{.data.ca\.crt}' | base64 -d > "$CA"
     umask 077
     TOK=$(kubectl --context "$I" -n zentrale exec deploy/forgejo -c forgejo -- \
       /app/gitea/forgejo-cli --config /etc/forgejo/app.ini admin user generate-access-token \
       --username "$PROBE" --token-name "b6-detach-$(openssl rand -hex 4)" --scopes write:repository --raw | tr -d '\r\n')
     printf 'Authorization: token %s\n' "$TOK" > "$WORK/probe.hdr"
     fapi() {
       curl -sSf --cacert "$CA" --resolve forgejo.zentrale.svc.cluster.local:8444:127.0.0.1 \
         -H "@$WORK/probe.hdr" -H 'Content-Type: application/json' "$@"
     }

     FILE_JSON=$(fapi "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/streams/$STREAM.yaml?ref=main")
     FILE_SHA=$(printf '%s' "$FILE_JSON" | jq -er '.sha')
     CUR_YAML=$(printf '%s' "$FILE_JSON" | jq -er '.content' | tr -d '\r\n' | base64 -d)
     NEXT_YAML=$(printf '%s\n' "$CUR_YAML" | sed 's/^\([[:space:]]*lifecycle:[[:space:]]*\)draining[[:space:]]*$/\1detached/')
     test "$NEXT_YAML" != "$CUR_YAML"
     BRANCH="b6-detach-$STREAM-$(openssl rand -hex 3)"
     SHA=$(fapi -X PUT -d "$(jq -nc --arg sha "$FILE_SHA" --arg br "$BRANCH" --arg msg "chore: detach stream $STREAM" \
       --arg c "$(printf '%s\n' "$NEXT_YAML" | base64 | tr -d '\n')" \
       '{sha:$sha,branch:"main",new_branch:$br,message:$msg,content:$c}')" \
       "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/streams/$STREAM.yaml" | jq -er '.commit.sha')
     PR=$(fapi -X POST -d "$(jq -nc --arg t "Detach stream $STREAM" --arg br "$BRANCH" '{title:$t,head:$br,base:"main"}')" \
       "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls" | jq -er '.number')

     REV_TOK=$(kubectl --context "$I" -n zentrale exec deploy/forgejo -c forgejo -- \
       /app/gitea/forgejo-cli --config /etc/forgejo/app.ini admin user generate-access-token \
       --username pruefer-eins --token-name "b6-rev-$(openssl rand -hex 4)" --scopes write:repository --raw | tr -d '\r\n')
     printf 'Authorization: token %s\n' "$REV_TOK" > "$WORK/pruefer-eins.hdr"
     curl -sSf --cacert "$CA" --resolve forgejo.zentrale.svc.cluster.local:8444:127.0.0.1 \
       -H "@$WORK/pruefer-eins.hdr" -H 'Content-Type: application/json' -X POST \
       -d '{"event":"APPROVED","body":"probe peer review (detach)"}' \
       "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls/$PR/reviews" >/dev/null

     CHECK_STATE=pending; GATE_STATE=pending
     for _ in $(seq 36); do
       STATUS_JSON=$(fapi "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/commits/$SHA/status")
       CHECK_STATE=$(printf '%s' "$STATUS_JSON" | jq -r --arg ctx "$STATUS_CTX/check" '([.statuses[]? | select(.context == $ctx) | (.status // .state)] | first) // "pending"')
       GATE_STATE=$(printf '%s' "$STATUS_JSON" | jq -r --arg ctx "$STATUS_CTX/gate" '([.statuses[]? | select(.context == $ctx) | (.status // .state)] | first) // "pending"')
       case "$CHECK_STATE" in failure|error) break ;; esac
       if [ "$CHECK_STATE" = "success" ] && [ "$GATE_STATE" = "success" ]; then break; fi
       sleep 5
     done
     echo "detach PR #$PR check=$CHECK_STATE gate=$GATE_STATE"
     test "$CHECK_STATE" = "success" && test "$GATE_STATE" = "success"
     fapi -X POST -d '{"Do":"merge","delete_branch_after_merge":true}' \
       "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls/$PR/merge" >/dev/null

     kubectl --context "$I" -n argocd wait "appproject/stream-$STREAM" --for=delete --timeout=300s
     kubectl --context "$I" -n "stream-$STREAM" wait pod -l app=vcluster --for=delete --timeout=300s
     READY=false
     for _ in $(seq 18); do
       if kubectl --context "$I" -n "$CTRL_NS" logs -l app.kubernetes.io/name=workspace-controller --all-containers=true --since=15m --tail=-1 \
         | jq -Rre --arg s "$STREAM" 'sub("^\\[[^]]+\\] "; "") | fromjson? | objects | ((.fields | objects | select(has("event"))) // .) | select(.event == "detached_prune_status" and .stream == $s and .ready_for_deletion == true)' >/dev/null; then
         READY=true
         break
       fi
       sleep 5
     done
     echo "detached_prune_status stream=$STREAM ready_for_deletion=$READY"
     test "$READY" = "true"
   )
   ```

   - **(5d) Tombstone PR (`2` distinct non-author approvals because `tombstones.yaml` is Class 3):** remove `streams/<stream>.yaml` and append `<stream>` to `tombstones.yaml` (preserving existing tombstones) on one branch, submit 2 distinct non-author `APPROVED` reviews (`pruefer-eins` and `pruefer-zwei`), wait for `<statusContext>/check` and `<statusContext>/gate` = `success`, merge, then remove snapshots and the Stream namespace and verify it is gone:

   ```sh
   (
     set -euo pipefail
     I="<installation>"; REPO="<owner>/<repository>"; PROBE="<probeUser>"
     STREAM="<usesKernel-true-stream>"; STATUS_CTX="<statusContext>"; LABEL_PREFIX="<labelPrefix>"
     WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT
     CA="$WORK/forgejo-ca.crt"
     kubectl --context "$I" -n zentrale get secret forgejo-tls -o jsonpath='{.data.ca\.crt}' | base64 -d > "$CA"
     umask 077
     TOK=$(kubectl --context "$I" -n zentrale exec deploy/forgejo -c forgejo -- \
       /app/gitea/forgejo-cli --config /etc/forgejo/app.ini admin user generate-access-token \
       --username "$PROBE" --token-name "b6-tomb-$(openssl rand -hex 4)" --scopes write:repository --raw | tr -d '\r\n')
     printf 'Authorization: token %s\n' "$TOK" > "$WORK/probe.hdr"
     fapi() {
       curl -sSf --cacert "$CA" --resolve forgejo.zentrale.svc.cluster.local:8444:127.0.0.1 \
         -H "@$WORK/probe.hdr" -H 'Content-Type: application/json' "$@"
     }

     FILE_SHA=$(fapi "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/streams/$STREAM.yaml?ref=main" | jq -er '.sha')
     TOMB_JSON=$(fapi "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/tombstones.yaml?ref=main")
     TOMB_SHA=$(printf '%s' "$TOMB_JSON" | jq -er '.sha')
     TOMB_CUR=$(printf '%s' "$TOMB_JSON" | jq -er '.content' | tr -d '\r\n' | base64 -d)
     BRANCH="b6-delete-$STREAM-$(openssl rand -hex 3)"
     fapi -X DELETE -d "$(jq -nc --arg sha "$FILE_SHA" --arg br "$BRANCH" --arg msg "chore: remove detached stream $STREAM" \
       '{sha:$sha,branch:"main",new_branch:$br,message:$msg}')" \
       "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/streams/$STREAM.yaml" | jq -er '.commit.sha' >/dev/null
     TOMB_NEW=$(printf '%s\n' "$TOMB_CUR" | python3 -c '
import re, sys
stream = sys.argv[1]
items = []
for line in sys.stdin:
    line = line.split("#", 1)[0].strip()
    m = re.match(r"^tombstones:\s*\[(.*)\]$", line)
    if m:
        items.extend(x.strip().strip("\"\x27") for x in m.group(1).split(",") if x.strip())
    elif line.startswith("- "):
        v = line[2:].strip().strip("\"\x27")
        if v:
            items.append(v)
if stream not in items:
    items.append(stream)
sys.stdout.write("schema: workspaces/v1\ntombstones:\n" + "".join(f"  - {x}\n" for x in dict.fromkeys(items)))
' "$STREAM")
     TOMB_CONTENT=$(printf '%s\n' "$TOMB_NEW" | base64 | tr -d '\n')
     SHA=$(fapi -X PUT -d "$(jq -nc --arg sha "$TOMB_SHA" --arg br "$BRANCH" --arg msg "chore: tombstone stream $STREAM" --arg c "$TOMB_CONTENT" \
       '{sha:$sha,branch:$br,message:$msg,content:$c}')" \
       "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/contents/tombstones.yaml" | jq -er '.commit.sha')
     PR=$(fapi -X POST -d "$(jq -nc --arg t "Remove and tombstone stream $STREAM" --arg br "$BRANCH" '{title:$t,head:$br,base:"main"}')" \
       "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls" | jq -er '.number')

     for u in pruefer-eins pruefer-zwei; do
       REV_TOK=$(kubectl --context "$I" -n zentrale exec deploy/forgejo -c forgejo -- \
         /app/gitea/forgejo-cli --config /etc/forgejo/app.ini admin user generate-access-token \
         --username "$u" --token-name "b6-rev-$(openssl rand -hex 4)" --scopes write:repository --raw | tr -d '\r\n')
       printf 'Authorization: token %s\n' "$REV_TOK" > "$WORK/$u.hdr"
       curl -sSf --cacert "$CA" --resolve forgejo.zentrale.svc.cluster.local:8444:127.0.0.1 \
         -H "@$WORK/$u.hdr" -H 'Content-Type: application/json' -X POST \
         -d '{"event":"APPROVED","body":"probe peer review (tombstone)"}' \
         "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls/$PR/reviews" >/dev/null
     done

     CHECK_STATE=pending; GATE_STATE=pending
     for _ in $(seq 36); do
       STATUS_JSON=$(fapi "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/commits/$SHA/status")
       CHECK_STATE=$(printf '%s' "$STATUS_JSON" | jq -r --arg ctx "$STATUS_CTX/check" '([.statuses[]? | select(.context == $ctx) | (.status // .state)] | first) // "pending"')
       GATE_STATE=$(printf '%s' "$STATUS_JSON" | jq -r --arg ctx "$STATUS_CTX/gate" '([.statuses[]? | select(.context == $ctx) | (.status // .state)] | first) // "pending"')
       case "$CHECK_STATE" in failure|error) break ;; esac
       if [ "$CHECK_STATE" = "success" ] && [ "$GATE_STATE" = "success" ]; then break; fi
       sleep 5
     done
     echo "tombstone PR #$PR check=$CHECK_STATE gate=$GATE_STATE"
     test "$CHECK_STATE" = "success" && test "$GATE_STATE" = "success"
     fapi -X POST -d '{"Do":"merge","delete_branch_after_merge":true}' \
       "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO/pulls/$PR/merge" >/dev/null

     kubectl --context "$I" -n argocd wait "application/stream-$STREAM" --for=delete --timeout=300s
     kubectl --context "$I" -n "stream-$STREAM" delete volumesnapshot --all --ignore-not-found
     kubectl --context "$I" label namespace "stream-$STREAM" "$LABEL_PREFIX/deletion-approved=true" --overwrite
     kubectl --context "$I" delete namespace "stream-$STREAM" --timeout=600s
     ! kubectl --context "$I" get namespace "stream-$STREAM" >/dev/null 2>&1
   )
   ```

   - **(5e) Full throw-away teardown:** once all Streams are removed, run `make abbauen INSTALLATION=<installation> KEYCLOAK_PROXY=http://127.0.0.1:<proxyPort>`: `infra/datenbank` lifts `prevent_destroy` on `aws_db_instance.zentrale` and `aws_s3_bucket.kern_blobs` (`force_destroy = true`), preserves both `aws_kms_key.kern_signer` and `aws_kms_key_policy.kern_signer` in state via `-exclude` (so the kept signing key retains both Deny statements until manual deletion; for an installation last applied before this fix, run `TG_FILTER=./infra/datenbank make ausrollen INSTALLATION=<installation>` once before `make abbauen` so state drops the old policy-to-role dependency edge), `infra/external-secrets` removes `core/kern-views-key` and `core/kern-subject-hmac-keys` with `recovery_window_in_days = 0`, and confirms 0 leftover buckets (`aws s3api head-bucket --bucket <installation>-<account>-kern-blobs` returns 404). Schedule deletion of the retained KMS keys (including `aws_kms_key.kern_signer`) via `Teardown of an installation` step 7. Permanent installations keep `prevent_destroy = true` on `aws_s3_bucket.kern_blobs`, `aws_kms_key.kern_signer`, and `aws_kms_key_policy.kern_signer`.

## Issue #86: cost ledger (`docs/SPEC.md` 6.12)

For one installation, in an account of ours or of another owner; everything below exists exactly while its manifest sets `spec.kosten`. `<installation>`, `<account>`, `<region>` and `<factory>` are its manifest's; `<inst_>` is `<installation>` with `-` replaced by `_`. Every step runs from the repository root of `main`. In this order:

1. **Cost tag keys.** The keys that decide this installation's lines must be active in the account before its export starts: `fabrik.example.org/installation` (the export's filter), `aws:eks:namespace`, `karpenter.sh/nodepool`, `fabrik.example.org/installation-pvc` (the Stream keys), and `aws:eks:cluster-name`. In an account of ours they are in `spec.costAllocationTags` of the account file already. In an account of another owner (`kontoObjekte: vorhanden`) the account file lists, under `spec.costAllocationTags`, only the keys no other repository writes there, each with `uebernehmen: true` if AWS already shows it active, and `spec.costAllocationTagsInstallation: <installation>`; `python3 infra/konten/check.py infra/konten/<account>.yaml` exits 0. Then `TG_FILTER=./infra/konto make ausrollen-plan INSTALLATION=<installation>`: it shows only `aws_ce_cost_allocation_tag.account["<key>"]`, one per listed key (created, or imported with `uebernehmen`), and no bucket, budget, policy or attachment; then `TG_FILTER=./infra/konto make ausrollen INSTALLATION=<installation>`. The one hand step that stays: a key AWS has not yet seen in a bill cannot be activated *(unverified)*; it is applied once the first delivered export carries it, by the same two commands.
2. **Base image.** The publisher's image builds on `docker.io/library/python` of the installation's mirror (`infra/spiegel/images.txt`). `TG_FILTER=./infra/cell make ausrollen-plan INSTALLATION=<installation>` shows `aws_ecr_repository.spiegel["spiegel/docker.io/library/python"]` to add only when no other `docker.io/library/python` image is in the installation's mirror list, otherwise no resource change, and no cost object yet; then `TG_FILTER=./infra/cell make ausrollen INSTALLATION=<installation>` and `make spiegel INSTALLATION=<installation>`, which copies the new tag.
3. **Image and manifest.** The image repository appears only with `spec.kosten`, so the image is built first and its digest is read from the local layout; the push in step 5 keeps it and checks that. The build pulls its base from the installation's registry and needs a login there (`aws ecr get-login-password --region <region> | docker login -u AWS --password-stdin "${REGISTRY%%/*}"`). Where the build machine has none, it takes the base from its public source by the same digest: add `--build-context "$REGISTRY/spiegel/docker.io/library/python:<tag>@<digest>=docker-image://docker.io/library/python@<digest>"` and the same with `$REGISTRY/spiegel/docker.io/library/python:<tag>` to the `docker buildx build` of the block, with `<tag>` and `<digest>` from the `FROM` line of `ledger/Dockerfile` (both forms of that reference, with and without the digest); the push check of step 5 accepted the resulting digest:

```sh
(
  set -euo pipefail
  TOOLCHAIN=$(python3 tools/toolchain/fetch.py --dir); export PATH="$TOOLCHAIN/bin:$PATH"
  REGISTRY=$(cd infra/cell && INSTALLATION=<installation> terragrunt output -raw registry)
  WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT; mkdir -p "$WORK/oci"
  docker buildx build --platform linux/arm64 --provenance=false --sbom=false --build-arg "REGISTRY=$REGISTRY" \
    --output "type=oci,dest=$WORK/publisher.oci.tar" ledger
  tar -xf "$WORK/publisher.oci.tar" -C "$WORK/oci"
  python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["manifests"][0]["digest"])' "$WORK/oci/index.json"
  command cp -f "$WORK/publisher.oci.tar" "${TMPDIR:-/tmp}/kosten-publisher.oci.tar"
)
```

   Set `spec.kosten: {abbild: <digest>, zeitplan: "15 6 * * *"}` in `infra/installationen/<installation>.yaml` on `main`.
4. **Export, bucket and repository.** `TG_FILTER=./infra/cell make ausrollen-plan INSTALLATION=<installation>`: it creates `aws_s3_bucket.kosten` and its versioning, public access block, ownership controls, encryption and policy, `aws_bcmdataexports_export.kosten` and `aws_ecr_repository.spiegel["spiegel/nexus-iac/kosten-publisher"]`, and changes nothing else. Then `TG_FILTER=./infra/cell make ausrollen INSTALLATION=<installation>`. AWS delivers the first export within 24 hours *(unverified)*; the ledger has nothing to build until then and reports the month `ausstehend`.
5. **Push.** With the digest of step 3 as `<digest>`:

```sh
(
  set -euo pipefail
  TOOLCHAIN=$(python3 tools/toolchain/fetch.py --dir); export PATH="$TOOLCHAIN/bin:$PATH"
  REGISTRY=$(cd infra/cell && INSTALLATION=<installation> terragrunt output -raw registry)
  WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT; mkdir -p "$WORK/docker" "$WORK/oci"
  export DOCKER_CONFIG="$WORK/docker"
  aws ecr get-login-password --region <region> | crane auth login "${REGISTRY%%/*}" -u AWS --password-stdin
  tar -xf "${TMPDIR:-/tmp}/kosten-publisher.oci.tar" -C "$WORK/oci"
  crane push "$WORK/oci" "$REGISTRY/spiegel/nexus-iac/kosten-publisher:$(git rev-parse --short=12 HEAD)"
  test "$(crane digest "$REGISTRY/spiegel/nexus-iac/kosten-publisher:$(git rev-parse --short=12 HEAD)")" = "<digest>"
  command rm -f "${TMPDIR:-/tmp}/kosten-publisher.oci.tar"
)
```

6. **Ledger objects.** `TG_FILTER=./ledger/aws make ausrollen-plan INSTALLATION=<installation>`: nine to add (thirteen when `spec.core` is also declared, adding the write-only Pod Identity `aws_iam_policy.model_usage_writer`, `aws_iam_role.model_usage_writer`, `aws_iam_role_policy_attachment.model_usage_writer`, and `aws_eks_pod_identity_association.model_usage_writer` for `observability/otel-collector` to write `s3:PutObject` on `model-usage/*` only, `#106`), nothing else: `aws_athena_workgroup.ledger` (`<installation>-kosten`), `aws_glue_catalog_database.ledger["<inst_>_kosten_roh"]` and `["<inst_>_kosten"]`, `aws_glue_catalog_table.raw["cur_rows"]` and `["model_usage"]`, `aws_iam_policy.publisher`, `aws_iam_role.publisher`, `aws_iam_role_policy_attachment.publisher`, `aws_eks_pod_identity_association.publisher`. Then `TG_FILTER=./ledger/aws make ausrollen INSTALLATION=<installation>`.
7. **Storage class of the Zentrale.** Only with `spec.grundlageVorForgejo`, and before any run that applies `infra/zentrale/wurzel`: its release writes `gp3` with the new tag parameter, and Helm cannot change a StorageClass's immutable parameters, so the upgrade would fail. `TG_FILTER=./infra/zentrale/wurzel make ausrollen-plan INSTALLATION=<installation>` shows the release changed in place (`gp3` with `tagSpecification_1`, and `kostenEnabled`, which admits the publisher to Forgejo); then `kubectl --context <installation> delete storageclass gp3` and at once `TG_FILTER=./infra/zentrale/wurzel make ausrollen INSTALLATION=<installation>`. Helm creates the class again with the tag parameter; Forgejo and Keycloak keep running. Without `spec.grundlageVorForgejo` the host chart's sync replaces `gp3`, `gp3-wegwerf` and `ebs-delete` itself (`Force=true,Replace=true`). Bound volumes keep their tags: only volumes made afterwards carry `fabrik.example.org/installation-pvc`, and an existing Stream volume stays `fixed` until it is recreated.
8. **Board read and merge styles.** `python3 infra/forgejo-bau/bootstrap.py <installation>` sets merge commits and squash merges only on the declaration repository. The same run replaces the controller's token alone when it lacks `read:issue`; then refresh `git-token` and restart the controller as in step 2 of "Raising the workspace layer on a standing installation" below, with no rotation of the other accounts. On an installation that is about to take that section, this is done once there, not twice. The ledger reads the new token at its next run.
9. **Roll out.** `make ausrollen-plan INSTALLATION=<installation>` shows no change in the units applied above, and in the host chart only the new objects in `kosten` (Namespace, NetworkPolicy, CiliumNetworkPolicy, ServiceAccount, Role, RoleBinding, ConfigMap, CronJob), the storage classes, and — when `spec.core` is also declared — `AgentgatewayPolicy/model-gateway-access-log`, `otel-collector` port `4321`, and `costBucket`/`costRegion` on `Application/observability`; then `make ausrollen INSTALLATION=<installation>`.
10. **Model provider credential (Issue `#107`, only when `spec.core.models.{hosted,selfHosted}.auth.secretName` is set).** Add `core-gateway: []` under `namensraeume` in `infra/external-secrets/eingabe/<installation>.yaml` (do **not** list `<secretName>` inside `eingabe/<installation>.yaml`: `infra/external-secrets` creates the empty KMS-encrypted Secrets Manager container `fabrik/<factory>/<installation>/core-gateway/<secretName>` under `ebs_key_arn` automatically whenever `spec.core.models` declares it). Apply `TG_FILTER=./infra/external-secrets make ausrollen INSTALLATION=<installation>` **before** `infra/cell-addons`. Then the **owner** sets the upstream provider API key out-of-band in one command (reading interactively from stdin so the value never enters shell history, OpenTofu state, Git, or agent context; `<key>` defaults to `Authorization`):

```sh
read -rs KEY && KEY_NAME="<key>" KEY="$KEY" python3 -c 'import json, os; print(json.dumps({os.environ["KEY_NAME"]: os.environ["KEY"]}))' | aws secretsmanager put-secret-value --region "<region>" --secret-id "fabrik/<factory>/<installation>/core-gateway/<secretName>" --secret-string file:///dev/stdin && unset KEY
```

    Force-sync ESO in `core-gateway` and verify the `ExternalSecret` is `Ready=True` (zero secret value printed):

```sh
kubectl --context "<installation>" -n core-gateway annotate externalsecret "<secretName>" external-secrets.io/force-sync="$(date +%s)" --overwrite
kubectl --context "<installation>" -n core-gateway wait "externalsecret/<secretName>" --for=condition=Ready=True --timeout=120s
```

    Rotate the provider API key the same way (owner runs `put-secret-value`, then `force-sync`).
11. **Proof and CUR lag measurement (`#86`, `#106`, `#108`).** One publisher run without waiting for the schedule, bounded at 90 minutes and ended by success or failure, whichever comes first:

```sh
(
  set -euo pipefail
  k() { kubectl --context <installation> -n kosten "$@"; }
  k create job --from=cronjob/kosten-publisher kosten-probe
  s=; i=0
  while [ -z "$s" ] && [ "$i" -lt 180 ]; do
    s=$(k get job kosten-probe -o jsonpath='{range .status.conditions[?(@.status=="True")]}{.type}{" "}{end}' | grep -Eo 'Complete|Failed' || true)
    [ -n "$s" ] || { sleep 30; i=$((i + 1)); }
  done
  k logs job/kosten-probe
  test "$s" = Complete
)
```

   The last log line is the JSON evidence with `"status": "succeeded"` (or `ausstehend` before the first delivery) per month and `"configmap": "created"|"updated"|"unchanged"` for the current UTC month. Verify the single-writer MTD handoff ConfigMap without cloud credentials (`schema: workspace-epic-spend/v1`, zero person fields) and measure AWS CUR 2.0 line-arrival lag by comparing `max(line_item_usage_end_date)` against the manifest `LastModified` timestamp:

```sh
kubectl --context <installation> -n kosten get configmap workspace-epic-spend -o jsonpath='{.data.mtd\.json}' | jq '{schema,month,currency,throughDate,totalCents,epics}'
aws s3 ls "s3://<installation>-<account>-kosten/model-usage/BILLING_PERIOD=$(date -u +%Y-%m)/"
```

   The statement of a day, in the Athena console or `aws athena start-query-execution --work-group <installation>-kosten --query-execution-context Database=<inst_>_kosten --query-string "<query>"`; the views hold the month built last in the run (the current one), so a day of the previous month needs a run that ended with it:

```sql
SELECT linie, kosten_art, im_cur, stream, board_repo, board_item, model, waehrung, sum(betrag) AS betrag, sum(tokens) AS tokens
FROM kosten_bezug_tag
WHERE tag = DATE '<YYYY-MM-DD>'
GROUP BY 1, 2, 3, 4, 5, 6, 7, 8
ORDER BY 1, 2, 4, 6
```

One row per Stream, board item, and cost kind (`board-item`: `compute`, `volumes`, `snapshots`, `model`), per Stream without a reference (`unreferenced`), and one row per overhead line; per currency the cloud lines (`im_cur = true`) sum to `betrag_cur` of `abgleich_tag` for that day, and the gateway model lines (`im_cur = false`) reconcile to `model_aufrufe`.

**Teardown.** A throw-away installation's `make abbauen` (Teardown of an installation) destroys `ledger/aws` (the workgroup with `force_destroy`, both Glue databases with every table and view in them, the role, boundary and Pod Identity) and `infra/cell`'s export, bucket (`force_destroy`: delivered bills, day files and statements) and image repository; step 6 of that table finds none of them left. `infra/konto` is in no teardown: the tag keys stay, like state and KMS keys. Nothing here needs `state rm` or a deletion by hand. A permanent installation is never torn down.

## Raising the workspace layer on a standing installation (issue #92)

For an installation that runs an older layer pin and has Streams without `boardItem`, taken to the pin of `infra/installation/schema/PIN.json` (`docs/SPEC.md` 4.6, "Tags of the layer's artifacts"). Every step runs from the root of this repository at `main`, with `bash infra/tunnel.sh <installation>` and `kubectl --context <installation> -n zentrale port-forward --address 127.0.0.1 service/forgejo 8444:8444` open, `python3 infra/zentrale/wurzel/keycloak_proxy.py --context <installation>` running with its port `<port>`, and the A6.3 setup run once in your shell (`I`, `R`, `F`, `REPO`, `CTRL_NS`, `CA`). `TOK` is a token of a member of team `deklaration` with the scopes `write:repository,write:issue`: on a probe minted for `<probeUser>` as in A6.3 Form B; otherwise the person makes it in Forgejo's settings (Applications) and enters it with `read -rs TOK`; `fapi` as in A6.3. With `spec.core`, a pull request also needs `<statusContext>/gate` and its approvals before it merges: two non-author approvals for `installation.yaml` (Class 3), one for a Stream file (Class 2), given by people of the team or, on a probe, by the B6.2 reviewing block ("Probe reviewing accounts").

**Why this order.** Three ordering invariants apply:
1. **Board items (`#92`, only when upgrading from a pre-`boardItem` pin):** the new controller refuses every pull request whose head holds a Stream file without `boardItem` (`stream-board-item-missing`), changed by the pull request or not; the old controller refuses `boardItem` as an unknown field (its `stream.schema.json` has `additionalProperties: false`). Everything else (board, token, artifacts, `installation.yaml`) therefore runs before step 6, and step 7 opens immediately after step 6. Installations that already completed `#92` and `#118` (every Stream already names `boardItem` and `workspace-controller-git` already carries `write:issue,write:repository`) skip steps 1, 2, and 7 and run only steps 3 → 4 → 5 → 5a (when crossing a realm-attribute or FGAP v2 bump such as `7ec2fd3` or `nexus_iac#177` / `08fe31d`) → 6 → 8.
2. **Gateway `AppProject` isolation (`charts/boundary >= 0.1.1-9358720` BEFORE `charts/installation 0.1.6-9358720`) and two-phase `installation.yaml` across `48b7ffc` -> `9358720`:** `charts/installation` `0.1.6` splits per-Stream `core-gateway` `HTTPRoute`/`AgentgatewayPolicy` resources out of `AppProject/workspace-host` (`renderScope: stream`) into dedicated `AppProject/workspace-gateway` + `ApplicationSet/workspace-stream-gateway` (`renderScope: gateway`, `Application/gateway-stream-<name>`), and `charts/boundary` `0.1.1-9358720` adds both `renderScope` and zero-egress `pushBroker` NetworkPolicies. Therefore **every** ring crossing `48b7ffc` -> `9358720` (or hosting `pushBroker` Streams) MUST raise `boundaryChart` to `>= 0.1.1-9358720` in step 4 and sync every `Application/stream-<name>` to `Synced/Healthy` in step 5 **before** applying `infra/cell-addons` (`charts/installation` `0.1.6-9358720`) in step 6. In addition, on a standing `spec.core` installation whose running `workspace-controller` is still at `48b7ffc`, the old controller's closed `installation.core.gateway` validator rejects `9358720`-only keys (`core.gateway.internalGatewayName`/`internalPort`/`internalMaxRequestBytes`/`internalAccessLogCollector`, `core.schedulers`/`core.schedulerRuntime`, and `core.adapters.declared[].kind`): step 5 MUST therefore merge a ring-`boundaryChart`-only PR first (omitting those `9358720`-only keys while `48b7ffc` still judges), step 6 rolls the `9358720` controller + `charts/installation` `0.1.6-9358720`, and step 6b then runs `infra/installation` from the `9358720` checkout to merge the full `installation.yaml`. Enable `spec.core.models.*.auth.secretName` (`#107`) or `spec.workspaces.budgets` (`#108`) only after step 6 (and step 6b on `spec.core`) finishes with `Application/installation`, every `Application/stream-<name>`, and (with `spec.core`) every `Application/gateway-stream-<name>` `Synced/Healthy`.
3. **Keycloak realm mapper allowlist & FGAP v2 `ebene2` group permissions (`infra/zentrale/keycloak` BEFORE step 6 when upgrading from a pin older than `7ec2fd3` or a `nexus_iac` checkout predating `nexus_iac#177`):** Keycloak 26.8.2 lets a least-privilege `manage-clients` administrator write only the protocol mapper types listed in the realm attribute `allowedProtocolMapperTypesForClientAdministrators`, and `08fe31d` or newer (current pin `b7dbe6f`) additionally reconciles canonical `/{factory}/{stream}/{role}` realm groups under `realm-management` `query-groups` + FGAP v2 `ebene2` permissions (`nexus_iac#177`). Run step 5a (`infra/zentrale/keycloak`) **before** step 6 rolls `workspace-controller:0.1.6-08fe31d` or newer (current pin `0.1.6-b7dbe6f`); otherwise the controller receives `HTTP 403` when reconciling `stream-<name>-apps` or enterprise role subgroups (recoverable once step 5a runs). Applying step 5a while the older controller runs is harmless, and if `infra/zentrale/keycloak` was already applied from `>= eea8b03` (`nexus_iac#177`), step 5a cleanly plans `No changes.`.

**0. The mirror's build project** (issue #90, `docs/SPEC.md` 4.9), only with `spec.registry.art: eigen`, before anything that needs `make spiegel` (a new host chart version such as `0.1.24`, a new line of `infra/spiegel/images.txt`). Until this apply has run, `make spiegel` stops before any push with `make spiegel: infra/cell has no output spiegel_projekt to read: apply it from this checkout first …`.

```sh
TG_FILTER=./infra/cell make ausrollen-plan INSTALLATION="$I"
TG_FILTER=./infra/cell make ausrollen INSTALLATION="$I"
```

The plan must show `Plan: 6 to add, 0 to change, 0 to destroy.` with exactly `aws_cloudwatch_log_group.spiegel[0]`, `aws_iam_policy.spiegel_boundary[0]`, `aws_iam_role.spiegel[0]`, `aws_iam_role_policy.spiegel[0]`, `aws_security_group.spiegel[0]` and `aws_codebuild_project.spiegel[0]`, and the new output `spiegel_projekt`; anything else, stop. The apply ends `Apply complete! Resources: 6 added, 0 changed, 0 destroyed.` An installation that already holds the six from before the interface rights of `docs/SPEC.md` 4.9 shows instead `Plan: 0 to add, 2 to change, 0 to destroy.`, `aws_iam_role_policy.spiegel[0]` and `aws_iam_policy.spiegel_boundary[0]` updated in place. Nothing that runs changes. Then `make spiegel INSTALLATION="$I"` only when a chart or a line is new; every line already mirrored prints `present <ref>`.

**1. Board, issues unit and the controller's token** (`infra/forgejo-bau/bootstrap.py`, `docs/SPEC.md` 4.8). Record the hash of `git-token` first, then read the dry run:

```sh
GH=$(kubectl --context "$I" -n "$CTRL_NS" get secret git-token -o jsonpath='{.metadata.annotations.reconcile\.external-secrets\.io/data-hash}')
python3 infra/forgejo-bau/bootstrap.py --dry-run "$I"
```

The dry run shows `plan: POST /repos/<owner>/<repository>/labels` twice (`kind/epic`, `kind/task`), `plan: PATCH /teams/<id>` (the issues unit of team `deklaration`), `plan: PATCH /repos/<owner>/<repository>` only if the issues unit is off, and for `workspace-controller-git` alone the line `token of workspace-controller-git: scopes differ from write:issue,write:repository; …`, `plan: DELETE /admin/users/workspace-controller-git`, `plan: POST /admin/users`, `plan: PUT /repos/<owner>/<repository>/collaborators/workspace-controller-git` and `plan: token for workspace-controller-git -> secretsmanager`. If `argocd-deklaration` or `nexus-kernel-git` shows the same lines, stop: their tokens carry other scopes than declared, which this order does not expect. Then `python3 infra/forgejo-bau/bootstrap.py "$I"`: it prints `issued: token workspace-controller-git-…` and `done`. At once a second dry run, which must find nothing left to do:

```sh
if ! OUT=$(python3 infra/forgejo-bau/bootstrap.py --dry-run "$I" 2>&1); then printf '%s\n' "$OUT"; echo "STOP: the dry run failed"
elif printf '%s\n' "$OUT" | grep -E 'plan:|scopes differ'; then echo "STOP: the bootstrap does not settle"
else echo "settled"; fi
```

Expected: `settled`. `STOP: the dry run failed` (with its output above) means the dry run itself did not run through: stop and bring its output to the issue. Any `plan:` line or `scopes differ` means the scope comparison does not match what Forgejo stored, and every further run would replace that account's token again: stop, run the bootstrap no third time, and bring the printed lines to the issue. From the real run until step 2 has rolled the controller, the controller's old token is gone and it posts no status, so run steps 1 and 2 together.

The person who owns the cost of the existing Streams makes their task (or one per Stream; a person's step, in the browser with the label `kind/task`, or with `TOK`):

```sh
U="https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO"
TASK_LABEL=$(fapi "$U/labels" | jq -er '.[] | select(.name == "kind/task") | .id')
ITEM=$(fapi -X POST -d "$(jq -nc --argjson l "$TASK_LABEL" '{title:"Existing Streams",labels:[$l]}')" "$U/issues" | jq -er '.number'); echo "ITEM=$ITEM"
```

**2. The controller reads the new token.** The old controller keeps working with it (it never needed `read:issue` or `write:issue`). This is B3.7 step (5) of Issue #10 (B3) for `git-token` alone; no other Secret changed:

```sh
kubectl --context "$I" -n "$CTRL_NS" annotate externalsecret git-token external-secrets.io/force-sync="$(date +%s)" --overwrite
i=0; until [ "$(kubectl --context "$I" -n "$CTRL_NS" get secret git-token -o jsonpath='{.metadata.annotations.reconcile\.external-secrets\.io/data-hash}')" != "$GH" ]; do i=$((i + 1)); [ "$i" -lt 30 ] || { echo "git-token did not change" >&2; break; }; sleep 2; done
kubectl --context "$I" -n "$CTRL_NS" rollout restart deploy/workspace-controller && kubectl --context "$I" -n "$CTRL_NS" rollout status deploy/workspace-controller --timeout=300s
```

Expected output: `deployment "workspace-controller" successfully rolled out`, and no `git-token did not change`.

**3. Build and push the layer's artifacts:** A6.1 as it stands, with `<layerDir>` a checkout of `nexus-workspaces` that holds the pinned commit. Expected output: `commit: <PIN commit>`, `installationChart: <ver>-<commit7>@sha256:…`, `boundaryChart: <ver>-<commit7>@sha256:…`, `controller.image: <installation chart ver>-<commit7>@sha256:… (linux/arm64)`, and with `spec.core` `adapterChart: <ver>-<commit7>@sha256:…`. Each of the four tags (installation chart, boundary chart, controller image, and the adapter chart, which A6.1 pushes wherever its ECR repository exists, that is with `spec.core`, even when the manifest sets no `spec.core.adapterChart`) is new, so no push meets an existing one; without `spec.core` there are three.

**4. The manifest.** Set in `infra/installationen/<installation>.yaml` (not committed): `spec.workspaces.installationChart` `{commit, version, digest}`, `spec.workspaces.controller.image` `{tag, digest}`, `boundaryChart` `{version, digest}` of each ring you raise now (**all rings** when crossing `charts/installation` `<= 0.1.5` → `0.1.6` or crossing `48b7ffc` → `9358720` / hosting `pushBroker` Streams so every ring runs `boundaryChart >= 0.1.1-9358720`; on later bumps within `>= 0.1.6-9358720`, a ring left alone keeps its pin, layer `SPEC.md` 10.3), and `spec.core.adapterChart` `{version, digest}` only where the manifest already has it or binding adapters are wanted (W1; `>= 0.2.0-9358720` when declaring `kind: schema-pg-rds`). Leave `spec.workspaces.budgets`, `spec.core.models.*.auth.secretName`, and any new `spec.core.schedulers` / `kind: schema-pg-rds` entries unchanged until after step 6 (and step 6b on `spec.core`) confirms `Application/installation` `0.1.6-9358720` and `Application/gateway-stream-*` are `Synced/Healthy`. Then `python3 infra/installationen/check.py infra/installationen/<installation>.yaml` prints `0 finding(s)`.

**5. `installation.yaml` while the old controller judges.** Only `infra/installation` (an output, no resource), so `infra/cell-addons` does not yet switch the controller.

- **Important when crossing `48b7ffc` → `9358720` with `spec.core`:** the standing `48b7ffc` controller enforces a closed `installation.core.gateway` schema and rejects `9358720`-only keys (`core.gateway.internalGatewayName`, `internalPort`, `internalMaxRequestBytes`, `internalAccessLogCollector`, `core.schedulers`/`core.schedulerRuntime`, and `core.adapters.declared[].kind`) that `infra/installation/main.tf` emits under the `9358720` schema. On a standing `spec.core` installation crossing `48b7ffc` → `9358720`, generate the step-5 `installation.yaml` by updating **only** each ring's `boundaryChart` pin to `0.1.1-9358720@<digest>` (and existing `adapterChart` if already present, without `declared[].kind`, `core.schedulers`, or `core.gateway.internal*` — for example by rendering `infra/installation` with `-var=schema_path=<prior-48b7ffc-installation.schema.json>` or updating only the `boundaryChart` lines of `origin/main:installation.yaml` and validating against the `48b7ffc` schema). Merge that `boundaryChart`-only PR first while `48b7ffc` still judges, sync every `Application/stream-<name>`, roll the `9358720` controller in step 6, and then run step 6b below from the `9358720` checkout.
- **Standalone (no `spec.core`) or bumps already on `>= 9358720`:** render directly from the new checkout:

```sh
TG_FILTER=./infra/installation make ausrollen-plan INSTALLATION="$I" KEYCLOAK_PROXY=http://127.0.0.1:<port>
TG_FILTER=./infra/installation make ausrollen INSTALLATION="$I" KEYCLOAK_PROXY=http://127.0.0.1:<port>
(cd infra/installation && INSTALLATION="$I" terragrunt output -raw installation_yaml) > /tmp/installation.yaml
"$(python3 tools/toolchain/fetch.py --dir)/bin/jv" infra/installation/schema/installation.schema.json /tmp/installation.yaml
make installation-diff INSTALLATION="$I"
```

The plan shows no resource, only the output `installation_yaml` changed; `jv` prints `instance /tmp/installation.yaml: ok`; `make installation-diff` ends `make: *** [installation-diff] Error 1` (its recipe exits 1 on a drift; `make` itself then exits 2, as for any recipe that fails: a drift shows as `make: *** [installation-diff] Error 1` below a unified diff whose header is `--- origin/main:installation.yaml`; any other `Error <n>` without a diff (a missing clone or a wrong origin is `Error 2`) is a real error, not a drift), and its diff holds only the `boundaryChart` line of each raised ring (`…/charts/boundary:<ver>-<commit7>@sha256:…`) — and on bumps already on `>= 9358720`, any updated `adapterChart` / `core.adapters` block. Open and merge the pull request:

```sh
FILE_SHA=$(fapi "$U/contents/installation.yaml?ref=main" | jq -er '.sha')
SHA=$(fapi -X PUT -d "$(jq -nc --arg sha "$FILE_SHA" --arg c "$(base64 < /tmp/installation.yaml | tr -d '\n')" \
  '{sha:$sha,branch:"main",new_branch:"layer-pin",message:"chore: raise the workspace layer",content:$c}')" "$U/contents/installation.yaml" | jq -er '.commit.sha')
PR=$(fapi -X POST -d '{"title":"Raise the workspace layer","head":"layer-pin","base":"main"}' "$U/pulls" | jq -er '.number')
for _ in $(seq 60); do fapi "$U/commits/$SHA/status" | jq -r '.statuses[]? | "\(.context) \(.status // .state)"'; echo; sleep 10; done | grep -m1 -E '/check (success|failure|error)'
```

The wait loops of this section end on `grep -m1`, which closes the pipe once it has its line: under `set -o pipefail` the pipeline then returns 141 although `grep` found the line, so run them without `pipefail` (`set +o pipefail`), where the status is `grep`'s. Expected: `<statusContext>/check success` (with `spec.core` then the approvals and `<statusContext>/gate success`); merge with `fapi -X POST -d '{"Do":"merge","delete_branch_after_merge":true}' "$U/pulls/$PR/merge"`. On standalone / `>= 9358720` bumps `make installation-diff INSTALLATION="$I"` now exits 0 (on a `spec.core` `48b7ffc` → `9358720` crossing, `make installation-diff` settles in step 6b after the `9358720` controller arrives). Wait until **every** `Application/stream-<name>` of every raised ring (**every** ring when crossing `48b7ffc` → `9358720` or `boundaryChart` `< 0.1.1`) has synced to the new boundary digest and reports `Synced/Healthy` before proceeding to step 6; its objects do not change for a Stream without `applications` or `pushBroker`, and no virtual cluster restarts.

**5a. Keycloak realm mapper allowlist & FGAP v2 `ebene2` permissions (`infra/zentrale/keycloak`, before step 6 when upgrading from a pin older than `7ec2fd3` or a `nexus_iac` checkout predating `nexus_iac#177`)** *(unverified: live AWS plan/apply not yet run on `b7dbe6f`)*.

```sh
TG_FILTER=./infra/zentrale/keycloak make ausrollen-plan INSTALLATION="$I" KEYCLOAK_PROXY=http://127.0.0.1:<port>
TG_FILTER=./infra/zentrale/keycloak make ausrollen INSTALLATION="$I" KEYCLOAK_PROXY=http://127.0.0.1:<port>
TG_FILTER=./infra/zentrale/keycloak make ausrollen-plan INSTALLATION="$I" KEYCLOAK_PROXY=http://127.0.0.1:<port>
```

Expected: if upgrading from before `7ec2fd3` / `nexus_iac#177`, the first plan updates `keycloak_realm.realm` in place (`allowedProtocolMapperTypesForClientAdministrators` gains `,oidc-usermodel-property-mapper`, `edit_username_allowed = false`) and/or adds the `nexus_iac#177` `query-groups` + FGAP v2 `ebene2` group policy/permission resources with `0 to destroy` (if `infra/zentrale/keycloak` was already applied from `>= eea8b03`, the first plan shows `No changes.`); any destroy or unrelated change, stop. The second plan ends with `No changes.`

**6. The controller and the installation chart.** (Only after step 5 has synced every ring's `Application/stream-<name>` to `boundaryChart >= 0.1.1-9358720`, and after step 5a when upgrading from before `7ec2fd3` / `nexus_iac#177`.)

```sh
TG_FILTER=./infra/cell-addons make ausrollen-plan INSTALLATION="$I"
TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION="$I"
TAG=$(python3 -c 'import sys; sys.path.insert(0, "infra/installationen"); import check; print(check.parse_yaml(open(sys.argv[1]).read())["spec"]["workspaces"]["controller"]["image"]["tag"])' "infra/installationen/$I.yaml")
i=0; until kubectl --context "$I" -n "$CTRL_NS" get deploy workspace-controller -o jsonpath='{..image}' | grep -q ":$TAG@" \
  && [ "$(kubectl --context "$I" -n argocd get application installation -o jsonpath='{.status.sync.status}/{.status.health.status}')" = Synced/Healthy ]; do
  i=$((i + 1)); [ "$i" -lt 60 ] || { echo "the new controller did not arrive" >&2; break; }; sleep 10; done
kubectl --context "$I" -n argocd get application installation -o jsonpath='{.status.sync.status}/{.status.health.status}{"\n"}'
kubectl --context "$I" -n "$CTRL_NS" rollout status deploy/workspace-controller --timeout=300s
kubectl --context "$I" -n "$CTRL_NS" get deploy workspace-controller -o jsonpath='{..image}{"\n"}'
kubectl --context "$I" -n "$CTRL_NS" get pods -l app.kubernetes.io/name=workspace-controller -o wide
kubectl --context "$I" -n argocd get application -l '<labelPrefix>/stream' -o jsonpath='{range .items[*]}{.metadata.name}={.spec.project}:{.status.sync.status}/{.status.health.status}{"\n"}{end}'
```

The plan must show `helm_release.installation[0]` updated in place (installation chart digest, controller image tag/digest, and `controller.topologySpreadConstraints` when crossing to `0.1.6`), and the `data.aws_ecr_image` reads. `helm_release.host[0]` changes too wherever it exists, that is wherever the manifest has no `spec.wiederaufbauVon` (`count = local.standalone` in `infra/cell-addons/host.tf`): its values carry the whole manifest (`merge(local.manifest, …)`), so exactly the lines step 4 changed change there (plus `spec.host.chart` when also raising host chart to `0.1.40`), and the plan is `0 to add, 2 to change, 0 to destroy`. Only a throw-away rebuild (`spec.wiederaufbauVon`) has no host release and shows `0 to add, 1 to change, 0 to destroy`; anything else, stop. The loop waits until the Deployment runs the new tag and Application `installation` is `Synced/Healthy` (a `rollout status` right after the apply passes on the old Deployment); the lines after it are read only then. Expected: `Synced/Healthy`, the rollout done, the two `workspace-controller` pods spread across both `system-ondemand` nodes (`controller.topologySpreadConstraints`), the image `…/nexus-workspaces/workspace-controller:<ver>-<commit7>@sha256:…`, and every `stream-<name>` (`workspace-host`) plus — with `spec.core` — every `gateway-stream-<name>` (`workspace-gateway`) reporting `Synced/Healthy` (confirming clean ownership handover of `core-gateway` `HTTPRoute`/`AgentgatewayPolicy`). If the installation has not yet added `boardItem` to its Stream files, every pull request fails from here until step 7 merges; otherwise skip step 7 and proceed to step 6b (with `spec.core` crossing `48b7ffc` → `9358720`) and then step 8.

**6b. Full `9358720` `installation.yaml` after the new controller is live (standing `spec.core` installations crossing `48b7ffc` → `9358720`).** Once step 6 has rolled `workspace-controller` to `0.1.6-9358720` (and step 7 has merged if `boardItem` was added), run `infra/installation` from the `9358720` checkout, validate `/tmp/installation.yaml` with `jv` against `infra/installation/schema/installation.schema.json`, and open and merge the Class 3 PR using the exact commands of step 5 so `core.gateway.internalGatewayName` / `internalPort` / `internalMaxRequestBytes` / `internalAccessLogCollector` (plus any optional `core.adapters.declared[].kind` or `core.schedulers` / `core.schedulerRuntime`) land on `main` under the `9358720` controller. Verify `make installation-diff INSTALLATION="$I"` exits 0 and `Application/installation` stays `Synced/Healthy`; only then enable `spec.core.models.*.auth.secretName` (`#107`), `spec.workspaces.budgets` (`#108`), `kind: schema-pg-rds`, or `spec.core.schedulers` in a follow-up rollout.

**7. At once: every existing Stream names its board item,** in one pull request:

```sh
FIRST=1
for P in $(fapi "$U/contents/streams?ref=main" | jq -r '.[] | select(.type == "file") | .path'); do
  J=$(fapi "$U/contents/$P?ref=main"); S=$(printf '%s' "$J" | jq -er .sha)
  C=$(printf '%s' "$J" | jq -er .content | base64 -d | awk -v n="$ITEM" '{print} /^stream:[[:space:]]*(#.*)?$/ {print "  boardItem: " n}' | base64 | tr -d '\n')
  if [ "$FIRST" = 1 ]; then B='{sha:$s,branch:"main",new_branch:"board-items",message:"feat: name the board item of every Stream",content:$c}'; FIRST=0
  else B='{sha:$s,branch:"board-items",message:"feat: name the board item of every Stream",content:$c}'; fi
  SHA=$(fapi -X PUT -d "$(jq -nc --arg s "$S" --arg c "$C" "$B")" "$U/contents/$P" | jq -er .commit.sha)
done
N=0; ONE=0
for P in $(fapi "$U/contents/streams?ref=board-items" | jq -r '.[] | select(.type == "file") | .path'); do
  N=$((N + 1)); [ "$(fapi "$U/contents/$P?ref=board-items" | jq -er .content | base64 -d | grep -c '^  boardItem: ')" = 1 ] && ONE=$((ONE + 1))
done
echo "Stream files: $N, with exactly one boardItem: $ONE"
if [ "$N" = "$ONE" ]; then
  PR=$(fapi -X POST -d '{"title":"Board item of every Stream","head":"board-items","base":"main"}' "$U/pulls" | jq -er '.number')
  for _ in $(seq 60); do fapi "$U/commits/$SHA/status" | jq -r '.statuses[]? | "\(.context) \(.status // .state)"'; echo; sleep 10; done | grep -m1 -E '/check (success|failure|error)'
else echo "STOP: no pull request opened"; fi
```

Expected: the two counts equal, then `<statusContext>/check success`. If they differ, no pull request is opened and nothing is waited for (`STOP: no pull request opened`): stop, fix the file without its line on the branch `board-items` by hand, and run only the count and the pull request again. Merge as in step 5 (with `spec.core` after one approval and `<statusContext>/gate success`). The controller reads the item of every Stream file the pull request changes, here all of them. Afterwards each `Application/stream-<name>` syncs once (its values now carry `boardItem`) and stays `Synced/Healthy`, its objects unchanged:

```sh
kubectl --context "$I" -n argocd get application -l '<labelPrefix>/stream' -o jsonpath='{range .items[*]}{.metadata.name}={.status.sync.status}/{.status.health.status}{"\n"}{end}'
for P in $(fapi "$U/contents/streams?ref=main" | jq -r '.[] | select(.type == "file") | .path'); do fapi "$U/contents/$P?ref=main" | jq -er .content | base64 -d | grep -H --label="$P" '^  boardItem:'; done
```

**8. Close.** `make ausrollen-plan INSTALLATION="$I" KEYCLOAK_PROXY=http://127.0.0.1:<port>` shows no resource change and only `infra/cell`'s output `cell_identity` changing, in `manifest_sha256` and, where the installation has no end, `ownership.shared_manifest_sha256` (both the hash of the manifest, `infra/cell/identity.tf`), and no unit plans a change to an account-wide object; then `make ausrollen INSTALLATION="$I" KEYCLOAK_PROXY=http://127.0.0.1:<port>` (`0` resource changes) and `make installation-diff INSTALLATION="$I"` exits 0 with no output.

**The board rule, shown by four pull requests** that are not merged and change only the board item of ONE existing Stream file `streams/<stream>.yaml` (fill in the name of a Stream of the declaration repository). A pull request that adds a Stream would not do: on an installation at its capacity it fails on `capacity-cpu-exceeded` (W38) first, and the status description names only the first finding. The four point `boardItem` at a new open `kind/task` issue made for it, drop it, point it at `999999`, and at an issue without a label:

```sh
P=streams/<stream>.yaml
J=$(fapi "$U/contents/$P?ref=main"); FS=$(printf '%s' "$J" | jq -er .sha)
mk() {  # $1 branch, $2 replacement for the boardItem line or "" to drop it; prints the head commit
  C=$(printf '%s' "$J" | jq -er .content | base64 -d | awk -v r="$2" '/^  boardItem: / { if (r != "") print r; next } { print }' | base64 | tr -d '\n')
  HS=$(fapi -X PUT -d "$(jq -nc --arg s "$FS" --arg c "$C" --arg b "$1" '{sha:$s,branch:"main",new_branch:$b,message:"feat: board probe",content:$c}')" "$U/contents/$P" | jq -er '.commit.sha')
  fapi -X POST -d "$(jq -nc --arg b "$1" '{title:$b,head:$b,base:"main"}')" "$U/pulls" | jq -er '"PR #\(.number)"' >&2; echo "$HS"; }
st() { for _ in $(seq 30); do X=$(fapi "$U/commits/$1/status" | jq -r '.statuses[]? | select(.context | endswith("/check")) | "\(.status // .state) \(.description)"'); case "$X" in success*|failure*|error*) echo "$X"; return ;; esac; sleep 10; done; echo "pending"; }
TL=$(fapi "$U/labels" | jq -er '.[] | select(.name == "kind/task") | .id')
OK=$(fapi -X POST -d "$(jq -nc --argjson l "$TL" '{title:"Board probe task",labels:[$l]}')" "$U/issues" | jq -er '.number')
NL=$(fapi -X POST -d '{"title":"Not on the board"}' "$U/issues" | jq -er '.number')
st "$(mk board-ok "  boardItem: $OK")"
st "$(mk board-none "")"
st "$(mk board-missing "  boardItem: 999999")"
st "$(mk board-unlabelled "  boardItem: $NL")"
```

Expected, one line each, as on the run of 2026-11-26: `success Declaration check passed (…)`; `failure … [stream-board-item-missing W43] streams/<stream>.yaml: …`; `failure … [board-item-not-found W44] …`; `failure … [board-item-not-epic-or-task W45] …` (the wording is the layer's proposal). Post the four lines at the issue. Then close each pull request without merging and delete its branch, and close the two issues made for the block: `fapi -X PATCH -d '{"state":"closed"}' "$U/pulls/<n>"`, `fapi -X DELETE "$U/branches/<branch>"`, `fapi -X PATCH -d '{"state":"closed"}' "$U/issues/$OK"`, `fapi -X PATCH -d '{"state":"closed"}' "$U/issues/$NL"`.

## Switching on the application entry on a standing installation (issue #91)

For an installation that runs without `spec.eintritt.appDomain` and gets it: the entry's listener `apps` for `*.<appDomain>`, then a Stream's applications behind its login proxy (`docs/SPEC.md` 4.4, layer `SPEC.md` 5.9). Every step runs from the root of this repository at `main`, with the tunnel, the Forgejo port-forward, `keycloak_proxy.py` with its port `<port>` and the A6.3 setup (`I`, `R`, `F`, `REPO`, `CTRL_NS`, `CA`, `TOK`, `fapi`) as in "Raising the workspace layer on a standing installation". Steps 1 to 5 ran on 2026-11-26 from `main` `cd76841` with the layer at `e9a60f4`.

**With "Replacing the entry CA".** Setting `appDomain` changes the names `entry-ca` permits (host chart `0.1.25` and newer), and cert-manager does not issue the CA again for that alone. Order when both are due, in one shell: first the record block of step 1 of "Replacing the entry CA" (`NS`, `/tmp/entry-ca-old.pem`, `OLD`), before anything is rolled out; then steps 1 to 3 here (the chart raise and `appDomain` in one manifest change, which is that section's steps 1 and 2 as well), and after step 2 here that section's step 2 reads: `Synced/Healthy`, `nameConstraints` on `Certificate/entry-ca` with `<appDomain>` among the domains, and the Secret still at `$OLD`; then steps 3 to 5 of "Replacing the entry CA" (a new CA that permits `<appDomain>`); then steps 4 to 7 here. Where the old CA already carries constraints (host chart `0.1.25` or newer), a browser that trusts it refuses `*.<appDomain>` until that replacement, although `Certificate/entry-apps-tls` is `Ready`; coming from `0.1.24` the old CA has no constraints and accepts the new leaf, and the replacement is due all the same.

**1. The manifest.** In `infra/installationen/<installation>.yaml` (not committed): `spec.eintritt.appDomain` (neither `spec.eintritt.domain` nor a parent or child of it), `spec.host.chart` `{version, digest}` of a host chart with the listener `apps` and the constrained CA, `0.1.25` or newer (the run of 2026-11-26 used `0.1.24`, which has the listener without the constraints), with the digest `make spiegel INSTALLATION="$I"` printed, and `spec.workspaces.capacity` only where a further Stream is to fit. `python3 infra/installationen/check.py infra/installationen/<installation>.yaml` prints `1 manifest(s), 0 finding(s)`.

**2. The host chart.**

```sh
TG_FILTER=./infra/cell-addons make ausrollen-plan INSTALLATION="$I"
TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION="$I"
```

The plan shows `Plan: 0 to add, 1 to change, 0 to destroy.`, only `helm_release.host[0]`, whose changed value lines are `+ "appDomain"`, the host chart's `{version, digest}`, the Application's `targetRevision`, and the capacity `{cpu, memory}` where step 1 changed it. `helm_release.installation[0]` does not change where `spec.workspaces.connect` was already set (it passes `connect.proxy.image` already); without `connect` it changes too and gains `connect.proxy.image` (`infra/cell-addons/installation.tf`) *(unverified: the run had `connect`)*. Anything else, stop. The apply ends `Apply complete! Resources: 0 added, 1 changed, 0 destroyed.`

**2a. The identity service admits the login proxies** (issue #103):

```sh
TG_FILTER=./infra/zentrale/wurzel make ausrollen-plan INSTALLATION="$I"
TG_FILTER=./infra/zentrale/wurzel make ausrollen INSTALLATION="$I"
kubectl --context "$I" -n zentrale get networkpolicy zentrale-keycloak -o jsonpath='{range .spec.ingress[0].from[*]}{.namespaceSelector}{" "}{.podSelector}{"\n"}{end}' | grep apps-login
```

Without `spec.core` the plan shows `Plan: 0 to add, 1 to change, 0 to destroy.`, only `helm_release.zentrale` updated in place: its values gain `+ "applicationsEnabled": true` and its description carries the new chart hash. With `spec.core`, as on the run of 2026-11-26, it shows `Plan: 1 to add, 1 to change, 1 to destroy.`: the same update of `helm_release.zentrale`, and `terraform_data.kern_db_secrets[0]` replaced, since its `triggers_replace` holds the chart hash and the values hash (the wait helper of A5/B6, no cloud object); the apply ends `Apply complete! Resources: 1 added, 1 changed, 1 destroyed.` Anything else, stop. Keycloak and Forgejo do not restart, since only the NetworkPolicy changes; only the `forgejo-admin` hook pod runs again. The last line prints the two `apps-login` peers: namespaces with `<labelPrefix>/stream` and either `<labelPrefix>/applications: "true"` or `<labelPrefix>/terminal: "true"`, pods `apps-login`. Without this step a Stream's `apps-login` times out on the issuer's discovery and never becomes available (standing installations that ran step 2a before `stream.terminal` support must re-apply `infra/zentrale/wurzel` before declaring a terminal-only Stream). Once this commit is on `main`, the plan of `infra/zentrale/wurzel` shows the same update on every installation (the chart hash changes), there without `applicationsEnabled`.

**3. Read-backs**, after about 75 s on the run of 2026-11-26:

```sh
kubectl --context "$I" -n argocd get application host -o jsonpath='{.status.sync.status}/{.status.health.status} {.status.sync.revision}{"\n"}'
kubectl --context "$I" -n agentgateway-system get gateway entry -o jsonpath='{range .spec.listeners[*]}{.name} {.hostname}{"\n"}{end}'
kubectl --context "$I" -n agentgateway-system get gateway entry -o jsonpath='{range .status.listeners[?(@.name=="apps")]}{.name} Programmed={.conditions[?(@.type=="Programmed")].status} attachedRoutes={.attachedRoutes}{"\n"}{end}'
kubectl --context "$I" -n agentgateway-system get certificate entry-apps-tls -o jsonpath='Ready={.status.conditions[?(@.type=="Ready")].status} {.spec.dnsNames}{"\n"}'
```

Expected: `Synced/Healthy` with the digest of step 1; the listeners `streams *.<domain>`, `connect <connect host>` (with `spec.workspaces.connect`) and `apps *.<appDomain>`; `apps Programmed=True attachedRoutes=0`; `Ready=True ["*.<appDomain>"]`.

**4. `installation.yaml`.** As step 5 of "Raising the workspace layer on a standing installation": `TG_FILTER=./infra/installation make ausrollen-plan INSTALLATION="$I" KEYCLOAK_PROXY=http://127.0.0.1:<port>` shows no resource, only the output `installation_yaml`; apply it, write `/tmp/installation.yaml`, check it with `jv`, and open the pull request with a branch and title of its own (for example `app-domain`, "Open the application entry"). `make installation-diff INSTALLATION="$I"` before it shows only `installation.entry.appDomain` and, where step 1 changed it, `installation.capacity`. The file is Class 3: with `spec.core` it merges after two non-author approvals, `<statusContext>/check success` and `<statusContext>/gate success`. After the merge `make installation-diff INSTALLATION="$I"` exits 0.

**5. Close.** `make ausrollen-plan INSTALLATION="$I" KEYCLOAK_PROXY=http://127.0.0.1:<port>`: no unit plans a resource change, and `infra/cell` changes only its output `cell_identity`, as in step 8 of "Raising the workspace layer on a standing installation".

**6. A Stream declares an application**, by pull request to its file `streams/<stream>.yaml` (layer schema `schemas/stream.schema.json`: `applications` and `applicationRoles` come together; `port` is the Service's port and equals its target port). Record the virtual control planes first, so that step 6's last check can show that only this Stream's restarted:

```sh
S=<stream>
kubectl --context "$I" get pods -A -l app=vcluster -o custom-columns=NS:.metadata.namespace,NAME:.metadata.name,START:.metadata.creationTimestamp --no-headers > /tmp/vc-before.txt
U="https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/$REPO"; P="streams/$S.yaml"
J=$(fapi "$U/contents/$P?ref=main"); FS=$(printf '%s' "$J" | jq -er .sha)
if printf '%s' "$J" | jq -er .content | base64 -d | grep -qE '^  (applications|applicationRoles):'; then
  echo "STOP: $P declares applications already; add the entry to its lists by hand"
else
  C=$(printf '%s' "$J" | jq -er .content | base64 -d | awk '{print} /^stream:[[:space:]]*(#.*)?$/ {
    print "  applications:"; print "    - {namespace: web, service: echo, port: 8080, path: /}"; print "  applicationRoles: [admin]"}' | base64 | tr -d '\n')
  SHA=$(fapi -X PUT -d "$(jq -nc --arg s "$FS" --arg c "$C" '{sha:$s,branch:"main",new_branch:"app-echo",message:"feat: open the application echo",content:$c}')" "$U/contents/$P" | jq -er .commit.sha)
  PR=$(fapi -X POST -d '{"title":"Open the application echo","head":"app-echo","base":"main"}' "$U/pulls" | jq -er '.number')
fi
```

Then wait and merge as A6.6 step 1 from its `st()` line on (`U`, `SHA`, `PR` and `CORE` set; one approval, the file is Class 2). The application itself is the Stream's own workload: a Service `echo` in namespace `web` of the virtual cluster, port `8080`. After the merge the layer renders in `stream-<stream>`: `Deployment/apps-login`, `Service/apps-login` (port 4180), `HTTPRoute/apps-login` (parent `Gateway/entry`, host `<stream>.<appDomain>`), the NetworkPolicies `allow-apps-login-ingress`, `allow-apps-login-egress` and `allow-app-echo`, `Service/app-echo` once the Service exists in the virtual cluster, and the namespace label `<labelPrefix>/applications: "true"`; the controller makes the client `stream-<stream>-apps` in the realm.

```sh
kubectl --context "$I" -n "stream-$S" get deploy/apps-login svc/apps-login httproute/apps-login networkpolicy/allow-apps-login-ingress networkpolicy/allow-apps-login-egress networkpolicy/allow-app-echo
kubectl --context "$I" -n "stream-$S" get httproute apps-login -o jsonpath='{range .status.parents[*]}{.parentRef.name} Accepted={.conditions[?(@.type=="Accepted")].status}{"\n"}{end}{.spec.hostnames}{"\n"}'
kubectl --context "$I" -n agentgateway-system get gateway entry -o jsonpath='{range .status.listeners[?(@.name=="apps")]}{.name} attachedRoutes={.attachedRoutes}{"\n"}{end}'
kubectl --context "$I" get namespace "stream-$S" -L '<labelPrefix>/applications'
kubectl --context "$I" -n "stream-$S" get svc app-echo
kubectl --context "$I" -n "stream-$S" rollout status deploy/apps-login --timeout=420s
kubectl --context "$I" -n "stream-$S" get deploy apps-login -o jsonpath='Available={.status.conditions[?(@.type=="Available")].status}{"\n"}'
kubectl --context "$I" -n "stream-$S" get deploy apps-login -o jsonpath='{range .spec.template.spec.containers[*].volumeMounts[*]}{.name} {.mountPath} readOnly={.readOnly}{"\n"}{end}'
kubectl --context "$I" -n argocd get application "stream-$S" -o jsonpath='{.status.sync.status}/{.status.health.status}{"\n"}'
kubectl --context "$I" get pods -A -l app=vcluster -o custom-columns=NS:.metadata.namespace,NAME:.metadata.name,START:.metadata.creationTimestamp --no-headers | diff /tmp/vc-before.txt -
```

Expected, as on the run of 2026-11-26: the six objects; `entry Accepted=True` and `["<stream>.<appDomain>"]`; `apps attachedRoutes=1`; the label `true`; `app-echo` once `echo` exists inside; `deployment "apps-login" successfully rolled out`, `Available=True` and `Synced/Healthy` (these three need step 2a: without the identity service's peer the proxy times out on discovery, `CrashLoopBackOff`, and the Application stays `Synced/Progressing`; the read-backs before them pass while it crash-loops, so only these show that it serves); the mounts `cookie-key /var/run/apps-login readOnly=true` and `identity-ca /var/run/apps-login-ca readOnly=true`, the CA beside the cookie key, not inside it (layer `7495077` on; `identity-ca` only where the identity service has its own CA); and a diff of exactly the line of `stream-<stream>` `vc-<stream>-0`, which restarted once because the declaration adds a replicated Service to the virtual cluster's values; the other Streams' pods are unchanged.

A proxy that crash-looped before step 2a (step 6 run first, or a Stream that declared applications before it) becomes available only at its next restart: the kubelet's back-off between restarts grows to at most 5 minutes, so wait up to about 6 minutes after step 2a's apply, which the `--timeout=420s` above covers; on the run of 2026-11-26 that took about 5 minutes, then the Application went `Synced/Healthy`. No `kubectl rollout restart`: that would be a second writer of the Deployment.

**7. Verify member, outsider, and application login end-to-end (`tools/ausrollen/person_check.py`, Issue #111)** *(unverified: not yet run live on this script version)*. Needs the people path of Issue #5 (`svc/entry` and `svc/keycloak` port-forwards, combined CA bundle of `entry-ca` and `<installation>-ca.pem`); for headless verification without `/etc/hosts` edits, render a temporary copy of `tools/ausrollen/person_check_app.yaml` with `<registry>` replaced by the installation's registry base (`cd infra/cell && INSTALLATION=<installation> terragrunt output -raw registry`) and run `tools/ausrollen/person_check.py` with `--app-domain <appDomain> --app-path / --app-roles admin --apply <filled-copy>` as shown in A6.6 step 3. Expected: `ok member/app-request` (`200`), `ok member/app-no-token` (`0 hits`), `ok outsider/app-callback` (`403` and no `__Host-ws_app` session cookie), `ok outsider/app-request` (`302`), and `ok all steps` (exit 0). When finished testing with `--apply`, clean up the synthetic `web/echo` workload inside the Stream's virtual API (`kubectl --kubeconfig <stream-kubeconfig> delete namespace web`).

**Fixed fault:** with the layer at `e9a60f4`, `apps-login` did not start on an installation whose identity service has its own CA, as every installation of this repository has (`infra/installation` sets `identity.certificateAuthority`), because the CA was mounted inside a read-only mount; it is fixed from layer commit `7495077` on (current pin `b7dbe6fd` in `infra/installation/schema/PIN.json`), so an installation at `e9a60f4` first raises the layer ("Raising the workspace layer on a standing installation") before this step. Note that raising the boundary chart to `0.1.1-029273d` or newer (current pin `0.1.1-b7dbe6f`) from an earlier pin rolls every Stream's `apps-login` pod (mounting the dark Nexus `error.html` template and bumping `--cookie-csrf-expire=15m` / `--approval-prompt=auto`), which rotates its in-memory cookie key and signs existing Stream browser sessions out once until their next 1-click SSO redirect.

**Standing-installation upgrade notes (layer pins `7ec2fd3` / `08fe31d` or newer, current pin `b7dbe6f` — `stream-<name>-apps` `app-preferred-username` mapper & FGAP v2 `ebene2` group reconciliation)** *(unverified: live AWS plan/apply not yet run on `b7dbe6f`)*:
- **Apply `infra/zentrale/keycloak` BEFORE rolling `workspace-controller:0.1.6-08fe31d` or newer (current pin `0.1.6-b7dbe6f`) (step 5a above):** `7ec2fd3` reconciles `app-preferred-username` (`oidc-usermodel-property-mapper`, mapping non-self-editable `username` to `preferred_username`) on `stream-<name>-apps`, and `08fe31d` or newer (current pin `b7dbe6f`) additionally reconciles canonical realm groups under `/{factory}/{stream}/{role}` using `realm-management` `query-groups` + FGAP v2 `ebene2` permissions (`nexus_iac#177`). Before `infra/cell-addons` rolls `workspace-controller` to `0.1.6-08fe31d` or newer (`0.1.6-b7dbe6f`), ensure step 5a has been applied from `>= eea8b03` so `allowedProtocolMapperTypesForClientAdministrators` includes `oidc-usermodel-property-mapper`, `edit_username_allowed = false` stays enforced, and the `nexus_iac#177` FGAP v2 group policies/permissions are in place (otherwise least-privilege `workspace-controller` receives `HTTP 403` when reconciling `stream-<name>-apps` or enterprise role subgroups):
  ```sh
  TG_FILTER=./infra/zentrale/keycloak make ausrollen-plan INSTALLATION="$I" KEYCLOAK_PROXY=http://127.0.0.1:<port>
  TG_FILTER=./infra/zentrale/keycloak make ausrollen INSTALLATION="$I" KEYCLOAK_PROXY=http://127.0.0.1:<port>
  TG_FILTER=./infra/zentrale/keycloak make ausrollen-plan INSTALLATION="$I" KEYCLOAK_PROXY=http://127.0.0.1:<port>
  ```
  Expected: `0 to destroy` (applying only the pending `keycloak_realm.realm` mapper attribute and/or `nexus_iac#177` FGAP v2 policy/permission additions, or `No changes.` if `infra/zentrale/keycloak` was already applied from `>= eea8b03`), then `No changes.` on the second plan.

**Standing-installation upgrade notes (Stage-2 N11c subject HMAC keyring + host chart `0.1.45`):**
- **Host chart `0.1.45` (`core/kern-subject-hmac-keys` for N11c `secrets.subjectHmacKeys`):** on every standing installation declaring `spec.core`, apply `infra/external-secrets` **before** `infra/cell-addons` so `fabrik/<factory>/<installation>/core/kern-subject-hmac-keys` (KMS-encrypted write-only `AssertionKeyring` JSON) and `DecryptKernSubjectHmacKeys` exist before `ExternalSecret/core/kern-subject-hmac-keys` and `Application/kernel` mount `secrets.subjectHmacKeys: kern-subject-hmac-keys` (`/var/run/nexus/subject-hmac/keys.json`); this updates `checksum/input`, rolls `Deployment/core/nexus-kernel-node`, and requires a refreshed step-4d `valuesObject` export for `bind` check 9 (unlocking capabilities with person-answered asks such as `zeit`).

**Standing-installation upgrade notes (host chart `0.1.57` — Store-2 Authority Store KMS per-subject DEK infrastructure & WORM/non-WORM prefix separation, Issue `#189`, `MF-8`, `OD-5`):**
- **Zero-drift default:** `spec.core.authorityStore` is strictly opt-in. Standing installations that omit `spec.core.authorityStore` (or set `enabled: false`) see zero new AWS resources, zero IAM/bucket-policy diffs, and zero `Application/kernel` changes when upgrading to host chart `0.1.57`.
- **Day-0 enablement (`spec.core.authorityStore: {enabled: true, ready: false}`):** requires explicit owner Go before applying `infra/datenbank` (creates one symmetric KMS key `aws_kms_key.kern_identity_link_dek` ~$1/month and one unversioned KMS-encrypted S3 bucket `<installation>-<account>-kern-deks`). Apply `TG_FILTER=./infra/datenbank make ausrollen INSTALLATION=$I` first so `kern_identity_link_dek`, `kern_subject_deks`, Store-2 `kern_blobs` prefix-separation denies, and zero-wildcard Store-2 IAM policies exist and emit `output "kern_authority_store"`.
- **Day-1 activation (`spec.core.authorityStore: {enabled: true, ready: true}`):** remains refused fail-closed across `check.py`, `host.tf`, and `vorlagen/core/application.yaml` until `infra/host/chart/ci/kernel-contract/values.schema.json` advances to a `nexus-kernel` chart pin defining all 9 `authorityStore.*` fields (`ledgerPrefix`, `identityLinkPrefix`, `dekBucket`, `dekEndpoint`, `dekRegion`, `dekPrefix`, `dekKmsKeyArn`, `dekEncryptionContextPurpose`, `dekEncryptionContextInstallation`). Once pinned, set `ready: true`, run `python3 infra/installationen/check.py`, and apply `TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION=$I` *(live AWS rollout unverified)*.

**Standing-installation upgrade notes (host chart `0.1.56` — Keycloak Back-Channel Logout plumbing, `forge.oidc`, offline Tier-0 `ownerRole`, and `previous` `subjectHmacKeys`, Issue `#188`):**
- **Host-chart golden parity & expected standing diffs:** leaving `spec.workspaces.connect.backchannelLogoutPath`, `spec.identity.forgejoBackchannelLogoutUrl`, `spec.core.forge.oidc`, `key-authority` `ownerRole`, and `spec.core.subjectHmacPreviousKeyVersions` unset (with `subjectHmacKeyVersion: 1`) produces **zero drift on the host-chart renders (`nordwind-golden.yaml`, `core-golden.yaml`) and `nordwind.installation.yaml`**. On standing installations, two small non-destructive in-place diffs occur outside the host chart: (1) `infra/zentrale/wurzel` (`helm_release.zentrale`) updates `ConfigMap/keycloak-realm` (`realm.json` gains `frontchannelLogout` + `backchannel.logout.*` on `forgejo`, which Keycloak ignores on existing realms), and (2) `infra/zentrale/keycloak` updates `keycloak_openid_client.connect` in place with `frontchannel_logout_enabled = false`, `backchannel_logout_session_required = true`, and `backchannel_logout_revoke_offline_sessions = true` (plus `0 to destroy`).
- **Keycloak OIDC Back-Channel Logout (`D-05` — fail-closed opt-in plumbing):** with no back-channel logout URL configured by default (pinned Forgejo `15.0.11` and `oauth2-proxy` do not yet expose OIDC Back-Channel Logout receiver endpoints), D-05 establishes fail-closed plumbing only. `infra/zentrale/keycloak` sets `frontchannel_logout_enabled = false`, `backchannel_logout_session_required = true`, and `backchannel_logout_revoke_offline_sessions = true` on `keycloak_openid_client.connect` (leaving `backchannel_logout_url = null` until `spec.workspaces.connect.backchannelLogoutPath` opts in), and `infra/zentrale/templates/keycloak.yaml` sets those same defaults on the imported `forgejo` client (plus optional `backchannel.logout.url`, `KC_TRUSTSTORE_PATHS=/var/run/tls/ca.crt`, and Keycloak -> Forgejo `8444` ingress when `spec.identity.forgejoBackchannelLogoutUrl` is set). Because `--import-realm` skips existing realms and `infra/zentrale/keycloak` deliberately does not manage client `forgejo` (keeping its secret out of state), align all four attributes on standing installations using the B3 shell helpers (`T=$(token)`, `kc`, `auth`, `KC`, `REALM`, setting `BCL_URL` to `spec.identity.forgejoBackchannelLogoutUrl` or empty string) without modifying `forgejo`'s client secret *(live AWS execution unverified)*:
  ```sh
  BCL_URL=""  # or exact spec.identity.forgejoBackchannelLogoutUrl when configured
  T=$(token) && cid=$(kc -H @<(auth) "$KC/admin/realms/$REALM/clients?clientId=forgejo" | jq -er '.[0].id') \
    && kc -H @<(auth) "$KC/admin/realms/$REALM/clients/$cid" \
      | jq --arg u "$BCL_URL" '
          .frontchannelLogout = false
          | .attributes = ((.attributes // {})
              + {"backchannel.logout.session.required": "true", "backchannel.logout.revoke.offline.tokens": "true"}
              + (if $u != "" then {"backchannel.logout.url": $u} else {} end))
          | if $u == "" then del(.attributes["backchannel.logout.url"]) else . end
        ' \
      | kc -X PUT -H @<(auth) -H 'Content-Type: application/json' --data-binary @- "$KC/admin/realms/$REALM/clients/$cid"
  # Verify all four attributes on client forgejo:
  kc -H @<(auth) "$KC/admin/realms/$REALM/clients/$cid" \
    | jq -e --arg u "$BCL_URL" '
        .frontchannelLogout == false
        and .attributes["backchannel.logout.session.required"] == "true"
        and .attributes["backchannel.logout.revoke.offline.tokens"] == "true"
        and (if $u != "" then .attributes["backchannel.logout.url"] == $u else (.attributes["backchannel.logout.url"] // "") == "" end)
      ' >/dev/null && echo "forgejo backchannel-logout attributes verified"
  ```
- **Opt-in `spec.core.forge.oidc` (`D-10` — gated fail-closed on Forgejo `>= 17.0.1` + `prevent_destroy` one-way door):** replaces the static Forgejo PAT (`ExternalSecret/core/forge-token`, `secrets.forgeToken: ""`) with an RFC 7523 `federated-jwt` Keycloak client (`keycloak_openid_client.kernel_forge_oidc`, bound strictly to `system:serviceaccount:core:nexus-kernel-node`, exhaustive `default_scopes: ["basic"]`, zero `realm-management` roles; `scope` and `audience` strictly paired all-or-none). Refused fail-closed across `check.py`, `infra/zentrale/keycloak/main.tf`, `infra/cell-addons/host.tf`, and `vorlagen/core/application.yaml` until `infra/zentrale/values.yaml` upgrades `images.forgejo` to `>= 17.0.1` AND sets `forgejoOidcBearerSupported: true` alongside `kernel-contract` (leave omitted on standing Forgejo `15.0.11` clusters to preserve `forge-token` compatibility). **Permanent-installation `prevent_destroy` note:** once enabled on a permanent installation (`spec.lebensdauer: dauerhaft`), `infra/zentrale/keycloak/terragrunt.hcl` attaches `prevent_destroy = true` to all five `kernel_forge_oidc` Keycloak resources, so removing `spec.core.forge.oidc`, renaming `clientId`, or dropping `audience` fails plan with `Instance cannot be destroyed` (requiring `mit-neuaufbau` or a scoped one-shot override matching A6.7).
- **Offline Tier-0 `Kind::KeyAuthority` quorum (`D-10`, `OD-4`):** dedicated `kinds: ["key-authority"]` keys now also accept optional non-synthetic `ownerRole` (preserved on wire JSON alongside `ownerTeam` and `hardwareBacked: true`, forbidden on non-`key-authority` keys, zero `forge` field admitted). Both `ConfigMap/core/nexus-kernel-trust-keys` and `ConfigMap/<controllerNs>/nexus-cell-key-list` reconcile directly from ECR `paket/host-chart` via `Application/host` with zero Forgejo/Keycloak runtime dependency (even when `rueck.zentraleCa` is unresolved).
- **`previous` `subjectHmacKeys` rotation continuity (`D-11`) — mandatory pre-upgrade gate for pre-`0.1.56` rotated installations:** before applying `infra/external-secrets` from `0.1.56` on any standing installation declaring `spec.core`, verify the base secret's current `active.kid` (using B3's `wert` and `P` helpers):
  ```sh
  kid=$(wert "$P/core/kern-subject-hmac-keys" | jq -er '.keyring | fromjson | .active.kid') && echo "base active.kid=$kid"
  ```
  - **If `kid` is `k1` (standard unrotated installation):** upgrade normally (`0` changes on `kern_subject_hmac_keys`), then follow updated step `B3.12` above for future rotations (apply `infra/external-secrets` before `infra/cell-addons` for additions; reverse order for purges/removals) *(live AWS rollout unverified)*.
  - **If `kid` is `k<N>` with `N >= 2` (previously rotated in-place on `<= 0.1.55`):** **STOP — do NOT apply `0.1.56` while staying at `subjectHmacKeyVersion: N`!** Staying at `N` would either mint a second colliding `kN` (`nexus_v2` `AssertionKeyring` rejects duplicate `kid`s *(unverified live)*) or, at `N >= 3` with default previous, schedule deletion of the base secret holding the real live `kN`. Although `aws_secretsmanager_secret_version.kern_subject_hmac_keys` carries `lifecycle { ignore_changes = [secret_string_wo_version] }` so the real `kN` value is never overwritten, preserve full continuity by updating the manifest **before** applying `0.1.56` to **`spec.core.subjectHmacKeyVersion: <N + 1>`** AND **`spec.core.subjectHmacPreviousKeyVersions: [1]`** (the ESO `keys.json` template passes the base secret's `.active` object through verbatim with its real `kid: "k<N>"` inside `previous[]` while `-v<N+1>` mints the new `active` `kid: "k<N+1>"`), applying `infra/external-secrets` first, then `infra/cell-addons`, force-syncing `ExternalSecret/kern-subject-hmac-keys`, and rolling `deploy/nexus-kernel-node`. On a migrated installation, always refer to that legacy in-place `k<N>` key only as version `1` (never list `<N>` in `subjectHmacPreviousKeyVersions`, which would drop the base secret holding the real `k<N>` and mint a fresh random `-v<N>` under the same `kid`). Once historical lookbacks past `kN` expire, remove `1` from `subjectHmacPreviousKeyVersions` following the `B3.12` purge order (`infra/cell-addons` first, then `infra/external-secrets`).

**Standing-installation upgrade notes (host chart `0.1.55` — distinct-team hardware-backed `Kind::KeyAuthority` keys, Issue `#187`):**
- **Host chart `0.1.55` (`spec.core.keyList` `kinds: ["key-authority"]` + `ownerTeam` + `hardwareBacked: true`):** zero drift on every existing installation that does not declare `key-authority` keys (existing `rule-release` keys continue stripping custody-only `ownerTeam` from wire JSON). Every `key-authority` entry must be dedicated (`kinds: ["key-authority"]`, never mixed with other kinds and forbidden on `spec.core.signer`), set `hardwareBacked: true` (forbidden on non-`key-authority` keys), and declare a valid non-synthetic `ownerTeam` with at least `2` distinct case-consistent `ownerTeam` values across declared `key-authority` keys (never exempted by `spec.core.allowStagingSyntheticKeys: true`). Both `ConfigMap/core/nexus-kernel-trust-keys` and `ConfigMap/<controllerNs>/nexus-cell-key-list` preserve `ownerTeam` and `hardwareBacked: true` on wire JSON for `key-authority` entries (keep `bau` Tier-0 `key-authority` keys strictly separate from daily business accounts, `OD-4`). **Fail-closed pin gate & rollout order:** `check.py`, `infra/cell-addons/host.tf`, and `_kern_keys.tpl` refuse `key-authority` keys fail-closed until **both** `infra/installation/schema/PIN.json` and `infra/host/chart/ci/layer-contract/PIN.json` share the same `KeyAuthority`-aware `nexus-workspaces` commit and `infra/host/chart/ci/layer-contract/PIN.json` sets `controllerKeyAuthority: true` (propagated by `host.tf` as `derived.controllerSupportsKeyAuthority: true`), preventing a pre-KeyAuthority `workspace-controller` (`deny_unknown_fields`) from rejecting `ConfigMap/<controllerNs>/nexus-cell-key-list`; bump both layer pin files and roll out the `KeyAuthority`-aware `workspace-controller` first, bump `spec.host.chart` to `0.1.55` (`make spiegel`), add `key-authority` entries to `spec.core.keyList`, apply `infra/cell-addons`, and roll both workloads using the existing rolling-restart commands (`kubectl --context "$I" -n core rollout restart deploy/nexus-kernel-node && kubectl --context "$I" -n core rollout status deploy/nexus-kernel-node --timeout=300s` and `kubectl --context "$I" -n "$CTRL_NS" rollout restart deploy/workspace-controller && kubectl --context "$I" -n "$CTRL_NS" rollout status deploy/workspace-controller --timeout=300s`; verify `deployment "nexus-kernel-node" successfully rolled out` and `deployment "workspace-controller" successfully rolled out` *(live AWS rollout unverified)*). **Routine rotation vs compromise revocation & recovery:** use `until` for routine rotation (never `revokedAfter` — `nexus-kernel` `verify_hardware_quorum` unconditionally distrusts any `key-authority` key carrying `revokedAfter` and rejects any envelope signed by it); reserve `revokedAfter` strictly for key compromise. `nexus_iac` intentionally admits lists whose declared `key-authority` keys span `>= 2` distinct case-consistent teams even when `revokedAfter` (or disjoint `[from, until)` windows) leaves fewer than `2` live unrevoked teams so emergency compromise revocation reconciles without deadlock (hardware-quorum operations fail closed until recovered). To recover quorum after compromise revocation: append a replacement `key-authority` entry with the exact `ownerTeam` spelling and `hardwareBacked: true` in `infra/installationen/<installation>.yaml`, recompute `spec.core.keyList.digest`, validate with `python3 infra/installationen/check.py infra/installationen/<installation>.yaml`, apply `TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION="$I"`, wait for `Application/host` `Synced/Healthy`, and run the kernel and controller rolling-restart commands above.

**Standing-installation upgrade notes (host chart `0.1.53` — triple-gated Non-Prod Full-Cell Generation & Reset, Issue `#175`):**
- **Host chart `0.1.53` (`spec.core.generation` + `spec.nonprod.allowCellReset` + `tools/ausrollen/reset_nonprod_cell.py`):** zero drift on every existing installation (and zero reset manifests, Jobs, or nonprod annotations ever rendered on `prod`). `spec.nonprod` and `spec.core.generation` are refused fail-closed across `infra/installationen/installation.schema.json`, `infra/installationen/check.py`, `infra/cell-addons/host.tf`, `infra/host/chart/values.schema.json`, and `infra/host/chart/templates/host.yaml` + `vorlagen/core/application.yaml` whenever `spec.typ == "prod"` (or missing/unknown), whenever `spec.datenklasse != "synthetisch"` (for `allowCellReset: true` or `generation`), or while `infra/host/chart/ci/kernel-contract/PIN.json` lacks `kernelGeneration: true` in lockstep with `values.schema.json` defining `properties.installation.properties.generation`. `infra/cell-addons/host.tf` also enforces a durable live high-water mark against `Application/argocd/host` (`unset -> gen-0001 -> gen-0002 -> ...`, refusing removal, decrease, or multi-step jumps).
- **Companion `nexus_v2/kernel/deploy` pin contract (required before unlocking `kernelGeneration: true` in `infra/host/chart/ci/kernel-contract/PIN.json`):**
  1. `kernel/deploy/values.yaml` adds `installation.generation: ""` (default empty string); `kernel/deploy/values.schema.json` adds `installation.properties.generation: {"type": "string", "pattern": "^$|^gen-[0-9]{4}$", "not": {"const": "gen-0000"}}`.
  2. `kernel/deploy/templates/_input.tpl` fails closed whenever `installation.typ == "prod"` (default `"prod"`) receives a non-empty `installation.generation`, and emits `installation_typ` and `origin` (`<trustDomain>/<factory>/journal` when unset/`""`, `<trustDomain>/<factory>/journal/<generation>` when set on `bau`/`exp`, with no extra top-level `generation` key) into `core/*-input` `input.json` / N56c chunked `manifest.json` (read by `reset_nonprod_cell.py` during live cluster attestation and post-bootstrap convergence).
  3. `nexus-kernel` namespaces S3 WORM Object-Lock / D17 lineage per generation on `bau`/`exp` and refuses startup fail-closed if an existing non-empty `kern` database contains chains from a different generation (enforcing that `kern` is dropped and re-bootstrapped cleanly).
  4. The pin-update PR in `nexus_iac` refreshes `infra/host/chart/ci/kernel-contract/` files + SHA-256 sums and sets `"kernelGeneration": true` in `infra/host/chart/ci/kernel-contract/PIN.json` **in the same commit** as `values.schema.json` `properties.installation.properties.generation` (any mismatch fails closed unconditionally in `check.py`, `host.tf`, and `reset_nonprod_cell.py`); `infra/cell-addons/host.tf` then emits `derived.kernelSupportsGeneration: true`, pinning `installation.generation: ""` in Layer-2 `valuesObject` on `prod` (defeating hostile Layer-1 overrides) and propagating `spec.core.generation` on non-prod synthetic cells.
- **Non-Prod (`bau`/`exp`) Full-Cell Generation & Reset procedure (synthetic data only; bounded non-prod carve-out to `AGENTS.md` §3/§5; live AWS `bau` execution verified `2026-12-03` on `<unset> -> gen-0001`):**
  0. **Optional pre-reset Keycloak group snapshot:** `prepare` prunes runtime-created non-platform `/{factory}/{stream}/<role>` subgroups so `workspace-controller` recreates them cleanly during `reconcile`. Export human operators' non-platform group memberships beforehand if they hold Stream business roles that should be re-attached after Step 4.
  1. **Dry-run plan (read-only default):** start the SSM tunnel (`infra/tunnel.sh`) and verify the triple-gate and strict `+1` monotonic target generation (`unset -> gen-0001 -> gen-0002`, etc.) against both the local manifest and the live cluster:
     ```sh
     python3 tools/ausrollen/reset_nonprod_cell.py \
       --manifest infra/installationen/<installation>.yaml \
       --next-generation <gen-NNNN> \
       --kube-context <installation>
     ```
  2. **Phase 1 — Prepare (Steps 1–4a: quiesce, Keycloak prune, drop `kern` + `enterprise` WITH FORCE):** start `infra/zentrale/wurzel/keycloak_proxy.py --context <installation>`, export `HTTPS_PROXY=http://127.0.0.1:<port>`, and run `--execute --phase prepare` (CA and bootstrap credentials are always harvested directly from the attested `--kube-context` cluster; loopback proxy variables are stripped automatically when resolving RDS metadata via `aws rds describe-db-instances`; optionally pass cluster-FQDN `--kernel-api-url` + `--kernel-ca` with `NEXUS_OPERATOR_TOKEN` to emit `bereich.gestoppt` `POST /v1/stop` before writer/Stream scale-down). `prepare` pauses parent Applications (`host`, `installation`), pauses owning `ApplicationSet`s so `argocd-applicationset-controller` cannot restore child `selfHeal` during scale-down, pauses child Applications, scales writers/Streams/controller (`app.kubernetes.io/name=` or `app.kubernetes.io/component=`) to 0 while ignoring historical `Succeeded`/`Failed` pods, revokes active Keycloak refresh/SSO sessions via `/logout-all`, prunes only attribute-tagged non-permanent synthetic users and non-platform Stream subgroups (preserving OpenTofu-managed `probeUser`, service accounts, `/forgejo`, platform `admin`/`gitops`/`lead` groups, and unclassified humans), and runs an ephemeral namespace-`zentrale` **drop-only** Job leaving `kern` (and `enterprise`) non-existent and unconnectable during the gap (RDS master credentials never leave namespace `zentrale`, and cleanup of all ephemeral objects and target Secrets is verified in `finally`):
     ```sh
     HTTPS_PROXY=http://127.0.0.1:<port> python3 tools/ausrollen/reset_nonprod_cell.py \
       --manifest infra/installationen/<installation>.yaml \
       --next-generation <gen-NNNN> \
       --execute --phase prepare \
       --confirm-installation <installation> \
       --kube-context <installation>
     ```
  3. **Bump `spec.core.generation` declaratively and apply `infra/cell-addons`:** set `spec.core.generation: "<gen-NNNN>"` in `infra/installationen/<installation>.yaml` (and if staging fresh schema/declarativeSync bundles, apply them with `tools/ausrollen/stage_enterprise_bundles.py`), validate with `python3 infra/installationen/check.py`, review `TG_FILTER=./infra/cell-addons make ausrollen-plan INSTALLATION=<installation>`, and apply `TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION=<installation>` (which verifies the live high-water mark against `Application/argocd/host`, updates `Application/argocd/host` with `<gen-NNNN>`, hashes `<gen-NNNN>` into `enterprise-rds-ca` `fabrik.example.org/migration-revision`, and stamps `fabrik.example.org/cell-generation: <gen-NNNN>`).
  4. **Phase 2 — Reconcile (Steps 5a -> 4b -> 5b):** resumes ONLY `Application/argocd/host`, waits until `Application/argocd/kernel` attests `<gen-NNNN>` with zero running kernel node pods (so zero old-generation pods can write an empty DB while avoiding PreSync `migrate` deadlock before `kern` exists), runs the ephemeral namespace-`zentrale` **bootstrap-only** Job (`bootstrap-kern.sql` + `bootstrap-enterprise.sql`, verified absent in `finally`), verifies post-bootstrap `core/*-input` convergence (`input.json` or N56c chunked `manifest.json`) to `<gen-NNNN>`, resumes `Application/argocd/installation` declaratively (restoring `ApplicationSet`s and child Applications to automated `selfHeal`), and verifies `spec.replicas >= 1` Deployment readiness (`workspace-controller`, `nexus-kernel`, `binding-adapter`, matching `app.kubernetes.io/name=` or `app.kubernetes.io/component=`) plus `fabrik.example.org/cell-generation` + `sha256:` `migration-revision`-stamped Wave-1 `schema-migrate` and Wave-2 `sync-bundles`/`catalog-sync` Job completion:
     ```sh
     python3 tools/ausrollen/reset_nonprod_cell.py \
       --manifest infra/installationen/<installation>.yaml \
       --next-generation <gen-NNNN> \
       --execute --phase reconcile \
       --confirm-installation <installation> \
       --kube-context <installation>
     ```
  5. **Verification, post-reset group restore, resume, and abort recovery:**
     - **Post-reconcile check:** confirm zero leftover `nonprod-*` objects or Secrets in `zentrale`, confirm `core/*-input` `input.json` (or reassembled N56c chunked `manifest.json`) reports `"origin": "<trustDomain>/<factory>/journal/<gen-NNNN>"`, confirm `Application/{host,kernel,installation}` (and all Stream/adapter Applications) report `Synced/Healthy`, and confirm `make installation-diff INSTALLATION=<installation>` exits 0:
       ```sh
       kubectl --context <installation> -n zentrale get jobs,externalsecrets,secrets,cm,netpol -l app.kubernetes.io/name=nonprod-db-reset
       kubectl --context <installation> -n argocd get applications
       make installation-diff INSTALLATION=<installation>
       ```
     - **Re-attach human operator groups & operational data note:** re-attach human operators to any recreated non-platform `/{factory}/{stream}/<role>` subgroups captured in Step 0 (users sign back in via SSO since Step 2 revoked sessions). Wave-2 `catalog-sync`/`sync-bundles` populates declarative catalogs automatically; operational domain tables and the `kern` journal start cleanly empty (`0` runs, `0` holds).
     - **Interrupted `prepare` or `reconcile` (idempotent resume):** both `--phase prepare` (quiesce, Keycloak prune, `DROP DATABASE IF EXISTS ... WITH (FORCE)`) and `--phase reconcile` (`host` resume, idempotent `bootstrap-*.sql`, `installation` resume) are safe to re-run with the same `--next-generation <gen-NNNN>`.
     - **Abort before DB drop (Steps 2–3 only):** if an operator aborts before Step 4a drops `kern`/`enterprise`, restore declarative sync by patching `Application/argocd/host` and `Application/argocd/installation` back to `{"spec":{"syncPolicy":{"automated":{"prune":true,"selfHeal":true}}}}` (if Step 4a already dropped `kern`, finish steps 3–4 above — never resume the previous generation against an empty database).

**Standing-installation upgrade notes (host chart `0.1.52` — `outbox_worker` role + domain-neutral wave-2 `sync-bundles`, Issue `#174`):**
- **Host chart `0.1.52` (`bootstrap-enterprise.sql` `outbox_worker` + wave-2 `sync-bundles` pin gate + `rueck.enterpriseBundleDigest`):** zero drift on installations without `schema-pg-rds`. **Standing `schema-pg-rds` manifests that previously relied on the implicit `catalog.json` default MUST set `rds.catalogFile: catalog.json` explicitly before bumping to `0.1.52`** (directory `sync-bundles` mode requires a `catalogConfigMap` distinct from `schemaConfigMap` and is refused fail-closed across `check.py`, `host.tf`, and `host-chart` until `infra/host/chart/ci/kernel-contract/PIN.json` sets `adapterSyncBundles: true` and pins a `sync-bundles`-capable `schema-pg-adapter` image; the follow-up PR unlocking `adapterSyncBundles: true` must verify `schema-pg-adapter sync-bundles` reads Kubernetes ConfigMap volume symlinks `*.json` -> `..data/*.json` while skipping hidden `..data`/`..<ts>` entries; both `sync-bundles` live RDS execution and adapter-side `outbox_worker` DDL remain *(unverified)* until proven on a probe rollout). Bumping any standing `schema-pg-rds` installation to `0.1.52` populates `rueck.enterpriseBundleDigest`, updating `ConfigMap/enterprise-rds-ca` `fabrik.example.org/migration-revision` and re-running idempotent wave-1 `schema-migrate` (and wave-2 `catalog-sync`). For installations declaring `kind: schema-pg-rds`: (1) re-apply `TG_FILTER=./infra/zentrale/wurzel make ausrollen INSTALLATION="$I"` (`bootstrap-enterprise.sql` changes its SHA-256 and automatically re-runs `datenbank-rollen` to forward-provision `NOLOGIN`/`NOINHERIT`/`NOBYPASSRLS` role `outbox_worker` with zero `DELETE`/`TRUNCATE` privileges and zero new Secrets Manager entries); (2) bump `spec.host.chart` to `0.1.52` (`make spiegel`) in `infra/installationen/<installation>.yaml` — keeping explicit `rds.catalogFile` until `PIN.json` unlocks `adapterSyncBundles: true`, or once unlocked omitting `rds.catalogFile` and pinning the matching `-<PIN commit[:7]>` `rds.image` digest in ECR (omit `catalogConfigMap` on 0-dataset minimal fixtures); (3) set `ADP_NAME=<name>; ADP_NS=adapter-$ADP_NAME; BUNDLE_DIR=<path to adapters/$ADP_NAME>; SCHEMA_CM=<schemaConfigMap>; CAT_CM=<catalogConfigMap-or-empty>` and stage the compiled non-secret ConfigMaps into `adapter-<name>` via Server-Side Apply using the context-bound `k` helper (on the first Server-Side Apply over hand-created ConfigMaps, pass `--force-conflicts` and remove any stale keys owned by `kubectl-client-side-apply` so wave-2 `sync-bundles` sees zero orphan `.json` files): `want_bd=$(python3 tools/ausrollen/stage_enterprise_bundles.py --bundle-dir "$BUNDLE_DIR" --manifest infra/installationen/<installation>.yaml --verify-manifest --json-summary | jq -r .bundleDigest) && python3 tools/ausrollen/stage_enterprise_bundles.py --bundle-dir "$BUNDLE_DIR" --manifest infra/installationen/<installation>.yaml --verify-manifest | k apply --server-side --field-manager=stage-enterprise-bundles -f - && for cm in "$SCHEMA_CM" ${CAT_CM:+"$CAT_CM"}; do got_bd=$(k -n "$ADP_NS" get cm "$cm" -o jsonpath='{.metadata.annotations.fabrik\.example\.org/bundle-digest}'); [ -n "$want_bd" ] && [ "$got_bd" = "$want_bd" ] || exit 1; done`; (4) apply `TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION="$I"` (`host.tf` verifies all declared ConfigMaps exist and hold non-empty entries — storing those non-secret JSON bundles, capped at 900 KiB each, in `cell-addons.tfstate` — hashes `schemaFile` plus sorted `catalogConfigMap` keys into `rueck.enterpriseBundleDigest`, dirties `enterprise-rds-ca`, and runs wave-1 `schema-migrate` + wave-2 `catalog-sync`/`sync-bundles`); (5) after wave-1 `schema-migrate` completes, roll `binding-adapter` so every replica mounts the refreshed `schemaConfigMap`: `k -n "$ADP_NS" rollout restart deploy -l app.kubernetes.io/name=binding-adapter && k -n "$ADP_NS" rollout status deploy -l app.kubernetes.io/name=binding-adapter --timeout=300s`.

**Standing-installation upgrade notes (host chart `0.1.51` — optional `spec.components.normen.governance.{proverTools,allowedHold4CallbackSpiffeIds}`):**
- **Host chart `0.1.51` (`proverTools` + `NodePool/normen-prover-amd64` + `allowedHold4CallbackSpiffeIds`):** zero drift when both fields are omitted; live AWS `amd64` prover scheduling and Hold-4 callback execution *(unverified)* until proven on a probe rollout. Bump `spec.host.chart` to `0.1.51` (`make spiegel`).
  - **When enabling `governance.proverTools` (`spec.typ: bau`, `replicas: 1`):** (1) ensure `spiegel/nexus-normen/normen-api` in ECR is a multi-arch (`linux/amd64,linux/arm64`) or `linux/amd64` OCI image index because `beweis-pflichten` `RELEASE` proofs require `linux/x86_64` and `normen-api` schedules on tainted `NodePool/normen-prover-amd64` — because ECR tags are immutable, upgrading an existing `linux/arm64`-only tag requires pushing a **new** multi-arch tag and updating `spec.components.normen.images.api.{tag,digest}` to the new OCI index digest (verify `linux/amd64` in the index via `crane manifest`, since OpenTofu's `aws_ecr_image` data source verifies digest equality only and cannot inspect OCI platform lists); (2) ensure `spec.kapazitaet.vcpuGesamt` has headroom for the `+4` vCPU ceiling of `NodePool/normen-prover-amd64` and `vcpuJeInstanz >= 4` (both enforced by the one capacity rule `infra/cell/kapazitaet` via `infra/cell` and `infra/konten/check.py`); (3) create and populate a disjoint read-only PVC `rule-store/<pvcName>` (e.g. `normen-prover-tools-pvc`) with `<kernelDir>` (`kernel/{decl,pflichten,SHA256SUMS}`) and `<solverDir>` (`solvers/bin/{z3,cvc5}` — pinned `linux/x86_64` Z3 `5.4.1` & cvc5 `1.4.2`) **before** applying `infra/cell-addons` (`host.tf` checks PVC existence as a precondition) — because the PVC is mounted `readOnly: true`, kubelet `fsGroup` does not rewrite ownership/permissions, so stage directories `0755`, binaries (`decl`, `pflichten`, `z3`, `cvc5`) `0755`, and `SHA256SUMS` `0644` so UID `65532` can read/execute them; (4) AWS EBS `gp3` is `ReadWriteOnce` and single-AZ, and both managed node groups (`system-ondemand`) and `karpenterSubnetz` (`NodePool/normen-prover-amd64`) share `aws_subnet.private[0]` (same AZ, so existing `statePvc`/`corpusPvc` and fresh `WaitForFirstConsumer` PVCs align automatically; any future `replicas >= 2` governance deployment requires `ReadOnlyMany` storage instead of `RWO` EBS); and (5) refresh the Stream's Werkbank values from `ConfigMap/rule-store/normen-werkbank-module` to advertise `"prover.dry_run"`.
  - **When enabling `governance.allowedHold4CallbackSpiffeIds`:** declare `1..8` SPIFFE IDs matching `spec.trustDomain` naming `<spec.core.kernelPath>`, `adapter/<declared>`, `scheduler/<declared-active>`, or a dedicated non-reserved `ns/<ns>/sa/<sa>` (strictly refusing general callers, `stream/*`, ALL `ns/stream-*` namespaces per `CRIT-14`, all reserved host namespaces including `core`, `rule-store`, `kube-system`, `argocd`, `kosten`, and `controller.namespace`, plus `ns/{adapter,scheduler}-*`). Naming `<spec.core.kernelPath>` wires both `normen-api` ingress and `NetworkPolicy/core/allow-kernel-to-normen-api` (`Prune=true`). Naming `adapter/<declared>` or `scheduler/<declared-active>` opens `normen-api`'s receiving ingress peer only (caller-side egress in `adapter-*`/`scheduler-*` stays closed by `charts/adapter` / `charts/scheduler` until those workspace-layer charts add egress to `rule-store/normen-api:8443`). Dedicated `ns/<ns>/sa/<sa>` callers require an operator-staged `ClusterSPIFFEID` issuing `spiffe://<trustDomain>/ns/<ns>/sa/<sa>`, pod label `app.kubernetes.io/name: <sa>`, and a caller-side egress NetworkPolicy to `rule-store/normen-api:8443`.

**Standing-installation upgrade notes (host chart `0.1.50` — optional `spec.components.normen` Wave-1 pass-through values):**
- **Host chart `0.1.50` (`spec.components.normen.enterpriseBinding` + `seed.{primaryCorpusDir,primaryManifestSha256,baselineContractsFile}`):** zero drift when all four fields are omitted; live Wave-1 binding mount and seed consumption *(unverified)* until proven on an AWS rollout. Upgrade `charts/normen` (`>= d162c67`) in ECR and bump `spec.host.chart` to `0.1.50`. When enabling `enterpriseBinding`, stage `ConfigMap/rule-store/<configMapName>` holding `<configMapKey>` (default `nexus-enterprise.yaml`) **before** setting `ready: true` (or before applying `infra/cell-addons` on a standing `ready: true` installation), because `host.tf` checks key presence as a precondition. `seed.primaryCorpusDir` should point inside `seed.corpusPvc` (mounted at `/opt/normen-corpus`, since ConfigMap volumes are flat; operator guidance, not enforced by schema/template) and on `spec.typ: prod` requires non-zero `seed.primaryManifestSha256`; `seed.baselineContractsFile` is `bau`/`exp` only (unconditionally refused on `prod`).

**Standing-installation upgrade notes (Stage-2 layer pin `16031f27` + optional `spec.components.normen` Part A/B + host chart `0.1.49`, Issues `#152`, `#153`, `#154`):**
- **Layer pin `16031f27` (`charts/installation 0.1.6-16031f2`, `charts/boundary 0.1.1-16031f2`, `workspace-controller:0.1.6-16031f2`, host chart `0.1.49`):** raises the pinned `nexus-workspaces` schema and boundary contract to `16031f2702d33f04348ec55f5250e9a9a98ee9bc` (adding `installation.core.hostServices[]` Stream-to-host Service replication, native `charts/boundary` `allow-workload-to-host-services[-<ns>]` egress NetworkPolicy retiring the transitional host-chart `allow-werkbank-to-normen-api`, and Option A dedicated D19 single-audience Keycloak exchange clients `stream-<stream>-host-<alias>` bound to `host-exchange-<alias>` ServiceAccounts alongside Connect Portal `installation.connect.components[]`; zero drift when `spec.components.normen` is omitted), includes AWS RDS PG18 `rds_superuser` in `rule-store-catalog-audit`'s `declared_admins` (`#152`), deploys optional `spec.components.normen` Part A (`normen-api` + optional `normen-seed` Job + `ConfigMap/rule-store/normen-werkbank-module` targeting `charts/werkbank >= 0.2.5`, `#153`), and adds optional `spec.typ: bau`-only Part B zero-egress `normen-intake` (`/normen-uploads/{ticket}` `<= 50 MiB` on `Gateway/entry` over SPIFFE TLS + `egressDeny: all`, using per-route `entry-apps-login-<stream>-buffer` `10 MiB` on `HTTPRoute/stream-<stream>/apps-login` so `agentgateway v1.7.0`'s listener buffer does not cap `/normen-uploads/*` at `10 MiB`) and live `regelwerk-pflege` governance (`#154`, with receiving Forgejo `:8444` ingress owned by `infra/zentrale` `normenForgejoEnabled: true`).
  1. **Prerequisites:** complete `spec.core.ruleStore.ready: true` and PgBouncer Pass 2 (`rueck.pgbouncerRuleStoreCa` populated), raise the workspace layer to `16031f27` (`workspace-controller:0.1.6-16031f2` + `charts/installation:0.1.6-16031f2` + `charts/boundary:0.1.1-16031f2`), and ensure the target Stream declaration in Forgejo sets `usesKernel: true` and does **not** use `pushBroker` (otherwise `charts/boundary` emits no `allow-workload-to-host-services-<ns>` egress policy and `workspace-controller` rejects the `hostServices` entry; `host.tf` verifies `installation.core.hostServices` schema + `infra/installation/main.tf` wiring before admitting `ready: true`).
  2. **ECR repositories, Keycloak audience client, and artifact push:** add `spec.components.normen` with `ready: false` and an explicit `werkbankNamespace` to `infra/installationen/<installation>.yaml`, apply `infra/cell` (creating immutable `spiegel/nexus-normen/{charts/normen,normen-api,normen-intake}`) and `infra/zentrale/keycloak` (creating the `BEARER-ONLY` client for `spec.components.normen.audience`), then build/package and push the digest-pinned artifacts to ECR and record the returned `@sha256:...` digests in `infra/installationen/<installation>.yaml`:
     ```sh
     REG=$(cd infra/cell && INSTALLATION="$I" terragrunt output -raw registry)
     AWS_REGION=$(cd infra/cell && INSTALLATION="$I" terragrunt output -raw region)
     aws ecr get-login-password --region "$AWS_REGION" | helm registry login --username AWS --password-stdin "$REG"
     aws ecr get-login-password --region "$AWS_REGION" | docker login --username AWS --password-stdin "$REG"
     # Package and push charts/normen from the pinned nexus-normen checkout ($NORMEN_DIR):
     helm package "$NORMEN_DIR/charts/normen" --version "$CHART_VER" -d /tmp/normen-pkg
     helm push "/tmp/normen-pkg/normen-${CHART_VER}.tgz" "oci://${REG}/spiegel/nexus-normen/charts"
     # Build and push multi-arch (linux/amd64,linux/arm64) normen-api so it runs both on arm64 system-ondemand
     # and on amd64 NodePool/normen-prover-amd64 when governance.proverTools is enabled (plus linux/arm64 normen-intake):
     docker buildx build --platform linux/amd64,linux/arm64 -f "$NORMEN_DIR/containers/normen-api/Containerfile" \
       -t "${REG}/spiegel/nexus-normen/normen-api:${IMG_TAG}" --push "$NORMEN_DIR"
     # Verify the pushed OCI index includes linux/amd64 before enabling governance.proverTools:
     crane manifest "${REG}/spiegel/nexus-normen/normen-api:${IMG_TAG}" \
       | python3 -c 'import json, sys; m = json.load(sys.stdin); archs = {e.get("platform", {}).get("architecture") for e in m.get("manifests", [])}; assert "amd64" in archs, f"missing amd64 in {archs}"'
     docker buildx build --platform linux/arm64 -f "$NORMEN_DIR/containers/normen-intake/Containerfile" \
       -t "${REG}/spiegel/nexus-normen/normen-intake:${IMG_TAG}" --push "$NORMEN_DIR"
     ```
  3. **Pass 1 (`ready: false`):** apply `TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION="$I"` so `Application/host` emits `ConfigMap/rule-store/normen-werkbank-module` only (`infra/installation` omits `installation.core.hostServices[]` and `installation.connect.components[]` while `ready: false` so Connect Portal shows no dead link).
  4. **Stage read-only JWKS, optional `enterpriseBinding`, and (when `seed.enabled: true`) Part A seed inputs in namespace `rule-store`:** `normen-api` has zero egress to Keycloak, and OpenTofu intentionally never reads private signing Secrets or large ConfigMaps (`corpusConfigMap`, `nutzungBaselineConfigMapName`) into state (`host.tf` verifies only small public ConfigMaps — including `enterpriseBinding.configMapName` when set, storing its small non-secret `enterprise/v1` YAML body in OpenTofu state — and configured PVCs).
     - **Stage (and rotate) Keycloak OIDC JWKS (`ConfigMap/rule-store/normen-keycloak-jwks`):** open the standard Keycloak port-forward (`kubectl --context "$I" -n zentrale port-forward svc/keycloak 18443:8443`), fetch the realm's public JWKS over verified TLS (`CA` = `<installation>-ca.pem`, `REALM` = `spec.identity.realm`), and apply the ConfigMap. **On every Keycloak realm signing key rotation**, re-run these two commands and restart `deploy/normen-api`:
       ```sh
       curl -fsS --cacert "$CA" --resolve keycloak.zentrale.svc.cluster.local:18443:127.0.0.1 \
         "https://keycloak.zentrale.svc.cluster.local:18443/realms/${REALM}/protocol/openid-connect/certs" \
         -o /tmp/normen-jwks.json
       kubectl --context "$I" -n rule-store create configmap normen-keycloak-jwks \
         --from-file=jwks.json=/tmp/normen-jwks.json --dry-run=client -o yaml \
         | kubectl --context "$I" apply -f -
       rm -f /tmp/normen-jwks.json
       # After a key rotation on a running installation:
       kubectl --context "$I" -n rule-store rollout restart deploy/normen-api && kubectl --context "$I" -n rule-store rollout status deploy/normen-api --timeout=300s
       ```
     - **Seed inputs (only when `seed.enabled: true`):** stage the public corpus (`corpusConfigMap` or `corpusPvc`), `writerTrustKeysConfigMapName` (`writer-trust-keys.json`), external `witnessAttestationsConfigMapName` (`witness-attestations.json`, required whenever `allowLocalWitness` is `false` and mandatory on `spec.typ: prod`), and the 64-hex (32-byte) signing Secrets (`normen-seed-release-key`, `normen-seed-scope-key`, and on non-`prod` with `allowLocalWitness: true`, `normen-seed-witness-key`) from mode-`0600` files inside a `umask 077` temporary directory removed on exit:
       ```sh
       kubectl --context "$I" -n rule-store create configmap normen-writer-trust-keys \
         --from-file=writer-trust-keys.json="$WRITER_TRUST_JSON" --dry-run=client -o yaml | kubectl --context "$I" apply -f -
       # When allowLocalWitness is false (always on prod):
       kubectl --context "$I" -n rule-store create configmap "$WITNESS_ATTESTATIONS_CM" \
         --from-file=witness-attestations.json="$WITNESS_ATTESTATIONS_JSON" --dry-run=client -o yaml | kubectl --context "$I" apply -f -
       # Private 64-hex signing keys (mode 0600 local files; use plain create — never kubectl apply — so keys never land in last-applied-configuration):
       kubectl --context "$I" -n rule-store create secret generic normen-seed-release-key \
         --from-file=key="$RELEASE_PRIVKEY_HEX_FILE"
       kubectl --context "$I" -n rule-store create secret generic normen-seed-scope-key \
         --from-file=key="$SCOPE_KEY_HEX_FILE"
       # Only on non-prod with allowLocalWitness: true:
       kubectl --context "$I" -n rule-store create secret generic normen-seed-witness-key \
         --from-file=key="$WITNESS_PRIVKEY_HEX_FILE"
       ```
     - **Enterprise binding ConfigMap (optional, host chart `0.1.50` when `spec.components.normen.enterpriseBinding` is set):** stage the non-secret `enterprise/v1` binding YAML into namespace `rule-store` before applying `infra/cell-addons` with `ready: true`, verify key presence, and after any later binding update roll `deploy/normen-api` and re-run `normen-seed`:
       ```sh
       export ENTERPRISE_BINDING_KEY="${ENTERPRISE_BINDING_KEY:-nexus-enterprise.yaml}"
       kubectl --context "$I" -n rule-store create configmap "$ENTERPRISE_BINDING_CM" \
         --from-file="${ENTERPRISE_BINDING_KEY}=${ENTERPRISE_BINDING_FILE}" --dry-run=client -o yaml \
         | kubectl --context "$I" apply -f -
       kubectl --context "$I" -n rule-store get configmap "$ENTERPRISE_BINDING_CM" -o json \
         | python3 -c 'import json, os, sys; d = json.load(sys.stdin).get("data", {}); k = os.environ["ENTERPRISE_BINDING_KEY"]; assert d.get(k), f"missing key {k}"'
       # After updating the binding on a running installation (re-sync Application/normen too when seed.enabled: true so the PostSync normen-seed Job re-runs):
       kubectl --context "$I" -n rule-store rollout restart deploy/normen-api && kubectl --context "$I" -n rule-store rollout status deploy/normen-api --timeout=300s
       kubectl --context "$I" -n argocd patch application normen --type merge -p '{"operation":{"sync":{"prune":false}}}'
       ```
  5. **Part A Pass 2 (`ready: true`), Connect Portal, Option A `hostServices`, and Werkbank upgrade:** flip `spec.components.normen.ready: true` and apply `TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION="$I"` so `Application/normen` deploys `normen-api` (`allowedAzp: [stream-<stream>-host-normen-api]`, SPIFFE TLS 1.3 mTLS), wait for `Application/normen` `Synced/Healthy`, apply `TG_FILTER=./infra/installation make ausrollen INSTALLATION="$I"` and merge the Class-3 `installation.yaml` PR publishing `installation.core.hostServices[]` (reconciling `workspace/normen-api`, `allow-workload-to-host-services-<werkbankNamespace>`, and Keycloak `stream-<stream>-host-normen-api`) and `installation.connect.components[]`, wait for `Application/stream-<stream>` `Synced/Healthy`, then upgrade the Stream's Werkbank (`charts/werkbank >= 0.2.5`) with `werkbank-values-snippet.yaml` from `ConfigMap/rule-store/normen-werkbank-module`.
  6. **Optional Part B staging (`spec.typ: bau` only, Issues `#154` — zero-egress `normen-intake` + live `regelwerk-pflege` governance):** because AWS EBS `gp3` PVCs are `ReadWriteOnce`, every active pod (`normen-seed`, `normen-api`, `normen-intake`) MUST use a distinct corpus PVC (or a `ConfigMap`), and `governance.statePvc` MUST be a separate durable PVC. Stage the PVCs, two public ConfigMaps, and six private Secrets in namespace `rule-store` inside a `umask 077` temporary directory removed on exit (plain `kubectl create secret generic` — never `kubectl apply`):
     ```sh
     # 1. Create durable governance state PVC and disjoint corpus PVCs (using StorageClass gp3-wegwerf on throw-away bau or gp3-retain):
     SC="gp3-wegwerf" # or gp3-retain on permanent installations
     for pvc in normen-governance-state-pvc normen-gov-corpus-pvc normen-intake-corpus-pvc; do
       kubectl --context "$I" -n rule-store apply -f - <<EOF
     apiVersion: v1
     kind: PersistentVolumeClaim
     metadata:
       name: ${pvc}
     spec:
       accessModes: [ReadWriteOnce]
       storageClassName: ${SC}
       resources:
         requests:
           storage: 1Gi
     EOF
     done
     # Populate normen-gov-corpus-pvc (and normen-intake-corpus-pvc when intake.corpusPvc is set) with the verified regelwerke/ + herkunft/ tree via a short-lived Pod before enabling Part B.
     # When enabling governance.proverTools (host chart 0.1.51), also create and populate a disjoint PVC (e.g. normen-prover-tools-pvc)
     # with pinned linux/x86_64 binaries at kernel/{decl,pflichten,SHA256SUMS} and solvers/bin/{z3,cvc5} (Z3 5.4.1, cvc5 1.4.2).
     # Because proverTools is mounted readOnly: true (kubelet fsGroup does not rewrite permissions), chmod directories and binaries
     # 0755 and SHA256SUMS 0644 so UID 65532 can read/execute them; system-ondemand and karpenterSubnetz share aws_subnet.private[0] (same AZ).

     # 2. Generate the 5 cryptographic Secrets (mode 0600, umask 077) + matching public AST trust-key ConfigMap:
     (
       umask 077
       TMP=$(mktemp -d)
       trap 'rm -rf "$TMP"' EXIT
       openssl rand -hex 32 | tr -d '\n' > "$TMP/ticket.hex"
       openssl rand -hex 32 | tr -d '\n' > "$TMP/principal-hmac.hex"
       openssl rand -hex 32 | tr -d '\n' > "$TMP/signer-master.hex"
       openssl rand -hex 32 | tr -d '\n' > "$TMP/hold4-confirm.hex"
       # Ed25519 software AST signing keypair (32-byte raw private seed hex + public trust-key JSON for astSignerKeyId):
       python3 - "$TMP" "${AST_KEY_ID:-bau-sw-ast-extractor-v1}" <<'PY'
     import base64, json, pathlib, subprocess, sys
     d, kid = pathlib.Path(sys.argv[1]), sys.argv[2]
     pem = d / "ast.pem"
     subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(pem)], check=True)
     priv_der = subprocess.check_output(["openssl", "pkey", "-in", str(pem), "-outform", "DER"])
     pub_der = subprocess.check_output(["openssl", "pkey", "-in", str(pem), "-pubout", "-outform", "DER"])
     (d / "ast-priv.hex").write_text(priv_der[-32:].hex(), encoding="utf-8")
     (d / "ast-trust-key.json").write_text(
         json.dumps({"keyid": kid, "publicKeyB64": base64.b64encode(pub_der[-32:]).decode("ascii")}, indent=2) + "\n",
         encoding="utf-8",
     )
     PY
       kubectl --context "$I" -n rule-store create secret generic normen-intake-ticket-key --from-file=key="$TMP/ticket.hex"
       kubectl --context "$I" -n rule-store create secret generic normen-intake-ast-key --from-file=key="$TMP/ast-priv.hex"
       kubectl --context "$I" -n rule-store create secret generic normen-principal-hmac-key --from-file=key="$TMP/principal-hmac.hex"
       kubectl --context "$I" -n rule-store create secret generic normen-signer-master-key --from-file=key="$TMP/signer-master.hex"
       kubectl --context "$I" -n rule-store create secret generic normen-hold4-confirm-key --from-file=key="$TMP/hold4-confirm.hex"
       kubectl --context "$I" -n rule-store create configmap normen-intake-ast-trust-key \
         --from-file=ast-trust-key.json="$TMP/ast-trust-key.json" --dry-run=client -o yaml \
         | kubectl --context "$I" apply -f -
     )

     # 3. Stage the public Nutzung baseline ConfigMap (nutzung.json — required by charts/normen; host.tf deliberately omits
     #    it so large payloads never enter OpenTofu state, so a missing ConfigMap leaves deploy/normen-api in ContainerCreating):
     kubectl --context "$I" -n rule-store create configmap normen-nutzung-baseline \
       --from-file=nutzung.json="$NUTZUNG_BASELINE_JSON" --dry-run=client -o yaml \
       | kubectl --context "$I" apply -f -

     # 4. When governance.forgejo.enabled: true, create a non-admin technical account as a repository WRITE COLLABORATOR
     #    (NEVER a member of team `deklaration`, which is the main-branch merge whitelist!) and mint a scoped write:repository
     #    token using the exact deploy/forgejo CLI invocation of infra/forgejo-bau/bootstrap.py:
     (
       umask 077
       TMP=$(mktemp -d)
       trap 'rm -rf "$TMP"' EXIT
       # Create non-admin user (ignore exit if already present; verify is_admin=false before proceeding):
       kubectl --context "$I" -n zentrale exec deploy/forgejo -c forgejo -- \
         /app/gitea/forgejo-cli --config /etc/forgejo/app.ini admin user create \
           --username normen-governance-bot --email normen-governance-bot@local.invalid \
           --random-password --must-change-password=false || true
       # Grant write collaborator permission on $DECL_REPO (with Forgejo port-forward on 127.0.0.1:8444, $CA = forgejo CA,
       # $ADMIN_TOKEN = admin token from Forgejo bootstrap) — NOT team `deklaration`, so main branch protection blocks merge:
       curl -fsS --cacert "$CA" --resolve forgejo.zentrale.svc.cluster.local:8444:127.0.0.1 \
         -X PUT -H "Authorization: token ${ADMIN_TOKEN}" -H "Content-Type: application/json" \
         -d '{"permission":"write"}' \
         "https://forgejo.zentrale.svc.cluster.local:8444/api/v1/repos/${DECL_REPO}/collaborators/normen-governance-bot"
       # Mint scoped write:repository token (zero admin, zero merge bypass):
       kubectl --context "$I" -n zentrale exec deploy/forgejo -c forgejo -- \
         /app/gitea/forgejo-cli --config /etc/forgejo/app.ini admin user generate-access-token \
           --username normen-governance-bot --token-name "normen-pr-bot-$(date +%Y%m%d%H%M%S)" \
           --scopes "write:repository" --raw | tr -d '\r\n' > "$TMP/forgejo-token"
       kubectl --context "$I" -n rule-store create secret generic normen-forgejo-token \
         --from-file=token="$TMP/forgejo-token"
     )
     ```
     Set `spec.components.normen.replicas: 1`, `intake: {enabled: true, maxRequestBytes: 52428800, corpusPvc: normen-intake-corpus-pvc}`, and `governance: {enabled: true, statePvc: normen-governance-state-pvc, corpusPvc: normen-gov-corpus-pvc, apiMemoryLimit: 1Gi, forgejo: {enabled: true}}` in `infra/installationen/<installation>.yaml`, then apply `infra/zentrale/wurzel` **first** (so `NetworkPolicy/zentrale/zentrale-grundlage-forgejo` admits `rule-store/normen-api` on TCP `8444` via `normenForgejoEnabled: true`), then apply `infra/cell-addons` and sync `Application/host`. When upgrading an existing Part A `deploy/normen-api` in place to Part B (`strategy.type: Recreate` for RWO `normen-governance-state-pvc`), clear the defaulted `spec.strategy.rollingUpdate` field before syncing `Application/normen` under Server-Side Apply (`kubectl --context "$I" -n rule-store patch deploy normen-api --type=json -p='[{"op":"remove","path":"/spec/strategy/rollingUpdate"},{"op":"replace","path":"/spec/strategy/type","value":"Recreate"}]'`). Verify `Application/normen` `Synced/Healthy` and `HTTPRoute/agentgateway-system/entry-apps-normen-uploads-<stream>` `Accepted=True ResolvedRefs=True`, and re-upgrade the Stream's Werkbank with the refreshed `ConfigMap/rule-store/normen-werkbank-module` (`allowedMethods: [GET, POST, PUT]`, `runs.read`, `holds.sign`, `intake.write`). **Live Part B verification checklist:** (a) from inside `deploy/normen-intake`, verify outbound TCP/HTTPS, DNS (`kube-dns:53`), PgBouncer (`:6432`), and Forgejo (`:8444`) all fail closed (`CiliumNetworkPolicy/normen-intake-zero-egress`); (b) through `Gateway/entry`, confirm `POST /normen-uploads/<ticket>` `> 10 MiB` (`<= 50 MiB`) succeeds while `POST /uploads/<ticket>` `10 MiB + 1` and `apps-login` `10 MiB + 1` fail `413` and `GET /normen-uploads/x` fails `403`.
  7. **Decommission (removing `spec.components.normen` Part A and/or Part B):** because `Application/host` and `Application/normen` sync with `Prune=false` and permanent Argo CD (`rechte.json`) has no `delete` verb on Deployments, Services, PodDisruptionBudgets, or ConfigMaps, do **not** attach `resources-finalizer.argocd.argoproj.io` on permanent installations (cascade deletion would hang). Remove the component in this exact order:
     ```sh
     # 1. Remove the normen module block from the Stream's Werkbank release values and upgrade Werkbank.
     # 2. Remove spec.components.normen from infra/installationen/<installation>.yaml, then re-apply
     #    (removes installation.core.hostServices[] / Connect Portal card, closes Forgejo ingress in zentrale,
     #    and prunes Prune=true host policies/routes/ReferenceGrant/CNPs):
     TG_FILTER=./infra/installation make ausrollen INSTALLATION="$I" KEYCLOAK_PROXY="http://127.0.0.1:${PROXY_PORT}"
     #    (merge the Class-3 installation.yaml PR removing hostServices[] and the Connect Portal component card)
     TG_FILTER=./infra/zentrale/wurzel make ausrollen INSTALLATION="$I"
     TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION="$I"
     TG_FILTER=./infra/zentrale/keycloak make ausrollen INSTALLATION="$I" KEYCLOAK_PROXY="http://127.0.0.1:${PROXY_PORT}"
     # 3. Delete Application/normen (non-cascading on permanent installations), then delete every leftover Part A + Part B object by name:
     kubectl --context "$I" -n argocd delete application normen --wait=true --timeout=120s --ignore-not-found
     kubectl --context "$I" -n rule-store delete --ignore-not-found \
       deploy/normen-api deploy/normen-intake svc/normen-api svc/normen-intake pdb/normen-api job/normen-seed \
       cm/normen-spiffe-helper cm/normen-werkbank-module cm/normen-forgejo-ca \
       sa/normen-api sa/normen-seed sa/normen-intake \
       networkpolicy/normen-api networkpolicy/normen-seed networkpolicy/normen-intake-zero-egress
     kubectl --context "$I" delete --ignore-not-found \
       clusterspiffeid/normen-normen-api clusterspiffeid/rule-store-normen-intake
     kubectl --context "$I" -n rule-store get pods -l 'app.kubernetes.io/name in (normen-api,normen-seed,normen-intake)'
     # 4. Delete hand-staged Part A + Part B ConfigMaps, signing/Forgejo Secrets, and PVCs (to avoid leaking EBS volumes):
     kubectl --context "$I" -n rule-store delete configmap --ignore-not-found \
       normen-keycloak-jwks normen-writer-trust-keys normen-intake-ast-trust-key normen-nutzung-baseline
     kubectl --context "$I" -n rule-store delete secret --ignore-not-found \
       normen-seed-release-key normen-seed-witness-key normen-seed-scope-key \
       normen-intake-ticket-key normen-intake-ast-key normen-principal-hmac-key \
       normen-signer-master-key normen-hold4-confirm-key normen-forgejo-token
     kubectl --context "$I" -n rule-store delete pvc --ignore-not-found \
       normen-governance-state-pvc normen-gov-corpus-pvc normen-intake-corpus-pvc normen-corpus-pvc normen-prover-tools-pvc
     #    (NodePool/normen-prover-amd64 and NetworkPolicy/core/allow-kernel-to-normen-api carry Prune=true and are pruned in step 2;
     #    also delete any custom witnessAttestationsConfigMapName / corpusConfigMap / enterpriseBinding.configMapName / proverTools.pvcName,
     #    and delete the normen-governance-bot Forgejo user via DELETE /api/v1/admin/users/normen-governance-bot to revoke all tokens cleanly)
     ```

**Standing-installation upgrade notes (Stage-2 layer pin `309f68ff` + host chart `0.1.46`):**
- **Layer pin `309f68ff` (`charts/boundary 0.1.1-309f68f` BEFORE `charts/installation 0.1.6-309f68f`, `charts/adapter 0.2.0-309f68f`, `charts/scheduler 0.1.0-309f68f`, `charts/terminal-workbench 0.1.0-309f68f`, host chart `0.1.46`):** package and push the `309f68f` charts, `workspace-controller:0.1.6-309f68f` image, and optional multi-arch workbench images (`terminal-workbench:0.1.0-309f68f` and `desktop-workbench:0.1.0-309f68f`) via A6.1 to ECR; on every standing installation, raise **every** ring's `boundaryChart` to `0.1.1-309f68f` first via a ring-`boundaryChart`-only `installation.yaml` PR (delivering opt-in `stream.terminal.desktop` routing and TCP `18081` gateway-bridge `NetworkPolicy` isolation while omitting new scheduler `readBindings`/`projectCapabilities` until the new controller rolls) and wait for every `Application/stream-<name>` to reach `Synced/Healthy` **before** applying `infra/cell-addons` (`charts/installation 0.1.6-309f68f` + `charts/scheduler 0.1.0-309f68f` alongside `workspace-controller:0.1.6-309f68f` delivering unified sidebar Connect Portal + mobile issuer wrap, Stream-scoped `mcp-kernel-scoped-roles` Keycloak mapper, N11d `staging`/`staging-read` `declarations.calls` admission, Stage-2 `over: "object"` views, `call: "view"`, N11c `person:<cap>`, `binding.json` `batchMax`, layer-side scheduler `viewObjectTypes` / `"viewSource": "kernel"` config parity (not yet exposed through `spec.core.schedulers[]`, so rendered schedulers omit `viewObjectTypes` and default to `[]`), and the workspace-first Connect Portal — and host chart `0.1.46` admitting Factory-scoped N11d `staging`/`staging-read` `operatorCalls` alongside KMS-encrypted N11c `kern-subject-hmac-keys`, `UX-1a` receiving-side `allow-app-mcp-ingress` + `ReferenceGrant/allow-entry-mcp-backend`, `stream.isolatedConfirmationOrigin: true` required whenever a Stream combines `stream.mcp` + `stream.applications` + `stream.usesKernel: true` with distinct `stream.mcp.namespace`, scheduler `readBindings`/`projectCapabilities` -> `call: project`, `KeyList` `revokedAfter`/`witness` consumer parity, K6 kernel OIDC Forgejo auth, standing Kata synthesis, CUR 2.0 reconciler, and opt-in `stream.terminal` boundaries). Apply `infra/zentrale/keycloak` so the `realm-management` `client-administrators` client policy admits `oidc-usermodel-client-role-mapper`, apply `infra/zentrale/wurzel` (`mcpEnabled: true` when `spec.eintritt.mcp` is declared), apply `infra/external-secrets` (N11c `kern-subject-hmac-keys` note above), and apply `infra/cell-addons`.
- **Stage-2 MCP / Intake Broker verification (`spec.eintritt.mcp`):** verify `spec.eintritt.mcp.streams[].{namespace,service,port}` matches `streams/<stream>.yaml`'s `stream.mcp.namespace`, `app-<stream.mcp.service>`, and `stream.mcp.port`, then confirm Gateway attachment and cross-namespace `ReferenceGrant` resolution on every MCP Stream:
  ```sh
  kubectl --context "$I" -n agentgateway-system get httproute "entry-mcp-$S" -o jsonpath='{range .status.parents[*]}{.parentRef.name} Accepted={.conditions[?(@.type=="Accepted")].status} ResolvedRefs={.conditions[?(@.type=="ResolvedRefs")].status}{"\n"}{end}'
  ```
  Expected: `entry Accepted=True ResolvedRefs=True` (plus `entry-apps-uploads-$S` `Accepted=True ResolvedRefs=True` when `intakeBroker` is declared). If `spec.eintritt.mcp.intakeBroker.spiffePath` is configured, verify `ClusterSPIFFEID/entry-gateway` is reconciled and `Gateway/entry` proxy pods mount `/run/spire/sockets` cleanly.
- **`spec.core.ruleStore.ready: true` unlock (host chart `0.1.42`):** rebuild and push `spiegel/nexus-normen/rule-store-ddl:<new-tag>` from an RDS-safe `nexus-normen` commit (`>= 3228d36` querying `pg_catalog.pg_user_mappings`, never reusing an existing immutable tag) before flipping `spec.core.ruleStore.ready: true` (wave-1 `rule-store-slice1-ddl` and wave-2 `rule-store-t6-ddl` inspect the image's `graph_store.{catalog_check,template_catalog_check}` bytecode before connecting to RDS and exit `1` fail-closed on any pre-`3228d36` image so zero partial DDL is written).
- **Stage-2 kernel pin (`nexus-kernel >= 0.2.13`, pinned `0.2.16`, `NC-0b` / `NC-1`, host chart `0.1.42`):** roll `schema-pg-adapter` DDL (`install` / `schema-migrate`, creating `used_nonces` and `BINDING_V2` init-plan schema with PG >= 17 `transaction_timeout`) **before** rolling `Deployment/core/nexus-kernel-node`. On `nexus-kernel >= 0.2.13`, `Application/kernel` switches from `declarations.keys` to decoupled `trustKeys: {configMap: nexus-kernel-trust-keys, digest: ""}` (ensure `Application/host` has synced `ConfigMap/core/nexus-kernel-trust-keys` wave `-2` + `ValidatingAdmissionPolicy/nexus-kernel-trust-keys-owner` wave `-1`, and confirm `Deployment/core/nexus-kernel-node` mounts `/var/run/nexus/trust-keys`); `revokedAfter` KRL cutoffs, dedicated `witness` keys, and `spec.typ: prod` + `kernelReady: true` S3 Object Lock (`x-amz-checksum-sha256`) are unlocked cleanly. **Required hand step after EVERY key-list change (`spec.core.keyList` revocation, removal, rotation, or addition — not only emergencies):** because `trustKeys.digest` stays `""` so revocation stays decoupled from `enterprise.generated.yaml`, `Deployment/core/nexus-kernel-node` does not auto-restart when `ConfigMap/core/nexus-kernel-trust-keys` updates; wait for `Application/host` to reach `Synced/Healthy`, then run:
  ```sh
  kubectl --context "$I" -n core rollout restart deploy/nexus-kernel-node && kubectl --context "$I" -n core rollout status deploy/nexus-kernel-node --timeout=300s
  ```
  (Note: during the rolling restart — or if one pod restarts early before this step — the older replica still trusts the previous key list until replaced.)

**Standing-installation upgrade notes (Stage-1 pin `9358720` + kernel `0.2.7` @ `125cc96`, host chart `0.1.40`):**
- Remove any deprecated `datenknoten:` key from `infra/zentrale/eingabe/<installation>.yaml` before applying `infra/zentrale/wurzel` (`#109`).
- Applying `infra/cell-addons` scales `Deployment/kube-system/cilium-operator` from `1` to `2` replicas across the two system nodes (`#109`; rolling update with `maxUnavailable: 50%` and hostname anti-affinity).
- **Layer pin `9358720` (`charts/boundary 0.1.1-9358720` BEFORE `charts/installation 0.1.6-9358720`, `charts/adapter 0.2.0-9358720`, `charts/scheduler 0.1.0-9358720`, host chart `0.1.40`):** raise **every** ring's `boundaryChart` to `0.1.1-9358720` via a ring-`boundaryChart`-only `installation.yaml` PR (omitting `9358720`-only `core.gateway.internal*`, `core.schedulers`, and `core.adapters.declared[].kind` while the standing `48b7ffc` controller still judges) and wait for every `Application/stream-<name>` to reach `Synced/Healthy` **before** applying `infra/cell-addons` (`charts/installation 0.1.6-9358720`, `controller.topologySpreadConstraints`, `AppProject/workspace-gateway`, `ApplicationSet/workspace-stream-gateway`, RP-Initiated Logout, `schema-pg-rds` adapter runtime, non-stream schedulers, internal gateway coordinates, zero-egress `pushBroker`, and native Forgejo RFC 7523 Bearer JWT auth). Re-run `python3 infra/forgejo-bau/bootstrap.py <installation>` so `workspace-controller-git` carries `write:repository,write:issue` (Forgejo normalizes `write:issue` to imply `read:issue`, covering board reads and idempotent epic budget comments `#118`), then force-sync `ExternalSecret/git-token` and roll `deploy/workspace-controller`. Once step 6 has rolled `workspace-controller` to `0.1.6-9358720`, run step 6b (`infra/installation` from the `9358720` checkout) to merge the full `installation.yaml` carrying `core.gateway.internal*` (and optional `declared[].kind` / `core.schedulers`) and confirm `make installation-diff` exits 0. Only after `Application/installation`, every `Application/stream-<name>`, and (with `spec.core`) every `Application/gateway-stream-<name>` report `Synced/Healthy`, enable `spec.core.models.*.auth.secretName` (`#107`), `spec.workspaces.budgets` (`#108`), `kind: schema-pg-rds`, or `spec.core.schedulers`. On first live deployment, confirm `workspace-admission-gateway-budget-policies` VAP CEL compile (when `budgets` is enabled), `workspace-controller` 2-node hostname spread, and Keycloak RP-Initiated Logout on Connect and Stream apps.
- When `spec.core.models.{hosted,selfHosted}` is configured, declare explicit `auth: {secretName: ...}` (or `auth: {none: true}` on `selfHosted`), add `core-gateway: []` to `infra/external-secrets/eingabe/<installation>.yaml`, apply `infra/external-secrets` before `infra/cell-addons`, and set the secret value out-of-band per step 10 of the cost ledger section (`#107`).
- When a standing installation declares custom `spec.core.gate.rules` alongside `spec.core`, add `"budgets.yaml": 3` (Class 3, two non-author approvals) and recompute `spec.core.gate.digest` before applying `infra/cell-addons` (updating the Gate rules/digest changes `input.json` and rolls `Deployment/core/nexus-kernel-node` via `checksum/input`).
- Upgrading a standing installation with `spec.core` to host chart `0.1.41` (`#137`) lifts default `Deployment/core/nexus-kernel-node` container resources from `100m/128Mi` (`limits: 500m/256Mi`) to `250m/512Mi` (`limits: "2"/1Gi`, configurable via `spec.core.resources` with `limits.memory` in `1Gi..2Gi`; this updates `Application/kernel`'s `valuesObject`, rolls `nexus-kernel-node`, and refreshes the step-4d `valuesObject` export for `bind` check 9), adds production RDS sizing options (`db.m7g.{large,xlarge,2xlarge,4xlarge}`, `speicherGb` up to `16384`, optional `gp3Iops` `12000..64000` for `speicherGb >= 400`, `multiAz` mandatory `true` on `spec.typ: prod` — **cost note: flipping a standing single-AZ `prod` RDS instance to Multi-AZ roughly doubles hourly RDS instance and storage charges; obtain explicit owner Go before applying `infra/datenbank` on a standing `prod` installation**), adds PG18 security parameters (`log_parameter_max_length=0`, `log_parameter_max_length_on_error=0`, `track_functions=all` in `infra/datenbank`), adds optional unified PG18 `rule_store` support (`spec.core.ruleStore`: push the `nexus-normen` DDL/audit image to `spiegel/nexus-normen/rule-store-ddl:<tag>`, declare `uebernahme.rule-store` with all 15 login secrets including `rule-store-auditor-db` in `infra/external-secrets/eingabe/<installation>.yaml`, apply `infra/external-secrets` -> `infra/cell-addons` (`ready: false`) -> `infra/datenbank` -> `infra/zentrale/wurzel`; flipping `spec.core.ruleStore.ready: true` is unlocked in host chart `0.1.42` above once an RDS-safe `>= 3228d36` image is pushed under a new tag; partial-state repair if a future wave 1/2 initial DDL hook aborts mid-run: take a manual RDS snapshot first, inspect `pg_namespace` in `rule_store`, restore the pre-DDL snapshot or drop unpopulated partial schemas cleanly, then re-sync `Application/host`), and adds optional namespace-local PgBouncer `1.26.0` connection poolers (`spec.core.pgbouncer`: `pool_mode = transaction` for `rule-store/pgbouncer-rule-store` and optional `core/pgbouncer-journal` strictly in `pool_mode = session` when `journalSessionPool: true`; `adapter-<name>/pgbouncer-enterprise` and `adapters[].rds.usePgBouncer: true` stay refused fail-closed until the pinned workspace-layer A9 admission policy admits pooler pods). **PgBouncer enablement (zero-downtime 2-apply progression):** run `make spiegel` to mirror `ghcr.io/cloudnative-pg/pgbouncer:1.26.0`, set `spec.core.pgbouncer.enabled: true` (and `journalSessionPool: true` if desired), apply `infra/cell-addons` once so cert-manager issues `pgbouncer-*-tls` (clients stay on direct RDS `:5432` during Apply 1), then apply `infra/cell-addons` a second time so `host.tf` publishes the public PgBouncer CA (`rueck.pgbouncer*Ca`) and switches client URLs atomically to `:6432`. **PgBouncer day-2 operations:** (a) leaf cert renewal at day 75 reloads online via in-container `SIGHUP` with zero dropped connections; (b) yearly CA renewal (`duration: 8760h`, `renewBefore: 720h`, day 335): because `host.tf` harvests the CA from the leaf's active `CertificateRequest.status.ca`, first force a leaf re-issue (`cmctl renew pgbouncer-<pool>-tls -n <ns>` or delete `Secret/<ns>/pgbouncer-<pool>-tls` and wait for `Certificate/pgbouncer-<pool>-tls` `Ready=True` so a new `CertificateRequest` carries the renewed CA), then re-apply `infra/cell-addons` before CA expiry so `host.tf` publishes the renewed public CA into client CA bundles, and roll clients; (c) rotating any pooled DB role password (B3) requires `kubectl rollout restart deploy/pgbouncer-<pool> -n <ns>` after `datenbank-rollen` + ESO sync so the initContainer regenerates `userlist.txt` before rolling clients; (d) disabling `spec.core.pgbouncer.enabled: false` immediately prunes PgBouncer `ServiceAccount`/`NetworkPolicy`/`CiliumNetworkPolicy` (`Prune=true`) and switches clients back to `:5432`, after which remove the retained (`Prune=false`, `SPEC.md` §4.6) `Deployment`/`Service`/`PDB`/`ConfigMap`/`Certificate`/`Issuer`/`Secret` (`kubectl delete deploy,svc,pdb,cm,certificate,issuer -n <ns> -l app.kubernetes.io/name=pgbouncer-<pool>` and delete `pgbouncer-<pool>-{ca,tls}` Secrets) and rotate the previously pooled DB passwords per B3.
- Upgrading a standing installation with `spec.core` to host chart `0.1.40` pins `nexus-kernel` to `0.2.7` (`125cc96f59bee5de85b8e44efd4a72818e8a12da`, `0.2.7-125cc96`, adding N11c/N21b/N61/N26b contract support and Layer-2 pins `installation.{typ,clockMode}`, `installationAuthority.start`, `secrets.subjectHmacKeys: ""`, `secrets.adapterAssertionKeys` (`"kern-adapter-assertion-keys"` when `kind: schema-pg-rds` is declared per `#134`, `""` otherwise — apply `infra/external-secrets` before `infra/cell-addons` so both `core/adapter-assertion-keys` and `adapter-<name>/enterprise-assertion-keys` exist before `Application/kernel` mounts `kern-adapter-assertion-keys`; toggling `kind: schema-pg-rds` changes `checksum/input`, rolls `Deployment/core/nexus-kernel-node`, and requires a refreshed step-4d `valuesObject` export for `bind` check 9), `egress.advisor: []`, `tokens: "token"` in `installation.usageKinds` (`#133`, which changes `checksum/input`, rolls `Deployment/core/nexus-kernel-node`, and updates the step-4d `valuesObject` export for `bind` check 9), hardened key hygiene banning synthetic/test IDs and denylisted RFC 8032 / synthetic public keys while supporting scoped `key:<scope>/<name>` IDs and disjoint `ownerTeam` custody on `rule-release` keys (`#131`, `#136`; `ownerTeam` is stripped from wire JSON so manifest `spec.core.keyList.digest` differs from the rendered ConfigMap `digest`; `revokedAfter` and `witness` remain refused until the `NC-0b` pin PR), pre-staged standalone `ConfigMap/core/nexus-kernel-trust-keys` (guarded by `ValidatingAdmissionPolicy/nexus-kernel-trust-keys-owner`, inactive for kernel runtime reads until the `NC-0b` kernel pin wires `trustKeys.configMap`) reconciled directly by `Application/host` outside `$declaration/kernel/enterprise.generated.yaml` (`#136`), and optional `modules.configMaps` projected mount at `/var/run/nexus/modules`); applying `infra/datenbank` enables standalone S3 Object Lock (`ObjectLockEnabled = "Enabled"` — **irreversible on an existing S3 bucket in AWS; obtain explicit owner Go before applying on a standing installation**; default retention `COMPLIANCE` 365d *(proposal)* on `spec.typ: prod` and `GOVERNANCE` 1d *(proposal)* on non-`prod`, defaulting to `blobRetention: false` on non-`prod` until the `NC-0b` kernel pin sends `x-amz-checksum-sha256`, zero bucket replacement) and `s3:if-none-match = "*"` WORM policy + `DenyBlobDestruction` on `kern_blobs` (`#136`); installations upgrading from `<= 0.1.29` (whereas `0.1.30`–`0.1.39` already completed the placement migration on earlier `0.2.2`–`0.2.7` pins) also switch kernel pod placement to native chart values and let Argo CD declaratively prune the retired `MutatingAdmissionPolicy`/`MutatingAdmissionPolicyBinding` `basis-platz-core` (`Prune=true`); applying `infra/zentrale/keycloak` adds `valid_post_logout_redirect_uris = ["https://<connectHost>[:<entryPort>]/"]` to `spec.workspaces.connect.clientId`; applying `infra/cell` rolls `steuerung-ondemand` launch template to register `node.cilium.io/agent-not-ready=true:NoSchedule`, and host chart `>= 0.1.30` adds `startupTaints` to Karpenter `NodePool/shared` (`#89`).
- **Off-host replaying verifier & ML-DSA-44-ready C2SP witness bootstrap (`#140`, `OD-NS-05`, `D17`, unverified live until Wave-4 cutover):** strictly run inside an independent witness AWS account (`witness_account_id != witnessed_account_id`, never on the witnessed host EKS cluster). **Prerequisites (witness account):** a separate AWS account (`witnessAccountId != witnessedAccountId`), a pre-created versioned/KMS-encrypted OpenTofu state S3 bucket in the witness account (`WITNESS_STATE_BUCKET`, never the witnessed account's state bucket), and either (a) for default `runtime: ecs`: an independent witness VPC (non-overlapping CIDR with `witnessedVpcCidr`) with private subnets and NAT or AWS VPC endpoints (`s3`, `kms`, `ecr.api`, `ecr.dkr`, `logs`, `sts`) for HTTPS egress, or (b) for `runtime: eks_pod_identity` / `eks_irsa`: an independent non-witnessed EKS cluster with Pod Identity Agent or IAM OIDC provider configured. **Cost objects requiring owner Go before apply:** three AWS KMS keys (`witness_archive`, `witness_mldsa44`, `witness_ed25519`), one permanent `COMPLIANCE` WORM S3 archive bucket on `prod` (**irreversible retention**), one immutable witness ECR repository, plus (for `runtime: ecs`) KMS-encrypted CloudWatch Logs (`90` days *(proposal)*) + ECS Container Insights, ARM64 Fargate tasks (`0.5 vCPU / 1 GiB` every `1..=5` minutes + `0.25 vCPU / 0.5 GiB` daily UTC anchor *(proposal)*), and NAT or VPC endpoints for the independent witness VPC private subnets.
  1. Export the witnessed cell's read-only source coordinates from `infra/datenbank` (combine active `signer_public_key_hex` with any historical rotated signer public keys from `spec.core.keyList` into `witnessedSignerPublicKeysHex` so full-history replay survives key rotations):
     ```sh
     (cd infra/datenbank && INSTALLATION=<installation> terragrunt output -json witness_source) > /tmp/witness-source.json
     ```
  2. Write a witness input manifest at `infra/witness/eingabe/<witness>.yaml` (after `infra/witness/eingabe/witness-north.yaml`, validated against `infra/witness/witness.schema.json`) with `schedulesReady: false` (Day-0 bootstrap), disjoint witness VPC/subnets (or `runtime: eks_pod_identity` / `eks_irsa` with the independent witness EKS cluster ARN / OIDC provider so `aws_iam_role.replay_verifier` trusts that cluster instead of ECS), `checkpointFormat: c2sp-3line-no-extensions`, `cadenceMinutes` in `1..=5`, and `keyAlgorithm: dual` (required while `nexus_v2` `spec.core.keyList` verifies `scheme: ed25519` keys only). Validate the manifest before planning, apply Day-0 in the independent witness AWS account to create the KMS keys, WORM archive bucket, witness IAM role, and witness ECR repository, then build and push the `linux/arm64` `replay-verifier` image by digest into `replay_verifier_ecr_url`; for `runtime: ecs`, set `schedulesReady: true` + `replayVerifierImage` (`@sha256:...`), re-validate, and apply Day-1:
     ```sh
     python3 infra/witness/check.py infra/witness/eingabe/<witness>.yaml
     (cd infra/witness && WITNESS_DEPLOY=1 WITNESS_NAME=<witness> WITNESS_STATE_BUCKET=<witness-state-bucket> WITNESS_STATE_REGION=<region> terragrunt plan)
     (cd infra/witness && WITNESS_DEPLOY=1 WITNESS_NAME=<witness> WITNESS_STATE_BUCKET=<witness-state-bucket> WITNESS_STATE_REGION=<region> terragrunt apply)
     (cd infra/witness && WITNESS_DEPLOY=1 WITNESS_NAME=<witness> WITNESS_STATE_BUCKET=<witness-state-bucket> WITNESS_STATE_REGION=<region> terragrunt output -json) > /tmp/witness-outputs.json
     ```
     (Operators using an independent witness EKS cluster set `--namespace <eksNamespace>` and `serviceAccount.name=<eksServiceAccount>` to match `infra/witness/eingabe/<witness>.yaml` exactly, and run one of the following against the independent witness kubeconfig — never the witnessed cluster's kubeconfig; `runtime: eks_pod_identity` already creates `aws_eks_pod_identity_association.replay_verifier` so no role annotation is set, whereas `runtime: eks_irsa` annotates the ServiceAccount with `verifier_role_arn` from `/tmp/witness-outputs.json`:
     ```sh
     # runtime: eks_pod_identity -> awsAuthMode=podIdentity
     helm --kubeconfig <witness-kubeconfig> upgrade --install witness infra/witness/chart \
       --namespace <eksNamespace> --create-namespace -f /tmp/witness-values.yaml \
       --set awsAuthMode=podIdentity --set serviceAccount.name=<eksServiceAccount>
     # runtime: eks_irsa -> awsAuthMode=irsa
     ROLE_ARN=$(jq -er .verifier_role_arn.value /tmp/witness-outputs.json)
     helm --kubeconfig <witness-kubeconfig> upgrade --install witness infra/witness/chart \
       --namespace <eksNamespace> --create-namespace -f /tmp/witness-values.yaml \
       --set awsAuthMode=irsa --set serviceAccount.name=<eksServiceAccount> \
       --set-string "serviceAccount.annotations.eks\.amazonaws\.com/role-arn=$ROLE_ARN"
     ```
     )
  3. On the witnessed installation, **first build/publish host chart `0.1.44` (`make spiegel INSTALLATION=<installation>`) and pin `spec.host.chart` to `0.1.44`**, then record `spec.core.witness: {accountId, verifierRoleArn}` (and register `witness_ed25519.public_key_hex` from `/tmp/witness-outputs.json` under `spec.core.keyList` with `kinds: ["witness"]`, `scheme: ed25519`) in `infra/installationen/<installation>.yaml` and apply the read-only cross-account S3 + KMS grants (`infra/cell` for `AllowOffHostWitnessReadBlobsViaS3` and `infra/datenbank` for `AllowOffHostWitnessListBlobs`/`AllowOffHostWitnessGetBlobs`; re-apply both if `aws_iam_role.replay_verifier` is ever recreated):
     ```sh
     python3 infra/installationen/check.py infra/installationen/<installation>.yaml
     TG_FILTER=./infra/cell make ausrollen INSTALLATION=<installation>
     TG_FILTER=./infra/datenbank make ausrollen INSTALLATION=<installation>
     ```
  4. Verify in CloudWatch Logs (`/aws/ecs/<witness>-replay-verifier`, or the witness CronJob pods on independent EKS) that the first scheduled replay run replays `tlog-tiles` from `kern_blobs` read-only and writes a 3-line cosigned checkpoint (zero extension lines) into `witness_archive` without touching kernel `/readyz`.
  5. **Teardown of a throw-away witness (`endet: true`, strict order; permanent `typ: prod` witnesses refuse destroy):**
     1. On the witnessed installation, remove `spec.core.witness` (and the retired witness key from `spec.core.keyList` if decommissioning) in `infra/installationen/<installation>.yaml`, check with `python3 infra/installationen/check.py infra/installationen/<installation>.yaml`, and apply `TG_FILTER=./infra/cell make ausrollen INSTALLATION=<installation>` and `TG_FILTER=./infra/datenbank make ausrollen INSTALLATION=<installation>` so neither bucket nor KMS key policy retains a deleted principal ARN.
     2. In the witness account (after uninstalling the `infra/witness/chart` Helm release if `runtime` was EKS), destroy the throw-away witness stack (`terragrunt.hcl` lifts `prevent_destroy` only on `aws_s3_bucket.witness_archive` and excludes all five KMS key/policy resources):
        ```sh
        (cd infra/witness && WITNESS_DEPLOY=1 WITNESS_NAME=<witness> WITNESS_STATE_BUCKET=<witness-state-bucket> WITNESS_STATE_REGION=<region> terragrunt destroy)
        ```
     3. On the owner's go, schedule deletion of the three retained witness KMS keys (`witness_archive`, `witness_mldsa44`, `witness_ed25519`) in the witness account: `aws kms schedule-key-deletion --region <region> --key-id <id> --pending-window-in-days 7`.
- **Ordinal-safe `OD-NS-09` data-class migration (retiring mixed `confidential` on a standing enterprise installation, `#140`, unverified live until owner Go):**
  1. *Phase 1 — Audit:* run the offline migration audit against the installation manifest and its declaration repository clone (`DECL_REPO` MUST be set and contain `streams/`; scans all `**/*.yaml`/`**/*.yml` including `streams/**`, `enterprise/**`, `kernel/enterprise.generated.yaml`, and `adapters/**` for both mapping keys and values):
     ```sh
     python3 infra/installationen/check.py --audit-dataclass-migration infra/installationen/<installation>.yaml "${DECL_REPO:?set DECL_REPO}"
     ```
     Stop if `safe` is `false` (remap any Stream, offer, generated enterprise flow class, or declassification referencing `confidential` to `vertraulich` first, and verify PG18 `rule_store`/`vertrag` `CHECK` constraints carry zero `confidential` rows). Confirm `clearance_index_before == clearance_index_after` (`normal` remains ordinal `1`, strictly below `vertraulich`).
  2. *Phase 2 — Manifest & declaration PR:* remove `confidential` from `spec.workspaces.dataClasses` in `infra/installationen/<installation>.yaml` so it equals the canonical 5-class enterprise lattice `["public", "normal", "vertraulich", "streng-vertraulich", "besonders"]`, validate strictly via `python3 infra/installationen/check.py --strict-dataclass-lattice infra/installationen/<installation>.yaml`, re-render `installation.yaml` (`TG_FILTER=./infra/installation make ausrollen INSTALLATION=<installation>`), and open a Class-3 Gate PR updating `installation.yaml` in the declaration repository.
  3. *Phase 3 — Post-merge verify:* after the Gate PR merges and Argo CD syncs, run `make installation-diff INSTALLATION=<installation>` (exit `0`) and confirm every `usesKernel: true` Stream reports `Synced`/`Healthy` with `hostedModelClearance: normal`.
- **Edge Gateway TCB Werkbank `/kernel-direct` enablement (host chart `0.1.59`, `#199`):** before enabling `spec.eintritt.werkbank.kernelDirect.enabled: true` on an installation:
  1. Add `agentgateway-system: []` under `uebernahme:` in `infra/external-secrets/eingabe/<installation>.yaml` and apply `TG_FILTER=./infra/external-secrets make ausrollen INSTALLATION=<installation>` so IRSA role `<installation>-eso-agentgateway-system` can read `fabrik/<factory>/<installation>/agentgateway-system/*` for `ExternalSecret/<tokenExchangeSecretName>`.
  2. Apply `TG_FILTER=./infra/zentrale/wurzel make ausrollen INSTALLATION=<installation>` (`werkbankKernelDirectEnabled: true` admits `Gateway/entry -> zentrale/keycloak:8443`), then apply `TG_FILTER=./infra/zentrale/keycloak make ausrollen INSTALLATION=<installation> KEYCLOAK_PROXY=http://127.0.0.1:<port>` to provision the write-only Secrets Manager `clientSecret`, the confidential RFC 8693 client (`standard_token_exchange_enabled = true`, `aud=<kernelAudience>`, `roles`, `human: true`, `nexus_channel: "first-party"`), and the reusable realm client scope `<tokenExchangeClientId>-subject` (`included_client_audience = <tokenExchangeClientId>`).
  3. *`nexus-workspaces` layer-pin prerequisite:* update the pinned `nexus-workspaces` release so `charts/boundary` enables `--set-xauthrequest=true` on every Stream's `apps-login` (`oauth2-proxy`, required so `/oauth2/auth` returns `X-Auth-Request-Access-Token` to `Gateway/entry`'s `extAuth`; `entry-apps-wildcard-response-sanitize` on `sectionName: apps` and `entry-apps-<stream>-response-sanitize` on every exact `apps-<stream>` listener plus route-level response modifiers strip all five `x-auth-request-*` response headers so bearer tokens never leak to browser JS on any Stream) and `workspace-controller` attaches realm client scope `<tokenExchangeClientId>-subject` as a **default** client scope (not optional, since `oauth2-proxy` requests `--scope=openid` only; or equivalent `included_client_audience = <tokenExchangeClientId>` mapper) to each `stream-<stream>-apps` client so Keycloak V2 standard token exchange accepts the subject token's `aud` claim. Then apply `TG_FILTER=./infra/cell-addons make ausrollen INSTALLATION=<installation>` and verify `ExternalSecret/<tokenExchangeSecretName>` is `Ready` in `agentgateway-system` and `ValidatingAdmissionPolicy/werkbank-static-image-pin-1` enforces the digest-pinned `staticBundle.image`.
- **Enterprise and decision-intelligence ECR repositories (`infra/cell/spiegel.tf`, `spec.core` only; live AWS apply *(unverified)*):** installations with `spec.core` and `spec.registry.art: eigen` receive immutable, scan-on-push, lifecycle-managed ECR repositories under `<pfad>spiegel/nexus-enterprise/{charts/werkbank,charts/intake-broker,werkbank-bff,werkbank-spa,mcp,schedule-ticker,intake-broker,dokument-leser}` and `<pfad>spiegel/nexus-decision-intelligence/{charts/nexus-di,nexus-di-gateway,nexus-di-verifier,nexus-di-distiller,nexus-di-lab,nexus-di-renderer,nexus-di-ui}` (denied to CodeBuild `spiegel_boundary`; standalone installations without `spec.core` see zero new repositories). On a standing `spec.core` installation where any of those repositories were previously created out-of-band, adopt each existing repository into `infra/cell` state before applying `infra/cell` so AWS does not reject `CreateRepository` with `RepositoryAlreadyExistsException`:
  ```sh
  (
    set -euo pipefail
    I="<installation>"; R="<region>"; PFAD="<pfad>"
    STATE=$(cd infra/cell && INSTALLATION="$I" terragrunt run --non-interactive -- state list)
    for key in \
      spiegel/nexus-enterprise/charts/werkbank \
      spiegel/nexus-enterprise/charts/intake-broker \
      spiegel/nexus-enterprise/werkbank-bff \
      spiegel/nexus-enterprise/werkbank-spa \
      spiegel/nexus-enterprise/mcp \
      spiegel/nexus-enterprise/schedule-ticker \
      spiegel/nexus-enterprise/intake-broker \
      spiegel/nexus-enterprise/dokument-leser \
      spiegel/nexus-decision-intelligence/charts/nexus-di \
      spiegel/nexus-decision-intelligence/nexus-di-gateway \
      spiegel/nexus-decision-intelligence/nexus-di-verifier \
      spiegel/nexus-decision-intelligence/nexus-di-distiller \
      spiegel/nexus-decision-intelligence/nexus-di-lab \
      spiegel/nexus-decision-intelligence/nexus-di-renderer \
      spiegel/nexus-decision-intelligence/nexus-di-ui; do
      addr="aws_ecr_repository.spiegel[\"$key\"]"
      printf '%s\n' "$STATE" | grep -Fxq "$addr" && continue
      repo="${PFAD}${key}"
      if err=$(aws ecr describe-repositories --region "$R" --repository-names "$repo" 2>&1 >/dev/null); then
        (cd infra/cell && INSTALLATION="$I" terragrunt run --non-interactive -- import "$addr" "$repo")
      elif ! printf '%s\n' "$err" | grep -q 'RepositoryNotFoundException'; then
        printf 'failed checking ECR repository %s: %s\n' "$repo" "$err" >&2; exit 1
      fi
    done
  )
  TG_FILTER=./infra/cell make ausrollen-plan INSTALLATION=<installation>
  TG_FILTER=./infra/cell make ausrollen INSTALLATION=<installation>
  ```
  Verify the plan shows `0 to destroy` (only new repositories, in-place immutability/scan/lifecycle policy convergence, and the `spiegel_boundary` deny update) before applying.
