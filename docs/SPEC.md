# Installation base on AWS: specification

Status: draft of 2026-11-24, revised the same day for the owner's decisions (section 2.0) and for its place, the repository `nexus_iac`. Inputs: the gap list `gap.md` beside this file; the layer `nexus-workspaces` (SPEC v3, `docs/host-prerequisites.md`, `schemas/installation.schema.json`, `harness/preflight-checks.yaml`); the kernel `nexus_v2` (`kernel/deploy/`); the package `factory-iac` (release 1, `paket.json` `quelle.commit` `f1f037f80`); the Factory repository at that commit. Path prefixes: **P** release 1 of the package `factory-iac`, the starting material of this repository (the same paths here, see `docs/origin.md`), **L** layer, **K** kernel, **F** Factory repository. *(proposal)* marks a value or claim without a checked source. *(decision n)* marks text that rests on decision n of section 2.1, all decided since. Release facts were read on 2026-11-24 from the cited pages.

## 1. Purpose and boundary

An **installation** is one host cluster with the base on it: the four Zentrale services (identity, Git, delivery, registry), the trust root, the core gateway, the workspace controller, and the kernel if the installation uses it. Streams run as virtual clusters on that host. Hard separation is a second installation. What older documents call a Cell is the host cluster of one installation; "Cell" appears here only where it names existing code.

This spec covers (A) how this repository, `nexus_iac`, starting from release 1 of the package `factory-iac`, produces a new installation on AWS (EKS, eu-central-1) and writes the layer's `installation.yaml`, and (B) how the base services run for production use there. It does not cover the layer's own charts and controller, the kernel's code, the Factory model (Factory operator, Stellwerk, Factory vCluster), or any change to the running Cell 01 (section 10).

| Repository | Owns | Changed by this spec |
|---|---|---|
| `nexus_iac` (this repository) | AWS account and network, EKS host, node pools, keys, ECR mirror, the host chart (O4), Zentrale services, Argo CD, the generator of `installation.yaml` | yes: Parts A and B |
| `nexus-workspaces` (L) | installation chart (admission A1 to A8, priority classes, APF, ApplicationSet), boundary chart, vCluster values, `workspace-controller`, preflight, schemas | no; findings for it are in section 12 |
| `nexus_v2` (K) | kernel image and its chart `kernel/deploy/` | no; installed as is when the core is declared |
| `factory-iac` (P) | release 1 of the Cell model, the source of the starting material | no; it stays untouched |
| Factory repository (F) | today's source of `blaupause/cell-host`, and Cell 01 | no; files are copied out, nothing is removed (4.0) |

## 2. Decisions

### 2.0 Decided by the owner

| # | Decision |
|---|---|
| O1 | One host cluster per installation with the base on it; Streams are virtual clusters on that host; hard separation is a second installation. |
| O2 | The production base lives in its own repository, `nexus_iac`, which is its own source from the first commit. `factory-iac` stays untouched as release 1 of the Cell model. |
| O3 | The bootstrap approach stays: OpenTofu brings up the cluster and Argo CD; Argo CD then installs the host parts (SPIRE, Karpenter controller, Kata, observability, storage classes, network policies and the rest) from a chart. |
| O4 | The host chart lives with the infrastructure, in `nexus_iac` under `infra/host/chart`, beside the roots. |
| O5 | Entry and reach: no domain, no load balancer, no AWS Load Balancer Controller, no hosted zone, no root `infra/eintritt`. The entry is a Gateway inside the host cluster (ClusterIP); people use the tunnel to the private EKS endpoint and `kubectl port-forward`; certificates come from the installation's own CA. A load balancer and a zone come later, when someone needs reach without a tunnel. |
| O6 | Outbound access stays as release 1 has it: an internet gateway and a NAT instance, nothing inbound, no managed NAT gateway. Private endpoints in place of the internet path are a later change, in another account. |

Places for the host chart considered and not chosen (O4):
- **Factory repository**: in the new structure it need not exist before an installation does, and every root change would need a second commit there plus a pin bump.
- **Workspace layer**: it is cloud-neutral and names host bootstrap as the package's part (L `host-prerequisites.md` §1); the chart is full of EKS specifics (`EC2NodeClass`, IAM role ARNs, EBS KMS keys).
- **Kernel** (`nexus_v2`): the kernel is optional in an installation and its chart "creates no cluster-wide object" (K `README.md` §4); its CI runs only on `kernel/**` (K `.github/workflows/pre-ci.yml` lines 5 and 8), so a chart outside `kernel/` is never checked and one inside triggers the Rust, Lean and Kani jobs for a YAML change.
- **Enterprise** (`nexus-enterprise`): it holds a company's authored sources above the kernel and refuses any installation name (its `AGENTS.md`, "Boundaries"); a host chart is not a company source.

### 2.1 The former open decisions, decided on 2026-11-24

No decision of the owner is open. *(decision n)* in the text below marks what rests on decision n.

| n | Decided |
|---|---|
| 1 | Kubernetes **1.36** for a new host, as an input key. The vendor's list of supported host versions for the pinned vCluster 0.37.7 names 1.34 to 1.36 (<https://vcluster.com/docs/vcluster/manage/upgrade/supported_versions>), and Cilium 1.20.5 lists 1.33 to 1.36 (<https://docs.cilium.io/en/stable/network/kubernetes/compatibility/>); a cluster created at a version cannot be rolled back to an older one (<https://docs.aws.amazon.com/eks/latest/userguide/rollback-cluster.html>). |
| 2 | Cilium 1.20.5 chained to the AWS VPC CNI, with the VPC CNI's policy agent off, proven first (A2); the VPC CNI stays the IP manager AWS supports. If either of the layer's two rules fails in chaining mode: Cilium in ENI mode replacing the VPC CNI. |
| 3 | Entry: agentgateway v1.7.0 as the controller; no domain, no zone, no load balancer (O5). |
| 4 | One instance per stateful service with a proven restore; two Keycloak pods. |
| 5 | Amazon RDS for PostgreSQL 18, single-AZ, the smallest class (`db.t4g.micro`), one instance with one database each for Keycloak, Forgejo and, with the core, the kernel. |
| 6 | The core (core gateway and kernel) is not part of the first proof; it is work package B6. |
| 7 | The Factory-only roots of the Cell model are not brought into this repository. |
| 8 | This repository says `installation`; the rename of what the starting material still calls `cell` is work package A0. |
| 9 | Private reach only: the tunnel and port-forward (O5). |

### 2.2 Decisions taken here

