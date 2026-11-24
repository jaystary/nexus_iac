# factory-iac

Infrastructure as code for one Cell of the Factory on AWS. A Cell is one EKS cluster with its network, keys, registry and
storage, the Zentrale (Keycloak, Forgejo, PostgreSQL, Temporal, Management Plane), Argo CD, and on top of it a Factory with
its Streams and their capabilities. This package holds the OpenTofu roots, one Terragrunt unit for each of the 17 Cell
bootstrap roots up to "Factory ready", the remaining post-bootstrap Step 26 root (`infra/bau-ci/plattform` with its wrapper
`infra/build/bau-ci-apply.sh`), the input schemas and one example Cell.

Every one of the 17 Cell bootstrap roots has its unit `terragrunt.hcl`, which includes `infra/root.hcl`. Terragrunt orders the units by their
`dependencies`; `infra/root.hcl` takes the Cell from `CELL` and every name, account, region and state bucket from the input
files. What a person or a job does between two runs stands in order, with its exact command, in
`tools/ausrollen/ausserhalb-iac.md`.

![A Cell of the Factory on AWS: the operator, what exists once per account, and the Cell with its VPC, EKS cluster, Zentrale, Factory and AWS services](docs/factory-iac.svg)

How to read the picture:

- **Blue** is written by an OpenTofu root; the unit is named in each box. `make ausrollen CELL=<cell>` creates it.
- **Green** is synced by Argo CD from `blaupause/` on `main` in the Cell's own Forgejo: the Cell host (SPIRE, observability,
  network policies, Karpenter) and the Factory (operator, Stellwerk services, vCluster `fab-<factory>`).
- **Yellow** exists once per account and stays when a Cell is torn down.
- **Grey** is the operator: the input files, the two `make` targets, the tunnel into the private cluster, and the steps
  between the runs.

`AGENTS.md` walks through one rollout from the checkout to "Factory ready" and back down, with the check after each step.
[`docs/handover-betrieb-haertung.md`](docs/handover-betrieb-haertung.md) documents the deferred operational and security hardening backlog handed over with this package.

## Proof status (22.11.2026 live probe and release)

Proven against AWS on 22.11.2026 in a fresh empty probe Cell with an end date (`spec.lebensdauer` set to a date, without `wiederaufbauVon`) in an account that already runs the first Cell, directly from `main`:

- **Rollout without hand-help (22.11.2026, `93c2e4ab3` → `835a27efd` → `3b6827483`, steps 0–25).** `make ausrollen` brings every unit up with exit 0, and the exact order of `tools/ausrollen/ausserhalb-iac.md` reaches **"Factory ready"** with zero manual workarounds (step 9 exercised with a synthetic ephemeral probe identity and a denied negative identity): `bootstrap`, `observability`, and the Factory blueprint Application are `Synced` and `Healthy`; the Factory reports `VClusterReady`, `StreamsReady`, `SharedForgeAccessReady`, `GitOpsSynced`, and `GroupsSynced` all `True`; the login page passes `AK-47-46`; `forgejo-bootstrap-2` is idempotent; and a repeated `make ausrollen-plan` plans `14/14` units with `No changes`.
- **Optional hardening and multi-factory features proven live (22.11.2026).** The same live probe proved opt-in EKS KMS Secrets envelope encryption (`spec.eksSecretsEncryption: { aktiv: true }`, `resources: ["secrets"]`), opt-in vCluster S3 backup readiness (`spec.vclusterSicherung: { aktiv: true }`, S3 lifecycle + EKS Pod Identity Association), configurable Argo CD reconciliation (`spec.argocd.reconciliationTimeout: 30s`, `reconciliationJitter: 15s`), and a second non-default Factory name without literals.
- **Teardown and cascade fix (22.11.2026).** During `make abbauen` on the running Factory, the Factory blueprint Application kept `resources-finalizer.argocd.argoproj.io` after `helm_release.argocd` uninstalled because the Factory Operator's `ApplicationSet` omitted `syncPolicy.preserveResourcesOnDeletion: true`. After manually clearing that stuck finalizer and removing the orphaned `kubernetes_namespace_v1.argocd` state entry once, `make abbauen` completed across all 13/13 units with `0` AWS leftovers across EC2, EBS, ENI, VPC, EKS, S3, Secrets Manager, and IAM (the 5 KMS keys of the ended probe Cell were scheduled for 7-day deletion; OpenTofu states remain). The root cause was then fixed on `main` (`8dbd60745`) and verified live on the first Cell (`r116b`, `a40c1be30`), where the running Factory blueprint Application automatically dropped `resources-finalizer.argocd.argoproj.io` while remaining `Synced` and `Healthy`.
- **First Cell (22.11.2026, `r116b`, `a40c1be30`).** After rolling `r116b` and applying the single `helm_release.zentrale` update (`0/1/0`), `make ausrollen-plan` across all **17/17 units** of the first Cell succeeded with **zero resource changes** (15 units `No changes`, `infra/zentrale/wurzel` `Plan: 0 to add, 0 to change, 0 to destroy`, `infra/spire/aws` output-only `+ spire_server.schluessel = "seeder"`).

