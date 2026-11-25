# Root of the Zentrale

One OpenTofu root for the Helm release `zentrale` (chart [`..`](../README.md)). It reads the RDS instance of [`infra/datenbank`](../../datenbank/README.md) back by its name (or the restored instance `spec.datenbank.endpunkt` names) and passes address, master secret ARN, CA bundle and `bootstrap.sql` to the chart. The realm is the root [`../keycloak`](../keycloak/README.md), applied after this one.

## Input

`infra/zentrale/eingabe/<installation>.yaml`, fields in [`zentrale.schema.json`](../eingabe/zentrale.schema.json). From the manifest `infra/installationen/<installation>.yaml`: `spec.eintritt.identityHost`, `spec.identity.realm`, `spec.git.declarationRepo`, `spec.workspaces.controller.namespace` (also the webhook host `workspace-controller.<namespace>.svc.cluster.local`), `spec.netz`, `spec.zugang`. State: `installations/<installation>/zentrale.tfstate` in the account's state bucket.

## Start

Before it, by the unit's dependencies: `infra/cell` (with cert-manager), `infra/cell-addons` (Cilium, the External Secrets Operator, the host chart with the namespace `zentrale` and its SecretStore `secrets-manager`), `infra/datenbank`; `infra/external-secrets` with `rdsMaster: true` comes before `infra/cell-addons`. Also the images of `infra/spiegel/images.txt` in the account's ECR (`make spiegel`). `infra/tunnel.sh <installation>` runs in its own terminal.

```bash
export INSTALLATION=<installation>
cd infra/zentrale/wurzel
terragrunt plan -out=zentrale.tfplan
terragrunt apply zentrale.tfplan
```

## Outputs

- `api_url`: `https://forgejo.zentrale.svc.cluster.local:8444/api/v1`
- `declaration_repo_url`: `https://forgejo.zentrale.svc.cluster.local:8444/<spec.git.declarationRepo>.git`; the repository itself is created by the bootstrap step (`tools/ausrollen/ausserhalb-iac.md`).

## Teardown

`terragrunt destroy` runs only for an installation with an end (`prevent_destroy` of the unit); its claim `forgejo-data` then goes with the release.

## Checks

`tofu validate`; [`keycloak_proxy_test.py`](keycloak_proxy_test.py) for the proxy the realm root uses. The proof is plan and apply on a probe installation, then a second plan without changes.

## Mode C

No model takes part.
