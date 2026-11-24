# Realm of the identity service

OpenTofu root (SPEC 4.7), applied after [`../wurzel`](../wurzel/README.md). It provides what the workspace layer needs before its controller starts, and nothing wider:

- the realm `spec.identity.realm`, adopted from the chart's realm import (an `import` block);
- the group tree of `spec.identity.groupScheme` for the Streams of `spec.identity.streams`, with the roles `admin` and `gitops`; memberships are set by a realm admin;
- the identity provider `host-kubernetes` (type `kubernetes`, issuer = the cluster's service account issuer);
- the client `spec.identity.controllerClientId`: authenticator `federated-jwt`, bound to that provider and to the subject `system:serviceaccount:<controller namespace>:<controller service account>`, full scope off, with the optional scope `kc-admin-api` that carries `manage-clients` and `manage-identity-providers` of `realm-management`;
- the group `/forgejo` and the mapper `group_paths` on the client `forgejo` (Forgejo's login);
- in an installation with an end only: the synthetic user `spec.identity.probeUser`. Its password is drawn by Secrets Manager during the apply and written write-only to Keycloak and to the entry `fabrik/<factory>/<installation>/zentrale/probe-user`.

**The layer's controller does the rest per Stream:** it creates and removes the identity provider of the Stream, the workload client `stream-<name>`, and the login client `stream-<name>-login` (public, code flow with PKCE) with its audience, group and `human` mappers. So this root writes no login client and no group mapper.

## Start

`infra/tunnel.sh <installation>` runs. The provider reaches Keycloak under its Service name; beside the tunnel, each in its own terminal:

```bash
kubectl --context "$INSTALLATION" -n zentrale port-forward service/keycloak 18443:8443
python3 infra/zentrale/wurzel/keycloak_proxy.py 18443   # prints its port <p>
export HTTPS_PROXY=http://127.0.0.1:<p> NO_PROXY=amazonaws.com,127.0.0.1,localhost
cd infra/zentrale/keycloak && terragrunt apply
```

The provider logs in as Keycloak's bootstrap admin from the Secrets Manager entry `fabrik/<factory>/<installation>/zentrale/keycloak-bootstrap`, read as an ephemeral value. The PushSecret `keycloak-bootstrap` of the namespace `zentrale` makes that entry; without it, see `tools/ausrollen/ausserhalb-iac.md`.

## Outputs

`issuer` (`https://<identityHost>:8443/realms/<realm>`), `admin_url` (`https://<identityHost>:8443/admin/realms/<realm>`), `realm`, `issuer_ca_pem` (public CA of `keycloak-tls`), `probe_user` (name and secret entry, never a value).

## Protection

For an installation without an end the unit generates `prevent_destroy` on every resource of this root: a plan that would remove a Keycloak object stops.

## Open on EKS

Keycloak's `kubernetes` identity provider was tried by the layer on k3s only. On EKS the issuer of service account tokens is a public URL of AWS, and Keycloak sends its pod's token to the key endpoint, which some endpoints refuse (<https://github.com/keycloak/keycloak/issues/54193>). The first apply on a probe settles it with the token request of the pull request text.

## Mode C

No model takes part.