Not proven:

- **Commits after the 22.11.2026 probe and repeat teardown after `8dbd60745`.** The exported revision recorded in `paket.json` (`quelle.commit`) carries commits past the probe commit `3b6827483`: the teardown cascade fix (`8dbd60745`), CI test-fixture alignment (`e560ca50d`), `r116b` image pins (`a40c1be30`), and package documentation updates. While `8dbd60745` is proven in unit/access tests and verified live on the first Cell's running Factory Application, a fresh probe Cell rollout and unattended teardown running the exported revision end-to-end has not yet been re-executed.
- **Steps 26 to 28 of the order** (CI, charters, capabilities). Until the charters are signed the Factory API
  waits for its charter trust; the rule files of the risk classifier have no step yet. Step 26 (`infra/bau-ci/plattform`) has no Terragrunt unit and uses `infra/build/bau-ci-apply.sh`.
- **An empty account.** See "Known limits".

## Release 1: what it does and what it does not

Release 1 is the rollout part of the Factory repository, cut out by path. `paket.json` names the revision of the Factory
repository it was taken from and the checksum of every file.

It does:

- plan and apply every root of the order for a Cell that is declared in the input files (`make ausrollen-plan`, `make ausrollen`);
- list each step a person has to do, in order, with its exact command (`tools/ausrollen/ausserhalb-iac.md`);
- compare two Cells by a written list of 43 read-only checks;
- tear down a Cell that declared an end date; a permanent Cell is refused by `prevent_destroy`.

It does not:

- **run on its own.** The rollout reads files of the Factory repository at plan and apply time. Release 1 is used on top of a
  checkout of that repository; the table "What the package reads from the Factory repository" names every read.
- **build images.** The Factory's own images (`eigenbau/*`) and the Keycloak provider are built by the image round of the
  Factory repository. The inputs carry their digests and the location of the build result. Release 1 neither builds nor copies them.
- **run Tasks in the new Cell's Factory.** The order ends when the Factory is `Ready` and the Application of the Stream's
  capabilities is `Synced`. A Task needs four more roots that are started per run (model window, gate round, action round,
  workspace). The order lists them as exclusions, they are not in this package, and they still name the first Factory and
  Cell. Next release.
- **make the Context Lakehouse of a Cell.** Its root has no unit; the lakehouse is made by its own procedure in the
  Factory repository.
- **carry the tests of the roots.** Most tests plan against the inputs of the first Cell, which are not in the package.
  Release 1 ships the tests that run in the package tree alone (see "Tests").

The interface of the next release is a release manifest: the image digests and the Blaupause revision as one input file,
so that the package no longer reads a Factory checkout.

## Using release 1 on top of a Factory checkout

Every file of this package has the same path as in the Factory repository. To work with it:

```sh
git -C ../factory checkout "$(python3 -c 'import json; print(json.load(open("paket.json"))["quelle"]["commit"])')"
rsync -a --exclude /.git --exclude /README.md --exclude /AGENTS.md --exclude /Makefile --exclude /.gitignore \
  --exclude /paket.json --exclude /docs/factory-iac.svg --exclude /docs/handover-betrieb-haertung.md ./ ../factory/
cd ../factory
```

`README.md`, `AGENTS.md`, `Makefile`, `.gitignore`, `paket.json`, `docs/factory-iac.svg` and [`docs/handover-betrieb-haertung.md`](docs/handover-betrieb-haertung.md) belong to the package alone. The rollout targets (`make ausrollen-plan`,
`make ausrollen`, `make abbauen-plan`, `make abbauen`) are those of the Factory repository's `Makefile`; each is one
`terragrunt run --all`. The package's own `Makefile` only checks the package (see "Tests"). All commands below run in that checkout.

