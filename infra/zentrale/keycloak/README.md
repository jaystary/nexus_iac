# Realm of the identity service

OpenTofu root (SPEC 4.7), applied after [`../wurzel`](../wurzel/README.md). It provides what the workspace layer needs before its controller starts, and nothing wider:

- the realm `spec.identity.realm`, adopted from the chart's realm import (an `import` block);
- the group tree of `spec.identity.groupScheme` for the Streams of `spec.identity.streams`, with the roles `admin` and `gitops`; memberships are set by a realm admin;
- the realm attribute `allowedProtocolMapperTypesForClientAdministrators` = `oidc-audience-mapper,oidc-group-membership-mapper,oidc-hardcoded-claim-mapper`: the controller holds `manage-clients` and no `manage-realm`, and Keycloak 26.8.2 lets such an administrator write only the mapper types listed there (`ProtocolMappersResource.requireManageProtocolMappers`);
- the identity provider `host-kubernetes` (type `kubernetes`, issuer = the cluster's service account issuer, read from the EKS API);
- the client `spec.identity.controllerClientId`: authenticator `federated-jwt`, bound to that provider and to the subject `system:serviceaccount:<controller namespace>:<controller service account>`, full scope off, default scopes exactly `basic` and `roles`, with the optional scope `kc-admin-api` that carries `manage-clients` and `manage-identity-providers` of `realm-management`;
- the group `/forgejo` (Forgejo's login; the client `forgejo` and its mapper `group_paths` stay the chart's realm import's);
- in an installation with an end only: the synthetic user `spec.identity.probeUser`. Its password is drawn by Secrets Manager during the apply, written write-only to the entry `fabrik/<factory>/<installation>/zentrale/probe-user` and read back from there into Keycloak, so both hold the same value after a failed apply too.

**The layer's controller does the rest per Stream:** it creates and removes the identity provider of the Stream, the workload client `stream-<name>`, and the login client `stream-<name>-login` (public, code flow with PKCE) with its audience, group and `human` mappers. So this root writes no login client and no group mapper.

## Start

The second step of a rollout (`tools/ausrollen/ausserhalb-iac.md`, A5.1): a plain `make ausrollen` leaves this unit out, since the provider reaches Keycloak only through a port-forward that exists after `../wurzel`. With `infra/tunnel.sh <installation>` running, each in its own terminal:

```bash
python3 infra/zentrale/wurzel/keycloak_proxy.py --context "$INSTALLATION"   # prints its port <p>; auto-reconnects across rollouts
make ausrollen INSTALLATION="$INSTALLATION" KEYCLOAK_PROXY=http://127.0.0.1:<p>
```

Alternatively, run a separate port-forward (`kubectl --context "$INSTALLATION" -n zentrale port-forward --address 127.0.0.1 service/keycloak 18443:8443`) and `python3 infra/zentrale/wurzel/keycloak_proxy.py 18443`, restarting the port-forward whenever Keycloak rolls.

Before OpenTofu runs `plan`, `apply`, `destroy`, or `refresh`, the unit's read-only `before_hook` (`wait_ready.py`, configurable via `KEYCLOAK_WAIT_TIMEOUT` default 300 s and `KEYCLOAK_WAIT_INTERVAL` default 5 s) waits for `Deployment/keycloak` to complete its rolling update (skipped on teardown so a degraded `1/2` installation can still be destroyed; on a teardown rerun where `zentrale/keycloak` is already absent, the hook exits `0` without requiring `KEYCLOAK_PROXY`) and verifies HTTP `200` from `/realms/master/.well-known/openid-configuration` through `KEYCLOAK_PROXY` against `keycloak-tls`'s public CA from `CertificateRequest` (never reading a Secret). The unit hands `KEYCLOAK_PROXY` to its own run as `HTTPS_PROXY` (with `NO_PROXY=amazonaws.com,opentofu.org,github.com,githubusercontent.com,127.0.0.1,localhost`), so only the Keycloak provider goes through the proxy. A teardown never leaves the unit out: without the proxy the `before_hook` stops there, before the release goes. The provider logs in as Keycloak's bootstrap admin from the Secrets Manager entry `fabrik/<factory>/<installation>/zentrale/keycloak-bootstrap`, read as an ephemeral value; the PushSecret `keycloak-bootstrap` of the host chart makes it, and an installation with an end loses it at its teardown. A plan before cert-manager issued `keycloak-tls` stops with a message instead of an unverified connection.

## What lands in its state

No secret value. The controller's client gets a write-only random secret (`client_secret_wo`, version `1`); provider 5.10.0 then stores only the version and never reads the generated secret back (`provider/resource_keycloak_openid_client.go`, the branch on `client_secret_wo_version`). The client `realm-management`, read as a data source for its roles, is a bearer-only management client Keycloak creates without a secret (`KeycloakModelUtils.createManagementClient`). The Keycloak login and the probe user's password are ephemeral or write-only.

## Outputs

`issuer` (`https://<identityHost>:8443/realms/<realm>`), `admin_url` (`https://<identityHost>:8443/admin/realms/<realm>`), `realm`, `issuer_ca_pem` (public CA of `keycloak-tls`), `probe_user` (name and secret entry, never a value).

## Protection

For an installation without an end the unit generates `prevent_destroy` on every resource of this root: a plan that would remove a Keycloak object stops.

## Open on EKS

Keycloak's `kubernetes` identity provider was tried by the layer on k3s only. On EKS the issuer of service account tokens is a public URL of AWS, and Keycloak 26.8.2 sends its pod's token to the key endpoint whenever the token's issuer is the configured one, which that endpoint refuses (<https://github.com/keycloak/keycloak/issues/54193>). The Keycloak pod therefore mounts no token, and Keycloak asks without one (`KubernetesJwksEndpointLoader`). The first apply on a probe checks it with the controller's token request; if Keycloak still cannot load the keys, the fallback is an identity provider of type `oidc` on the issuer's `jwks_uri`.

## Mode C

No model takes part.