1. This repository is the source of a new installation and reads no Factory checkout; the planned "release manifest" (P `README.md` line 71) is replaced by the moved chart and the input files.
2. Cilium is a `helm_release` in `infra/cell-addons`, applied before Argo CD and ESO, so every later pod starts under it.
3. The CSI snapshot controller is the EKS add-on `snapshot-controller` in `infra/cell`; that root reaches only the AWS API (as P `infra/cell/cert-manager.tf`).
4. Gateway API CRDs: experimental channel v1.7.0, because the layer's preflight checks the channel annotation (L `harness/preflight-checks.yaml` line 575 ff.); `TLSRoute` v1 is served by both channels.
5. `installation.yaml` is computed by one output-only root, `infra/installation`, and reaches the declaration repository only through a pull request; OpenTofu never writes into Git.
6. ECR access for Argo CD (ESO generator `ECRAuthorizationToken` and the repo-creds `ExternalSecret`s) moves from the chart into `infra/cell-addons`, because the host chart itself is pulled with it.
7. Node pools: `system` (managed, untainted) runs the base; `steuerung` (managed, labelled and tainted) is `pools.controlPlane`; `shared` is a Karpenter `NodePool`; own pools come from the layer's boundary chart.
8. Kubelet `podPidsLimit` 4096 (the layer's value) by AL2023 `NodeConfig` in every launch template and both `EC2NodeClass` objects.
9. Tag key `fabrik.example.org/installation` on every new resource; the six existing keys stay until decision 8 is applied.
10. Every new image and chart enters `infra/spiegel/images.txt` by digest at least 7 days after release; the copy stays the listed hand step `make spiegel`, now with `crane` v0.22.1 pinned in this repository (today it comes from the Factory repository's `go.mod`, P `README.md` "What the package reads").
11. Secrets are made in the cluster by ESO generators and pushed to Secrets Manager by `PushSecret` where a second consumer needs them; no secret value enters OpenTofu state (same reason as P `ausserhalb-iac.md` line 13).
12. Keycloak keeps the starting material's own Deployment template with the vendor's documented production settings; the Keycloak Operator is not used: its Helm chart is experimental and its realm import only creates (<https://www.keycloak.org/operator/realm-import>), while the realm root already writes the realm.
13. SPIRE comes from the project's chart `spiffe/helm-charts-hardened` `spire` 0.31.0 (server 1.16.0, agent, CSI driver, controller manager) instead of the hand-kept manifests (F `addons/spire/*`); the deletion of own YAML outweighs the new chart.
14. Forgejo runs the LTS line 15 (15.0.12, supported to 2027-07-15, <https://forgejo.org/releases/>) from the time it is 7 days old (released 2026-11-18 19:28 UTC, so 2026-11-25 19:28 UTC; before that the newest release of that age is 15.0.11 of 2026-10-26); 17.x ends 2027-01-28. U24 is proven on it in section 9; if it fails, 17.x with a planned upgrade.
15. No ExternalDNS and no hosted zone (O5): no name needs a resolver: a client sends an entry name as the TLS server name, and the identity host is Keycloak's Service name (4.4). No pull-through cache: tag immutability stops ECR updating cached tags (<https://docs.aws.amazon.com/AmazonECR/latest/userguide/pull-through-cache.html>), and every pin is copied by digest anyway.
16. The EKS Argo CD capability is not used: login is AWS Identity Center only and it cannot reach a Forgejo inside the VPC (<https://docs.aws.amazon.com/eks/latest/userguide/argocd-comparison.html>).

## 3. Target picture

```
 AWS account (once): infra/konto (state bucket, budget, tags) · ledger/aws (CUR 2.0)
 ┌──────────────────────────── VPC: infra/cell ──────────────────────────────────────────────┐
 │ 2 AZ private subnets · public subnet, internet gateway, NAT instance · S3 endpoint        │
 │ ┌──────────── EKS 1.36, private endpoint, API auth mode: infra/cell ──────────────────────┐│
 │ │ nodes: system │ steuerung (taint) │ Karpenter: shared, own-<stream>, sandboxed         ││
 │ │ EKS add-ons: vpc-cni · kube-proxy · coredns · ebs-csi + snapshotter ·                  ││
 │ │              snapshot-controller · cert-manager · eks-pod-identity-agent              ││
 │ │ infra/cell-addons: Cilium (chained) → Argo CD → ESO + ECR creds → Application `host` ││
 │ │ Argo CD ← oci://<ecr>/paket/host-chart (version, digest checked):                     ││
 │ │   Gateway API CRDs · agentgateway + Gateway `entry` (ClusterIP Service)              ││
 │ │   SPIRE (server, agent, CSI, controller manager) · Karpenter · Kata                   ││
 │ │   storage and snapshot classes · observability (OTel, Mimir) · base policies          ││
 │ │ infra/zentrale/wurzel: Keycloak ×2 · Forgejo ──── RDS PostgreSQL: infra/datenbank    ││
 │ │ infra/zentrale/keycloak: realm, groups, controller client                             ││
 │ │ Argo CD Application `installation` (layer) ← declaration repo in Forgejo              ││
 │ │   per Stream: stream-<name> { vc-<name>, boundary, CoreDNS } ← TLSRoute ← entry       ││
 │ │ core (decision 6): core gateway (layer's choice) · kernel-node (K kernel/deploy)     ││
 │ └──────────────────────────────────────────────────────────────────────────────────────┘│
 │ ECR spiegel/* paket/* · KMS keys · Secrets Manager                                        │
 └──────────────────────────────────────────────────────────────────────────────────────────┘
 people: Session Manager tunnel to the private EKS endpoint (infra/tunnel.sh) → kubectl port-forward
         → Service of the Gateway `entry` (a Stream's API server) and Service of Keycloak (login)
```

| # | Part | Writer | Depends on |
|---|---|---|---|
| 1 | state bucket, budget, cost tags; SCAD switch in the console | `infra/konto`; SCAD by hand (P `ausserhalb-iac.md` line 9) | admin identity |
| 2 | VPC, subnets, NAT; KMS keys; ECR repositories incl. `paket/` | `infra/cell` | 1 |
| 3 | EKS cluster, access entries, node groups, add-ons, Karpenter and Pod Identity roles | `infra/cell`, `infra/spire/aws` | 2 |
| 4 | *(not built, O5: no zone, no load balancer, no root `infra/eintritt`)* | – | – |
| 5 | images and charts in ECR, the host chart as OCI artifact | hand step `make spiegel` (listed) | 2 |
| 6 | RDS instance (its databases and owners: the Job `datenbank-rollen` of row 10, 6.7) | `infra/datenbank` (new, from P `infra/zentrale/rds`) *(decision 5)*, applied after `infra/cell-addons` | 2, 7 |
| 7 | Cilium, Argo CD, ESO, ECR creds, Application `host` | `infra/cell-addons` | 3, 5 |
| 8 | host parts of 4.0 | Argo CD, Application `host` | 7 |
| 9 | no CoreDNS rewrite: entry names need no resolver, the identity host is Keycloak's Service name (4.4) | none | none |
| 10 | Keycloak, Forgejo, their Secrets, databases and owners on RDS, Argo CD's credential for the declaration repository | `infra/zentrale/wurzel` | 6, 7, 8 |
| 11 | realm, groups, clients | `infra/zentrale/keycloak`, the second step of the rollout (9) | 10 |
| 12 | Forgejo organisation, declaration repository with its first commit `tombstones.yaml`, branch protection, team `deklaration`, Argo CD's reading account and token, webhook | hand step `forgejo-bootstrap` (listed) | 11 |
| 13 | `installation.yaml` | `infra/installation` output, then a pull request (listed) | 3 to 12 |
| 14 | layer: installation chart, controller, ApplicationSet | Application `installation`, written by `infra/cell-addons` | 12, 13 |
| 15 | core *(decision 6)* | Applications of the host chart, `core.enabled` | 6, 8, 11 |

**Installation ready** means all of these hold (read-only commands):
1. `make ausrollen-plan INSTALLATION=<name>` plans every unit with no change.
2. `kubectl get application -n argocd host installation -o jsonpath='{range .items[*]}{.status.sync.status}/{.status.health.status} {end}'` prints `Synced/Healthy` twice.
3. `python3 harness/preflight.py --profile <throwaway-probe-host|production-host>` of the layer passes every check that applies to a standalone installation (all checks when `core` is declared).
4. From a pod on the host, `curl --cacert <installation CA> https://<identity host>:8443/realms/<realm>/.well-known/openid-configuration` answers 200, and its `issuer` equals `installation.identity.issuer`.
5. `kubectl get gateway -n agentgateway-system entry -o jsonpath='{.status.conditions[?(@.type=="Programmed")].status}'` is `True`.
6. `make installation-diff INSTALLATION=<name>` exits 0 (section 5).

## 4. Part A: changes to the IaC for the new structure

### 4.0 The host chart moves into this repository (O3, O4)

**What comes in.** From F `blaupause/cell-host/` at the package's source commit into `infra/host/chart/` of this repository (the first commit holds the files unchanged, `docs/origin.md`; the changes below are work package A3):

| From F | To this repository | Change on the way |
|---|---|---|
| `Chart.yaml`, `values.yaml`, `values.schema.json`, `templates/{host.yaml,_welle.tpl,_eintrag.tpl,_otel-knoten.tpl}` | `infra/host/chart/` | values `cell.*` become `installation.*` *(decision 8)*; the `<<rueck:…>>` wait marks stay |
| `vorlagen/addons/spire/*`, `templates/_spire-server.tpl` | `vorlagen/spire/application.yaml` | replaced by one Application of the hardened `spire` chart (2.2 item 13) |
| `vorlagen/addons/karpenter/{controller,crds}.yaml` | `vorlagen/karpenter/` | `ci.yaml` is replaced by NodePool `shared` and the `EC2NodeClass` pair (4.1) |
| `vorlagen/addons/kata/kata.yaml` | `vorlagen/kata/` | neutral node label instead of `m1-pilot` (4.1) |
| `vorlagen/addons/observability/*`, and F `infra/observability/chart/` | `vorlagen/observability/`, `infra/host/observability/` | the Application's `repoURL` becomes the OCI artifact; `hookdHostNamespace` goes; ruler added (4.10) |
| `vorlagen/addons/cert-manager/guard.yaml` | `vorlagen/cert-manager/` | the cert-manager Application goes: it is the EKS add-on of `infra/cell` (one writer) |
| `vorlagen/addons/external-secrets/{dns.yaml, namensraeume/{observability,zentrale}.yaml}` | `vorlagen/external-secrets/` | `namensraeume/argocd.yaml` moves to `infra/cell-addons` (2.2 item 6) |
| `vorlagen/namensraeume.yaml` | `vorlagen/` | host namespaces only: `argocd`, `spire`, `observability`, `karpenter`, `kata-system`, `zentrale`, `agentgateway-system` |
| `vorlagen/workloads/basis/{speicherklassen,speicherklasse-wegwerf}.yaml` | `vorlagen/speicher/` | plus `VolumeSnapshotClass` (4.3) |
| F `infra/basis/images-aus-ecr.yaml` | `vorlagen/basis/` | registry from values |
| F `infra/forgejo-sicherung/{sicherung.py output}` | not moved | replaced by RDS backups and DLM (6.2) |

**What stays in F**, because it belongs to a Factory and not to a host: `templates/factory-host.yaml`, `vorlagen/plattform/**`, `vorlagen/workloads/werkstatt-runner/**`, `vorlagen/workloads/basis/{bau-jobs-vorlage,bau-namespaces,fabrik-cell}.yaml`, the ESO namespaces `bau-ci`, `fabrik-system`, `stellwerk`, `werkstatt-runner`, `eso-probe` and `probe.yaml`, and `blaupause/{crds,factories,factory-host,cells}/`, F `infra/basis/bau-dns.yaml`. Nothing is removed from F and nothing changes in Cell 01, which keeps syncing `blaupause/cells/<its name>` from its own Forgejo (P `infra/cell-addons/main.tf` lines 177 to 184).

**How Argo CD gets the source before the installation's Git service runs.** Today the Application `bootstrap` reads `https://<forgejo>:8444/<org>/<repo>.git` at `targetRevision: main` (P `infra/cell-addons/main.tf` lines 135 and 150; `cell_host.tf` lines 223 to 226). That source exists only after Forgejo runs, its bootstrap made the repository (step 12) and a person pushed the Factory repository into it (step 14, `zell_push.sh`); the pin is whatever commit was pushed. For a new installation the chart is packaged as an OCI Helm chart and copied into the installation's ECR (`paket/host-chart`, immutable tags) by the listed hand step that already mirrors images. The Application `host` names `oci://<ecr>/paket/host-chart` at the chart version. Argo CD already pulls OCI charts from ECR through ESO-made repo-creds (P `infra/external-secrets/eingabe/external-secrets.schema.json` line 28), and `infra/cell-addons` already reads chart digests from ECR (`data "aws_ecr_image" "chart"`, P `main.tf` line 514). The host parts therefore sync right after Argo CD, before Keycloak and Forgejo; the Git service is no longer a precondition of the base. The chart's source of truth stays in Git, in this repository; ECR is only its delivery path. Argo CD's OCI Helm source: <https://argo-cd.readthedocs.io/en/stable/user-guide/helm/>.

**How the pin is set.** The chart version is `version` in `infra/host/chart/Chart.yaml`. The installation manifest key `spec.host.chart: {version, digest}` names it, a precondition in `infra/cell-addons` refuses the plan when a field is missing or malformed or the ECR digest of that tag differs, and the Application `host` pulls the chart by that digest, never by the tag. A root change the chart depends on (an IAM role name, a node label) and the chart change land in one commit and one chart version.

**What the chart reads.** Its values are the installation manifest itself (`helm template -f infra/installationen/<name>.yaml`) and two objects that `infra/cell-addons` computes: `derived` (the registry's complete base with its path prefix, the service CIDR with the API and DNS addresses, whether the installation has an end, the entries a teardown deletes) and `rueck` (values read from the running installation: the EBS key, Karpenter's security group and subnet, the two CA certificates of the log path). A file whose `<<rueck:…>>` value is missing is left out. The two CA certificates exist only after the Application `observability` runs, so the first apply renders the chart without the two files that wait for them, a second apply adds them, and the plan after that shows no change. The chart refuses to render when `spec.host.chart.version` is not its own version.

**The observability chart is an artifact of its own.** Argo CD expects `path: .` for a Helm chart artifact (Argo CD 3.6.1, `docs/user-guide/oci.md`: "In the case of OCI Helm charts … the path should always be set to `.`"), so the chart cannot travel as a directory of the host chart's artifact. `make spiegel` packs `infra/host/observability` to `paket/observability` (a repository of `infra/cell`); the manifest key `spec.host.observability: {version, digest}` pins it like the host chart, the same precondition checks it, and the Application `observability` pulls it by that digest with `path: .`. Each chart keeps its test inputs out of its artifact (`.helmignore`), so they never change its digest.

**Sync waves in every installation.** Each object of the host chart gets its wave from its kind (`templates/_welle.tpl`): namespaces and network policies -3, CRDs and what a workload runs with -2, admission and secret stores -1, the rest 0. Argo CD applies a CRD before the objects of its kind, waits until it is Established and skips their dry run while the CRD is part of the same sync (Argo CD 3.6.1, `gitops-engine/pkg/sync/sync_context.go`: `hasCRDOfGroupKind`, `ensureCRDReady`), so every CRD the host chart's own objects need is a file of the chart (Karpenter, SPIRE, Gateway API, `PrometheusRule`), never a second Application. A teardown deletes the highest wave first.

**Namespaces and images.** `vorlagen/namensraeume.yaml` writes `spire` and `zentrale`, each with its Pod Security level at the version `spec.kubernetes.minor`; it is the one writer of `zentrale`, which `infra/zentrale/wurzel` installs into and never creates. Every other host namespace is written by the file of its add-on, `argocd` and `external-secrets` by `infra/cell-addons`. The order of the units is `infra/cell`, `infra/cell-addons`, `infra/datenbank`, `infra/zentrale/wurzel`, `infra/zentrale/keycloak`. The policy `images-aus-ecr` admits a pod only when every image comes from the installation's registry by digest; `kube-system` and `cert-manager` (EKS add-ons) and the namespaces that carry `<labelPrefix>/stream` (the layer's rules apply there) are exempt *(shortcut: the two add-on namespaces as a whole, until the probe lists the add-ons' service accounts)*. `make pre-ci` renders every chart an Application of the host chart installs, with the values it passes, and holds each render to the image rule, to `rechte.json` (exactly what is needed) and to the DNS rule.

**DNS.** CoreDNS serves every pod of the cluster: no network policy of this repository selects CoreDNS (`k8s-app: kube-dns` in `kube-system`) for ingress, because one such policy turns its ingress into an allow-list that drops every client it does not name. Each client keeps its own egress rule to DNS. `tools/ausrollen/render_check.py` fails on such a policy in any render.

**Rule for the copy.** The moved chart is part of this repository: no account number, no name of a person, no attribution to a model, vendor or tool. The guards (P `infra/cell/no_name_literals_test.py` pattern and the account placeholder check) cover `infra/host/` through `tools/guard/`; F comments that name Cell 01, tickets or people are dropped when the chart is reworked (A3) and not rewritten in F.

### 4.1 Host cluster and nodes (`infra/cell`; host chart)

| Change | Gap | Detail |
|---|---|---|
| Kubernetes minor as input | H1, X7 | `spec.kubernetes.minor` (enum `1.34`, `1.35`, `1.36`) replaces `local.kubernetes = "1.37"` (P `main.tf` line 24); each add-on version is an input key, `spec.kubernetes.addons.<add-on>`, and the node image release is `spec.kubernetes.nodeRelease`, each filled from `aws eks describe-addon-versions` and the SSM parameter of the image at pin time *(decision 1)*; every key is required, so EKS never installs a version nobody pinned, and a pin is at least 7 days old where its upstream release date is knowable. The example manifest carries EKS's default versions for 1.36 in eu-central-1, read 2026-11-24. 1.34 leaves EKS standard support on 2026-12-02, 1.36 on 2027-08-02 (<https://docs.aws.amazon.com/eks/latest/userguide/kubernetes-versions.html>) |
| Admin access | H5 | `spec.zugang.admins` keeps the deploy identity the Helm and Kubernetes providers apply through; new `spec.zugang.breakGlassRole`: an access entry with `AmazonEKSClusterAdminPolicy` for a role nobody holds standing (L D16) |
| Control-plane pool | H12 | managed node group `steuerung`, label `<labelPrefix>/pool: steuerung`, taint `<labelPrefix>/pool=steuerung:NoSchedule`, from `spec.knoten.steuerung` (default 1 × `t4g.medium`, 1 to 3 *(proposal)*); `<labelPrefix>` is `spec.workspaces.labelPrefix`, which `infra/cell` reads |
| `podPidsLimit` | H6 | AL2023 `NodeConfig` user data (`kubelet.config.podPidsLimit`) in the `system` and `steuerung` launch templates; value `spec.knoten.podPidsLimit` |
| Karpenter IAM | H11 | ungated from `factoryKnoten` (P `m1-capacity.tf` line 4); namespace and service account stay `karpenter:karpenter` (P `karpenter.tf` lines 35 to 36) |
| m1 pool | H13 | the pools `m1-pilot` and `zentrale-daten`, EFS, the `eigenbau/*` and `mocks/*` repositories with their KMS key `artifacts`, and the keys `spec.factoryKnoten`, `spec.datenKnoten`, `spec.registry.bauRepositories`, `spec.registry.extraServiceRepositories`, `spec.twins` and `spec.cellRds` are removed; the cert-manager add-on is no longer gated by `spec.grundlageVorForgejo` |
| Tags | H22 | 2.2 item 9; Karpenter NodePool templates carry the installation key |
| Snapshots | H21 | `aws_eks_addon "snapshot_controller"` (no IAM needed, <https://docs.aws.amazon.com/eks/latest/userguide/workloads-add-ons-available-eks.html>) |
| Outputs | H10 | `cluster_name`, `oidc_issuer_url`, `private_subnet_cidrs`, `api_service_ip`, `ebs_kms_key_arn`, `node_role_name`, `registry`, `steuerung_selector` |

Host chart, `vorlagen/karpenter/`: NodePool `shared` (label `<labelPrefix>/pool: shared`, no taint, limits from `spec.knoten.shared`), and two `EC2NodeClass` objects, `default` (Graviton, AL2023) and `sandboxed` (x86 with nested virtualization as P `m1-capacity.tf` lines 11 to 15, or `.metal` *(proposal)*), each with KMS-encrypted root volume, IMDSv2 hop limit 1, `kubelet.podPidsLimit` and the installation tag (H15). The limit is set through the class's `userData` (a `NodeConfig` for AL2023), because `spec.kubelet` of `EC2NodeClass` has no such field; the value is `spec.knoten.podPidsLimit`. Kata (H16, X6): the `RuntimeClass` selector and the installer's admission policy move from `m1-pilot` to the label `<labelPrefix>/kata: "true"`, set only by the `sandboxed` class; the RuntimeClass carries no toleration, so it cannot clash with rule A1; an own pool's toleration comes from the layer's `enforceTolerations`.

### 4.2 Network (`infra/cell`, `infra/cell-addons`, host chart)

- Cilium `helm_release` first in `infra/cell-addons`: `cni.chainingMode=aws-cni`, `cni.exclusive=false`, `enableIPv4Masquerade=false`, `routingMode=native`, `l7Proxy=true`, no kube-proxy replacement (<https://docs.cilium.io/en/stable/installation/cni-chaining-aws-cni/>) *(decision 2)*. `vpc-cni` has `enableNetworkPolicy = "false"` from birth (`infra/cell/eks.tf`, built in A1), so one enforcer remains (H9): a fresh installation holds no network policy before Cilium, so nothing is unenforced in between, and the policy agent is never switched off under running policies. Pods that started before the Cilium release (the EKS add-ons of `infra/cell`, CoreDNS among them) are restarted once after it, as a listed hand step: chaining "will not apply to any pod that is already running", and without the restart the layer's DNS rule selects no CoreDNS pod (same page). Cilium names layer 7 policy as limited in chaining mode and runs its own EKS chaining test without the layer 7 and FQDN tests (`verified.md` point 1); the layer's DNS rules are layer 7, so A2 is their only proof. The manifest key `spec.netz.cni` names the mode: `chained` (also when the key is absent or null) or `eni`, decision 2's alternative. `eni` is not built: `infra/installationen/check.py` and the plans of `infra/cell` and `infra/cell-addons` refuse it. It would need `infra/cell` without the `vpc-cni` add-on, an IAM role for the Cilium operator with the EC2 interface rights, the taint `node.cilium.io/agent-not-ready` on every node, and Cilium's ENI values as a second entry of the one map in `infra/cell-addons/cilium.tf` where the modes differ. In `chained` the values are the four of the chaining page and `ipam.mode=cluster-pool`, as Cilium's own EKS chaining test sets them (<https://github.com/cilium/cilium/blob/v1.20.5/.github/workflows/conformance-aws-cni.yaml>, lines 267 to 279); per-endpoint routes stay off, as there, and the chart turns off the route of the pod range to `cilium_host` in chaining (chart `templates/cilium-configmap.yaml` at 1.20.5: "While chaining, it is the responsibility of the underlying plugin to enable routing"). The DNS proxy answers a denied name with `NXDOMAIN` (`dnsProxy.dnsRejectResponseCode: nameError`), not the default `REFUSED`: an EKS pod's search list ends with the VPC's domain `<region>.compute.internal` after the cluster's three, the layer's rules allow only the cluster's expansions, and musl stops the search list at the first `REFUSED` but goes on after `NXDOMAIN` (`verified.md` point 1). Hubble is off, the operator runs once, a changed value rolls the pods with the apply, and a failed install or upgrade is rolled back (`atomic`), so a retry starts clean. The plan parses the render and admits only the pinned digests of the mirror, at least one image. A teardown leaves Cilium in place, like ESO, until the cluster goes: its CNI plugin stays in each node's chain and needs the agent while later units delete pods.
- Base policies of the host namespaces come from the host chart and from the Zentrale release (P `templates/grundlage-netz.yaml`). The `apiPeers` CronJob of P (`templates/api-peers.yaml`) is gone: the layer forbids endpoint patching (L `host-prerequisites.md` §2.3), `host.apiServerEgress: cniEntity` needs no addresses, and the one pod of the Zentrale release that calls the API server, the Job `forgejo-admin`, reaches it by a `CiliumNetworkPolicy` with `toEntities: [kube-apiserver]`, the form of the Cilium probe (`infra/cell-addons/probe/api.yaml`).
- Argo CD controller egress (Z9): a rule to pods `app=vcluster` on TCP 8443 in namespaces carrying `<labelPrefix>/stream` is added to the policy in P `main.tf` lines 456 to 470; the vCluster chart's Service maps port 443 to `targetPort: 8443` (`chart/templates/service.yaml` at `v0.37.7`).
- The identity host is Keycloak's own Service name, `keycloak.zentrale.svc.cluster.local` on port 8443, which the cluster's DNS resolves without a rewrite, so control planes reach Keycloak at its pod address after DNAT and the layer's `identity.podSelector` rule matches; the certificate carries that name. No CoreDNS rewrite for the identity host is built: `infra/installationen/check.py` refuses any other `spec.eintritt.identityHost` *(shortcut: replace when a rewrite of another name is built in `infra/cell`)*. A person's machine maps both `127.0.0.1` and `::1` to that name (4.4).

### 4.3 Storage and snapshots

- `infra/cell/speicher.tf`: `sidecars.snapshotter.forceEnable = true` (P line 234); `ec2:CreateSnapshot`, `ec2:DeleteSnapshot` and `ec2:CreateTags` on `snapshot/*`, limited by the installation tag, in `aws_iam_policy.ebs_boundary` (H19); `ec2:CreateSnapshot` also on the installation's volumes, and `ec2:CreateVolume` from the installation's snapshots, because both calls are authorized on both resources and the second is the restore; a boundary grants nothing, and AWS's driver policy allows `ec2:CreateVolume` only from snapshots tagged `ebs.csi.aws.com/cluster`, which DLM's are not, so the role's own policy `ebs_restore` grants it from the installation's snapshots (B1) *(proposal: the conditions are not yet proven against AWS)*.
- Host chart: `StorageClass` `gp3-retain` (`Retain`, `WaitForFirstConsumer`, gp3, encrypted, `kmsKeyId` = `ebs_kms_key_arn`, expansion on) is `storage.controlPlaneClass` also on a probe, because restore is part of the proof (H20); `VolumeSnapshotClass` `ebs-delete` (`driver: ebs.csi.aws.com`, `deletionPolicy: Delete`) is `storage.volumeSnapshotClass`. A probe's teardown deletes its retained volumes by the listed step (pattern P `ausserhalb-iac.md` line 49).

### 4.4 Entry (host chart; `infra/cell` for the names) *(O5)*

- Not built: a root `infra/eintritt`, a load balancer, the AWS Load Balancer Controller, a Route 53 zone of any kind.
- Host chart: Gateway API experimental-channel CRDs v1.7.0 (2026-10-29, kubernetes-sigs; `TLSRoute` v1 is GA since v1.5.0, <https://gateway-api.sigs.k8s.io/reference/api-types/tlsroute/>) (H17); agentgateway v1.7.0 with `GatewayClass` `agentgateway` and Gateway `entry` (listener `TLS`, `tls.mode: Passthrough`, hostname `*.<domain>`, `allowedRoutes.namespaces` by selector on `<labelPrefix>/stream`), its Service of type `ClusterIP`, set by an `AgentgatewayParameters` object (`agentgateway.dev/v1alpha1`, `spec.service.spec.type: ClusterIP`) that the Gateway names in `spec.infrastructure.parametersRef`; the default is `LoadBalancer` (<https://agentgateway.dev/docs/kubernetes/latest/documentation/setup/customize/configs/>) (H18). The same object pins the proxy image by digest from the mirror and sets two replicas, a zone spread and a disruption budget. The controller is an Application of the project's OCI chart from the mirror, its image pinned by digest with the registry set explicitly; the controller writes the `GatewayClass` `agentgateway` itself (one writer), so the host chart does not. The CRDs are files of the host chart, so they sync with the objects of their kinds and come first (4.0): agentgateway's as the render of its chart `agentgateway-crds` v1.7.0 (`vorlagen/agentgateway/crds.yaml`), Gateway API's as the release's `experimental-install.yaml` (`vorlagen/gateway-api/crds.yaml`). `agentgateway-system` enforces Pod Security `restricted`: the proxy binds port 443 through the sysctl `net.ipv4.ip_unprivileged_port_start`, which restricted admits, and both pods get the seccomp profile `RuntimeDefault`. Its network policies: nothing reaches a pod of the namespace from another pod (people come by port-forward); the controller reaches the API server and DNS and admits the proxies on 9978; the proxy reaches the controller, DNS and pods `app=vcluster` on 8443 in the namespaces with `<labelPrefix>/stream`. The controller makes the certificate of its own channel to the proxies; the entry holds no certificate, because it passes TLS through.
- Names: `spec.eintritt.domain` is a name from the input file that no resolver has to answer. No zone and no CoreDNS rewrite holds it: no component of the layer resolves these names inside the cluster (`verified.md` point 4), and a client sends the name as the TLS server name. The identity service is not routed through the entry: everyone reaches it at `https://<identity host>:8443`, and for the first proof the identity host is the Service's own cluster name, so pods need no rewrite either.
- People reach a Stream as they reach the host: the Session Manager tunnel to the private EKS endpoint (P `infra/tunnel.sh`), then `kubectl port-forward` to the entry Service and a kubeconfig whose `server` is the local port, whose `tls-server-name` is `<stream>.<domain>` and whose CA is the virtual cluster's own, because the entry passes TLS through by server name and the virtual API server ends it (agentgateway's documentation tests its passthrough listener the same way, <https://agentgateway.dev/docs/kubernetes/latest/documentation/setup/listeners/https/>). For the login, a second port-forward to the identity Service on local port 8443 and a hosts entry for the identity host, so that the issuer name in a token is the name the person's machine reaches. Both are listed hand steps with their exact commands.
- Later, when someone needs reach without a tunnel: an internal load balancer and a private zone.

### 4.5 Trust root (host chart; `infra/spire/aws`)

Application `spire` of the hardened chart: trust domain from `spec.trustDomain`, server 1 replica with `sqlite3` on a `gp3-retain` PVC and `disk` key manager *(decision 4)*, agent with `rebootstrap_mode = "never"` (C1; the chart's default is `always`, so `spire-agent.rebootstrapMode: never` is set), CSI driver 0.3.0 (C2; 0.4.0 is dated 2026-11-24, too young), controller manager 0.8.1 (C3), bundle ConfigMap `spire/spire-bundle`. The chart's hooks are off and its CRDs are a file of the host chart (`vorlagen/spire/crds.yaml`, the render of `spire-crds` 0.6.1), so the Application needs no second chart and no hook image. `infra/spire/aws` writes nothing for an installation with `spec.spireSchluessel: disk`; with decision 4 replicated it grants the server's Pod Identity role the `aws_kms` key manager's KMS actions on keys tagged with the installation, and `spireSchluessel` gains the value `kms`. Outputs: `trust_domain`, `bundle_configmap`.

### 4.6 Delivery (`infra/cell-addons`, `infra/argocd`)

- Argo CD 3.6.1, the layer's tested version (Z7; 3.6 is tested on Kubernetes 1.34 to 1.37, <https://argo-cd.readthedocs.io/en/stable/operator-manual/tested-kubernetes-versions/>), in `infra/argocd/runtime.json` and `images.txt` (the upstream index, by digest) with its argo-helm chart 10.18.0. ESO to 2.15.0 (only the current minor is supported, <https://external-secrets.io/latest/introduction/stability-support/>).
- `rechte.json` `clusterRules` and the AppProject whitelists gain the layer's kinds (Z8): `secrets`, `pods`, `priorityclasses`, `flowschemas`, `prioritylevelconfigurations`, `validatingadmissionpolicies`, `validatingadmissionpolicybindings`, `nodepools`, `clusterspiffeids`, `tlsroutes`, `volumesnapshots`, `ciliumnetworkpolicies`, `appprojects`, `applicationsets`, `prometheusrules`, with `delete` where the layer prunes (list: L `deploy/throwaway-host/templates/argocd.yaml` lines 55 to 104). `rechte.json` becomes this repository's own source; its test derives it from the rendered host chart and the layer's list instead of F `blaupause/cells/<cell>/` (P `infra/cell-addons/README.md`).
- Application `installation`: sources are the layer's installation chart from `oci://<ecr>/spiegel/…` at the ring pin, and the declaration repository as `$values` for `installation.yaml`; `count` waits until `installation.yaml` is on `main` (as P does with `argocd_crds_bereit`).
- ESO generator `ECRAuthorizationToken` and ExternalSecrets `spiegel-repo-creds` and `paket-repo-creds` in `argocd` are written here (2.2 item 6), together with the AppProject `default` and the Application `host`: three Helm releases of the one-template chart `infra/cell-addons/objects/`, so that each object is applied in the same apply as its CRD and the Application `host` is removed first on a teardown. `infra/cell-addons/rechte_test.py` fails when a kind of the host chart's committed render or of the layer's list is missing from `rechte.json`.
- The Helm provider of `infra/cell-addons` pulls its charts from the installation's registry with its own login: the provider's `registries` argument, fed at every plan and apply from an ephemeral `aws_ecr_authorization_token` of the run's AWS credentials, so the token never enters state or plan (2.2 item 11) and the machine's Docker login is never used. `registry_config_path` with a credential helper does not work: hashicorp/helm 3.3.0 builds its registry client with `registry.NewClient()` and no credentials file (`helm/provider.go` line 608), so Helm 3.20.2 reads only `$HELM_CONFIG_HOME/registry/config.json` and then the Docker config (`pkg/registry/client.go` lines 105 to 145). Helm saves the login in its credentials file or, when that file names no registry, in the machine's keychain (`Login`, line 336; oras-go 2.6.0 `DetectDefaultNativeStore`); the unit therefore sets `HELM_CONFIG_HOME` inside its data directory and writes that file with one empty entry for the registry's host before each run. `infra/helm_registry_test.py` holds every root that pulls an OCI chart to this.

### 4.7 Identity (`infra/zentrale/wurzel`, `infra/zentrale/keycloak`)

- Keycloak 26.8.2 (2026-11-05; the layer's tried version, Z1), 2 replicas, `KC_CACHE=ispn` with the default `jdbc-ping` stack, database on RDS *(decision 5)*, `KC_HOSTNAME=https://<identity host>:8443` from `spec.eintritt.identityHost` (the Service name, 4.2), certificate from the installation's own CA through cert-manager (6.8). No service account token in the Keycloak pod (`automountServiceAccountToken: false`): on EKS the cluster's issuer is the public `https://oidc.eks.<region>.amazonaws.com/id/<id>`, whose discovery and keys need no token, and Keycloak 26.8.2 sends its mounted token to the issuer whenever the token's issuer is the configured one (`services/src/main/java/org/keycloak/broker/kubernetes/KubernetesJwksEndpointLoader.java` and `KubernetesUtils.getServiceAccountToken` at tag `26.8.2`), which that endpoint refuses (<https://github.com/keycloak/keycloak/issues/54193>, open, reported against 26.8.1); without a token file it sends none. Keycloak reaches the issuer through the NAT instance on 443. Checked live in A5's proof (section 9): the controller's `client_assertion` gets a token; if Keycloak still cannot load the keys, the fallback is an identity provider of type `oidc` with the issuer's `jwks_uri` (`keycloak_oidc_identity_provider`), with the client bound to it the same way.
- Realm name from `spec.identity.realm`, not the fixed `fabrik` (P `keycloak/main.tf` line 155).
- The realm root `infra/zentrale/keycloak` is its own root with its own state, applied after `infra/zentrale/wurzel`. It adopts the realm the chart imports and provides exactly this: the group tree of `spec.identity.groupScheme` for the Streams of `spec.identity.streams` with the roles `admin` and `gitops` (Z2; memberships are set by a realm admin); the identity provider `host-kubernetes` (type `kubernetes`, issuer = the cluster's service account issuer, the same value as `oidc_issuer_url` of `infra/cell`, read from the EKS API); the client `spec.identity.controllerClientId` with authenticator `federated-jwt` bound to that provider and to the subject `system:serviceaccount:<spec.workspaces.controller.namespace>:<serviceAccount>`, full scope off, default scopes exactly `basic` and `roles`, a write-only random client secret Keycloak never asks for (so the provider stores none in state), with the optional scope `kc-admin-api` carrying `realm-management` `manage-clients` and `manage-identity-providers` and nothing wider (L `SPEC.md` §7.1); the realm attribute `allowedProtocolMapperTypesForClientAdministrators = oidc-audience-mapper,oidc-group-membership-mapper,oidc-hardcoded-claim-mapper`, without which Keycloak 26.8.2 refuses the controller, a client administrator without `manage-realm`, every write of the mappers of `stream-<name>-login` (`ProtocolMappersResource.requireManageProtocolMappers`, `Constants.ALLOWED_PROTOCOL_MAPPER_TYPES_FOR_CLIENT_ADMINISTRATORS` at tag `26.8.2`; found live by the layer's builder); the group `/forgejo` (the client `forgejo` and its mapper `group_paths` stay the chart's realm import's, since the provider's client data source would read the client's secret into state); in an installation with an end only, the synthetic user `spec.identity.probeUser` (never a real person), whose password Secrets Manager draws during the apply and which is written write-only to the entry `fabrik/<factory>/<installation>/zentrale/probe-user` and from there to Keycloak, never to state or the repository. The root reaches Keycloak only through the port-forward and `infra/zentrale/wurzel/keycloak_proxy.py`, so it is the second step of the rollout: its unit runs only with `KEYCLOAK_PROXY` set, and every teardown runs it (section 9).
- **Contract with the layer for a person's login** (decided by the layer's builder, 2026-11-24): the layer's controller creates and removes one login client per Stream itself, `stream-<name>-login` (public, code flow with PKCE), with its audience, group and `human` mappers. The realm root therefore provides no login client and no group mapper; `spec.identity.groupClaim` is only passed on to `installation.yaml`. The check of a person's login in the live proof belongs to A6.
- Outputs: `issuer`, `admin_url`, `realm` (Z3), `issuer_ca_pem` (the public CA of the certificate, for A6), `probe_user` (name and secret entry, never a value).

### 4.8 Git (`infra/zentrale/wurzel`; hand step `forgejo-bootstrap`)

- Forgejo 15.0.11 (2.2 item 14: the newest release of the LTS line that is 7 days old; 15.0.12 follows by a new digest from 2026-11-25 19:28 UTC); its login source maps the Keycloak group `/forgejo` (claim `group_paths`) to the team `deklaration` of the declaration repository's organisation; `forgejoWebhookHosts` is the host of the layer's controller Service, `workspace-controller.<spec.workspaces.controller.namespace>.svc.cluster.local` (Z6); database on RDS. Its login source reads Keycloak's discovery under the identity host, the Service name (4.2).
- The listed bootstrap step (P `infra/forgejo-bau/bootstrap.py`; for a manifest with `spec.git` it writes only this) creates the organisation and the private repository named by `spec.git.declarationRepo` (`<owner>/<repository>`), seeds `main` with the layer's empty `tombstones.yaml` (`schema: workspaces/v1`, `tombstones: []`) while no rule exists, then locks it: no direct push, admins included, and the required status `<statusContext>/check` once `main` holds `installation.yaml` (before that no controller runs to write it, so the first pull request, `installation.yaml` from #7, merges by a member of the team `deklaration`, and the next run of the step adds the requirement). It creates the team `deklaration` (write on code and pull requests of that repository only), the technical account `argocd-deklaration` with read on that repository only and a token of scope `read:repository`, put into the container `fabrik/<factory>/<installation>/argocd/argocd-deklaration` of `infra/external-secrets`, which the release `zentrale` brings to Argo CD as the repository Secret `argocd/deklaration-repo` through External Secrets; and the push, pull-request and review webhook to `http://workspace-controller.<controller namespace>.svc.cluster.local:8080/webhooks/git` (the Service, port and path of the layer's chart and controller; plain HTTP inside the cluster, authenticated by the HMAC signature) with the HMAC key read from Secrets Manager (6.8), where `infra/external-secrets` generated it under `fabrik/<factory>/<installation>/<controller namespace>/<webhookSecretName>` (key `current`). A missing container, a refused call or an unreadable value fails the step; a rerun repairs a public repository and a webhook with other events or content type. The controller's own Git access (reading the repository, writing statuses) is U24 and comes with the layer (#7); this step makes no token for it.
- Outputs: `api_url`, `declaration_repo_url`.

### 4.9 Registry and mirror list (`infra/spiegel/images.txt`, `infra/cell`)

Added by digest (Z10): vCluster chart and images 0.37.7 (the layer's pin), `ghcr.io/loft-sh/kubernetes` v1.36.6 and v1.35.10, coredns 1.15.0, the layer's installation and boundary charts and controller image, Cilium 1.20.5, Gateway API CRDs v1.7.0, agentgateway v1.7.0, SPIRE 1.16.0 with the `spire` chart 0.31.0, spiffe-csi-driver 0.3.0, spire-controller-manager 0.8.1, Argo CD 3.6.1, ESO 2.15.0, Keycloak 26.8.2, Forgejo 15.0.12, Prometheus Operator CRDs. ECR prefix `paket/` for the host chart in `infra/cell/spiegel.tf`: the repository `paket/host-chart`, with immutable tags and the history rule of the mirror repositories.

**An installation owns its registry under its own path** (owner, 2026-11-24). `spec.registry.pfad` is a real prefix, for example `<installation>/`: with `art: eigen`, `infra/cell` creates every repository as `<pfad>spiegel/…` and `<pfad>paket/…`, and its output `registry` is the base `<account>.dkr.ecr.<region>.amazonaws.com/<pfad without the last slash>` that every image and chart reference starts with (`make spiegel`, the roots after `infra/cell`, the host chart, the ECR pull policies of `infra/external-secrets`). In an account whose account-wide objects belong to another repository (`kontoObjekte: vorhanden`), `art: eigen` with an empty `pfad` is refused, by `infra/installationen/check.py` and by a precondition of `infra/cell`: its `spiegel/*` would collide with the repositories of the other installations there; only an account file that says `eigen` admits an empty path. A throw-away rebuild (`wiederaufbauVon`) has no `registry` and takes its owner's path. The repositories are the installation's own, not state and not keys, and carry no `prevent_destroy`: a line retired from `infra/spiegel/images.txt` is an ordinary plan and apply that deletes its repository. An installation with an end deletes them with their images (`force_delete`), also at its teardown; for a permanent one AWS refuses to delete a repository that still holds images, so a person deletes those images deliberately before the apply (`tools/ausrollen/ausserhalb-iac.md`, A1 step 8).

### 4.10 Metrics (host chart)

Prometheus Operator CRDs (`PrometheusRule` only; the file of prometheus-operator v0.95.2 under `vorlagen/observability/`), and a sync of `PrometheusRule` objects into the Mimir ruler by Grafana Alloy's `mimir.rules.kubernetes` component (generally available; Alloy v1.22.0 of 2026-11-13, Grafana Labs; <https://grafana.com/docs/alloy/latest/reference/components/mimir/mimir.rules.kubernetes/>) (H23, C7). Output `metrics_query_url` = Mimir's Prometheus-compatible query base: the prefix `/prometheus` is Mimir's default, and a query needs the header `X-Scope-OrgID` unless multi-tenancy is off (<https://grafana.com/docs/mimir/latest/references/http-api/>) (C6).

### 4.11 The core, when declared *(decision 6)*

Host chart `core.enabled`: the core gateway as the layer specifies it, with no product chosen by this repository (6.11); the kernel from K `kernel/deploy` packaged into `spiegel/`, its database on RDS with `sslmode=verify-full` and the RDS CA bundle, blobs in an S3 bucket of `infra/datenbank` (K values `blobs`, N52d) (C5, C8). Outputs: the `core.*` keys of section 5.

### 4.12 Inputs

New or changed keys of the installation manifest (today `infra/zellen/<cell>.yaml` with `cell.schema.json`; directory and schema renamed by decision 8). Each key enters the schema with type, pattern and `x-wirkung` like the existing keys; `infra/zellen/check.py` lints them offline.

| Key | Type | Read by |
|---|---|---|
| `spec.kubernetes.minor` | enum `1.34`, `1.35`, `1.36` | `infra/cell` |
| `spec.kubernetes.addons.<add-on>`, `spec.kubernetes.nodeRelease` | required; `v<x.y.z>-eksbuild.<n>` for `vpcCni`, `kubeProxy`, `coredns`, `podIdentity`, `ebsCsi`, `snapshotController`, `certManager`; `<Kubernetes version>-<date>` of the minor | `infra/cell` |
| `spec.kontoObjekte` (account file) | enum `eigen`, `vorhanden` *(proposal)*; required, no default: an account file without it stops every run. With `vorhanden` the account-wide objects belong to another repository: the units `infra/konto` and `ledger/aws` are excluded from every run, `infra/cell` makes no cost bucket and no cost report (`kosten.tf`), and the file carries the state bucket, the region and `kapazitaet` but no `kontoweiteInstallation`, `scad`, `budgetDeckel`, `costAllocationTags` or `loeschschutzAufgehoben`; `infra/konto` and `ledger/aws` also refuse such an account by their own validation, outside `run --all` too | `infra/root.hcl`, `infra/konto`, `ledger/aws`, `infra/cell`, `infra/konten/check.py` |
| `spec.registry.pfad` | prefix, empty or segments of `[a-z0-9]+` joined by single `.`, `_` or `-`, each ending in `/` (ECR's rule); not empty for `art: eigen` unless the account file says `eigen` (4.9); a throw-away rebuild takes its owner's | `infra/cell`, `infra/cell-addons`, `infra/zentrale/wurzel`, `infra/external-secrets` |
| `spec.zugang.breakGlassRole` | IAM role ARN, optional | `infra/cell` |
| `spec.knoten.steuerung`, `.shared`, `.podPidsLimit` | `{typ, min, max}`; `{limits: {cpu, memory}}`; integer 1 to 4096 | `infra/cell`, host chart |
| `spec.host.chart` | `{version, digest}` | `infra/cell-addons` |
| `spec.netz.cni` | enum `chained`, `eni`, null; absent or null is `chained`, `eni` is refused (4.2) | `infra/cell-addons` |
| `spec.eintritt` | `{domain, identityHost}`; `identityHost` must be `keycloak.zentrale.svc.cluster.local` (4.2), `domain` names the entry's listener (4.4) and needs no resolver | Keycloak, host chart |
| `spec.datenbank` | `{klasse, version, speicherGb, sicherungTage (default 7, 1 to 35), endpunkt}`; RDS single-AZ is the only kind built, so there is no `art` and no `multiAz`; `endpunkt`, optional, is the identifier `<installation>-zentrale-<YYYYMMDDHHMM>` of an instance restored to a point in time, which `infra/zentrale/wurzel` reads instead of `<installation>-zentrale` (6.7) | `infra/datenbank`, `infra/zentrale/wurzel` *(decision 5)* |
| `spec.identity` | `{realm, groupClaim, groupScheme, controllerClientId, streams, probeUser: {name, groups} (installation with an end only)}` | `infra/zentrale/keycloak`, `infra/zentrale/wurzel` (`realm`) |
| `spec.git` | `{declarationRepo, statusContext}` (the webhook address follows from `spec.workspaces.controller.namespace`, 4.8) | bootstrap step, `infra/zentrale/wurzel`, `infra/installation` |
| `spec.workspaces` | `{labelPrefix, controller: {namespace, serviceAccount, webhookSecretName}, catalogSources, modelTokensPerDay, capacity, sizes, rings, dataClasses, hostedModelClearance, declassifications, snapshots, runtimesAllowed}` | `infra/installation` (passed through, checked against the layer's schema); `labelPrefix` also `infra/cell` (label and taint of the pool `steuerung`) |
| `spec.core` | optional `{kernelAudience, kernelPath, controllerPath, usageKinds, tokenProxyPath}` | `infra/installation`, host chart |
| `spec.trustDomain` | pattern widened to a DNS name; the `<typ>.fabrik` suffix (P `README.md` line 154) stays only for Cell-model inputs | `infra/spire/aws`, host chart |
| `spec.factory` | pattern narrowed to the layer's 1 to 30 characters | all |

## 5. The output: `installation.yaml`

One generator: the output-only root `infra/installation`. Its `dependency` blocks read the other roots' outputs; its output `installation_yaml` is `yamlencode` of `{schema: workspaces/v1, installation: {…}}`; it writes no resource. Drift: an input or root output change shows as a changed output in `make ausrollen-plan`, and the read-only check `make installation-diff INSTALLATION=<name>` compares that output with `installation.yaml` on `main` of the declaration repository and exits 1 on any difference. Offline, the output is validated against the layer's `schemas/installation.schema.json` at the pinned layer version (an input lint).

| Key | Source |
|---|---|
| `name` | input: installation name |
| `factory` | input `spec.factory` |
| `modelTokensPerDay`, `capacity`, `sizes`, `dataClasses`, `hostedModelClearance`, `declassifications`, `snapshots`, `labelPrefix` | input `spec.workspaces` |
| `rings` | input `spec.workspaces.rings` (ring number to versions); refs and digests computed from `images.txt` and `registry` |
| `identity.issuer`, `adminUrl` | outputs of `infra/zentrale/keycloak` |
| the issuer's CA | output `issuer_ca_pem` of `infra/zentrale/keycloak`; the layer's schema has no key for it yet (section 12), so it is left out until the layer has the field |
| `identity.service`, `port`, `podSelector` | fixed: `zentrale/keycloak`, 8443, `app.kubernetes.io/name: keycloak` (P `templates/keycloak.yaml` lines 120 to 124) |
| `identity.groupClaim`, `groupScheme` | input `spec.identity` |
| `identity.tokenProxyPath` | input `spec.core.tokenProxyPath`, else fixed `/identity/token` *(proposal; the layer's schema requires the key also in standalone)* |
| `identity.workloadSubject`, `egressCidrs` | omitted |
| `git.declarationRepo`, `apiUrl` | outputs of `infra/zentrale/wurzel` |
| `git.provider` | fixed `forgejo` |
| `git.statusContext` | input `spec.git.statusContext` |
| `delivery.namespace`, `podSelector` | fixed `argocd`, `app.kubernetes.io/name: argocd-application-controller` |
| `delivery.catalogSources` | input |
| `controller.*` | input `spec.workspaces.controller`; `identityClientId` = `spec.identity.controllerClientId` |
| `registry.url` | output `registry` of `infra/cell` + `/spiegel` |
| `core.*` | outputs of 4.5 and 4.11, input `spec.core`; omitted when `spec.core` is absent |
| `entry.gateway`, `dataPlaneNamespace`, `podSelector` | fixed names of the host chart: `agentgateway-system/entry`, `agentgateway-system`, the proxy's pod labels |
| `entry.domain` | input `spec.eintritt.domain` |
| `host.apiServerEgress`, `cniPolicyKind` | fixed `cniEntity`, `CiliumNetworkPolicy` *(decision 2)* |
| `host.apiServerCidrs`, `apiServerPort` | omitted; outputs `private_subnet_cidrs` and 443 exist for `cidrs` mode if the entity rule fails (section 9) |
| `host.dns` | fixed `kube-system`, `k8s-app: kube-dns`, 53 |
| `storage.*` | fixed `gp3-retain`, `ebs-delete` |
| `pools.controlPlane.nodeSelector` | output `steuerung_selector` |
| `pools.shared.nodeSelector` | fixed `<labelPrefix>/pool: shared` |
| `pools.own` | fixed `karpenter`, `default`, `sandboxed` |
| `runtimes` | `sandboxed` fixed `kata-clh-runtime-rs`; `allowed` from input |

**The declaration repository** is created by the bootstrap step (4.8). Its first commit, written by the bootstrap step, is `tombstones.yaml` with an empty list; `installation.yaml` (the generator's output) follows as the first pull request, merged by review before the controller runs (4.8; the layer's `check` admits an empty base, L `SPEC.md` §4.6); `streams/` starts as an empty tree. Every later change of `installation.yaml` is a pull request of Risk Class 3 (L D21), opened from the generator's output.

## 6. Part B: the base services for production

### 6.1 Identity (Keycloak)
- **Today:** 26.8.1, 1 replica, `Recreate`, `KC_CACHE=local`; CNPG database; self-signed in-cluster CA; secrets from a pre-install hook, never rotated (gap part 5).
- **Target and solution:** the vendor's single-cluster setup: `ispn` cache with the default `jdbc-ping` discovery, at least as many replicas as zones (two), topology spread across zones, a PodDisruptionBudget of 1 (<https://www.keycloak.org/high-availability/single-cluster/concepts>, <https://www.keycloak.org/server/caching>, which calls `local` "only for development and testing").
- **Availability:** two pods, spread over zones as a preference (`ScheduleAnyway`), so a host with one zone or one or two nodes still runs both; the spread takes effect once the node groups span zones, and today's host has one; the database is single-AZ *(decision 4)*, so a zone loss of the database is a restore, not a failover.
- **Data:** database `keycloak` on RDS; realm config is code in `infra/zentrale/keycloak`.
- **Backup and restore:** RDS automated backups (6.7); the drill restores RDS to a point in time into a new instance, switches the endpoint input, and shows a login and the controller's client assertion working.
- **Secrets:** DB login from the RDS-managed master secret is not used by apps; each app gets its own role whose password ESO generates (6.8); the bootstrap admin is generated by ESO and pushed to Secrets Manager, which replaces hand step 7 of P `ausserhalb-iac.md` (A′); rotation as in 6.8.
- **Upgrade:** new digest in `images.txt` and the release values; a patch release rolls without downtime; any other version change runs with all pods replaced, a short login outage (<https://www.keycloak.org/server/update-compatibility>).
- **Exposure:** `https://<identity host>:8443` at its Service name inside the cluster (4.2), admitted by the release's NetworkPolicy `zentrale-keycloak` in every installation only from the namespace `zentrale`, Argo CD, the controller's namespace and the vCluster pods of namespaces labelled `<labelPrefix>/stream`; a Stream's workload has no path (4.7); certificate from the installation's own CA for the Service name, which is the identity host; people by port-forward (O5).
- **Layer contract:** discovery over verified HTTPS from control planes (4.2, the Service name), audience-scoped tokens, RFC 7523 client assertions, the controller's admin path (4.7).
- **Open:** U5 on 26.8.2 against a real virtual cluster's key set (section 9 step 9).

### 6.2 Git (Forgejo)
- **Today:** 15.0.10, 1 replica, PVC `forgejo-data` 5 GiB + CNPG database; hourly DLM snapshots; dump CronJobs outside the package (gap part 5).
- **Target and solution:** single replica: Forgejo says it "is not HA-ready yet" (<https://code.forgejo.org/forgejo-helm/forgejo-helm/src/branch/main/docs/ha-setup.md>). Backup as the vendor describes: database with its native tool, the data directory, and the secrets of `app.ini` (<https://forgejo.org/docs/latest/admin/setup/backup/>); `forgejo dump` is not used for restore, its SQL re-import has known bugs (<https://forgejo.org/docs/latest/admin/upgrade/>).
- **Availability:** one pod; an outage stops declaration changes and syncs only (L `SPEC.md` §10.2).
- **Data:** repositories on `forgejo-data` (class `gp3`: `Retain` in a permanent installation, `Delete` in one with an end), database `forgejo` on RDS.
- **Backup and restore:** DLM policy hourly, 48 kept, enabled in every installation, a probe too (`infra/forgejo-sicherung`, release 1's DLM pattern without the bucket, the dump jobs' roles and the readback marker): it targets the attached volume of the claim, found by the EBS CSI tags `kubernetes.io/created-for/pvc/name = forgejo-data` and its namespace and cluster, through a tag of its own, so a restored volume takes over at the next apply; each snapshot carries `kubernetes.io/created-for/pvc/name = forgejo-data` and the installation's tags; a probe's teardown deletes them by a listed step, because DLM keeps them when the policy goes. RDS point in time to the snapshot's start time; the two are no atomic copy (section 7). The steps: `tools/ausrollen/ausserhalb-iac.md`, B1. Drill: new PVC from a snapshot, RDS restored to the same minute, Forgejo started, `forgejo doctor check --all` clean and the declaration repository's `main` at the expected commit.
- **Secrets:** `SECRET_KEY`, `INTERNAL_TOKEN`, `JWT_SECRET` generated once by ESO, pushed to Secrets Manager, mounted by `*_URI` file references as today; `INTERNAL_TOKEN` and `JWT_SECRET` rotate as in 6.8, `SECRET_KEY` never: "If you lose it, the data encrypted by it (like 2FA secret) can't be decrypted anymore" (Forgejo 15.0.11 `custom/conf/app.example.ini`), and Forgejo has no re-encryption.
- **Upgrade:** LTS patch by digest; a line change (15 to a later LTS) after a drill on a probe.
- **Exposure:** in-cluster HTTPS; people reach it through the entry with a `TLSRoute` `git` *(proposal)*.
- **Layer contract:** HTTPS with OIDC login, branch protection with the required status, HMAC webhooks to the controller's host, status writes with identity-service tokens (U24).
- **Open:** U24 on the pinned Forgejo 15.0.11, and again on 15.0.12 once that is pinned (section 9 step 8).

### 6.3 Delivery (Argo CD)
- **Today:** Argo CD Core 3.5.6, chart defaults, one Redis, no server or Dex.
- **Target and solution:** Argo CD 3.6.1 core install, non-HA *(decision 4)*; the HA manifests need three nodes for anti-affinity (<https://argo-cd.readthedocs.io/en/stable/operator-manual/high_availability/>).
- **Availability:** one controller; an outage stops changes of rendered objects only.
- **Data:** none of its own: every Application, AppProject and repo-creds object is written by `infra/cell-addons` or by the layer from Git; Redis is a cache.
- **Backup and restore:** none needed beyond Git and OpenTofu; restore is `make ausrollen` of `infra/cell-addons`. `argocd admin export` (<https://argo-cd.readthedocs.io/en/stable/operator-manual/disaster_recovery/>) is kept as a read-only record before upgrades.
- **Secrets:** no admin account; ECR creds by ESO generator (12-hour tokens, refreshed); Forgejo read credentials for the declaration repository by ESO from Secrets Manager, rotated by the Forgejo bootstrap (6.8).
- **Upgrade:** pin in `runtime.json` and chart; minor upgrades follow the layer's tested version.
- **Exposure:** none outside the cluster.
- **Layer contract:** Matrix of two Git generators with `pathParamPrefix`, Go templates with `templatePatch`, multi-source, `PreSync`, non-cascading deletion, RBAC for the layer's kinds (4.6); U11 and U17 are proven by the layer on 3.6.1.
- **Open:** the controller's memory ceiling with many Streams (L U14).

### 6.4 Registry (ECR)
- **Today:** ECR `spiegel/*`, immutable tags, scan on push; filled by `make spiegel` (a script outside IaC).
- **Target and solution:** the same, plus `paket/` for the host chart; copy by digest with `crane` v0.22.1 (google/go-containerregistry, 2026-09-04, <https://github.com/google/go-containerregistry/releases>) pinned by checksum in this repository.
- **Availability and data:** AWS-managed; the repositories of a throw-away installation go with its teardown, those of a permanent one stay (4.9).
- **Backup:** none; every artifact is re-copied from upstream by its pin.
- **Secrets:** IAM only; node role pulls; Argo CD by ESO token.
- **Upgrade:** a new pin line and `make spiegel`.
- **Exposure:** through the NAT instance or the S3 gateway endpoint; no path from Stream workloads (layer default-deny).
- **Layer contract:** OCI v2, pulls by digest from nodes, charts and images mirrored (L `SPEC.md` §7.4).
- **Open:** the copy stays a hand step until a declarative catalog exists (P `ausserhalb-iac.md` line 30).

### 6.5 Trust root (SPIRE)
- **Today:** 1.15.4, one server, sqlite and `disk` keys on a 1 GiB PVC, no backup, no controller manager, CSI 0.2.13.
- **Target and solution:** the project's chart `spire` 0.31.0 (2026-11-16, <https://github.com/spiffe/helm-charts-hardened/releases>) with server 1.16.0 (2026-11-05), controller manager 0.8.1, CSI driver 0.3.0. The chart states that more than one server needs an external database; all servers share one datastore and keys can live in AWS KMS (<https://spiffe.io/docs/latest/planning/scaling_spire/>, <https://raw.githubusercontent.com/spiffe/spire/main/doc/plugin_server_keymanager_aws_kms.md>).
- **Availability:** one server *(decision 4)*; issued SVIDs stay valid until expiry (default X.509 SVID TTL 1 h, CA TTL 24 h, <https://raw.githubusercontent.com/spiffe/spire/main/doc/spire_server.md>), so a restore must finish within the SVID TTL to avoid new-identity failures.
- **Data:** sqlite datastore and keys on `gp3-retain`, KMS-encrypted volume.
- **Backup and restore:** DLM hourly on the volume tagged `kubernetes.io/created-for/pvc/name = spire-data-spire-server-0`, 48 kept. Drill: delete the server pod and its PVC, create the PVC from the newest snapshot, start; the bundle in `spire/spire-bundle` keeps the same root, agents re-attest, a workload's SVID renews.
- **Secrets and rotation:** CA and JWT keys rotate by SPIRE itself on its TTLs; no seeder.
- **Upgrade:** server before agents, one minor at a time: "SPIRE Servers must be upgraded before SPIRE Agents, and is limited to a jump of at most one minor version" (<https://github.com/spiffe/spire/blob/v1.16.0/doc/upgrading.md>).
- **Exposure:** in-cluster only.
- **Layer contract:** U23: server, agent on every node, `csi.spiffe.io` ephemeral with plugin dir 0700, `ClusterSPIFFEID` reconciled.
- **Settled from the code, not yet run:** the `aws_kms` plugin takes Pod Identity credentials. Its docs name access keys and the EC2 role only, but it builds its client with the AWS SDK's default credential chain (`config.LoadDefaultConfig`, `pkg/server/plugin/keymanager/awskms/client.go` at `v1.16.0`), and that chain reads Pod Identity (<https://docs.aws.amazon.com/eks/latest/userguide/pod-id-minimum-sdk.html>). The chart sets it with `spire-server.keyManager.awsKMS` (`enabled`, `region`, `keyIdentifierValue`) and `keyManager.disk.enabled: false`. Matters only for decision 4 replicated; B2 confirms it then (`verified.md` point 6).

### 6.6 Entry gateway
- **Today:** none.
- **Target and solution:** agentgateway v1.7.0 (Linux Foundation; 2026-10-27, <https://github.com/agentgateway/agentgateway/releases>), TLS passthrough conformant (Gateway API conformance report v1.7.0, profile GATEWAY-TLS core: success, <https://gateway-api.sigs.k8s.io/implementations/>), as a ClusterIP Service inside the cluster (O5); no load balancer. Considered: Envoy Gateway v1.10.0 (2026-11-06, CNCF, <https://gateway.envoyproxy.io/docs/tasks/security/tls-passthrough/>), Istio 1.32.0, NGINX Gateway Fabric v2.9.1, Traefik v3.8.0, all conformant; Cilium's Gateway API needs kube-proxy replacement (<https://docs.cilium.io/en/stable/network/servicemesh/gateway-api/gateway-api/>), which chaining mode does not give.
- **Availability:** two proxy replicas across zones.
- **Data:** none.
- **Backup:** none; declared.
- **Secrets:** none; passthrough keeps TLS at the backends.
- **Upgrade:** controller and proxy by digest; Gateway API CRD upgrades before the controller.
- **Exposure:** inside the cluster only; people by the tunnel and port-forward (O5); `*.<domain>`.
- **Layer contract:** `Programmed=True`, listener TLS Passthrough on `*.<entry.domain>`, Stream namespaces allowed (U22); vCluster 0.37.7 renders `TLSRoute` under `gateway.networking.k8s.io/v1` (L `docs/probe-results/early-probe.md` row U22).
- **Open:** a Stream's API server sees the proxy's address, not the caller's; audit rests on the token's subject *(proposal)*.

### 6.7 Database
- **Today:** CNPG 1.30.1, one instance, DLM snapshots, nightly `pg_dump` outside the package.
- **Target and solution:** RDS for PostgreSQL single-AZ *(decision 5)*: automated backups `spec.datenbank.sicherungTage` (default 7) with point-in-time restore, deletion protection on, storage encrypted with the installation's key, minor version auto-upgrade in a window; Multi-AZ DB instance when decision 4 is replicated (<https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Concepts.MultiAZSingleStandby.html>).
- **Availability:** one instance; RDS replaces a failed host in the same zone.
- **Data:** one database and one owner role each: `keycloak`, `forgejo`, and `kern` (decision 6). The Job `datenbank-rollen` of the release `zentrale` writes the first two with `infra/datenbank/bootstrap.sql`, logged in as the RDS master through an ExternalSecret.
- **Backup and restore:** drill: restore to a point in time into a new instance `<installation>-zentrale-<minute>` in the same subnet group, security group and parameter group, with an RDS-managed master secret; set `spec.datenbank.endpunkt` to it, apply; apps reconnect. After the drill the endpoint input goes, the apps return to the instance of `infra/datenbank`, and the restored instance is deleted by its listed step after the owner's go. After a real restore the restored instance stays outside OpenTofu, which is a listed step until its adoption is decided (`tools/ausrollen/ausserhalb-iac.md`, B1).
- **Secrets:** master password managed by RDS in Secrets Manager, rotated every 7 days (<https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/rds-secrets-manager.html>), used only by the role bootstrap: its ExternalSecret and Job are pre-install and pre-upgrade hooks, so the Secret exists only while the Job runs; the role of `zentrale` reads the secret RDS tags with the instance's ARN. App role passwords come from the host chart's `Password` generators (6.8); the Job sets them on every install and upgrade, and a rotation (6.8) renames it, so it runs before Keycloak and Forgejo restart.
- **Upgrade:** minors managed; a major version is a blue-green or snapshot restore done as its own change: a changed major in `spec.datenbank.version` stops the plan.
- **Exposure:** private subnets, a security group allowing 5432 from the node security group only; TLS required (`rds.force_ssl=1`).
- **Layer contract:** none directly; the kernel needs TLS with `verify-full` (L `host-prerequisites.md` §2.7).
- **Open:** whether one shared instance is acceptable for core and Zentrale together (decision 4 note; the kernel may get its own instance in B6). `db.t4g.micro` can be ordered with PostgreSQL 18 in eu-central-1 *(decision 5)*: `aws rds describe-orderable-db-instance-options --engine postgres --db-instance-class db.t4g.micro --region eu-central-1` lists 18.1, 18.2, 18.3, 18.4 and 18.6 (and 17.9 to 17.11) on 2026-11-24; class and engine version are the inputs `spec.datenbank.klasse` and `spec.datenbank.version` (example 18.6).

### 6.8 Secrets, certificates and DNS
- **Secrets:** ESO 2.15.0 (external-secrets, <https://github.com/external-secrets/external-secrets/releases>). `Password` generators make every app password and Forgejo key once; `PushSecret` writes those a second consumer needs to Secrets Manager (<https://external-secrets.io/latest/provider/aws-secrets-manager/>). The controller's webhook HMAC secret `controller.webhookSecretName` is written write-only by `infra/external-secrets` (`erzeugen`, never in state), read into `controller.namespace` by the layer's `ExternalSecret`, and registered at Forgejo by the bootstrap step from Secrets Manager. Built in A5 for the Zentrale: the host chart (`vorlagen/external-secrets/namensraeume/zentrale.yaml`) holds one `Password` generator per Secret (`keycloak-db`, `forgejo-db`, `keycloak-bootstrap`, `forgejo-oidc`, `forgejo-security`; 43 letters and digits, so `jwt-secret` also reads as 32 bytes base64url), a `PushSecret` with `selector.generatorRef` and `updatePolicy: IfNotExists` that writes the values once into Secrets Manager (<https://external-secrets.io/latest/guides/pushsecrets/>; ESO 2.15.0 `apis/externalsecrets/v1alpha1/pushsecret_types.go`, `PushSecretSelector.GeneratorRef`), and an `ExternalSecret` that reads them back into the Secret the pods mount, so a rebuilt cluster gets the values its databases hold. The pre-install hook and its image `eigenbau/zentrale-bootstrap` are gone, and with them `sicherung-db`, which nothing read. The Forgejo administrator `bau-admin` and its token Secret come from the Job `forgejo-admin`, a script on the pinned Forgejo image (its CLI and curl, Forgejo 15.0.11 `Dockerfile.rootless`). Grafana's `secret_key` (`observability/grafana-encryption`) comes the same way from a `Password` generator (B3).
- **Rotation** (B3), every 90 days *(proposal, the layer's period, L `SPEC.md` §7.2)*, as listed steps with their commands (`tools/ausrollen/ausserhalb-iac.md`, issue #10). One rule for every secret, decided on 2026-11-25 for the layer's secrets: a new value replaces the old in Secrets Manager, the `ExternalSecret` reads it back (`external-secrets.io/force-sync`, else within its `refreshInterval` of 1 h), and the consumer restarts once; no overlap of two keys. The `PushSecret`s keep `IfNotExists` and never overwrite a rotated value (ESO 2.15.0 `providers/v1/aws/secretsmanager/secretsmanager.go`, `SecretExists` is a `GetSecretValue`). A new value comes from whoever can make it: Secrets Manager's `GetRandomPassword` for a password, Keycloak for its client secret, Forgejo for a token, OpenTofu's write-only value with a new `version` for an `erzeugen` entry. The restarts of the Zentrale are declared: the input `rotation` of `infra/zentrale/eingabe/<installation>.yaml` goes up by one, which renames the Job `datenbank-rollen` and changes an annotation of the Keycloak and Forgejo pod templates; Helm runs the pre-upgrade Job, which sets both role passwords from the new Secrets, before it rolls the two Deployments. Between the new value in the cluster and that apply, a pod that restarts on its own takes a password the database does not hold yet, so the step runs both at once. No controller for restarts is added: the annotation is enough. RDS rotates its master secret itself every 7 days; the Job reads it at each run.

| Secret | Maker | Store | Readers | Rotation trigger | Restarts |
|---|---|---|---|---|---|
| `zentrale/keycloak-db`, `zentrale/forgejo-db` (database role passwords) | `Password` generator once; then `GetRandomPassword` | Secrets Manager, Secret by `ExternalSecret` | Keycloak or Forgejo; Job `datenbank-rollen` sets the role | rotation step, `rotation` + 1 | Job `datenbank-rollen`, then Keycloak (one pod at a time) and Forgejo |
| `zentrale/forgejo-security` | `Password` generator once; then `GetRandomPassword` for `internal-token` and `jwt-secret`; `secret-key` never (6.2) | as above | Forgejo, Job `forgejo-admin` | as above | Forgejo |
| `zentrale/forgejo-oidc` | `Password` generator once; then Keycloak (`POST .../clients/<id>/client-secret`) | as above, and Keycloak's client `forgejo` | Keycloak; Forgejo's login source, written by its init container at every start | as above | Forgejo |
| `zentrale/keycloak-bootstrap` | `Password` generator once; then `GetRandomPassword` as `AWSPENDING`, set in Keycloak by its admin API, then made `AWSCURRENT` | as above | the realm root (ephemeral, at each plan); Keycloak only at its first start | rotation step | none |
| RDS master `rds!db-…` | RDS (`manage_master_user_password`) | Secrets Manager, managed by RDS | Job `datenbank-rollen` only, through a hook `ExternalSecret` with `refreshInterval: 0` | RDS, every 7 days | none |
| `argocd/argocd-deklaration` (Argo CD's read token) | Forgejo bootstrap, Forgejo's CLI | Secrets Manager, repository Secret `argocd/deklaration-repo` | Argo CD | `bootstrap.py --rotate`: it deletes the technical account with all its tokens (Forgejo 15.0.11 deletes a single token only with basic auth, which is off) and makes it again with one new token | none; Argo CD watches its repository Secrets *(proposal, the drill shows it)* |
| the controller's Forgejo token (issue #7) | as above, a second technical account of the bootstrap's layer part | Secrets Manager, `ExternalSecret` in `controller.namespace` | the controller | as above | the controller |
| `<controller.namespace>/<webhookSecretName>` | `infra/external-secrets` `erzeugen`, write-only; a rotation raises its `version` | Secrets Manager; the layer's `ExternalSecret` (issue #7) | the controller; Forgejo's hook, written by `bootstrap.py --rotate` | rotation step: `version` + 1, apply, `bootstrap.py --rotate` | the controller |
| `observability/grafana-encryption` | `Password` generator once | Secrets Manager, Secret by `ExternalSecret` | Grafana | never: Grafana encrypts its stored secrets with it *(proposal)* | none |
| `zentrale/forgejo-bau-admin` (the standing admin token) | Job `forgejo-admin`, Forgejo's CLI | Kubernetes Secret only | the Forgejo bootstrap | not rotated (section 12) | none |
| `zentrale/probe-user` (throw-away installation only) | the realm root, write-only | Secrets Manager | the live proof's login | none; it goes with the probe | none |
| the controller client's secret in Keycloak | the realm root, write-only; nobody knows it | Keycloak | nobody (the controller signs in with its service account token) | none | none |
- **Certificates:** cert-manager v1.21.3 as the EKS community add-on (<https://docs.aws.amazon.com/eks/latest/userguide/community-addons.html>), issuing from the installation's own CA as release 1 does (P `templates/tls.yaml`), for every name, the identity host included (O5: no ACME, no public certificate); `Certificate` objects per backend because cert-manager does not issue for Passthrough listeners (<https://cert-manager.io/docs/usage/gateway/>). Renewal is automatic. Who must trust the CA: the layer's controller (its chart values `controller.caBundles`, which exist), each Stream's API server (needs a field in the layer's `installation.yaml`, section 12), and a person's machine (the CA file, a listed hand step).
- **DNS:** none outside the cluster (O5); no CoreDNS rewrite (4.2, 4.4); no network policy selects CoreDNS for ingress (4.0).
- **Open:** the layer's field for the issuer's CA (section 12).

### 6.9 Network policy enforcer
- **Today:** VPC CNI v1.23.1 with its policy agent; no DNS-name rules.
- **Target and solution:** Cilium 1.20.5 (2026-11-17, CNCF graduated, <https://github.com/cilium/cilium/releases>) chained to the VPC CNI. The chaining page lists "Layer 7 Policy" as possibly limited (issue 12454) (<https://docs.cilium.io/en/stable/installation/cni-chaining-aws-cni/>); Cilium's own EKS chaining test runs without the layer 7 and FQDN tests, with the comment "L7 policies are not supported in chaining mode" (<https://github.com/cilium/cilium/blob/v1.20.5/.github/workflows/conformance-aws-cni.yaml>, line 457), while users report that they work on the VPC CNI unless a pod has its own security group (issue 12454). The layer's DNS `matchName` and `matchPattern` rules need that L7 DNS proxy; the `kube-apiserver` entity is layer 3 and covers API servers outside the cluster for egress (<https://docs.cilium.io/en/stable/security/policy/layer3/>), EKS not named. AWS's own DNS-name policies work only on EKS Auto Mode nodes (<https://docs.aws.amazon.com/eks/latest/userguide/auto-net-pol.html>), so they are no option here.
- **Availability:** a DaemonSet. While a node's agent restarts, lookups of pods under a DNS rule on that node fail: "DNS requests targeted by policies depend on the availability of the Cilium agent pod" (<https://docs.cilium.io/en/stable/security/policy/layer3/>). That existing connections keep flowing is not stated for chaining mode *(proposal)*.
- **Upgrade:** one minor at a time, before the host's Kubernetes minor moves.
- **Layer contract:** `host.cniPolicyKind: CiliumNetworkPolicy`, the DNS `matchName` rule to the identity host and its three search-path expansions, and `toEntities: [kube-apiserver]` (U8), rendered in three objects: per Stream `allow-control-plane-cni-egress` and, for `access: admin`, `allow-snapshot-to-host-apiserver` (L `charts/boundary/templates/networkpolicies.yaml`), and the controller's `workspace-controller-cni-egress` with DNS rules for cluster-local Service names (`**.svc.cluster.local`) and exact names, `toServices`, and `toFQDNs` only for a host that is not a Service name (L `charts/installation/templates/controller-networkpolicy.yaml`). The boundary renders no `toFQDNs`.
- **Open:** both kinds of rule are unproven on EKS chaining, and the DNS kind is one Cilium does not support there; work package A2 settles it, the fallback is `host.apiServerEgress: cidrs` for the API rule; for the DNS rule there is no fallback inside the layer's contract.

### 6.10 Metrics and alerts
- **Today:** OTel Collector 0.164.0 writing to Mimir 3.2.4 from F `infra/observability/chart`; no query output, no rule loading.
- **Target:** the same stack moved with the chart (4.0); single Mimir in monolithic mode on `gp3-retain` *(proposal)*; `core.metricsQuery` = Mimir's Prometheus query base; `PrometheusRule` objects synced into Mimir's ruler (4.10); alert delivery to an Alertmanager receiver named by input *(proposal)*.
- **Backup:** none; metrics are rebuildable, the bill is the binding total (L `SPEC.md` §9).
- **Layer contract:** the six ceiling alerts loaded (W42), pod-IP-only Stream enrichment in the collector (`k8sattributes`) when the core is declared.
- **Open:** query path and tenant header; Alloy's maintenance facts.

### 6.11 Core gateway and kernel *(decision 6)*
- **Core gateway:** this repository follows whatever the layer merges and specifies no product of its own. The layer's choice in progress (issue #11 of `nexus-workspaces`), not merged and not on its `main`: agentgateway v1.7.0 with `envoyproxy/ratelimit` and Valkey 8.1 for the per-Stream token limits, and callers identified by SPIFFE only; this is known from the layer builder's report, not from merged code. Release 1 mirrors agentgateway v1.6.0 today (P `infra/spiegel/images.txt`), for the Factory model only. The entry Gateway of 6.6 is independent of this choice.
- **Kernel:** the kernel from K `kernel/deploy` (two replicas over one PostgreSQL, K `values.yaml` line 70) with RDS database `kern`, SVIDs from SPIRE, issuer and audience from Keycloak, S3 blobs.
- **Backup and restore:** the journal is the RDS database (6.7); blobs in a versioned S3 bucket.
- **Open:** the kernel's signing key service (K `values.yaml` line 41: a stand-in until the owner chooses); the chart takes static S3 keys (`access`, `secret`, `token`, K `values.yaml` line 100), while Pod Identity would need none; what issue #11 of the layer merges for the core gateway.

## 7. Operating the installation without a model

Every operation is a declaration and a deterministic writer. Release: a pin in `images.txt` or `Chart.yaml`, `make spiegel`, `make ausrollen`; Argo CD syncs by digest. Rollback: the previous version and digest in the input, the same two commands. Database restore: RDS point-in-time restore and a changed endpoint input. Scaling: Karpenter by NodePool limits, node groups by input, Streams by declaration. A Stream's restore follows the layer's runbook (L `docs/runbooks/restore-admin-stream.md`). None of these calls a model.

Where the Zentrale's state lives and what restores it (B1):

| State | Lives in | Restored by |
|---|---|---|
| Keycloak: users, memberships, persistent user sessions, the clients the controller makes | RDS database `keycloak` | RDS point-in-time restore and `spec.datenbank.endpunkt` |
| Keycloak: realm, group tree, identity provider, controller client | code in `infra/zentrale/keycloak` and the chart's realm import, and the same database | a new apply; the database as above |
| Keycloak: cache, authentication sessions in flight, action tokens | memory of the two pods (`ispn`) | the other pod; a new pod joins; when both go, a login in flight starts again |
| Forgejo: repositories and the data directory (attachments, LFS objects, avatars, packages) | volume of the claim `forgejo-data` (`/var/lib/gitea`) | a DLM snapshot into a new claim |
| Forgejo: users, organisations, pull requests, branch rules, webhooks, tokens | RDS database `forgejo` | RDS point-in-time restore to the snapshot's time |
| Secrets of both (database roles, Forgejo keys, OIDC client, bootstrap admin) | Secrets Manager, written once by `PushSecret` | the `ExternalSecret` reads them back into a rebuilt cluster |
| RDS master login | Secrets Manager, managed by RDS per instance | a restored instance gets its own |
| Argo CD's token for the declaration repository (`argocd/argocd-deklaration`) | Secrets Manager, written by `infra/forgejo-bau/bootstrap.py`; its hash in the database `forgejo` | its `ExternalSecret`; a database restored to a minute before the token was minted refuses it |
| Forgejo's admin token (`zentrale/forgejo-bau-admin`) | a Secret in the cluster only; its hash in the database `forgejo` | not backed up: a rebuilt cluster mints a new one, and the old one stays valid until an admin removes it by the name the Job printed |
| Password of the synthetic user (`zentrale/probe-user`, installation with an end) | Secrets Manager, written by `infra/zentrale/keycloak`; Keycloak's copy in the database `keycloak` | the same entry; the database as above |
| The installation's CA and certificates | Secrets in the cluster (cert-manager) | not backed up: a rebuilt cluster issues a new CA, whose public part is handed out again (`issuer_ca_pem`) |

Forgejo's database and its volume are restored separately and may stand at different moments: DLM snapshots the mounted volume while Forgejo writes (crash-consistent), and RDS replays to the snapshot's start time. A write near that moment can leave rows that name commits, branches or pull requests the repositories lack, or refs the database does not list. `forgejo doctor check --all` reports through its check `synchronize-repo-heads` a repository whose default branch in the database has no commit, which stays for a person, and a HEAD that points elsewhere, which `--fix` repairs; whether another check reports a branch or pull request row without its commit is not read *(proposal)*. The drill shows the aligned case (B1.3 writes only after the snapshot); after a real restore under writes the difference is accepted *(decision 4)*.

## 8. Work packages

Group 1 ends in the live proof of section 9 (standalone, one Stream). Group 2 brings the production properties of Part B. Each proof below runs on a throwaway installation from this repository and is torn down after it; state and KMS keys stay. A0 comes in front: it has no proof against AWS.

| WP | Goal | Depends on | Cloud objects created |
|---|---|---|---|
| A0 | the repository stands alone and is checked offline; the rename of `cell` | – | none |
| A1 | host roots for the new structure | A0 | VPC, subnets, internet gateway, NAT instance `t4g.nano`, EKS 1.36, node groups `system` 1 × `t4g.large`, `steuerung` 1 × `t4g.medium`, one public IPv4 address (NAT), one KMS key, ECR repositories, IAM roles, one IAM OIDC provider |
| A2 | Cilium chained, both layer rules proven | A1 | none beyond A1 |
| A3 | host chart moved and delivered by OCI | A1, A2 | Karpenter node `shared` 1 × `t4g.large` *(proposal)*, EBS volumes |
| A4 | entry, and the people path by port-forward | A3; A5 for its proof | none |
| A5 | Zentrale for the layer | A3 | RDS `db.t4g.micro`, 20 GiB, Secrets Manager secrets |
| A6 | `installation.yaml`, declaration repo, layer on top, live proof | A4, A5 | EBS volumes and snapshots of one Stream |
| B1 | Zentrale data: backups and restore drills | A6 | RDS restored instance (temporary), EBS snapshots |
| B2 | SPIRE on the hardened chart with backup | A3 | EBS snapshots |
| B3 | secrets by ESO, rotation | A5 | Secrets Manager secrets |
| B4 | metrics, rule loading, ceiling alerts | A3 | none |
| B5 | Kata, sandboxed and own pools | A3 | one nested-virt x86 node (temporary) |
| B6 | core: core gateway and kernel *(decision 6)* | B2, A5 | S3 bucket, RDS database |
| B7 | release of this repository | A6 to B6 | none |

**A0.** Removes every read of a Factory checkout that the roots need to validate, renames `cell` to `installation` *(decision 8)*, pins the toolchain, writes the make targets, and puts `tofu fmt`, `tofu validate`, the Terragrunt render and `helm template` into `make pre-ci`. Proof: `make pre-ci` exit 0 on the runner; nothing against AWS.

**A1.** Builds 4.1, 4.3 (IAM and snapshotter), the `paket/` repository, tags, outputs, the inputs of 4.12 for these roots. Proof, one unit only: `TG_FILTER=./infra/cell make ausrollen INSTALLATION=<probe>` exit 0; `TG_FILTER=./infra/cell make ausrollen-plan INSTALLATION=<probe>` then shows no change; with `infra/tunnel.sh <probe>` open, `kubectl get --raw /api/v1/nodes/<node>/proxy/configz | jq .kubeletconfig.podPidsLimit` gives 4096 on both groups (an admin of `spec.zugang.admins`); `kubectl get nodes -l <labelPrefix>/pool=steuerung -o jsonpath='{..taints}'` shows the taint; `kubectl get deploy -n kube-system snapshot-controller` Available.

**A2.** Builds 4.2's Cilium release; the VPC CNI switch (`enableNetworkPolicy = "false"`) is in the host roots of A1 (`infra/cell/eks.tf`). Proof: after the restart of 4.2, every pod that is not finished and has no host network has a `CiliumEndpoint` and is Ready. In a test namespace under the layer's default deny, the layer's two DNS rules exactly as the layer renders them (L `818a588`; `toEndpoints` the CoreDNS pods on port 53 with `rules.dns`; no `toFQDNs`): the boundary's exact names (the identity host, for which `example.com` stands, and its three cluster search-path expansions) and the controller's `matchPattern` `**.svc.cluster.local` with its exact names. `nslookup example.com.` and `nslookup kubernetes.default.svc.cluster.local.` answer; `nslookup example.org.` is denied (`NXDOMAIN` under `nameError`); through musl's search list `getent hosts kubernetes.default.svc` answers, and `getent hosts example.com` answers only because the denied fourth search name gets `NXDOMAIN`. A second policy `toEntities: [kube-apiserver]`: `wget https://$KUBERNETES_SERVICE_HOST/readyz` answers with it and times out without it. The probe image is Alpine with BusyBox `nslookup` and `wget` and musl `getent`, no `curl`. Commands and expected output: `tools/ausrollen/ausserhalb-iac.md`, "A2". Then the probe's objects are deleted. If a rule fails twice for a reason of the mode, the cause is fixed in this package before A3 (ENI mode is decision 2's alternative).

**A3.** Builds 4.0 and the chart parts of 4.1, 4.3, 4.5 (single server), 4.6, 4.10 (CRDs only), the OCI publish line in `make spiegel`, the precondition on the digest. Proof: `kubectl get application -n argocd host` is `Synced/Healthy`; `helm template infra/host/chart` with the probe inputs equals the committed golden render (generator-drift test, offline); the name guard passes on `infra/host/`; `kubectl get ec2nodeclass default sandboxed` Ready; a pod with the `shared` selector brings up one node.

**A4.** Builds 4.4. Proof: `kubectl get gateway -n agentgateway-system entry` `Programmed=True`; through the tunnel and a port-forward to the entry Service, with a test `TLSRoute` to a TLS echo server, `openssl s_client -connect 127.0.0.1:<port> -servername echo.<domain>` shows the echo server's own certificate; through the second port-forward and the hosts entry, the synthetic user's login returns a token whose `iss` is `https://<identity host>:8443/realms/<realm>`; no load balancer and no hosted zone exist.

**A5.** Builds 4.7, 4.8 and `infra/datenbank`; 4.2's Argo CD egress and 4.6's version and RBAC came with A3 (host chart, `infra/cell-addons`). Proof: readiness facts 4 of section 3; `curl` to the token endpoint with `client_assertion` = a projected host token of the controller's service account and `scope=kc-admin-api` answers 200, without the scope the admin API answers 403; the declaration repository exists with branch protection requiring `<statusContext>/check` (`GET /api/v1/repos/{owner}/{repo}/branch_protections`).

**A6.** Builds section 5, the first commit, the Application `installation`, then runs section 9. Proof: section 9's checks; `make installation-diff` exit 0; the layer's preflight passes.

**B1.** Builds 6.1, 6.2 and 6.7 production settings: Keycloak two replicas, PDB, spread; DLM for `forgejo-data`; RDS backup settings. Proof: delete one Keycloak pod during a login loop, no failed login; RDS restored to a minute into a new instance, Keycloak and Forgejo pointed at it, login and `git ls-remote` of the declaration repository succeed; Forgejo volume restored from a snapshot, `forgejo doctor check --all` clean.

**B2.** Builds 6.5. Proof: `kubectl get crd clusterspiffeids.spire.spiffe.io` Established; the restore drill of 6.5: bundle fingerprint equal before and after, a probe pod's SVID renews.

**B3.** Builds 6.8 rotation (the generators and the removal of the bootstrap hook went in A5). Proof: `kubectl get externalsecret -A` all `Ready`; after a rotation the new bootstrap admin logs in, Argo CD syncs with the new token and the old one answers 401, and a test webhook signed with the new key is accepted; `tofu state pull | grep -c <value>` is 0 for every root (no secret in state).

**B4.** Builds 4.10, 6.10. Proof: `curl <metrics_query_url>/api/v1/query?query=up` from the controller namespace answers 200; the ruler lists group `workspace-host-ceiling-alerts` with six rules.

**B5.** Builds Kata on `sandboxed` and own pools. Proof: a Stream with `pool: own`, `runtime: sandboxed` runs a pod with `runtimeClassName: kata-clh-runtime-rs` on a node of the `sandboxed` class; after `sleeping` the NodePool has zero nodes within its consolidation time.

**B6.** Builds 4.11 and 6.11. Proof: kernel `/readyz` 200; a `usesKernel: true` Stream pod receives `spiffe://<trustDomain>/stream/<name>` and calls the kernel over mTLS; `installation.core` present and the layer's preflight passes all checks.

**B7.** Finishes decisions 7 and 8 in this repository (no Cell-model name is left, the guard's baseline is empty), README and `tools/ausrollen/ausserhalb-iac.md` updated (every hand step of this spec with its exact command); nothing is delivered to `factory-iac`. Proof: `make pre-ci` green; one fresh probe from `main` reaches "installation ready" and is torn down with zero leftovers (P `ausserhalb-iac.md` "Abbau", step 4).

## 9. The live proof

A standalone installation with one Stream `probe` (`access: admin`, `pool: shared`, `runtime: default`, `usesKernel: false`, `size: small`), from this repository's `main`, in the existing account, region eu-central-1.

Bring up, in this order: (1) `infra/konto` unchanged; (2) `infra/cell`; (3) `make spiegel`; (4) `make ausrollen` with the tunnel open: `infra/cell-addons` (Cilium, Argo CD, ESO, Application `host`), `infra/datenbank`, `infra/zentrale/wurzel`, in that order by their dependencies, `infra/zentrale/keycloak` left out; (5) the port-forward on `service/keycloak` and `keycloak_proxy.py`, then `make ausrollen KEYCLOAK_PROXY=http://127.0.0.1:<port>`, which adds `infra/zentrale/keycloak` (`tools/ausrollen/ausserhalb-iac.md`, A5.1); (6) the port-forwards of 4.4; (7) the bootstrap step; (8) `infra/installation` and the first pull request (`installation.yaml`), merged by review, then the bootstrap step again (it adds the required status); (9) `infra/cell-addons` again (Application `installation`); (10) a pull request adding `streams/probe.yaml`, merged after `<statusContext>/check` succeeds.

Checks (each a command and its answer):
1. The Stream comes up: `kubectl get statefulset -n stream-probe vc-probe -o jsonpath='{.status.readyReplicas}'` is 1; `kubectl --server https://127.0.0.1:<port> --tls-server-name probe.<domain> get ns` through the entry lists the virtual namespaces with the token of check 2.
2. A person logs in through the identity service: the synthetic user `spec.identity.probeUser` gets a token by authorization code with PKCE (`kubectl oidc-login get-token`, kubelogin v1.36.4 of 2026-09-08, `int128/kubelogin`, kept by its owner, five releases in 2026, Apache-2.0). It needs the installation's CA (`--certificate-authority`), the hosts entry and port-forward of 4.4, and a login client that admits the redirect URIs `http://localhost:8000` and `http://localhost:18000` (<https://github.com/int128/kubelogin/blob/v1.36.4/docs/usage.md>); that client and the audience `stream-probe` in a person's token come from the layer's controller, which creates `stream-probe-login` (4.7), so this check runs in A6; `kubectl --server https://127.0.0.1:<port> --tls-server-name probe.<domain> auth whoami` shows its `sub` and the group path of `groupScheme`; the same token against the kernel audience would be refused (D19) when the core exists.
3. Isolation: a workload pod in the Stream cannot resolve the issuer host or reach the host API (`getent hosts`, `curl` time out).
4. A workload's token is accepted at the identity service: `kubectl --server https://127.0.0.1:<port> --tls-server-name probe.<domain> create token workload -n default --audience <stream client>` gives a token, and a host-side probe Job posts it as `client_assertion` to the token endpoint and gets 200 with `azp` of the Stream's client. In a standalone installation a workload has no network path to identity (it goes through `core.gateway`), so the path from inside the Stream is part of B6.
5. Snapshot and restore: the layer's snapshot CronJob runs once (`kubectl create job --from=cronjob/<snapshot job> -n stream-probe probe-snap`), the `VolumeSnapshot` is `readyToUse`; a ConfigMap created inside before the snapshot is deleted inside after it; the restore runbook (L `docs/runbooks/restore-admin-stream.md`) brings the ConfigMap back.
6. The layer's preflight `--profile throwaway-probe-host` passes its standalone checks; `make installation-diff` exits 0.
7. Delivery reaches the control plane: the Stream's root Application is `Synced` (Z9's port).
8. Git: the controller's `<statusContext>/check` status appears on the pull request of step 10, written with an identity-service token (U24).
9. Teardown: the Stream goes `detached`, then `make abbauen INSTALLATION=<probe>`; the inventory commands of P `ausserhalb-iac.md` "Abbau" step 4 count 0 for instances, volumes, ENIs, VPCs, load balancers, RDS instances, Secrets Manager secrets of the probe; KMS keys are scheduled for deletion with the 7-day window (owner's rule of 2026-11-19).

Objects that cost money while it runs: EKS control plane; nodes `t4g.large` ×2 and `t4g.medium` ×1; NAT `t4g.nano`; RDS `db.t4g.micro` with 20 GiB; EBS volumes and snapshots; Secrets Manager secrets; KMS keys; ECR storage. The objects billed by the hour cost 0.32 USD per hour, 7.70 USD for 24 hours, at AWS's on-demand prices for eu-central-1: EKS cluster 0.10, `t4g.large` 0.0768 each, `t4g.medium` 0.0384, `t4g.nano` 0.0048, public IPv4 address 0.005, RDS `db.t4g.micro` single-AZ 0.019 (price page data read 2026-11-24, table in `verified.md` point 8). Storage, snapshots, secrets, keys and data transfer come on top and are not summed *(unverified)*. What stays: OpenTofu states (empty) and KMS keys until their deletion window ends; the teardown deletes the installation's ECR repositories with their images.

## 10. A later move of Cell 01

A move would make Cell 01's host an installation: Streams become virtual clusters on the host instead of namespaces inside the Factory vCluster `fab-<factory>` (gap X3), the host chart from this repository replaces `blaupause/cells/<cell>/`, SPIRE moves from the seeder root (`spireSchluessel: seeder`) to the chart, and the Zentrale data (Keycloak realm, Forgejo repositories, CNPG databases) moves to RDS or stays on CNPG. Its host runs Kubernetes 1.37, which no released vCluster lists (0.38.0 included), and EKS rolls a cluster back only one minor within 7 days of an in-place upgrade (<https://docs.aws.amazon.com/eks/latest/userguide/rollback-cluster.html>); so the move is either a new installation beside it with data copied over, or a wait until the layer pins a vCluster release listing 1.37. To decide first: new host or in place; the fate of the Factory model running there; whether its trust root is kept (the seeder binds it) or a new one is made; and a data move plan that never deletes Forgejo, Keycloak or state. Nothing of this spec changes Cell 01.

## 11. Not in scope

The layer's charts, controller and probes; the kernel's code; the Factory model and its roots (gap part 3, "Unused"); Tasks, charters, capabilities; a second Factory per installation (L D10); multi-region or cross-account installations; installations outside AWS; Cell 01; cost reports; GPU pools.

## 12. Open points

| Point | Settles it |
|---|---|
| Cilium chaining delivers the layer's DNS `matchName` rule and `toEntities: [kube-apiserver]` on EKS 1.36. Cilium does not support layer 7 rules in chaining mode and leaves them out of its own test (6.9); decision 2 names the alternative | probe A2 |
| The controller's DNS patterns `*.svc` and `*.svc.*` could not match the names its clients resolve: in Cilium 1.20.5 a `*` stands for one label (<https://github.com/cilium/cilium/blob/v1.20.5/pkg/fqdn/matchpattern/matchpattern.go>). Settled in the layer at `818a588`: `**.svc.cluster.local` and exact names, and the boundary's search-path expansions | probe A2 (step 2 b) shows the layer's rules on a cluster |
| U5 on Keycloak 26.8.2 with a real virtual cluster's key set; the `kubernetes` provider against the EKS issuer with the mounted token (Keycloak issue 54193 is open) | probes A5 and section 9 check 4 |
| A person's login: the layer's controller creates the login client `stream-<name>-login` per Stream with its audience, group and `human` mappers (4.7); this repository's realm root provides none | the merged state of the layer, then section 9 check 2 in A6 |
| U24 on Forgejo 15.0.11 (status writes with identity-service tokens; again on 15.0.12) | section 9 check 8 |
| Add-on versions for 1.36 that no AWS page lists (`aws-ebs-csi-driver`, `snapshot-controller`, `eks-pod-identity-agent`, `cert-manager`) | `aws eks describe-addon-versions --kubernetes-version 1.36` at pin time (`verified.md`, last table, row 2) |
| `aws_kms` SPIRE key manager with Pod Identity: settled from the code (6.5), not yet run | a check in B2, only if decision 4 is replicated |
| The layer's `installation.yaml` has no field for the issuer's CA, and the issuer's certificate comes from the installation's own CA (O5) | dependency on `nexus-workspaces`: its builder has acknowledged the finding and adds an optional field. Until then the controller trusts the CA through `controller.caBundles`, and the checks in which a Stream's API server verifies the issuer wait (A6) |
| The entry on a cluster: the ClusterIP parameter and passthrough by server name through a port-forward are documented by agentgateway (4.4) and not yet run; a wildcard hostname on the passthrough listener was not found in its documentation | probe A4 |
| RDS class and storage sizing for production; whether the kernel gets its own instance | owner with a measurement in B6 |
| Kernel signing key service; Pod Identity instead of static S3 keys in K `kernel/deploy` | owner and the kernel repository |
| Core gateway product, token-limit backend and caller identification (the layer's choice in progress, issue #11 of `nexus-workspaces`, not merged) | the merged state of that issue, before B6 |
| vCluster 0.37 without the vendor's platform leaves active support on 2026-12-08 and ends on 2027-03-08; 0.38 (hosts 1.34 to 1.36, 0.38.0 of 2026-11-17) is supported to 2027-02-18 (<https://vcluster.com/docs/vcluster/manage/upgrade/supported_versions>); the layer pins 0.37.7 | finding for the layer: move rings to 0.38.x |
| The layer's preflight text asks for `TLSRoute` `v1alpha2` or `v1alpha3` (L `harness/preflight-checks.yaml` line 598), while vCluster renders `v1`; the experimental channel v1.7.0 serves `v1` and, deprecated, `v1alpha2` and `v1alpha3` (`vorlagen/gateway-api/crds.yaml`), so the check passes here | finding for the layer: check for `v1`, which both channels serve |
| The layer names a "Cell key-list ConfigMap" (L `SPEC.md` §5.6) although D3 removes the Cell | finding for the layer |
| Forgejo's standing admin token `forgejo-bau-admin` is not rotated: Forgejo 15.0.11 deletes a token only with basic auth (`routers/api/v1/api.go`, `/users/{username}/tokens/{id}`), which the chart turns off, and `bau-admin` cannot be deleted while it belongs to an organisation (`services/user/user.go`, `ErrUserHasOrgs`) | owner: a short-lived admin token per bootstrap run, or basic auth for that one route |
| The layer asks for a webhook secret "rotated every 90 days (supporting dual-secret overlap during rotation)" (L `SPEC.md` §7.2); the rotation of 6.8 replaces the key with no overlap, as decided on 2026-11-25, so deliveries between the new key at Forgejo and the controller's restart fail verification | finding for the layer: the controller takes a webhook as a trigger only and reads Git itself, so a lost delivery delays one check |
| Prices of the proof objects by size (storage, snapshots, secrets, keys, data transfer); the hourly objects are priced in section 9 | AWS price list before the owner's go |

Corrections to the gap list found while checking it: (1) its claim that no endpoint-patching CronJob exists in P is wrong: P `infra/zentrale/templates/api-peers.yaml` renders the CronJob `api-peers` that patches API addresses into eleven NetworkPolicies when `apiPeers.enabled` is set (also P `ausserhalb-iac.md` line 60); the layer's statement in L `host-prerequisites.md` line 183 is therefore right. (2) H17 and the layer call `TLSRoute` experimental; it is GA in the Standard channel since Gateway API v1.5.0. (3) X7 says CNPG 1.30 "does not list 1.37"; its matrix lists 1.37 as tested but not supported. The other claims checked held: H1, H5, H6, H8, H19, C1, Z1, Z3, Z4, Z6, Z7, Z9, part 5's DLM and Keycloak rows.