The overlay changes a few tracked files of the checkout: the files `paket.json` lists under `ersetzt`, which carry the
placeholder account, and `infra/bau-ci/plattform/eingabe.json`, the one input per account without a Cell in its name.
Commit the overlay and your input files on a branch of that checkout first; the steps of the order commit and push the
rendered Cell directory from there.

## Prerequisites

| What | Needed for | Version |
|---|---|---|
| An AWS account with access to billing data | budget, cost tags, Cost Ledger | – |
| An admin identity in that account (IAM user or role) and an AWS CLI profile for it | every plan and apply; it becomes cluster admin through `spec.zugang.admins` | must exist before the first apply; use an IAM user or role, not the account root user |
| OpenTofu | every root | 1.11.7 (the roots require 1.11.0 or newer); providers are pinned in each `.terraform.lock.hcl` |
| Terragrunt | the order of the units, `make ausrollen` and `make abbauen` | 1.2.1 |
| kubectl | waits, comparison, hand steps | 1.37.1 |
| Helm | Zentrale, add-ons, CI | 4.0.4 |
| AWS CLI v2 with the Session Manager plugin | tunnel to the private EKS endpoint, inventory | not pinned |
| Python 3 with PyYAML | guards, comparison, renderers | 3.9 or newer |
| Go | step `spiegel` (`go tool crane`, declared in the Factory repository's `go.mod`) | toolchain 1.27.3 |
| cosign | charter signatures | 3.1.3 |
| bash, git, jq, rsync | wrappers and hand steps | – |
| A Linux ARM64 machine with access to the Cell | hand steps `spire-seed`, `spire-server` | – |

EC2 quotas in the Cell's region: the example Cell runs 12 vCPU On-Demand before any CI node (one system node with 2 vCPU,
two Factory nodes with 4 vCPU each, the NAT instance with 2 vCPU). The account file declares the quotas it needs under
`spec.quote`; nothing in release 1 checks them against AWS, so check them yourself in Service Quotas.

## Input files

A Cell is declared by files only: its name, account, region, prefix and Factory come from the inputs below. Where a file
still carries a name as a literal, "Known limits" says so.

The package holds one example: Cell `bau-eu-central-1-21` in the placeholder account `999988887777`. Every value in it is
invented. Copy the example files, rename them to your Cell and account, and change the values. The checks read a subset
of YAML: block style only, no flow lists (`[a, b]`) and no flow maps (`{a: b}`).

| File | Schema | Read by |
|---|---|---|
| `infra/konten/<account>.yaml` | `infra/konten/konto.schema.json` | `infra/root.hcl`, every wrapper |
| `infra/zellen/<cell>.yaml` | `infra/zellen/cell.schema.json` | every root and wrapper |
| `infra/external-secrets/eingabe/<cell>.yaml` | `infra/external-secrets/eingabe/external-secrets.schema.json` | step `external-secrets` |
| `infra/zentrale/eingabe/<cell>.yaml` | `infra/zentrale/eingabe/zentrale.schema.json` | steps `zentrale`, `zentrale-realm`, `zentrale-laufzeit` |
| `infra/forgejo-bau/eingabe/<cell>.json` | `infra/forgejo-bau/eingabe.schema.json` | step `forgejo-bootstrap`, root `cell-addons` |
| `infra/hold/eingabe/<cell>.json` | `infra/hold/eingabe.schema.json` | steps `hold`, `ledger` |
| `infra/ledger/eingabe/<cell>.json` | `infra/ledger/eingabe.schema.json` | step `ledger` |
| `infra/fragen/eingabe/<cell>.json` | `infra/fragen/eingabe.schema.json` | steps `fragen`, `ledger` |
| `infra/bau-ci/plattform/eingabe.json` | `infra/bau-ci/plattform/eingabe.schema.json` | step `bau-ci` (once per account) |
| `infra/digest/eingabe/<cell>.json` | `infra/digest/eingabe.schema.json` | step `digest-plattform`; written after `forgejo-bootstrap` with the Forgejo ids of the Cell, so the package has no example of it. Today only the Cell that `infra/ledger/eingabe.json` names gets a Digest from it (ticket E23.348) |

