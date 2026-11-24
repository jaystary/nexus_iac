# AGENTS.md

A walkthrough for a coding agent, or a person, who rolls out one Cell with this package: from the checkout to "Factory
ready", and back down again. `README.md` is the reference; this file is the path through it. The picture of what gets
built is `docs/factory-iac.svg`.

The order of record is `tools/ausrollen/ausserhalb-iac.md` (German), section "Reihenfolge einer Cell". Step numbers below
are its row numbers. Where this file and that table differ, the table is right.

## Rules before you touch anything

- **Plan before apply.** `make ausrollen-plan CELL=<cell>` applies nothing. Read it before every first apply of a Cell and
  before every teardown.
- **One Cell, named every time.** Every command carries `CELL=<cell>` or `--context <cell>`. Never act on a Cell you were
  not asked to change. A permanent Cell and the `kontoweiteCell` cannot be torn down; do not try to work around
  `prevent_destroy`.
- **Never print a secret.** Secrets go from one command into the next through a pipe (step 7 shows the form). Nothing
  secret belongs in a file of the repository, in a commit or in your report.
- **Never delete state.** No `tofu state rm`, no deleting of the state bucket or of KMS keys by hand. A teardown leaves
  the keys out; scheduling them for deletion is its own step with a seven-day window.
- **Clean tree on `main`.** The rollout reads the checkout. Commit an input change before the run that needs it, one
  commit per step that asks for one.
- **Some steps need a person.** They are marked *person* below. Stop there, hand over the exact command or the place in
  the documentation, and continue when the check of that step passes. Do not log in as someone else.
- **`make ausrollen` may always run again.** A unit without a change stays untouched. A unit whose precondition is
  missing fails with the reason its root gives; do the step it names, then run again. Do not rerun the same failure a
  third time: find the cause.

## 1. Prepare the checkout

