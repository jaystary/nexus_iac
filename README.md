# nexus_iac

Infrastructure as code for one **installation** of the Nexus workspace layer on AWS.

An installation is one host cluster (EKS, eu-central-1) with the base on it: identity (Keycloak), Git (Forgejo),
delivery (Argo CD), registry (ECR), the trust root (SPIRE), the entry Gateway, and later the core gateway and the
kernel. Streams run on that host as virtual clusters; the workspace layer `nexus-workspaces` creates them. Hard
separation is a second installation.

## Status

Starting material from release 1 of the Cell model (`factory-iac`) and the host chart of the Factory repository.
Throwaway probe installations have been planned, applied, checked, and torn down from here (recorded in merged pull
requests and `tools/ausrollen/ausserhalb-iac.md`); no standing installation exists. Some roots still carry parts of the
Factory model; `docs/origin.md` lists every such place and the issue that removes it, and the mapping of the rename
from `cell` to `installation`. Every root validates offline (`make pre-ci`).

## The picture, in words

- **OpenTofu roots** (`infra/<root>`, one Terragrunt unit each, shared `infra/root.hcl`) write everything in AWS and
  bring up the cluster: the account objects (`infra/konto`), network, EKS, node pools, keys and ECR (`infra/cell`), the
  Cilium, Argo CD and External Secrets (`infra/cell-addons`), the database on RDS (`infra/datenbank`), Keycloak and
  Forgejo (`infra/zentrale/wurzel`), the realm (`infra/zentrale/keycloak`, a second step through a port-forward), in that
  order.
- **Argo CD** then installs the **host chart** (`infra/host/chart`) from the installation's ECR, pinned by version and
  digest: SPIRE, Karpenter, Kata, storage classes, observability, the entry Gateway, base policies.
- **One output-only root** (`infra/installation`, to come) computes **`installation.yaml`**, the one file the
  workspace layer reads. It reaches the declaration repository in Forgejo by a pull request, never by OpenTofu.
- **Every setting of an installation comes from an input file with a schema**: the installation manifest, the account
  file and one input per root. The tool pins in `tools/toolchain/versions.json` are checked by `fetch.py` itself. No name of an installation, account, Factory or Stream is bound in code. `spec.knoten.sandboxed` (`nestedVirtualization`, `instanceFamilies`) is validated offline against AWS EC2 nested-virtualization / `.metal` support and `spec.kapazitaet`, and forwarded by `infra/installation` into `installation.yaml` `pools.own` for the layer's boundary `NodePool`.
- **Network.** Nothing inbound. Outbound: an internet gateway and a NAT instance (an EC2 instance, not a managed NAT
  gateway), plus the S3 gateway endpoint; no paid interface endpoint. The EKS endpoint is private.
- **People** reach the host through a Session Manager tunnel (`infra/tunnel.sh`) and a Stream through
  `kubectl port-forward` to the entry Gateway. There is no domain, no load balancer and no hosted zone.
- **Hand steps** outside OpenTofu stand in one file with their exact commands: `tools/ausrollen/ausserhalb-iac.md`.

## Layout

```
docs/SPEC.md                 the requirement
docs/testing.md              how the installation base is checked
docs/gap.md                  the comparison the specification started from
docs/origin.md               where the starting material comes from, what was left out, what still depends on a Factory checkout
docs/release-1/              README and walkthrough of release 1, as reference for the copied roots
infra/root.hcl               what every Terragrunt unit shares
infra/installationen/, infra/konten/ installation manifests and account files, their schemas and lints
infra/konto/                 account: state bucket, budget, cost tags
infra/cell/                  network, EKS, node pools, keys, registry, storage
infra/cell-addons/           Argo CD, External Secrets, the Application of the host chart
infra/host/chart/            the host chart; infra/host/observability/ its metrics stack
infra/datenbank/             the RDS instance of the Zentrale
infra/zentrale/              Keycloak and Forgejo: chart, root (wurzel/), realm (keycloak/)
infra/spiegel/               the mirror list (images and charts by digest) and the copy step
infra/external-secrets/, infra/forgejo-bau/, infra/forgejo-sicherung/, infra/spire/aws/, ledger/aws/
tools/ausrollen/             the hand steps in order, and the read-only comparison
tools/guard/                 the guard of make pre-ci
```