Shared inputs that come with the package as they are: `infra/spiegel/images.txt` (mirrored images by digest),
`infra/argocd/runtime.json` (Argo CD images), `infra/cell-addons/rechte.json`, `infra/tags.yaml`,
`infra/zentrale/eingabe/organisation/unternehmen.json` (the synthetic organisation of the Stream `unternehmen`).

Check the inputs before anything else:

```sh
python3 infra/zellen/check.py
python3 infra/konten/check.py
```

### Required fields of the Cell manifest

| Field | Example | Meaning |
|---|---|---|
| `metadata.name` | `bau-eu-central-1-21` | `<typ>-<region>-<nn>`; equals the file name and the OpenTofu workspace; never changes |
| `spec.typ` | `bau` | `bau`, `exp` or `prod` |
| `spec.trustDomain` | `beispiel.bau.fabrik` | SPIRE trust domain, ends in `<typ>.fabrik`; unique among permanent Cells; required for a permanent Cell |
| `spec.groesse` | `XS` | size of the system pool; `XS` is the only size today |
| `spec.account` | `"999988887777"` | AWS account, twelve digits as text |
| `spec.region` | `eu-central-1` | AWS region |
| `spec.namen.praefix` | `beispiel` | 2 to 16 lower-case letters and digits; prefix of every account-wide name, distinct per Cell of an account; required for a permanent Cell, as is `spec.registry` |
| `spec.registry.account`, `spec.registry.region` | as the Cell | where the images are pulled from |
| `spec.registry.pfad` | `""` | path prefix in the registry; leave empty |
| `spec.registry.art` | `eigen` | `eigen`: this Cell creates and owns the repositories; `vorhanden`: it uses those of another Cell |
| `spec.registry.bauRepositories` | `werkbank` | build repositories `infra/cell` creates under `eigenbau/`, one name each, no slash; required with `eigen`, no default, without effect with `vorhanden` |
| `spec.netz.cidr` | `10.61.0.0/16` | VPC CIDR, /16 to /28 |
| `spec.zugang.admins` | `arn:aws:iam::999988887777:user/fabrik-admin` | list of identities that become cluster admin, at least one |
| `spec.zugang.tunnelPort` | `8451` | local port of `infra/tunnel.sh`, distinct per Cell |
| `spec.datenklasse` | `synthetisch` | data class the Cell may hold |
| `spec.connectivity` | `0` | degree of outside connection, 0 to 3 |
| `spec.budgetDeckel.euroProMonat` | `350` | monthly cap in EUR before tax; limit of the AWS budget |
| `spec.lebensdauer` | `dauerhaft` | `dauerhaft`, or an end date `YYYY-MM-DD` at most 14 days ahead; only a Cell with a date can be torn down |
| `spec.factory` | `pilot` | the Factory of the Cell, as declared in the Factory repository |
| `spec.grundlageVorForgejo` | `true` | cert-manager comes as the EKS add-on of `infra/cell` and the StorageClass gp3 from the Zentrale, both before Forgejo; every new Cell sets it, before its first apply of `zentrale` (the default `false` is the existing Cell 01, which has both from Argo CD). Without it the run stops at the wait `grundlage` before `zentrale` |

Optional, with defaults: `systemKnoten` (1; 1 to 3), `natTyp` (`t4g.nano`), `datenKnoten` (0), `factoryKnoten` (0; 0 to 2),
`betrieb` (`wach`), `ecrHistorie` (10), `netz.serviceCidr` (`172.20.0.0/16`), `eksSecretsEncryption` (`{ aktiv: false }`; set `eksSecretsEncryption.aktiv: true` for opt-in KMS envelope encryption of EKS Secrets using the Cell KMS key, disallowed with `wiederaufbauVon`), `vclusterSicherung` (`{ aktiv: false }`; set `vclusterSicherung.aktiv: true` for opt-in vCluster S3 backup lifecycle and Pod Identity readiness, disallowed with `wiederaufbauVon`), and `argocd.reconciliationTimeout` / `argocd.reconciliationJitter` (`60s` / unset). The example sets `factoryKnoten: 2`: above 0
the root `infra/cell` adds the Factory pool, the AWS side of Karpenter and EFS, and the steps that render the Cell's
directory need their outputs. A Cell with 0 stops at `cell-ruecklesung`.

### Required fields of the account file

