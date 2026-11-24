# Cluster add-ons of an installation: Argo CD, External Secrets, the Application `host`

OpenTofu root for what must exist in the cluster before Argo CD can install anything, and for the one Application that installs the rest. It writes, in this order:

- Argo CD Core (application controller, repo server, ApplicationSet controller, Redis) in the namespace `argocd`, from the argo-cd chart and the image digests of [`infra/argocd/runtime.json`](../argocd/runtime.json), both from the installation's mirror.
- The External Secrets Operator in `external-secrets`, chart and image by digest from the mirror catalog; no cluster-wide store, generator or push kind.
- Argo CD's access to the registry (release `argocd-registry`): the ServiceAccount and token Role for the role `<installation>-eso-argocd` of `infra/external-secrets`, the generator `ECRAuthorizationToken` `ecr`, and the ExternalSecrets `spiegel-repo-creds` and `paket-repo-creds`, one credential template per repository prefix.
- The AppProject `default` (release `project`): its source repositories are `paket/host-chart`, `paket/observability` and the charts of `ociCharts` in [`rechte.json`](rechte.json), its kinds the whitelists there.
- The Application `host` (release `host`, [`host.tf`](host.tf)): source `oci://<registry>/paket/host-chart` at the digest `spec.host.chart.digest`, with the installation manifest and what this root computes as its values. Argo CD needs neither the identity nor the Git service for it.

The three small releases use the one-template chart [`objects/`](objects/): a Helm release applies an Argo CD or ESO object in the same apply that brings its CRD, and removes it in order on a destroy.

`spec.host.chart` and `spec.host.observability` pin this repository's two charts. The plan refuses a missing or malformed pin, reads the digest the registry holds under `paket/<chart>:<version>` and refuses when it differs from the manifest (preconditions of `helm_release.host`); `make spiegel INSTALLATION=<installation>` pushes both charts and prints their digests.

## Start

After `infra/cell`, with the admin identity of `spec.zugang.admins`; the unit [`terragrunt.hcl`](terragrunt.hcl) sets backend, workspace, data directory and variables and orders this root after `infra/cell`, `infra/external-secrets` and `infra/spire/aws`. The units of an installation run in the order `infra/cell`, `infra/cell-addons`, `infra/datenbank`, `infra/zentrale/wurzel`, `infra/zentrale/keycloak`: the host chart writes the namespace `zentrale` the identity and Git services install into. Within this root Cilium comes first and Argo CD and ESO depend on it, so their pods start under its policies (issue #3 adds the release and that dependency). `make ausrollen INSTALLATION=<installation>` runs it with the other units; alone:

```sh
infra/tunnel.sh <installation>            # terminal 1, keeps running (port spec.zugang.tunnelPort)
cd infra/cell-addons
INSTALLATION=<installation> terragrunt plan -out=addons.tfplan
INSTALLATION=<installation> terragrunt apply addons.tfplan
```

Two files of the host chart wait for a value of the running installation (`rueck.knotenCa`, `rueck.observabilityCa`, the public CA certificates of the log path): the first apply renders the chart without them, a second apply after the Application `observability` is healthy adds them, and the plan after that shows no change.

## Configuration

- Every setting comes from `infra/installationen/<installation>.yaml` and the account file; the image digests from `infra/argocd/runtime.json`, the chart digests from `infra/spiegel/images.txt`. No address, instance or account literal.
- Registry: every chart and image address follows `local.registry` in `main.tf`; `local.ecr` (the registry's complete base, host and `spec.registry.pfad`, under which `spiegel/` and `paket/` lie) is what the host chart receives as `derived.registry`.
- Registry login: the Helm provider logs in to the registry's host at every plan and apply with an ephemeral `aws_ecr_authorization_token` of the run's AWS credentials (its `registries` argument), so no login by hand and no Docker login of the machine is used, and no token enters state or plan. Helm saves that login in `HELM_CONFIG_HOME`, which the unit sets to `.terraform/installations/<installation>/helm` inside its data directory; the file keeps the token until the next run empties it. AWS credentials without `ecr:GetAuthorizationToken` fail the plan at that ephemeral resource; without read rights on a repository, the chart's fetch fails with ECR's `denied` naming the missing action. `infra/helm_registry_test.py` fails when a root that pulls an OCI chart lacks this login.
- Network: Argo CD's repo server may reach DNS, port 443, its Redis and the declaration repository (the pods behind the Service `forgejo` in `zentrale`, port 8444); the controller DNS, port 443, the repo server and Redis. No policy here selects CoreDNS for ingress.
- `spec.argocd.reconciliationTimeout` and `.reconciliationJitter` set `timeout.reconciliation` and its jitter in `argocd-cm` (default 60s, no jitter).
- Cluster access: `data.aws_eks_cluster` reads endpoint and CA fresh; the providers talk to `https://127.0.0.1:<spec.zugang.tunnelPort>` and verify the certificate and name of the EKS host; the token comes from `aws eks get-token`. A public endpoint fails the plan.
- Rights: the application controller may write exactly the kinds of `rechte.json`; it deletes in a permanent installation only the workspace layer's kinds, which the layer prunes when a Stream goes, and in an installation with an end also what it may create, so that the cascade of `host` can remove it. `make pre-ci` holds `rechte.json` to the renders of the host chart and of the charts its Applications install (`rechte_test.py`): nothing missing, nothing more.

## Operation

- Nothing here needs a model; a plan and an apply are deterministic.
- Teardown of an installation with an end: the unit lifts `prevent_destroy` for Argo CD, ESO and the Application `host` (generated `abbau_override.tf`, only in the teardown run of an installation with an end); `helm_release.host` goes first and waits up to 30 minutes while Argo CD deletes what it synced. ESO and Cilium stay until the cluster goes: the unit excludes both releases (ESO clears the finalizers of ExternalSecrets other releases hold; Cilium's CNI plugin stays in each node's chain, so its agent must answer while later units still delete pods), and their state entries stay. The cascade cannot hang on missing rights: the Application `host` and its child Applications carry the deletion finalizer only in an installation with an end, and only there `controller_rules` adds `delete` to every kind the controller may create; `controller.sync.timeout.seconds` (600) ends a sync that waits on an unhealthy wave, so the deletion can start.
- A permanent installation keeps Argo CD, ESO, the Application `host` and their namespaces: `prevent_destroy` refuses a plan that would remove them, and the Application carries no finalizer, so a removal by hand leaves the synced objects in place.