The package runs on top of a checkout of the Factory repository at the commit `paket.json` names (`README.md`, "Using
release 1 on top of a Factory checkout"):

```sh
git -C ../factory checkout "$(python3 -c 'import json; print(json.load(open("paket.json"))["quelle"]["commit"])')"
rsync -a --exclude /.git --exclude /README.md --exclude /AGENTS.md --exclude /Makefile --exclude /.gitignore \
  --exclude /paket.json --exclude /docs/factory-iac.svg --exclude /docs/handover-betrieb-haertung.md ./ ../factory/
cd ../factory
```

Check the tools against the table "Prerequisites" in `README.md` (OpenTofu, Terragrunt, kubectl, Helm, AWS CLI with the
Session Manager plugin). Set `AWS_PROFILE` to the profile of the admin identity, never to the account's root user.

## 2. Declare the Cell

Everything that names the Cell, the account, the Factory or a Stream is an input file (`README.md`, "Input files"). Copy
the example Cell and change the values:

- `infra/zellen/<cell>.yaml`: the Cell manifest. `spec.lebensdauer` with a date makes it a Cell that can be torn down.
- `infra/konten/<account>.yaml`: the account file; add the Cell to `spec.budgetDeckel.cells`.
- `infra/zentrale/eingabe/<cell>.yaml`: the Zentrale. For an empty Cell it starts with the line `keycloakBereit: false`.
- `infra/forgejo-bau/eingabe/<cell>.json`, and the inputs of `infra/hold`, `infra/ledger`, `infra/fragen`,
  `infra/external-secrets`.
- `blaupause/factories/<factory>.yaml`: the Factory with its Streams.

```sh
python3 infra/zellen/check.py && python3 infra/konten/check.py     # schemas and cross-checks of the inputs
```

Commit the inputs. In an account that has never been rolled out, the first apply of `infra/konto` is a hand step
(*person*, table A of the order): it creates the state bucket every other root needs.

## 3. Plan

```sh
make ausrollen-plan CELL=<cell>
```

Expected for an empty Cell: `infra/konto` and `infra/cell` plan their objects; units that need the cluster fail to plan
until it exists. Nothing of another Cell may appear. If it does, stop.

## 4. The AWS base and the way into the cluster (steps 1 to 4)

```sh
make ausrollen CELL=<cell>                              # run 1: network, EKS, keys, buckets, roles
AWS_PROFILE=<profile> bash infra/tunnel.sh <cell>       # step 2, in its own terminal, open until the end
kubectl --context <cell> get --raw /readyz              # check: ok
```

The EKS API has no public endpoint; every later unit and check goes through the tunnel. `net/http: TLS handshake timeout`
against `127.0.0.1` means the tunnel session went stale: start it again, then repeat the command.

Step 3 (`make spiegel CELL=<cell>`) only for a Cell with its own registry. Step 4 checks that cert-manager's CRDs exist
before the Zentrale needs them.

## 5. The Zentrale (steps 6 to 8)

```sh
make ausrollen CELL=<cell>                              # run 2: PostgreSQL, Keycloak, Forgejo; Keycloak not written yet
```

Step 7 copies the Keycloak bootstrap admin into Secrets Manager with one piped command (the row in the table; nothing is
printed). Then open the second port-forward of step 2 to Keycloak, remove the line `keycloakBereit: false` from
`infra/zentrale/eingabe/<cell>.yaml`, commit, and run again:

```sh
make ausrollen CELL=<cell>                              # run 3: the realm, Argo CD, External Secrets
```

## 6. First login and the leads (steps 9 and 10) — *person*

The owner creates their account in the realm and logs in to Forgejo once (`infra/zentrale/README.md`, "Erster Login in
einer weiteren Cell"). This cannot be automated: the subjects of the Factory's leads exist only after it. Then the
subjects go into `blaupause/factories/<factory>.yaml`, one commit.

```sh
! grep -q 'oidc:\${' blaupause/factories/<factory>.yaml   # check: no placeholder left
```

## 7. Forgejo and the first sync (steps 11 to 17)

```sh
python3 infra/forgejo-bau/bootstrap.py <cell>                                   # step 12: organisations, repositories, tokens
AWS_PROFILE=<profile> bash infra/forgejo-bau/zell_push.sh <cell> "$(git rev-parse HEAD)"   # step 14: main into the Cell's Forgejo
make ausrollen CELL=<cell>                                                      # run 3b: the root Application bootstrap
kubectl --context <cell> wait application/bootstrap -n argocd \
  --for=jsonpath={.status.operationState.phase}=Succeeded --timeout=0s          # step 17
```

From here Argo CD syncs everything in the cluster that is not the Zentrale, Argo CD itself or External Secrets. After
every later commit, push with `zell_push.sh` again; Argo CD reads the Cell's Forgejo, not your checkout.

## 8. To "Factory ready" (steps 20 to 24)

```sh
kubectl --context <cell> wait pod/spire-server-0 -n spire --for=condition=Ready --timeout=0s   # step 20
make ausrollen CELL=<cell>                                                      # run 3c: values the running Cell gives back
python3 infra/forgejo-bau/bootstrap.py <cell>                                   # step 22: what only exists with the Factory
```

"Factory ready" is these checks, all true (step 24):

```sh
kubectl --context <cell> wait application/bootstrap -n argocd --for=jsonpath={.status.operationState.phase}=Succeeded --timeout=0s
kubectl --context <cell> wait application/bootstrap -n argocd --for=jsonpath={.status.health.status}=Healthy --timeout=0s
for c in VClusterReady StreamsReady GitOpsSynced; do
  kubectl --context <cell> wait factories.fabrik.example.org/<factory> --for=condition=$c --timeout=0s
done
```

If a check is false, look at what Argo CD reports for the object, fix the cause in the checkout, commit, push with
`zell_push.sh`, and run `make ausrollen` again where a root is involved. Do not patch objects in the cluster by hand:
each has one writer, and the next sync overwrites you.

## 9. After "Factory ready" (steps 25 to 28)

```sh
make ausrollen CELL=<cell>                              # run 4: Management Plane backend, Event Log, system database
make ausrollen CELL=<cell>                              # again: reports no change
```

Still waiting by design: the Factory API until the Charters of the Streams are signed (step 27, *person*), and the
capabilities after them (step 28). `README.md`, "Proof status", says which of these steps have been run.

## 10. Teardown

Only for a Cell with an end date (`python3 infra/zellen/check.py --ende <cell>` exits 0). Tunnel and the Keycloak
port-forward stay open.

```sh
make abbauen-plan CELL=<cell>        # read it: no KMS key, nothing of another Cell
make abbauen CELL=<cell>             # one command; if a unit stops, the same command continues
```

Then check that nothing is left and schedule the Cell's keys for deletion (steps 4 and 5 of "Abbau einer Cell" in the
order). Ask EC2 itself; the tagging index still lists removed instances for hours.

## What to report

State what ran and what it returned: the commit, the units that changed, each check with its result, every step a
person did, and anything you did by hand that the order does not list. If a step is not done, say so.