| Field | Example | Meaning |
|---|---|---|
| `metadata.name` | `"999988887777"` | account id; equals the file name |
| `spec.region` | `eu-central-1` | home region: state bucket and backend of every root |
| `spec.kontoweiteCell` | `bau-eu-central-1-21` | the one permanent Cell that owns the account-wide objects (Cost Ledger, npm mirror, CI) |
| `spec.stateBucket.name` | `bau-eu-central-1-21-999988887777-rebuild-state` | S3 bucket for the OpenTofu state of every root |
| `spec.quote.vcpuOnDemand`, `spec.quote.vcpuSpot` | `16`, `8` | EC2 quotas the account needs, in vCPU |
| `spec.scad` | `resource-requests` | Split Cost Allocation Data for EKS: `aus` or `resource-requests` |
| `spec.budgetDeckel.cellDatei` | `../zellen/bau-eu-central-1-21.yaml` | Cell manifest that gives the budget its name and cap |
| `spec.budgetDeckel.cells` | `bau-eu-central-1-21` | list of the Cells the budget alarm covers; put every Cell in it |
| `spec.budgetDeckel.euroProUtcTag` | `20` | described limit per UTC day in EUR before tax |
| `spec.budgetDeckel.usdProEuro`, `spec.budgetDeckel.kursdatum` | `1.1172`, `"2026-10-30"` | exchange rate and its date |
| `spec.budgetDeckel.periodeAb` | `"2026-11-01"` | start of the monthly budget |
| `spec.budgetDeckel.schwellenProzent` | `50`, `80`, `100` | list of one to five alarm thresholds in percent |
| `spec.budgetDeckel.empfaengerSecret` | `fabrik/pilot/budget-empfaenger` | existing Secrets Manager secret that holds the alarm address |
| `spec.costAllocationTags.factory.schluessel`, `spec.costAllocationTags.cell.schluessel`, `spec.costAllocationTags.stream.schluessel`, `spec.costAllocationTags.task.schluessel`, `spec.costAllocationTags.agent.schluessel`, `spec.costAllocationTags.eksCluster.schluessel` | `fabrik.example.org/factory`, `fabrik.example.org/cell`, `fabrik.example.org/stream`, `fabrik.example.org/task`, `fabrik.example.org/agent`, `aws:eks:cluster-name` | the six cost allocation tag keys; the schema fixes these values |

`uebernehmen: true` on the bucket, the budget or a tag imports an object that already exists; leave it out in a new account.

## Rollout step by step

Terragrunt v1.2.1 with OpenTofu 1.11 (`infra/README.md`).

```sh
export AWS_PROFILE=<profile of the admin identity>
make ausrollen-plan CELL=<cell>   # terragrunt run --all -- plan -lock=false; applies nothing
make ausrollen CELL=<cell>        # terragrunt run --all -- apply, in the order of the units' dependencies
```

`make ausrollen` may run again at any time: a unit without a change stays untouched, and a unit whose precondition is still
missing fails with the reason its root gives and runs on the next call. Between the runs come the steps of
`tools/ausrollen/ausserhalb-iac.md`, section "Reihenfolge einer Cell": the tunnel, the mirror, the Keycloak admin login, the
first login and the leads of the Factory, the Forgejo bootstrap, the two passes of the Cell directory with their commits and
pushes, the SPIRE seeder and server, the PostgreSQL CA, the Charter signatures and the capabilities. Each row names who
does it, the exact command and what it unblocks.

`ledger/aws` and `infra/spiegel/npm` run once per account, for the `kontoweiteCell` only (an `exclude` block of their
units); `infra/factory/owner-memory-schedule` only with an input for the Cell.

No secret value is in a file of this package. Secrets live in Secrets Manager; the cluster reads them through External Secrets.

## Comparing two Cells

`infra/ausrollen-vergleich.yaml` is a list of 43 read-only checks (kubectl `get`, AWS `describe`/`list`, OpenTofu `state list`).

```sh
python3 tools/ausrollen/vergleich.py --check                                  # lint the list, runs nothing
python3 tools/ausrollen/vergleich.py lesen --cell <a> --out <dir-a>           # read one Cell into an empty directory
python3 tools/ausrollen/vergleich.py lesen --cell <b> --out <dir-b>
python3 tools/ausrollen/vergleich.py vergleichen --a <dir-a> --b <dir-b> --out <file>
```

