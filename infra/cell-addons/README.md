# Cluster add-ons of an installation: Argo CD, External Secrets, the Application `host`

OpenTofu root for what must exist in the cluster before Argo CD can install anything, and for the one Application that installs the rest. It writes, in this order:

- Argo CD Core (application controller, repo server, ApplicationSet controller, Redis) in the namespace `argocd`, from the argo-cd chart and the image digests of [`infra/argocd/runtime.json`](../argocd/runtime.json), both from the installation's mirror.
- The External Secrets Operator in `external-secrets`, chart and image by digest from the mirror catalog; no cluster-wide store, generator or push kind.
- Argo CD's access to the registry (release `argocd-registry`): the ServiceAccount and token Role for the role `<installation>-eso-argocd` of `infra/external-secrets`, the generator `ECRAuthorizationToken` `ecr`, and the ExternalSecrets `spiegel-repo-creds` and `paket-repo-creds`, one credential template per repository prefix.
- The AppProject `default` (release `project`): its source repositories are the host chart and the charts of `ociCharts` in [`rechte.json`](rechte.json), its kinds the whitelists there.
- The Application `host` (release `host`, [`host.tf`](host.tf)): source `oci://<registry>/paket/host-chart` at `spec.host.chart.version`, with the installation manifest and what this root computes as its values. Argo CD needs neither the identity nor the Git service for it.

The three small releases use the one-template chart [`objects/`](objects/): a Helm release applies an Argo CD or ESO object in the same apply that brings its CRD, and removes it in order on a destroy.

`spec.host.chart` pins the chart. The plan reads the digest the registry holds under `paket/host-chart:<version>` and refuses when it differs from `spec.host.chart.digest` (precondition of `helm_release.host`); `make spiegel INSTALLATION=<installation>` pushes the chart and prints the digest.

## Start

After `infra/cell`, with the admin identity of `spec.zugang.admins`; the unit [`terragrunt.hcl`](terragrunt.hcl) sets backend, workspace, data directory and variables and orders this root after `infra/cell`, `infra/external-secrets`, `infra/spire/aws` and `infra/gateways/endpoints`. `make ausrollen INSTALLATION=<installation>` runs it with the other units; alone:

```sh
infra/tunnel.sh <installation>            # terminal 1, keeps running (port spec.zugang.tunnelPort)
cd infra/cell-addons
INSTALLATION=<installation> terragrunt plan -out=addons.tfplan
INSTALLATION=<installation> terragrunt apply addons.tfplan
```

Two files of the host chart wait for a value of the running installation (`rueck.knotenCa`, `rueck.observabilityCa`, the public CA certificates of the log path): the first apply renders the chart without them, a second apply after the Application `observability` is healthy adds them, and the plan after that shows no change.

## Configuration

- Every setting comes from `infra/installationen/<installation>.yaml` and the account file; the image digests from `infra/argocd/runtime.json`, the chart digests from `infra/spiegel/images.txt`. No address, instance or account literal.
- Registry: every chart and image address follows `local.registry` in `main.tf`; `local.ecr` (the registry's complete base, host and path prefix, under which `spiegel/` and `paket/` lie) is what the host chart receives as `derived.registry`.
- `spec.argocd.reconciliationTimeout` and `.reconciliationJitter` set `timeout.reconciliation` and its jitter in `argocd-cm` (default 60s, no jitter).
- Cluster access: `data.aws_eks_cluster` reads endpoint and CA fresh; the providers talk to `https://127.0.0.1:<spec.zugang.tunnelPort>` and verify the certificate and name of the EKS host; the token comes from `aws eks get-token`. A public endpoint fails the plan.
- Rights: the application controller may write exactly the kinds of `rechte.json`, never delete in a permanent installation (`Prune=false` is the default sync option), and delete what it may create in an installation with an end, so that the cascade of `host` can remove it.

## Operation

- Nothing here needs a model; a plan and an apply are deterministic.
- Teardown of an installation with an end: the unit lifts `prevent_destroy` for Argo CD and ESO; `helm_release.host` goes first and waits up to 30 minutes while Argo CD deletes what it synced, ESO stays until the cluster goes (it clears the finalizers of ExternalSecrets other releases hold).
- A permanent installation keeps Argo CD, ESO and their namespaces: `prevent_destroy` refuses a plan that would remove them.
