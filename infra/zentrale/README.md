# Zentrale: identity service and Git of one installation

Helm chart of the release `zentrale` in the namespace `zentrale` (SPEC 4.7, 4.8, 6.1, 6.2): Keycloak with two pods and Forgejo with one, both on the installation's RDS database ([`infra/datenbank`](../datenbank/README.md)). No model gateway and no kernel; nothing here needs them.

| Part | What |
|---|---|
| chart (this directory) | Keycloak, Forgejo, their certificates, the Job that writes the database roles, the secret bootstrap |
| [`wurzel/`](wurzel/README.md) | OpenTofu root that applies the chart; outputs `api_url`, `declaration_repo_url` |
| [`keycloak/`](keycloak/README.md) | OpenTofu root of the realm; outputs `issuer`, `admin_url`, `realm`, `issuer_ca_pem` |
| `eingabe/<installation>.yaml` | input of `wurzel/` (schema beside it); everything else comes from the manifest `infra/installationen/<installation>.yaml` |

## What the release holds

- **Keycloak** (`templates/keycloak.yaml`): 2 replicas, `KC_CACHE=ispn` with the default `jdbc-ping` stack, `KC_HOSTNAME=https://<spec.eintritt.identityHost>:8443`. The pod mounts its service account token so that the identity provider of type `kubernetes` can read the cluster's keys. The realm `spec.identity.realm` is imported at the first start with the client `forgejo`.
- **Forgejo** (`templates/forgejo.yaml`): one pod, repositories on the claim `forgejo-data` (5 GiB, kept when the release goes unless the installation has an end), login through Keycloak for members of the group `/forgejo`, webhooks only to the hosts of `forgejoWebhookHosts`.
- **Certificates** (`templates/tls.yaml`): the release's own CA `zentrale-ca` through cert-manager; `keycloak-tls` carries the Service name, which is the identity host.
- **Database roles** (`templates/datenbank-rollen.yaml`): a Job runs `infra/datenbank/bootstrap.sql` as the RDS master, whose login an ExternalSecret reads. It needs the External Secrets Operator with the SecretStore `secrets-manager` in `zentrale` before the release.
- **Secrets** (`templates/bootstrap.yaml`): a pre-install hook creates `keycloak-db`, `forgejo-db`, `sicherung-db`, `keycloak-bootstrap`, `forgejo-oidc` and `forgejo-security` in the cluster. Its image `eigenbau/zentrale-bootstrap` is built outside this repository (`docs/origin.md`).
- **Forgejo admin** (`templates/forgejo-admin.yaml`, with `forgejoAdmin`): the account `bau-admin` and its token Secret `forgejo-bau-admin`, which the bootstrap step reads.
- `templates/api-peers.yaml` stays disabled.

The identity host is the Service's own name `keycloak.zentrale.svc.cluster.local`, which the cluster resolves without a rewrite; `infra/installationen/check.py` refuses any other, as no CoreDNS rewrite is built. Forgejo's login source reads Keycloak's discovery under that name.

## Reaching it as a person

No domain and no load balancer. With `infra/tunnel.sh <installation>` running:

```bash
kubectl --context <installation> -n zentrale port-forward --address 127.0.0.1 service/keycloak 8443:8443
kubectl --context <installation> -n zentrale port-forward --address 127.0.0.1 service/forgejo 8444:8444
# two lines in /etc/hosts, so no lookup of a .local name leaves the machine:
# 127.0.0.1 keycloak.zentrale.svc.cluster.local forgejo.zentrale.svc.cluster.local
# ::1       keycloak.zentrale.svc.cluster.local forgejo.zentrale.svc.cluster.local
```

The browser must trust the CA of the output `issuer_ca_pem` of `keycloak/`.

## Checks

`python3 infra/zentrale/render_test.py` renders the chart with the values the root passes for the example installation and checks the Keycloak Deployment (part of `make pre-ci`; it needs `helm`). The proof of the release is its apply on a probe installation.

## Mode C

No model takes part.