`lesen` never reads a Secret and never writes to a cluster or to AWS; it records the Cell's features from its inputs
(lifetime, registry art, cert-manager before Forgejo, External Secrets namespaces) and the commit it read them at.
`vergleichen` writes one row per check and ends with 0 exactly when every difference is declared and the comparison and
both readings name a commit whose files they ran with unchanged: a check's `erklaert` entries name a feature, a value
and a line pattern, and a line only one Cell has passes only if that Cell has the value and the other does not, and a
declared pair (gp3 Delete or Retain) passes only whole. Steps without a check stand under `ausnahmen`. The result file
carries the commit, the list's sha256, both readings with run, time and commit, start and end, counts per verdict and
every declared difference it relied on. It does not see inside a Factory's vCluster, key policies, bucket policies,
Forgejo settings or Keycloak client settings.

## Teardown and what stays in the account

Only a Cell that declared its end at birth can be torn down: `spec.lebensdauer` is a date, no `wiederaufbauVon`, not the
`kontoweiteCell`. For every other Cell `infra/root.hcl` sets `prevent_destroy`, and Terragrunt refuses the destroy.

```sh
make abbauen-plan CELL=<cell>   # terragrunt run --all -- plan -destroy -lock=false
make abbauen CELL=<cell>        # terragrunt run --all -- destroy, backwards along the dependencies
```

`make abbauen` needs the tunnel and the port-forward to the Cell's Keycloak open (`tools/ausrollen/ausserhalb-iac.md`,
section "Abbau einer Cell"). The root Application's cascade deletes what Argo CD synced while the operators still run; the
External Secrets Operator is left out of the teardown and goes with the cluster. If a unit stops, the same command continues.

What stays:

- the OpenTofu states of the Cell in the state bucket, empty; state is never deleted;
- the KMS keys of `infra/cell`, `infra/spire/aws`, `infra/zentrale/wurzel`, `infra/forgejo-sicherung` and
  `infra/context/memory`, enabled; every destroy plan excludes them. Steps 4 and 5 of "Abbau einer Cell" check that
  nothing else is left and schedule the keys for deletion;
- everything that exists once per account: state bucket, budget, cost tags, Cost Ledger, npm mirror, CI, and the registry
  repositories of a Cell with `registry.art: eigen` (`infra/konto`, `ledger/aws` and `infra/spiegel/npm` run in no teardown).

The Context Lakehouse of a Cell is removed only by its own procedure.

## Cost and capacity as declared

These are the declared limits, not measurements; the package holds no cost measurement of a Cell. The budget is an alarm
and switches nothing off: set the cap to what you intend to spend. A Cell that is awake all month with a Factory pool can
cost more than the cap of the example.

| Number | Where | Value in the example |
|---|---|---|
| Monthly cap of the Cell | `spec.budgetDeckel.euroProMonat` of the Cell manifest | 350 EUR before tax |
| Described daily limit | `spec.budgetDeckel.euroProUtcTag` of the account file | 20 EUR before tax; an alarm, nothing is switched off |
| Alarm thresholds | `spec.budgetDeckel.schwellenProzent` | 50, 80, 100 percent of the monthly cap |
| System pool | `spec.groesse`, `spec.systemKnoten` | `XS`: `t4g.large` On-Demand, 2 vCPU per node; 1 node (1 to 3) |
| Factory pool | `spec.factoryKnoten` | `m7i.xlarge` On-Demand, 4 vCPU per node; 2 nodes (0 to 2) |
| NAT instance | `spec.natTyp` | `t4g.nano` (up to `t4g.large`) |
| EC2 quotas | `spec.quote` of the account file | 16 vCPU On-Demand, 8 vCPU Spot |
| Capacity rule | `stellwerk/kapazitaet.yaml` in the Factory repository | at most 16 vCPU per instance, 8 instances and 64 vCPU in total; the root `infra/cell` refuses a plan above it |

A Cell with `spec.betrieb: schlaf` runs no nodes of `infra/cell` and no NAT instance; control plane, volumes and storage
stay and keep costing.

## What the package reads from the Factory repository