## Inputs and commands

The example installations in the placeholder account `999988887777` are `nordwind` (`infra/installationen/nordwind.yaml`,
`infra/konten/999988887777.yaml`, and `eingabe/nordwind.*` beside the roots that take an input) and `harbor`
(`infra/installationen/harbor.yaml`, carrying the enterprise data classes, Factory, Streams, and `spec.core` coordinates).
**Git ignores every other installation manifest, account file, root input and read-back** (`.gitignore`): a real
installation's inputs stay on the machine that rolls it out.

| Command | What it does |
|---|---|
| `make toolchain` | fetches the pinned tools of `tools/toolchain/versions.json` into `$HOME/.cache/nexus_iac`, each checked against the sha256 its project publishes; a changed cached file stops it |
| `make pre-ci` | the guard and its tests, the input checks, `vergleich.py --check`, `tofu fmt -check`, `init -backend=false`, `validate` and `tofu test` of every root and module in Git, that every root with a backend is a Terragrunt unit, a Terragrunt render of every unit without a kubeconfig, `helm lint` and `helm template` of every chart in Git (`ci/nordwind-values.yaml`, the observability chart with the values the host chart's Application passes it), the host chart's render against its committed copy, a second installation's render, the renders of the charts the host chart's Applications install (`tools/ausrollen/children.py`) held to the image, Service and DNS rules (`render_check.py`), to `rechte.json`, and to real `otelcol-contrib validate` (`tools/ausrollen/otelcol_validate.py`), the mirror list held to its consumers (`infra/spiegel/consumers.py`); offline except for the first fetch of tools, providers and those chart archives. It writes per checkout only into `.pre-ci/`, which Git ignores; downloads, toolchain and provider plugins are shared in the cache |
| `make ausrollen-plan INSTALLATION=<name>`, `make ausrollen INSTALLATION=<name>` | one `terragrunt run --all` plan or apply over every unit |
| `make abbauen-plan INSTALLATION=<name>`, `make abbauen INSTALLATION=<name>` | the same for the teardown; only an installation with an end date can be torn down |
| `make spiegel INSTALLATION=<name>` | packs the charts without OCI upstream (`vcluster`, `spire`) and this checkout's host and observability charts into the installation's ECR (`chart-oci.sh`, printing each digest), then copies the images and charts of `infra/spiegel/images.txt` with `crane` |

German names in paths and inputs come from the starting material (`installationen` installations, `konten` accounts, `eingabe` input,
`wurzel` root, `ausrollen` roll out, `abbauen` tear down, `spiegel` mirror). They stay as they are.

## How work happens

- The requirement is [`docs/SPEC.md`](docs/SPEC.md). Its work packages A0 to B7 are the issues of this repository.
- One issue, one branch, one pull request. The pull request carries each proof bullet with its command and output.
- `make pre-ci` is the one check before review; it needs Python 3, `make`, `git` and network for the first fetch ([`docs/testing.md`](docs/testing.md)).
- The workflow `pre-ci` runs a pull request's code as the runner's user on the shared build server, with the shared
  cache writable: accepted for this private repository with trusted authors only, so there is no isolation between runs.
- Proof is plan and apply on a throwaway probe installation, torn down right after. Only the coordinator runs anything
  against AWS, and every apply needs the owner's yes. OpenTofu state and KMS keys are never deleted.
- [`AGENTS.md`](AGENTS.md) has the rules.

## Later

- Reach without a tunnel: an internal load balancer and a private zone, when someone needs it. Today the entry is a ClusterIP Service, reached through the tunnel and `kubectl port-forward` (`tools/ausrollen/ausserhalb-iac.md`, block "Issue #5").
- No internet path: private endpoints in place of the internet gateway and the NAT instance, in another account.
- A move of the Cell model's running Cell (specification section 10).

`factory-iac` stays as it is: release 1 of the Cell model. Nothing here is delivered there.
