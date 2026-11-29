# nexus_iac

Infrastructure as code for one **installation** of the Nexus workspace layer on AWS.

An installation is one host cluster (EKS, eu-central-1) with the base on it: identity (Keycloak), Git (Forgejo),
delivery (Argo CD), registry (ECR), the trust root (SPIRE), the entry Gateway, and, when declared, the core gateway and
the kernel. Streams run on that host as virtual clusters; the workspace layer `nexus-workspaces` creates them. Hard
separation is a second installation.

## Status

- Probe installations have been brought up from `main`, checked and torn down to an empty inventory; the runs from
  25.11.2026 on are in [`docs/probe-runs.md`](docs/probe-runs.md).
- Every root validates offline, and `make pre-ci` checks the whole tree ([`docs/testing.md`](docs/testing.md)).
- The core (core gateway, kernel) is part of the release and optional: an installation without `spec.core` renders
  none of it.
- The starting material, what was left out and the rename from `cell` to `installation` are in
  [`docs/origin.md`](docs/origin.md). German identifiers of the starting material stay; the READMEs of
  `infra/installationen`, `infra/konto` and `infra/spiegel` are still German.

## Prerequisites

- An AWS account and an admin identity in it; the account's state bucket (`spec.stateBucket` of the account file).
- On the machine that rolls out: Python 3 (plus Python 3.12 or 3.13 for the ledger fixture venv in `make pre-ci`, or set `LEDGER_PYTHON`), `make`, `git`, the AWS CLI v2 with the Session Manager plugin (for
  `infra/tunnel.sh`), `jq`, `curl`, `openssl`, and `docker` with `buildx` (the layer's controller image, runbook A6.1).
  These are not pinned here.
- Network for the first `make toolchain`, which fetches the pinned tools of
  [`tools/toolchain/versions.json`](tools/toolchain/versions.json), each checked against its published sha256:

  | Tool | Version |
  |---|---|
  | OpenTofu | 1.12.12 |
  | Terragrunt | 1.2.1 |
  | Helm | 4.0.4 |
  | kubectl | 1.37.1 |
  | crane | 0.22.1 |
  | jv | 6.0.3 |
  | otelcol-contrib | 0.164.0 |
  | PyYAML | 6.0.4 |

- A checkout of `nexus-workspaces` at the commit of `infra/installation/schema/PIN.json`; with `spec.core`, a checkout
  of `nexus_v2` at the commit runbook block B6.1 names.

## Start

Follow one file: [`tools/ausrollen/ausserhalb-iac.md`](tools/ausrollen/ausserhalb-iac.md). Its table "Order of an
installation" takes an empty account to "installation ready" (`docs/SPEC.md` section 3), each step with its exact
command and the check before the next; its table "Teardown of an installation" takes the installation down to an empty
inventory. Everything else is declared in the units of `infra/` and applied by `make ausrollen`.

| Command | What it does |
|---|---|
| `make toolchain` | fetches the pinned tools into `$HOME/.cache/nexus_iac`; a changed cached file stops it |
| `make pre-ci` | every offline check (`docs/testing.md`): the guard, the input lints, `tofu validate` and `tofu test` of every root, the Terragrunt render of every unit, the chart renders against their committed copies, the render, mirror and access checks, the runbook's names |
| `make ausrollen-plan INSTALLATION=<name>`, `make ausrollen INSTALLATION=<name>` | one `terragrunt run --all` plan or apply over every unit; `TG_FILTER=./infra/<root>` narrows it. With `KEYCLOAK_PROXY=http://127.0.0.1:<port>` (the proxy of runbook step 7) it includes `infra/zentrale/keycloak` and `infra/installation`; without it, they are left out |
| `make abbauen-plan INSTALLATION=<name>`, `make abbauen INSTALLATION=<name>` | the same for the teardown, with `KEYCLOAK_PROXY=http://127.0.0.1:<port>`: without it `infra/zentrale/keycloak` stops in its hook and nothing after it is destroyed. Only an installation with an end can be torn down |
| `make spiegel INSTALLATION=<name>` | pushes the charts of `infra/spiegel/images.txt` without an OCI source and this checkout's host and observability charts into the installation's ECR, printing the two chart digests, then starts the CodeBuild project of `infra/cell` that copies the images of the list inside AWS, and prints its log |
| `make installation-diff INSTALLATION=<name>` | compares a fresh render of `installation.yaml` with the one on `main` of the declaration repository; read-only |

## Configuration

Every setting of an installation comes from an input file with a schema; no name of an installation, account, Factory
or Stream is bound in code. The committed examples are the installations `nordwind` and `harbor` in the placeholder
account `999988887777`. **Git ignores every other manifest, account file and root input** (`.gitignore`): a real
installation's inputs stay on the machine that rolls it out.

| File | Schema and lint |
|---|---|
| `infra/installationen/<installation>.yaml`, the installation manifest | `installation.schema.json`, `python3 infra/installationen/check.py`; every field with its effect in [`infra/installationen/README.md`](infra/installationen/README.md) |
| `infra/konten/<account>.yaml`, the account file | `konto.schema.json`, `python3 infra/konten/check.py` |
| `infra/external-secrets/eingabe/<installation>.yaml` | `infra/external-secrets/eingabe/external-secrets.schema.json` |
| `infra/zentrale/eingabe/<installation>.yaml` | `infra/zentrale/eingabe/zentrale.schema.json` |

The keys of `spec` in the installation manifest (required ones marked \*):

| Key | What it sets |
|---|---|
| `typ`\* | kind of installation: `bau`, `exp` or `prod` |
| `account`\*, `region`\* | the AWS account (twelve digits, as text) and region; OpenTofu refuses any other |
| `factory`\* | the one Factory of the installation, as `installation.yaml` names it |
| `lebensdauer`\* | `dauerhaft`, or the date from which only the teardown is allowed |
| `groesse`\* | size class; only `XS` is built |
| `kubernetes`\* | the Kubernetes minor, node release and EKS add-ons of the host |
| `knoten`\* | nodes beyond the system pool: `steuerung`, the Karpenter classes `shared` and `sandboxed`, `podPidsLimit` |
| `systemKnoten`, `natTyp` | number of system nodes; instance type of the NAT instance |
| `netz`\* | the VPC and service CIDRs and the CNI |
| `zugang`\* | cluster admins (`admins`, `breakGlassRole`) and the local ports of the tunnel and of Keycloak |
| `workspaces`\* | the workspace layer: controller, `labelPrefix`, `installationReady`, `connect`, capacity, sizes, data classes, snapshots, runtimes |
| `registry`, `ecrHistorie` | ECR: own repositories or another installation's, and their path; images kept per repository |
| `host` | version and digest of the host chart and the observability chart in the installation's ECR |
| `datenbank` | the RDS instance of the Zentrale: class, version, storage, backup days, endpoint |
| `identity` | the realm, group claim and scheme, controller client, synthetic probe user |
| `eintritt`, `git` | the domain and identity host; the declaration repository and its status context |
| `trustDomain`, `spireSchluessel` | the SPIRE trust domain; where SPIRE keeps its keys |
| `grundlageVorForgejo` | cert-manager and gp3 come before Forgejo, without Argo CD (every new installation) |
| `verschluesselung`, `eksSecretsEncryption` | one KMS key or one per root; KMS envelope encryption of Kubernetes Secrets (opt-in) |
| `observability` | the metrics and alert stack |
| `argocd` | Argo CD's reconciliation time and jitter |
| `core` | the core gateway, the kernel, its signer, keys and adapters; absent, nothing of the core is rendered |
| `datenklasse`\*, `connectivity`\* | the class of data the installation may hold; its degree of outside connection |
| `budgetDeckel`\* | the installation's monthly cost cap |
| `namen`, `betrieb`, `ausgerollt`, `wiederaufbauVon`, `template` | account-wide name prefix; `wach` or `schlaf`; rolled out once; the permanent installation a disposable rebuild uses; template pin |

The keys of `spec` in the account file:

| Key | What it sets |
|---|---|
| `kontoObjekte`\* | who owns the account-wide objects: `eigen` (this repository's `infra/konto`) or `vorhanden` (another repository; `infra/konto` writes there only the cost tag keys of `costAllocationTags`, for `costAllocationTagsInstallation`) |
| `region`\*, `stateBucket`\* | the home region and the state bucket of every unit |
| `kapazitaet`\* | the cap on compute one installation may create, enforced by `infra/cell/kapazitaet` |
| `kontoweiteInstallation` | the one permanent installation that owns the account-wide objects |
| `quote`, `budgetDeckel`, `costAllocationTags`, `scad` | the vCPU quotas expected; the monthly budget alarm; the nine cost allocation tags; split cost allocation for EKS |
| `loeschschutzAufgehoben` | permanent installations whose deletion guard is lifted, only on the owner's go |

## Cost

What costs money while a probe installation runs (`docs/SPEC.md` section 9): the EKS control plane; nodes `t4g.large`
×2 and `t4g.medium` ×1; the NAT instance `t4g.nano`; RDS `db.t4g.micro` with 20 GiB; EBS volumes and snapshots;
Secrets Manager secrets; KMS keys; ECR storage. The hourly objects cost 0.32 USD per hour, 7.70 USD per 24 hours, at
on-demand prices for eu-central-1; storage, snapshots, secrets, keys and data transfer come on top *(unverified)*.
After a teardown the OpenTofu states and the KMS keys stay until the keys' deletion window ends.

## Operation without a model

Every operation is a declaration and a deterministic writer (`docs/SPEC.md` section 7). Release: a pin in
`infra/spiegel/images.txt` or a `Chart.yaml`, `make spiegel`, `make ausrollen`; Argo CD syncs by digest. Rollback: the
previous version and digest in the input, the same two commands. Database restore: RDS point-in-time restore and a
changed endpoint input. Scaling: Karpenter by NodePool limits, node groups by input, Streams by declaration. The restore
and rotation procedures are blocks B1 to B3 of the runbook. None of these calls a model.

## Layout

```
docs/SPEC.md                 the requirement
docs/testing.md              how the installation base is checked
docs/probe-runs.md           the record of the probe runs on AWS
docs/gap.md                  the comparison the specification started from
docs/origin.md               where the starting material comes from and what was left out
infra/root.hcl               what every Terragrunt unit shares
infra/installationen/, infra/konten/ installation manifests and account files, their schemas and lints
infra/konto/                 account: state bucket, budget, cost tags
infra/cell/                  network, EKS, node pools, keys, registry, storage
infra/cell-addons/           Cilium, Argo CD, External Secrets, the Application of the host chart
infra/host/chart/            the host chart; infra/host/observability/ its metrics stack
infra/datenbank/             the RDS instance of the Zentrale
infra/zentrale/              Keycloak and Forgejo: chart, root (wurzel/), realm (keycloak/)
infra/installation/          the output-only root that computes installation.yaml
infra/spiegel/               the mirror list (images and charts by digest) and the copy step
infra/external-secrets/, infra/forgejo-bau/, infra/forgejo-sicherung/, infra/spire/aws/, ledger/aws/
tools/ausrollen/             the hand steps in order, their check, and the read-only comparison
tools/guard/                 the guard of make pre-ci
```

German names in paths and inputs come from the starting material (`installationen` installations, `konten` accounts,
`eingabe` input, `wurzel` root, `ausrollen` roll out, `abbauen` tear down, `spiegel` mirror). They stay as they are.

## How work happens

- The requirement is [`docs/SPEC.md`](docs/SPEC.md). Its work packages A0 to B7 are the issues of this repository.
- One issue, one branch, one pull request. The pull request carries each proof bullet with its command and output.
- `make pre-ci` is the one check before review.
- The workflow `pre-ci` runs a pull request's code as the runner's user on the shared build server, with the shared
  cache writable: accepted for this private repository with trusted authors only, so there is no isolation between runs.
- Proof is plan and apply on a throwaway probe installation, torn down right after. Only the coordinator runs anything
  against AWS, and every apply needs the owner's yes. OpenTofu state and KMS keys are never deleted.
- [`AGENTS.md`](AGENTS.md) has the rules.

## Open from the hardening handover

The starting material came with a handover of hardening work (`docs/origin.md`). What of it applies to an installation
of this repository and is still open:

- Envelope encryption of Kubernetes Secrets with KMS is opt-in (`spec.eksSecretsEncryption`) and off by default;
  turning it on for an existing cluster is one-way.
- The system nodes are burstable `t4g`, and Argo CD polls Forgejo (`spec.argocd`, 60 s by default); no alarm watches
  the nodes' CPU credit balance.

## Later

- Reach without a tunnel: an internal load balancer and a private zone, when someone needs it. Today the entry is a
  ClusterIP Service, reached through the tunnel and `kubectl port-forward` (runbook block "Issue #5").
- No internet path: private endpoints in place of the internet gateway and the NAT instance, in another account.
