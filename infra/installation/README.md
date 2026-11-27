# `infra/installation`

Output-only OpenTofu root computing the workspace layer's `workspaces/v1` `installation.yaml` (`docs/SPEC.md` section 5).

## Purpose and Boundaries

- Creates no AWS, Kubernetes, or Git resources and declares no `provider`, `resource`, `data`, or `module` blocks.
- Reads only the single installation manifest `infra/installationen/<installation>.yaml` and upstream root outputs (`infra/cell`, `infra/zentrale/wurzel`, `infra/zentrale/keycloak`) through Terragrunt `dependency` blocks.
- Resolves mirrored upstream chart and image digests fail-closed from `infra/spiegel/images.txt` under `<registry>/spiegel/...`.
- Emits one output, `installation_yaml`. It reaches `main` of the declaration repository only through a pull request (`tools/ausrollen/ausserhalb-iac.md`).

## Offline Check and Drift Detection

`make pre-ci` runs `python3 infra/installation/check.py`, which checks the vendored schema pin (`schema/PIN.json`), verifies `golden/nordwind.installation.yaml` for generator drift and validates it with the toolchain-pinned `jv` binary against `schema/installation.schema.json`, verifies `spec.knoten.sandboxed` forwarding (`sandboxedNestedVirtualization` and `sandboxedInstanceFamilies`, defaulting to `["m7i"]` whenever `spec.knoten.sandboxed` is declared and omitted only when `spec.knoten.sandboxed` is absent) across nested-virtualization, bare-metal, omitted, and invalid-input cases, verifies optional W1 `core.adapters` emission (`adapterChart`, `spiffeHelperImage`, `podSecurityVersion`, `declared` including optional `kind` forwarding gated on schema support, disjoint `nodeSelector`, negative validation guards, exact 1-to-1 parity with `Application/kernel` `egress.adapters`, and that `NetworkPolicy/model-gateway-internal` does not admit `adapter-*`), verifies optional `core.schedulerRuntime`, `core.schedulers`, and schema-gated `core.gateway.internal*` coordinates against both the live pinned schema and explicit pre-scheduler/pre-internal-gateway schema fixtures, renders a disjoint second installation through `terragrunt.hcl` and OpenTofu without example names, runs the missing-key negative checks (`storage.volumeSnapshotClass`, `core.metricsQuery`), and exercises `terragrunt` `plan` and `show -json` offline against a local backend.

Compare a fresh render of the inputs against `origin/main:installation.yaml` of the declaration repository clone (default `.artifacts/ausrollen/<installation>/deklaration`, override with `DECL_REPO=<path>`; read-only, exits 1 on any difference):

```sh
make installation-diff INSTALLATION=<installation>
```

Regenerate the committed golden render after an intentional change:

```sh
PATH="$(python3 tools/toolchain/fetch.py --dir)/bin:$PATH" PYTHONPATH="$(python3 tools/toolchain/fetch.py --dir)/python" \
  python3 infra/installation/check.py --update-golden
```
