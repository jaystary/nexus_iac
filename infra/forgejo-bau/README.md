# Forgejo bootstrap of the layer's part

`bootstrap.py` brings the layer's part of an installation's Forgejo to the state `docs/SPEC.md` 4.8 describes: the
organisation and the private declaration repository of `spec.git.declarationRepo` with its first commit `tombstones.yaml`,
the rule of `main`, the team `deklaration`, Argo CD's reading account `argocd-deklaration` with its token in Secrets Manager,
and the webhook to the layer's controller, signed with the key `infra/external-secrets` makes. It is the hand step
`forgejo-bootstrap` (A5.2 of `tools/ausrollen/ausserhalb-iac.md`); a second run writes nothing.

## Start

```sh
python3 infra/forgejo-bau/bootstrap.py [--dry-run] [--rotate] <installation>
```

Preconditions: the release `zentrale` with `forgejoAdmin: true` (its Job `forgejo-admin` writes the admin token Secret
`zentrale/forgejo-bau-admin`), `infra/external-secrets` applied (the containers `argocd/argocd-deklaration` and
`<controller namespace>/<webhookSecretName>`), `kubectl --context <installation>` and an AWS profile that may write those
containers. The script opens its own port-forward to `service/forgejo` on a free local port; `--connect 127.0.0.1:<port>`
names another one. `--dry-run` prints the writes it would make (method and path, never a body).

## Configuration

Nothing but the manifest `infra/installationen/<installation>.yaml`: `spec.factory`, `spec.git.declarationRepo`,
`spec.git.statusContext`, `spec.workspaces.controller.namespace` and `.webhookSecretName`, linted by
`installation.schema.json`. An installation without `spec.git` is refused (exit 2).

## Rotation

`--rotate` (`docs/SPEC.md` 6.8, step B3.7) deletes each technical account with all its tokens, since Forgejo 15.0.11
deletes a single token only with basic auth, which the chart turns off; it makes the account again with one new token in
Secrets Manager and writes the webhook's key again from Secrets Manager.

## Operation in Mode C

No model is involved: the script is a fixed sequence of REST calls, Forgejo's CLI for the token, and the AWS CLI for
Secrets Manager. Exit 0 done, 1 Forgejo or cluster failed, 2 input refused. Its test is `schicht_test.py` (in `make pre-ci`).