| Path in the Factory repository | Step | Why |
|---|---|---|
| `stellwerk/kapazitaet.py`, `stellwerk/kapazitaet.yaml` | `cell`, `bau-ci` | the capacity rule: a plan above the declared limits is refused |
| `go.mod`, `go.sum` | `spiegel` | `go tool crane` copies the mirrored images into the Cell's registry |
| `infra/spire/bootstrap/` (Go source) | `spire-seed` | the seeder image `eigenbau/spire-bootstrap` is built from it |
| `tools/organisation/`, `infra/build/eingabe.py` | `zentrale`, `zentrale-realm`, `zentrale-laufzeit` | checks that the organisation file is the generated one |
| `extensions/keycloak/package.py` | `zentrale`, `zentrale-realm`, `zentrale-laufzeit` | packs the Keycloak provider named in the input into the release |
| `streams/<stream>/systeme/` | `zentrale`, `zentrale-realm`, `zentrale-laufzeit` | the Systeme database of a Stream; read only when the Zentrale input names it under `systeme` (see "Optional part") |
| `internal/events/schema.sql` | `zentrale`, `zentrale-realm`, `zentrale-laufzeit` | Event Log schema; `infra/zentrale/sql/workflow_events.sql` is a link to it |
| `tools/stand/keep.py`, `tools/stand/saat.py`, `tools/stand/stand.py`, `tools/stand/stand.schema.json` | `zentrale`, `zentrale-realm`, `zentrale-laufzeit` | scripts of the seed job; the files under `infra/zentrale/stand/` are links to them |
| `blaupause/factories/<factory>.yaml` | `factory-leitung` | the Factory manifest; the wait reads whether every lead names a subject |
| `blaupause/cells/<cell>/factories/` | `cell-factory`, `cell-addons`, `lease`, `context-memory`, `digest-plattform` | which Factories the Cell has (module `infra/fabriken`) |
| `stellwerk/*.cel.yaml`, `stellwerk/artefakttypen.yaml`, `stellwerk/pfadklassen.yaml`, `stellwerk/datensatztypen.json` | `digest-plattform` | gate rules for the Digest's gate run |
| `tools/cell_host/`, `tools/factory_host/`, `blaupause/cell-host/`, `infra/cell-addons/kontext.py`, `infra/cell-addons/bau_passage.py`, `ontologie/aktionen/`, `blaupause/factories/` | `cell-factory`, `cell-ruecklesung`, `cell-verzeichnis`, `cell-ruecklesung-2`, `cell-verzeichnis-2` | render the Cell's directory `blaupause/cells/<cell>/` and `blaupause/factory-host/zellen/<cell>.yaml`, written into the Factory checkout |
| `blaupause/` on `main` of the Factory repository in the Cell's Forgejo | `forgejo-main`, `cell-addons`, `bootstrap-sync`, `factory-ready`, `capabilities` | Argo CD syncs `blaupause/cells/<cell>` and `blaupause/factory-host` from it |
| `blaupause/factories/<factory>/charters/` | `charters` | the signed charters |
| `blaupause/factories/README.md`, `cmd/gate-service/` | `charters` | the signing lines by Factory and Stream the wait points to, and the CLI that writes payload and envelope |
| `infra/context/lakehouse/` | `context-lakehouse` | wrapper and root of the lakehouse; only with that input |
| `infra/build/` (image round) | before `zentrale`, `cell-addons`, `bau-ci` | builds the images whose digests the inputs name |

Image digests enter through four inputs: `infra/spiegel/images.txt`, `infra/argocd/runtime.json`,
`infra/zentrale/eingabe/<cell>.yaml` and `infra/bau-ci/plattform/eingabe.json`.

## Optional part `unternehmen-systeme`

The Systeme database of the Stream `unternehmen` (schemas, test matrix, initial rows, `job.sh`, `ruecksetzen.sh`) lives in
`streams/unternehmen/systeme/`, with the inputs of its initial rows in `streams/unternehmen/eingabe/erstbestand/`. It is not
part of the Zentrale: a Cell gets it only when its Zentrale input lists it, one entry per Factory:

```yaml
systeme:
  - factory: pilot
    stream: unternehmen
    sql: streams/unternehmen/systeme
```

The example Cell has no such entry. The package carries the directory only when it was exported with
`--teil unternehmen-systeme`; without it, an entry reads the directory from the Factory checkout.

## Layout

