# Forgejo bootstrap of the layer's part

`bootstrap.py` brings the layer's part of an installation's Forgejo to the state `docs/SPEC.md` 4.8 describes: the
organisation and the private declaration repository of `spec.git.declarationRepo` with its first commit `tombstones.yaml`,
its issues unit and the board's labels `kind/epic` and `kind/task`, the rule of `main`, the team `deklaration` (write on
code, pull requests and issues; plus, for a throw-away probe whose `spec.identity.probeUser` includes
`/forgejo`, that non-admin Forgejo user in team `deklaration` for headless PR merges), Argo CD's reading account
`argocd-deklaration` and the controller's Git status account `workspace-controller-git` (decision 18) with their tokens in
Secrets Manager, and the webhook to the layer's controller, signed with the key `infra/external-secrets` makes. It is the
hand step `forgejo-bootstrap` (A5.2 of `tools/ausrollen/ausserhalb-iac.md`); a second run writes nothing.

## Start

```sh
python3 infra/forgejo-bau/bootstrap.py [--dry-run] [--rotate] <installation>
```

Preconditions: the release `zentrale` with `forgejoAdmin: true` (its Job `forgejo-admin` writes the admin token Secret
`zentrale/forgejo-bau-admin`), `infra/external-secrets` applied (the containers `argocd/argocd-deklaration`,
`<controller namespace>/git-token`, and `<controller namespace>/<webhookSecretName>`), `kubectl --context <installation>`
and an AWS profile that may write those containers. The script opens its own port-forward to `service/forgejo` on a free
local port; `--connect 127.0.0.1:<port>` names another one. `--dry-run` prints the writes it would make (method and path,
never a body).

## Configuration

Nothing but the manifest `infra/installationen/<installation>.yaml`: `spec.factory`, `spec.git.declarationRepo`,
`spec.git.statusContext`, `spec.workspaces.controller.namespace` and `.webhookSecretName`, and optionally
`spec.identity.probeUser` (throw-away installations only), linted by `installation.schema.json`. An installation without
`spec.git` is refused (exit 2).

## Rotation

`--rotate` (`docs/SPEC.md` 6.8, step B3.7) replaces the webhook first and then rotates each technical account
(`argocd-deklaration`, `workspace-controller-git`, and with `spec.core` `nexus-kernel-git`) by deleting and recreating
the account with one new token in Secrets Manager (Forgejo 15 deletes a single token only with basic auth, which the
chart turns off). Because Forgejo 15.0.11 `PATCH /repos/{owner}/{repo}/hooks/{id}` ignores `config.secret`
(`routers/api/v1/utils/hook.go`, `editHook`) and exposes no delivery-list REST endpoint, `bootstrap.py` uses one
positive proof order (decision 17: single key, no second slot): before `--rotate`, ESO force-syncs
`Secret/<webhookSecretName>` to the new key and `deploy/workspace-controller` rolls out so every Ready pod starts
strictly after `Secret.data`'s update; `bootstrap.py --rotate` fails closed before writing anything (printing the
force-sync and rollout-restart commands to run first) if the Secret still holds an older key or any Ready pod started at
or before that update. Once ready, `bootstrap.py` creates the replacement hook (`POST`), proves it via
`POST .../hooks/{id}/tests` against the running `workspace-controller` pods' logs — strictly expecting
`webhook_authenticated` with `secret_slot: current` and rolling back the replacement hook on any failure before touching
technical accounts — and only then deletes the old hook(s). A plain run with one matching hook performs no write and no
`kubectl` controller check; a plain run with no existing hook creates it without requiring a controller delivery proof;
a plain rerun that finds a dead or missing token, or one whose scopes differ from the declared ones (read as an admin from
`GET /users/{username}/tokens`, matched by the token's last eight characters), recreates that technical account alone so
stale tokens never accumulate, and repairs drifted or duplicate hooks and board labels.

## Operation without a model

No model is involved: the script is a fixed sequence of REST calls, Forgejo's CLI for the token, and the AWS CLI for
Secrets Manager. Exit 0 done, 1 Forgejo or cluster failed, 2 input refused. Its test is `schicht_test.py` (in `make pre-ci`).
