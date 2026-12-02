# Zentrale: identity service and Git of one installation

Helm chart of the release `zentrale` in the namespace `zentrale` (SPEC 4.7, 4.8, 6.1, 6.2): Keycloak with two pods and Forgejo with one, both on the installation's RDS database ([`infra/datenbank`](../datenbank/README.md)). No model gateway and no kernel; nothing here needs them.

| Part | What |
|---|---|
| chart (this directory) | Keycloak, Forgejo, their certificates, the Job that writes the database roles, the Forgejo admin Job |
| [`wurzel/`](wurzel/README.md) | OpenTofu root that applies the chart; outputs `api_url`, `declaration_repo_url` |
| [`keycloak/`](keycloak/README.md) | OpenTofu root of the realm; outputs `issuer`, `admin_url`, `realm`, `issuer_ca_pem` |
| `eingabe/<installation>.yaml` | input of `wurzel/` (schema beside it); everything else comes from the manifest `infra/installationen/<installation>.yaml` |

## What the release holds

- **Keycloak** (`templates/keycloak.yaml`): 2 replicas, `KC_CACHE=ispn` with the default `jdbc-ping` stack, `KC_HOSTNAME=https://<spec.eintritt.identityHost>:8443`. The pod mounts no service account token: the identity provider of type `kubernetes` reads the public keys of the EKS issuer without one (keycloak/keycloak#54193). The realm `spec.identity.realm` is imported at the first start with `"loginTheme": "nexus"`, `"accessTokenLifespan": 900`, `"accessCodeLifespanLogin": 900` (15m, tightened from Keycloak's 30m default to align with the 15m token and target `oauth2-proxy` CSRF window), the client `forgejo` (with `baseUrl` on fresh imports), and its mapper `group_paths`. The static dark-mode `nexus` login theme (`themes/nexus/login/`: `theme.properties`, `template.ftl`, `error.ftl`, `info.ftl`, `resources/css/nexus.css`, `messages/messages_{de,en}.properties`; zero Java, zero custom JS, zero executable inline `<script>` tags — keeping only upstream's declarative `rfc4648` JSON import map and deliberately omitting `authChecker.js` multi-tab polling and `data-once-link` click-guard inline scripts — zero `?no_esc` sinks, zero external URLs, `data:image/svg+xml` Nexus wordmark in `nexus.css` plus inline-SVG threshold accent in `template.ftl`, calm error/info status cards in `error.ftl` and `info.ftl` with a primary `nx-btn nx-btn-primary` CTA whenever `client.baseUrl` / `pageRedirectUri` / `actionUri` is set, default `en` copy in `messages_en.properties` with `messages_de.properties` and the zero-JS locale switcher active when realm internationalization is enabled) is rendered into `ConfigMap/keycloak-login-theme` and mounted read-only (`defaultMode: 0444`, no `subPath`) at `/opt/keycloak/themes/nexus/login` via ConfigMap `items` paths; Pod template annotation `checksum/login-theme` rolls Keycloak on theme changes. The NetworkPolicy `zentrale-keycloak` admits 8443 only from `zentrale`, Argo CD, the controller's namespace, the vCluster pods of Stream namespaces (`<labelPrefix>/stream`) and, with `spec.eintritt.appDomain` (`applicationsEnabled`), each Stream's application/terminal login proxy `apps-login` in Stream namespaces labelled `<labelPrefix>/applications: "true"` or `<labelPrefix>/terminal: "true"` (`docs/SPEC.md` 4.4), the cache ports only between its pods. A rolling update replaces one pod at a time (`maxSurge: 0`); the PodDisruptionBudget `keycloak` lets a drain evict one pod at a time, and the scheduler prefers to spread the pods over zones (`ScheduleAnyway`), which never leaves a pod unscheduled.
- **Forgejo** (`templates/forgejo.yaml`): one pod, repositories on the claim `forgejo-data` (5 GiB, kept when the release goes unless the installation has an end), console logging with `[log] ROOT_PATH = /var/log/forgejo` backed by a bounded `emptyDir` (`sizeLimit: 16Mi`) so `forgejo doctor check` path checks pass without writing to the PVC, login through Keycloak for members of the group `/forgejo`, who land in the team `deklaration` of the declaration repository's organisation, webhooks only to the hosts of `forgejoWebhookHosts`. Its snapshots: [`infra/forgejo-sicherung`](../forgejo-sicherung/README.md).
- **Certificates** (`templates/tls.yaml`): the release's own CA `zentrale-ca` through cert-manager; `keycloak-tls` carries the Service name, which is the identity host.
- **Database roles** (`templates/datenbank-rollen.yaml`): a Job runs `infra/datenbank/bootstrap.sql` (and, when enabled under `spec.core`, `bootstrap-kern.sql`, `bootstrap-enterprise.sql` with its five least-privilege roles including NOLOGIN `outbox_worker` and `siegel_eigner`, and `bootstrap-rule-store.sql`) as the RDS master strictly inside namespace `zentrale`, whose login an ExternalSecret reads. Both are pre-install and pre-upgrade hooks: the roles exist before Keycloak and Forgejo start (optional core workloads are synced by Argo CD and gated separately by `kernelReady` / `rds.ready`), and the Secret with the master login goes when the Job ends (on success and on failure). It needs the External Secrets Operator with the SecretStore `secrets-manager` in `zentrale` (host chart, `infra/cell-addons`) before the release.
- **Argo CD's read access** (`templates/argocd-deklaration.yaml`): SecretStore and ExternalSecret in `argocd` that write the repository Secret `deklaration-repo` from the token the bootstrap step stores in `argocd/argocd-deklaration`.
- **Secrets:** the release makes none. `keycloak-db`, `forgejo-db`, `keycloak-bootstrap`, `forgejo-oidc` and `forgejo-security` come from the host chart (`infra/host/chart/vorlagen/external-secrets/namensraeume/zentrale.yaml`): a `Password` generator per Secret, a `PushSecret` that writes the values once into Secrets Manager, an `ExternalSecret` that reads them back. Pods that start before them wait. **Rotation** (`docs/SPEC.md` 6.8, steps in `tools/ausrollen/ausserhalb-iac.md`, issue #10): after the new values are in Secrets Manager and read back, `rotation` of the input goes up by one; the next apply reruns the Job `datenbank-rollen` and then restarts Keycloak and Forgejo, whose init container writes the client secret of `forgejo-oidc` into its login source at every start.
- **Forgejo admin** (`templates/forgejo-admin.yaml`, with `forgejoAdmin`): a post-install and post-upgrade Job on the pinned Forgejo image runs a script with Forgejo's CLI and curl: the account `bau-admin` only if it is missing, its token in the Secret `forgejo-bau-admin` only if that is missing (scopes `write:admin,write:organization,write:repository,write:issue,read:user`), and it stops before any write when the Secret exists without the account. The bootstrap step reads the Secret. It reaches the API server by a `CiliumNetworkPolicy` with `toEntities: [kube-apiserver]`.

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

`python3 infra/zentrale/render_test.py` and `python3 infra/zentrale/login_theme_test.py` render the chart with the values the root passes for the example installation and check the Keycloak Deployment, static `nexus` login theme contract, ConfigMap mount layout, and OpenTofu wiring (part of `make pre-ci`; needs `helm`). The proof of the release is its apply on a probe installation.

## Operation without a model

No model takes part.