```
infra/root.hcl                      what every Terragrunt unit of a Cell shares; each root has its terragrunt.hcl
infra/ausrollen-vergleich.yaml      the comparison list
infra/zellen/, infra/konten/        Cell manifests and account files, their schemas and checks
infra/konto/                        account: state bucket, budget, cost tags
infra/cell/                         the Cell: network, EKS, node pools, keys, registry, storage
infra/spire/                        SPIRE root in AWS and the seeder scripts
infra/external-secrets/, infra/saat/
infra/zentrale/                     chart of the Zentrale, its root (wurzel/), Keycloak and RDS modules, SQL
infra/forgejo-bau/, infra/forgejo-sicherung/
infra/cell-addons/, infra/argocd/   cluster add-ons and Argo CD
infra/hold/, infra/ledger/, ledger/aws/, infra/fragen/, infra/lease/, infra/context/memory/,
infra/gateways/endpoints/, infra/factory/owner-memory-schedule/, infra/spiegel/, infra/bau-ci/plattform/, infra/digest/
tools/ausrollen/                    comparison, and the steps outside IaC in order (ausserhalb-iac.md)
paket.json                          release, revision of the Factory repository, checksum of every file
AGENTS.md                           walkthrough of one rollout and teardown, for an agent or a person
docs/factory-iac.svg                the picture at the top of this file
docs/handover-betrieb-haertung.md   operational and security hardening handover specification
```

Names of files, fields and steps are German where they are terms of the Factory (`zellen` Cells, `konten` accounts,
`eingabe` input, `wurzel` root, `ausrollen` roll out, `abbauen` tear down, `bleibt` stays, `fehlt` is missing).

## Tests

In the package tree, without a Factory checkout:

```sh
make test      # the Python tests that run in the package tree alone
make pruefen   # checks the example inputs and lints the comparison list
```

Release 1 ships the Python tests that `make test` names. The OpenTofu tests of the roots
(`*.tftest.hcl`) plan against the inputs of the first Cell and stay in the Factory repository
until they read an example Cell.

## Contributing a change back

The Factory repository is the source until the project moves here. A change made in this repository goes back as a patch
by path, because every file has the same path there:

```sh
git format-patch -1 <commit> --stdout | git -C ../factory apply --index
```

Three kinds of files map differently. `README.md`, `AGENTS.md`, `Makefile`, `.gitignore`, `docs/factory-iac.svg`, `docs/handover-betrieb-haertung.md` and the example inputs live in the Factory
repository under `tools/iac_paket/paket/` (`git apply --directory=tools/iac_paket/paket`). A file listed in `paket.json`
under `ersetzt` carries the placeholder account instead of the real one; the patch applies as long as it does not touch
such a line. `paket.json` is written by the export and is never patched.

The next release is one commit on top: the export of the Factory repository after your change has landed there.

## Known limits

- Release 1 needs a Factory checkout (see above) and the images of the Factory's image round.
- One region has been rolled out so far: `eu-central-1`. The RDS trust bundle under `infra/temporal/rds-ca/` exists for that region only.
- One size: `XS`.
- The Factory pool is called `m1-pilot` in every Cell; the name is a contract with the Factory's controllers.
- A Cell without a Factory pool (`spec.factoryKnoten: 0`) cannot finish the order: the steps that render its directory refuse it.
- Some files still name the first Cell or its rebuild probe as a literal (`paket.json` counts them under `gezaehlt`); they
  do not change what a new Cell gets, and the count only shrinks.
- The files under `ersetzt` in `paket.json` carry the placeholder account (and zero-form KMS UUID in `infra/argocd/runtime.json`)
  in place of the source account values.
- `infra/bau-ci/plattform/eingabe.json` names the example Cell (`bau-eu-central-1-21`; its schema validates `zelle` by regex pattern)
  and fixes `repository` to the Factory repository short name; CI runs once per account in the account-wide Cell.
- The repository of the Factory in the Cell's Forgejo has a fixed short name, which shows in paths, in one Keycloak mapper
  and in a bucket prefix.
- The first apply of `konto` in an empty account, the SPIRE seeder and the push of the Factory repository are hand steps.
- An empty account has not been rolled out. Its first Cell is the `kontoweiteCell`, and the registry holds no image of the
  Factory yet: the image round (`infra/build` of the Factory repository) runs on EC2 workers in the account and names the
  first Cell of the existing account in its input (`worker.yaml`).
- A `kontoweiteCell` and a permanent Cell cannot be torn down (`prevent_destroy` in `infra/root.hcl`).
- No licence file: the repository is private.
