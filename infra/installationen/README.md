# infra/installationen: installation manifests

One file per installation, `<installation>.yaml`; the file name is the installation's name and the OpenTofu workspace of
`infra/cell`. The manifest is the one place with account-specific values; another account is a new manifest, not changed
code. The schema beside it, [`installation.schema.json`](installation.schema.json) (JSON Schema 2020-12), describes every
field: `description`, allowed values, `default` or `required` (optional fields without a default carry `x-optional`),
and `x-wirkung` with `kosten`, `riskClass` (0 to 3 or `null`) and `aenderbar` (`jederzeit`, `mit-neuaufbau`, `nie`).
Options and effects are read there, not in code. Git ignores every manifest but the examples `nordwind` and `harbor`.

## Fields

| Field | Meaning | Allowed | Changeable |
|---|---|---|---|
| `metadata.name` | name of the installation, equal to the file name | `^[a-z][a-z0-9-]{0,19}[a-z0-9]$`, 2 to 21 characters, without `-zentrale-` (else the database role of another installation could read its instance, `infra/external-secrets`) | never |
| `spec.typ` | kind of installation | `bau`, `exp`, `prod` | never |
| `spec.groesse` | size class; XS is `t4g.large` on demand as system node, about 56 USD a month per node | only `XS` (S, M, L are not built) | with a rebuild |
| `spec.systemKnoten` | number of nodes of the system pool `system-ondemand` (the Zentrale's services, the add-ons); about 56 USD a month per node | optional, 1 to 3; default 1; a disposable rebuild requires 1 | any time, without a rebuild |
| `spec.natTyp` | instance type of the NAT instance (egress of every private subnet): 0.0048 USD/h (`t4g.nano`) to 0.0768 USD/h (`t4g.large`), base bandwidth 0.032 to 0.512 Gbit/s | optional, `t4g.nano` to `t4g.large`; default `t4g.nano` | any time, without a rebuild, but the instance stops and starts |
| `spec.betrieb` | `wach`, or `schlaf` outside working hours: asleep, no node of `infra/cell` runs and the NAT instance is stopped; control plane, volumes and state stay | optional, `wach` or `schlaf`; default `wach`; a disposable rebuild stays `wach` | any time, without a rebuild, by "Sleep and wake" |
| `spec.kubernetes.minor` | minor version of the EKS cluster; the values are the host versions the pinned vCluster release supports | `1.34`, `1.35`, `1.36`; required | any time, upward only |
| `spec.kubernetes.addons.<add-on>` | version of an EKS add-on of `infra/cell`: `vpcCni`, `kubeProxy`, `coredns`, `podIdentity`, `ebsCsi`, `snapshotController`, `certManager`; read with `aws eks describe-addon-versions` ([`infra/cell/README.md`](../cell/README.md), "Versions") | optional, `v<x.y.z>-eksbuild.<n>`; absent, EKS installs its default for the minor | any time |
| `spec.kubernetes.nodeRelease` | release of the AL2023 image of the managed node groups | optional, `<Kubernetes version>-<date>` of `minor`; absent, the newest at creation | any time; replaces the nodes one by one |
| `spec.knoten.steuerung` | managed node group `steuerung-ondemand` for the control planes of the Streams: `typ`, `min`, `max`; label and `NoSchedule` taint `<workspaces.labelPrefix>/pool: steuerung` | optional; `t4g.medium` (default) or `t4g.large`, 1 to 3 nodes *(proposal)*, default 1 | any time |
| `spec.knoten.shared` | Karpenter `NodePool` `shared` (`limits.cpu`, `limits.memory`), summed with managed compute and any other declared Karpenter pool limits in `infra/cell/kapazitaet` against `spec.kapazitaet.vcpuGesamt` | required (`limits.cpu`, `limits.memory`) | any time |
| `spec.knoten.sandboxed` | `EC2NodeClass` `sandboxed` for Kata microVM own pools: `nestedVirtualization` (`true` sets `cpuOptions.nestedVirtualization: enabled`, `false` omits it for `.metal`), `instanceFamilies` (default `["m7i"]`). Validated offline against AWS nested-virt / x86_64 `.metal` support and `spec.kapazitaet`; `infra/installation` forwards `nestedVirtualization` (default `true`) and `instanceFamilies` (default `["m7i"]` whenever `spec.knoten.sandboxed` is declared; `1..16` unique family names matching `^[a-z][a-z0-9]{1,15}$`, omitted only when `spec.knoten.sandboxed` is absent) into `installation.yaml` `pools.own` so the layer's boundary `NodePool` renders `karpenter.k8s.aws/instance-family` and selects the `4 CPU / 16Gi` nested-virt or `96 CPU / 192Gi` `.metal` capacity floor | optional; `nestedVirtualization` boolean (default `true`), `instanceFamilies` 1..16 supported x86_64 family names matching `^[a-z][a-z0-9]{1,15}$` (default `["m7i"]`) | any time |
| `spec.knoten.podPidsLimit` | kubelet `podPidsLimit` of every node of the managed node groups and Karpenter `EC2NodeClass` objects | optional, 1 to 4096; default 4096 | any time; replaces the nodes one by one |
| `spec.workspaces.labelPrefix` | prefix of the layer's labels, `labelPrefix` of `installation.yaml` | DNS name; required | with a rebuild |
| `spec.zugang.breakGlassRole` | IAM role that is cluster admin by its own access entry, beside `admins` | optional, role ARN of the account, none of `admins` | any time |
| `spec.namen.praefix` | prefix of the account-wide names of this installation by `namen.json` | required for a permanent installation, 2 to 16 lower-case letters and digits, distinct per account; a disposable rebuild has no `namen` | never |
| `spec.trustDomain` | trust domain of this installation's SPIRE root, read by `infra/spire/aws` and the host chart's SPIRE Application | required for every installation without `wiederaufbauVon`, a DNS name, distinct across all installations in the repository (docs/SPEC.md 4.5); forbidden for a disposable rebuild (`wiederaufbauVon`), which keeps its owner's | never |
| `spec.registry` | image registry: `account`, `region`, `pfad`, `art` (`eigen` creates `spiegel/*` and `paket/*`, `vorhanden` uses those of the installation with `eigen`) | required for a permanent installation; its account and region; `pfad` (such as `<installation>/`) stands before every repository and in the base `registry`, and empty it is refused with `eigen` in an account with `kontoObjekte: vorhanden` (docs/SPEC.md 4.9); per account, region and `pfad` exactly one installation with `eigen`; a disposable rebuild has none | with a rebuild |
| `spec.eksSecretsEncryption` | optional KMS envelope encryption of Kubernetes Secrets in the EKS cluster with the installation's KMS key (`infra/cell/eks.tf`): `{ aktiv: true }` | optional, `{ aktiv: boolean }`; default `false`; refused with `wiederaufbauVon` | with a rebuild (EKS allows no later removal or change of key) |
| `spec.ecrHistorie` | number of newest builds each `spiegel/` and `paket/` repository keeps | optional, 1 to 1000; default 10 | any time, without a rebuild |
| `spec.account` | AWS account, as text | twelve digits | never |
| `spec.region` | AWS region | as in the name | never |
| `spec.netz.cidr` | VPC CIDR | IPv4, /16 to /28 | with a rebuild |
| `spec.netz.serviceCidr` | service CIDR of EKS | IPv4; default `172.20.0.0/16` | with a rebuild |
| `spec.zugang.admins` | cluster admins | IAM user or role ARNs of the account, at least one | any time |
| `spec.zugang.tunnelPort` | local port of `infra/tunnel.sh` | 1024 to 65535, distinct per installation | any time |
| `spec.datenklasse` | the class of data allowed | form `a-b`; known are `synthetisch`, `betrieblich`, `personenbezogen-maskiert` | with a rebuild |
| `spec.connectivity` | degree of outside connection; a change is risk class 2 | 0 to 3 | any time |
| `spec.budgetDeckel.euroProMonat` | monthly cap before tax | number > 0 | any time |
| `spec.lebensdauer` | `dauerhaft`, or the date from which only the teardown is allowed | `dauerhaft` or `YYYY-MM-DD` | any time |
| `spec.factory` | the installation's Factory | DNS label | never |
| `spec.argocd` | reconciliation times of Argo CD (`infra/cell-addons`, `argocd-cm`): `reconciliationTimeout` and optional `reconciliationJitter` | optional; `reconciliationTimeout` `10s` to `300s` (or `1m` to `5m`, default `60s`), `reconciliationJitter` `0s` to `120s` (or `1m` to `2m`, at most `reconciliationTimeout`, left out without the key) | any time |
| `spec.wiederaufbauVon` | makes the installation a disposable rebuild of this permanent installation | optional, name of a permanent installation | never |
| `spec.template` | pin of the template the installation is built from | optional, only the form object is checked | any time |

Cost and risk class per field stand in the schema. Not in the manifest, because they are fixed decisions: the NAT
instance apart from its type (`spec.natTyp`) and its run state (`spec.betrieb`), and the KMS deletion window.

## Order

1. Copy an example manifest and adapt it; the admin identity must exist before.
2. `python3 infra/installationen/check.py` checks each manifest against the schema, the file name against
   `metadata.name` and the `tunnelPort` values for uniqueness.
3. `TG_FILTER=./infra/cell make ausrollen-plan INSTALLATION=<installation>`, then the same with `make ausrollen`. The
   preconditions in `infra/cell/identity.tf` are the second lock and check what a schema cannot.
4. Go on with [`tools/ausrollen/ausserhalb-iac.md`](../../tools/ausrollen/ausserhalb-iac.md), "Order of an installation".

## Change the system nodes

`spec.systemKnoten` changes only the number of nodes of the system pool; the present node and its pods stay. With the
tunnel open (`infra/tunnel.sh <installation>`):

1. **Before.** Record the running pods:

   ```sh
   export INSTALLATION=<installation>
   stand=$(mktemp -d)
   pods() { kubectl --context "$INSTALLATION" get pods -A --field-selector status.phase=Running \
     -o jsonpath='{range .items[*]}{.metadata.namespace}/{.metadata.name} {.metadata.uid} {.spec.nodeName}{"\n"}{end}' | sort; }
   pods >"$stand/vorher"
   ```

2. **Plan.**

   ```sh
   python3 infra/installationen/check.py
   TG_FILTER=./infra/cell make ausrollen-plan INSTALLATION="$INSTALLATION"
   ```

   The plan must show `Plan: 0 to add, 1 to change, 0 to destroy.`: only `aws_eks_node_group.system` in place, with
   `desired_size`, `min_size` and `max_size` from 1 to 2, and the output `cell_identity` (hash of the manifest). Anything
   else, a replaced node group or a second resource too, means: do not apply. A plan above `spec.kapazitaet` of the
   account file fails at the precondition of the output `cluster`.

3. **Apply.** `TG_FILTER=./infra/cell make ausrollen INSTALLATION="$INSTALLATION"`. It plans again before it applies;
   that plan must equal the one of step 2.

4. **Readback**, read-only:

   ```sh
   aws eks describe-nodegroup --region <region> --cluster-name "$INSTALLATION" --nodegroup-name system-ondemand \
     --query 'nodegroup.[status,scalingConfig,health.issues]'
   kubectl --context "$INSTALLATION" get nodes -l eks.amazonaws.com/nodegroup=system-ondemand \
     -L topology.kubernetes.io/zone,node.kubernetes.io/instance-type
   kubectl --context "$INSTALLATION" get daemonsets -A
   pods >"$stand/nachher"; comm -23 "$stand/vorher" "$stand/nachher"
   TG_FILTER=./infra/cell make ausrollen-plan INSTALLATION="$INSTALLATION"
   rm -r "$stand"
   ```

   Expected: `ACTIVE` with `desiredSize`, `minSize` and `maxSize` 2 and no health issues; two nodes `Ready`, both
   `t4g.large` in the same zone; each DaemonSet with `READY` equal to `DESIRED`; `comm` prints at most pods of finished
   Jobs, no running pod changed UID or node; the second plan shows no change.

A smaller value drains a node EKS chooses and moves its pods; that is a step of its own, announced, with the same
commands.

## Change the NAT instance

`spec.natTyp` changes only the instance type of the NAT instance. The instance is not replaced, but stopped and started
again with the new type: some minutes without egress, and the public IP changes. With the tunnel open; plan and apply as
in "Change the system nodes", steps 2 and 3:

1. **Plan.** Expected: `Plan: 0 to add, 1 to change, 0 to destroy.`: only `aws_instance.nat` with `instance_type` from
   the old to the new type (`update`, no `replace`, `user_data` unchanged), and the output `cell_identity`. Anything
   else, `delete` or `replace` of the instance above all, means: do not apply.
2. **Apply.** It ends when the instance runs again.
3. **Readback**, read-only:

   ```sh
   aws ec2 describe-instances --region <region> --filters "Name=tag:Name,Values=$INSTALLATION-nat" "Name=instance-state-name,Values=running" \
     --query 'Reservations[].Instances[].[InstanceType,State.Name,PublicIpAddress]'
   TG_FILTER=./infra/cell make ausrollen-plan INSTALLATION="$INSTALLATION"
   ```

   Expected: exactly one running instance with the new type; the plan shows no change.

## Sleep and wake

**Not yet run on an installation of this repository.** `schlaf.py` reads what an installation has: the instances in
its VPC, the Argo CD Applications, the PodDisruptionBudgets, the bound claims, the Deployments and StatefulSets, and the
RDS instance of `infra/datenbank` (`<installation>-zentrale`, or `spec.datenbank.endpunkt` after a restore).
`schlaf_test.py` (in `make pre-ci`) holds `vorher` and `wach` to those objects.

`spec.betrieb: schlaf` puts a permanent installation to sleep: the node groups `system-ondemand` and
`steuerung-ondemand` run with 0 nodes, the NAT instance is stopped. Control plane, EBS volumes, S3, KMS keys, ECR,
the RDS instance (it keeps running and costing) and state stay; nothing is deleted. Waking is `betrieb: wach`. The checks of `schlaf.py` only read, and no step needs a
model. Durations are not measured yet.

While it sleeps, `infra/tunnel.sh` ("no running system node"), every port-forward, `kubectl`, Forgejo, Keycloak and
everything through them fail.

**Fall asleep:**

1. **Plan.** `betrieb: schlaf` under `spec:` in `infra/installationen/$INSTALLATION.yaml`, then
   `python3 infra/installationen/check.py` and `TG_FILTER=./infra/cell make ausrollen-plan INSTALLATION="$INSTALLATION"`.
   Expected: `Plan: 0 to add, 3 to change, 0 to destroy.` with `aws_ec2_instance_state.nat[0]`,
   `aws_eks_node_group.steuerung` and `aws_eks_node_group.system`, and the outputs `betrieb` and `cell_identity`.
   Anything else is another change to `infra/cell`; it comes first, awake, with its own plan.
2. **Check and apply** in one command, with the tunnel open, so nothing new starts between check and apply. The stand
   lies outside `/tmp`, which a restart empties. The NAT instance stops first, then EKS drains the nodes; the tunnel
   breaks.

   ```sh
   stand=".artifacts/schlaf/$INSTALLATION.json"
   date -u +%H:%M:%S; python3 infra/installationen/schlaf.py vorher "$INSTALLATION" "$stand" && TG_FILTER=./infra/cell make ausrollen INSTALLATION="$INSTALLATION"; date -u +%H:%M:%S
   ```

   Expected: `Schlaf frei: …`, then the apply. Otherwise `Schlaf verweigert:` names each reason (`instanz`, `argocd`,
   `pdb`, `lesen`) and nothing is applied: wait until the sync is done and Karpenter has emptied its nodes, then run the
   same command again. Never delete or scale anything.

3. **Readback**, AWS only:

   ```sh
   for group in system-ondemand steuerung-ondemand; do
     aws eks describe-nodegroup --region <region> --cluster-name "$INSTALLATION" --nodegroup-name "$group" \
       --query 'nodegroup.[nodegroupName,status,scalingConfig]' --output text
   done
   aws ec2 describe-instances --region <region> --filters "Name=tag:Name,Values=$INSTALLATION-nat" \
     --query 'Reservations[].Instances[].State.Name' --output text
   TG_FILTER=./infra/cell make ausrollen-plan INSTALLATION="$INSTALLATION"
   ```

   Expected: both node groups `ACTIVE` with `desiredSize` and `minSize` 0 and `maxSize` unchanged; the NAT instance
   `stopped`; the plan shows no change. An instance still in the VPC names its writer in its tags; a Karpenter node
   (`karpenter.sh/nodepool`) has no controller without system nodes and stays: wake up, wait until `vorher` passes,
   sleep again. Never end an instance by hand.

**Wake up:**

1. **Plan.** `betrieb: wach` in the manifest (or remove the line), then the plan as above. Expected: the same three
   addresses and two outputs as when falling asleep.
2. **Apply.** The NAT instance starts first, then the nodes:

   ```sh
   stand=".artifacts/schlaf/$INSTALLATION.json"
   start=$(date -u +%s); TG_FILTER=./infra/cell make ausrollen INSTALLATION="$INSTALLATION"; date -u +%H:%M:%S
   ```

3. **Tunnel**, in a second terminal, once a system node runs: `infra/tunnel.sh "$INSTALLATION"`.
4. **Check after waking**, read-only; it asks every 20 seconds and ends when all of the stand is back, at the latest 45
   minutes after `start`:

   ```sh
   python3 infra/installationen/schlaf.py wach "$INSTALLATION" "$stand" "$start"
   ```

   Expected: `wach: alles zurück, …`. Until then it names what is missing (`nat`, `knoten`, `datenbank`, `kubectl`,
   `volume`, `workload`, `argocd`); `datenbank` means the RDS instance, available before the sleep, is not `available`. `volume: …` means a claim is bound to another volume: stop, never delete a claim.

Never in the path: `kubectl delete`, `scale` or `annotate`, `tofu state rm`, `-target`, a deleted or new NAT instance.

## Check

`python3 infra/installationen/check.py [manifest…]` (standard library, exit 1 on a finding) also checks the schema
itself: every field needs the parts above. `python3 infra/installationen/check_test.py` holds positive and negative
cases and compares the verdicts with `jsonschema` and PyYAML when both are installed.
