# Realm of the identity service

OpenTofu root (SPEC 4.7), applied after [`../wurzel`](../wurzel/README.md). It provides what the workspace layer needs before its controller starts, and nothing wider:

- the realm `spec.identity.realm`, adopted from the chart's realm import (an `import` block) with `admin_permissions_enabled = true` (Keycloak 26.8.2 fine-grained admin permissions v2), `edit_username_allowed = false` (preventing users from self-editing their username for display identity and Git-author attribution), `access_token_lifespan = "15m"`, `access_code_lifespan_login = "15m"` (900 s, tightened from Keycloak's 30m default to align with the 15m token and target `oauth2-proxy` CSRF window), and `login_theme = "nexus"` (served from the read-only `ConfigMap/keycloak-login-theme` mounted by `../wurzel`);
- the group tree of `spec.identity.groupScheme` with the roles `admin`, `gitops`, and `lead` for the union of two sets of Streams ([`streams/`](streams/main.tf), checked offline by `streams/streams.tftest.hcl`): the Streams listed in `spec.identity.streams`, and the Streams declared by pull request, read from the host cluster as the namespaces `stream-<name>` labelled `<spec.workspaces.labelPrefix>/stream=<name>` and `<spec.workspaces.labelPrefix>/installation=<installation>`, which delivery renders for each Stream file of the declaration repository and keeps in every lifecycle (the layer's `SPEC.md` 4.4, 5.7). A listed Stream keeps its groups whatever the read returns, so a fresh installation before its first Stream and a read that returns too little plan no destroy. This root is the groups' one writer; the controller writes none. A Stream declared only by pull request gets its groups at the next apply of this root after its namespace exists; memberships are set by a realm admin, and nobody except the installation's identity admin can create groups (comma-free group paths invariant for `oauth2-proxy`);
- per-Stream read-only FGAP v2 permissions for each Stream's `lead` group: `realm-management` `query-groups` only (never `view-users`, `query-users`, or `manage-*`), `["view", "view-members"]` strictly on that Stream's own group (`ebene2`) and leaf groups (`admin`, `gitops`, `lead`), and `["view"]` only (never `view-members`) on the shared factory parent (`ebene1`) so a Stream lead navigates only to their own Stream in Keycloak's Groups console and gets 403 on sibling Streams and `/users`; with Streams declared, `query-groups` is also mapped onto Keycloak's shared scope `kc-admin-api` (`keycloak_generic_role_mapper.admin_api_lead`), without which the lead's console token carries neither that scope nor the admin API's audience and every admin REST call answers 401;
- the realm attribute `allowedProtocolMapperTypesForClientAdministrators` = `oidc-audience-mapper,oidc-group-membership-mapper,oidc-hardcoded-claim-mapper,oidc-usermodel-client-role-mapper,oidc-usermodel-property-mapper`: the controller holds `manage-clients` and no `manage-realm`, and Keycloak 26.8.2 lets such an administrator write only the mapper types listed there (`ProtocolMappersResource.requireManageProtocolMappers`), covering `stream-<name>-login`, `UX-1a` `applicationRoles` client-role mappers, and `stream-<name>-apps` `app-preferred-username` (`preferred_username` display/Git-author identity with `edit_username_allowed = false`; apply this root before rolling out a `workspace-controller` revision that reconciles `app-preferred-username`);
- the identity provider `host-kubernetes` (type `kubernetes`, issuer = the cluster's service account issuer, read from the EKS API);
- the client `spec.identity.controllerClientId`: authenticator `federated-jwt`, bound to that provider and to the subject `system:serviceaccount:<controller namespace>:<controller service account>`, full scope off, default scopes exactly `basic` and `roles`, with the optional scope `kc-admin-api` that carries `manage-clients` and `manage-identity-providers` of `realm-management`;
- optionally (when `spec.workspaces.connect` is set): the confidential connect page OIDC client `spec.workspaces.connect.clientId` (code flow with PKCE `S256`, `base_url` `https://<connectHost>[:<entryPort>]/`, redirect URI `https://<connectHost>[:<entryPort>]/oauth2/callback`, exhaustive default scopes `basic`, `profile`, `email`, empty optional scopes, full-path group mapper emitting `spec.identity.groupClaim` into ID token and userinfo), whose `client-secret` and 32-byte URL-safe base64 `cookie-secret` are generated ephemerally, stored write-only in Secrets Manager `fabrik/<factory>/<installation>/<controller namespace>/<credentialsSecretName>`, and read back ephemerally for `client_secret_wo`;
- optionally (when `spec.core` is set): the enabled `bearerOnly` realm client `spec.core.kernelAudience` (all flows off, write-only unused `client_secret_wo`) targeted by each Stream's W5 RFC 8693 human token-exchange client;
- the group `/forgejo` (Forgejo's login; the client `forgejo` and its mapper `group_paths` stay the chart's realm import's);
- in an installation with an end only: the synthetic user `spec.identity.probeUser`. Its password is drawn by Secrets Manager during the apply, written write-only to the entry `fabrik/<factory>/<installation>/zentrale/probe-user` and read back from there into Keycloak, so both hold the same value after a failed apply too.

**The layer's controller does the rest per Stream:** it creates and removes the identity provider of the Stream, the workload client `stream-<name>`, the login client `stream-<name>-login` (public, code flow with PKCE) with its audience, group and `human` mappers, and (with `core`) the token-exchange client `stream-<name>-kernel`. So this root writes no per-Stream login client.

## Start

The second step of a rollout (`tools/ausrollen/ausserhalb-iac.md`, A5.1): a plain `make ausrollen` leaves this unit out, since the provider reaches Keycloak only through a port-forward that exists after `../wurzel`. With `infra/tunnel.sh <installation>` running, each in its own terminal:

```bash
python3 infra/zentrale/wurzel/keycloak_proxy.py --context "$INSTALLATION"   # prints its port <p>; auto-reconnects across rollouts
make ausrollen INSTALLATION="$INSTALLATION" KEYCLOAK_PROXY=http://127.0.0.1:<p>
```

Alternatively, run a separate port-forward (`kubectl --context "$INSTALLATION" -n zentrale port-forward --address 127.0.0.1 service/keycloak 18443:8443`) and `python3 infra/zentrale/wurzel/keycloak_proxy.py 18443`, restarting the port-forward whenever Keycloak rolls.

Before OpenTofu runs `plan`, `apply`, `destroy`, or `refresh`, the unit's read-only `before_hook` (`wait_ready.py`, configurable via `KEYCLOAK_WAIT_TIMEOUT` default 300 s and `KEYCLOAK_WAIT_INTERVAL` default 5 s) waits for `Deployment/keycloak` to complete its rolling update (skipped on teardown so a degraded `1/2` installation can still be destroyed; on a teardown rerun where `zentrale/keycloak` is already absent, the hook exits `0` without requiring `KEYCLOAK_PROXY`) and verifies HTTP `200` from `/realms/master/.well-known/openid-configuration` through `KEYCLOAK_PROXY` against `keycloak-tls`'s public CA from `CertificateRequest` (never reading a Secret). The unit hands `KEYCLOAK_PROXY` to its own run as `HTTPS_PROXY` (with `NO_PROXY=amazonaws.com,opentofu.org,github.com,githubusercontent.com,127.0.0.1,localhost`), so only the Keycloak provider goes through the proxy. A teardown never leaves the unit out: without the proxy the `before_hook` stops there, before the release goes. The provider logs in as Keycloak's bootstrap admin from the Secrets Manager entry `fabrik/<factory>/<installation>/zentrale/keycloak-bootstrap`, read as an ephemeral value; the PushSecret `keycloak-bootstrap` of the host chart makes it, and an installation with an end loses it at its teardown. A plan before cert-manager issued `keycloak-tls` stops with a message instead of an unverified connection.

## What lands in its state

No secret value. Every `keycloak_openid_client` (`controller`, optional `connect`, optional `kernel_audience`) supplies `client_secret_wo` with `client_secret_wo_version`, so provider 5.10.0 stores only the version and never writes a generated secret back into state (`provider/resource_keycloak_openid_client.go`, the branch on `client_secret_wo_version`). The client `realm-management`, read as a data source for its roles, is a bearer-only management client Keycloak creates without a secret (`KeycloakModelUtils.createManagementClient`), and `admin-permissions` is looked up via `data "keycloak_saml_client"` so provider 5.10.0 never requests `/client-secret` (avoiding Keycloak 26.8.2's HTTP 403 on internal clients and keeping state secret-free). The Keycloak login, the connect `client-secret`/`cookie-secret`, and the probe user's password are all ephemeral or write-only.

## Outputs

`issuer` (`https://<identityHost>:8443/realms/<realm>`), `admin_url` (`https://<identityHost>:8443/admin/realms/<realm>`), `realm`, `issuer_ca_pem` (public CA of `keycloak-tls`), `probe_user` (name and secret entry, never a value).

## Protection

For an installation without an end the unit generates `prevent_destroy` on every Keycloak object and Secrets Manager secret container (`aws_secretsmanager_secret`) of this root: a plan that would remove one stops. `aws_secretsmanager_secret_version` is excluded from `prevent_destroy` so bumping `spec.workspaces.connect.secretVersion` rotates the secret version cleanly while keeping the container protected.

## What a plan shows on an existing installation

The first apply of this root after the read of Stream namespaces was added keeps every resource address (`keycloak_group.blatt["<factory>/<stream>/<role>"]` and so on), so no object moves and no `import`, `moved` or `removed` block is needed. Since the read only adds to `spec.identity.streams`, the plan shows:

- no change for a listed Stream, whether or not its namespace exists;
- for a Stream with a namespace that is not listed: its group `<factory>/<stream>`, its three groups, `keycloak_group_roles.stream_lead`, `keycloak_openid_client_group_policy.stream_lead` and `keycloak_group_admin_permissions.stream_lead` to add, and `keycloak_openid_client_group_policy.factory_leads` updated in place with its lead group (with no listed Stream: also the Factory's group, `factory_view` and `factory_leads` to add);
- nothing to destroy.

Read the plan before the apply: `make ausrollen-plan INSTALLATION=<installation> KEYCLOAK_PROXY=http://127.0.0.1:<port>` and look at this unit's `to destroy` count, which is `0`.

## Removing a Stream's groups

A Stream's groups go, with their members, only once both hold: its name is off `spec.identity.streams` and its namespace `stream-<name>` is gone (the layer's `SPEC.md` 4.6, the Stream's deletion). The next plan then destroys `keycloak_group.ebene2["<factory>/<stream>"]`, its three `keycloak_group.blatt`, and `stream_lead` of `keycloak_group_roles`, `keycloak_openid_client_group_policy` and `keycloak_group_admin_permissions`, and updates `factory_leads` in place (with the last Stream also the Factory's group, `factory_view` and `factory_leads`).

- In an installation with an end that plan applies.
- In an installation without an end `prevent_destroy` refuses it, and every later plan of this root stops until the objects are gone. The way out is the hand step A6.8 of `tools/ausrollen/ausserhalb-iac.md`: a realm admin deletes them in Keycloak, and the next plan's refresh drops them from state. No `state rm`.

## Open on EKS

Keycloak's `kubernetes` identity provider was tried by the layer on k3s only. On EKS the issuer of service account tokens is a public URL of AWS, and Keycloak 26.8.2 sends its pod's token to the key endpoint whenever the token's issuer is the configured one, which that endpoint refuses (<https://github.com/keycloak/keycloak/issues/54193>). The Keycloak pod therefore mounts no token, and Keycloak asks without one (`KubernetesJwksEndpointLoader`). The first apply on a probe checks it with the controller's token request; if Keycloak still cannot load the keys, the fallback is an identity provider of type `oidc` on the issuer's `jwks_uri`.

## Operation without a model

No model takes part.
