# Secrets Manager access per namespace for the External Secrets Operator

OpenTofu root (`docs/SPEC.md` 6.8). For each namespace of its input it creates:

- the IRSA role `<installation>-eso-<namespace>`, trusted only by `system:serviceaccount:<namespace>:external-secrets`, with one policy that is also its boundary: `secretsmanager:GetSecretValue` and `DescribeSecret` only on `fabrik/<factory>/<installation>/<namespace>/*`;
- per name under `namensraeume` a Secrets Manager container **without a value**; whoever makes the value writes it, so it never lands in the state;
- for the namespaces under `uebernahme` the statement `TakeOver`: `CreateSecret` and `TagResource` only on the named entries (and `DeleteSecret` in an installation with an end). The host chart's `PushSecret`s write these entries once from their `Password` generators (`infra/host/chart/vorlagen/external-secrets/namensraeume/`); no `PutSecretValue`, so the cluster never overwrites a value;
- per entry under `erzeugen` one random value, written write-only (never in state or plan); a higher `version` writes a new one (rotation);
- when `spec.core` is declared, the kernel views cursor sealing key `fabrik/<factory>/<installation>/core/kern-views-key` (64 lowercase hex digits derived via `sha256` from an ephemeral 64-char CSPRNG password, encrypted under the installation's KMS key `ebs_key_arn` from `infra/cell`, written write-only so no key enters state or plan; rotated by bumping `spec.core.viewsKeyVersion`) and the N11c subject HMAC keyring (`D-11`, Issue `#188`: version 1 stays immutably at `fabrik/<factory>/<installation>/core/kern-subject-hmac-keys` with `kid: k1`, `secret_string_wo_version = 1`, and `lifecycle { ignore_changes = [secret_string_wo_version] }` so pre-`0.1.56` in-place rotated installations never overwrite live key material on upgrade; every rotated version `N >= 2` gets its own immutable KMS-encrypted write-only secret `fabrik/<factory>/<installation>/core/kern-subject-hmac-keys-v<N>` with `{"kid":"k<N>","key":"<64 lower-hex>"}`, automatically retaining `[V - 1]` when `spec.core.subjectHmacPreviousKeyVersions` is omitted or up to 16 explicit previous versions `< V`, and supporting emergency compromise purge via `subjectHmacPreviousKeyVersions: []`; never re-list a previously dropped version, apply `infra/external-secrets` first when adding versions and `infra/cell-addons` first when purging/dropping old versions, and check `B3.12` / `Host chart 0.1.56` in `tools/ausrollen/ausserhalb-iac.md`), together with separate `kms:Decrypt` statements (`DecryptKernViewsKey`, `DecryptKernSubjectHmacKeys`) on `<installation>-eso-core` scoped strictly to `ebs_key_arn`, `kms:ViaService = secretsmanager.<region>.amazonaws.com`, and each exact active/retained secret ARN (revoking KMS decrypt immediately when a retired version leaves `subjectHmacPreviousKeyVersions`);
- when `spec.core.adapters[]` declares a `kind: schema-pg-rds` adapter, the transaction seal key `fabrik/<factory>/<installation>/adapter-<name>/enterprise-seal-key` (`DecryptEnterpriseSealKey`, rotated via `rds.sealKeyVersion`) and the shared N21b request-assertion HMAC keyring (Issue `#134`: one ephemeral 64-char CSPRNG password hashed via `sha256` into `{"active":{"kid":"k<assertionKeyVersion>","key":"<64 lower-hex>"}}` written identically write-only under `ebs_key_arn` within a single `tofu apply` — paired via cross-container `replace_triggered_by` across adapter renames/container replacements; not cross-secret atomic, so repair any partial apply by bumping `spec.core.adapters[].rds.assertionKeyVersion` — into namespace-scoped `fabrik/<factory>/<installation>/core/adapter-assertion-keys` with `DecryptCoreAdapterAssertionKeys` on `<installation>-eso-core` and `fabrik/<factory>/<installation>/adapter-<name>/enterprise-assertion-keys` with `DecryptEnterpriseAssertionKeys` on `<installation>-eso-adapter-<name>`, preserving strict per-namespace Secrets Manager isolation; rotated via `spec.core.adapters[].rds.assertionKeyVersion`);
- with `rdsMaster: true` for `zentrale` the read of the RDS-managed master secret, found by its tag `aws:rds:primaryDBInstanceArn`: the instance `<installation>-zentrale` or one restored to a minute, `<installation>-zentrale-<YYYYMMDDHHMM>` (`spec.datenbank.endpunkt`; `infra/installationen/check.py` refuses any installation name with `-zentrale-`, so no other installation's instance matches), for the Job `datenbank-rollen` of the release `zentrale`;
- for the namespaces under `ecr` the ECR pull rights of Argo CD's credential templates (`infra/cell-addons`).

ServiceAccounts, token Roles, `SecretStore`s, generators, `PushSecret`s and `ExternalSecret`s come from the host chart; the operator from `infra/cell-addons`.

## Start

A unit of `make ausrollen INSTALLATION=<installation>`; it runs after `infra/cell` and before `infra/cell-addons`.

## Configuration

One variable `eingabe`: `eingabe/<installation>.yaml` with `installation`, `namensraeume`, `uebernahme`, `erzeugen`, `ecr` and `rdsMaster`, described in `eingabe/external-secrets.schema.json`. `installation` equals the workspace (state `installations/<installation>/external-secrets.tfstate`).

## Rotation

`docs/SPEC.md` 6.8 lists every secret with its maker and its rotation; the steps are in `tools/ausrollen/ausserhalb-iac.md`, issue #10. For this root: raise `version` of an `erzeugen` entry and apply.

## Checks

`python3 infra/external-secrets/access_check.py <installation> <render>...` (part of `make pre-ci`) holds the access rule as declared data: each role reads only its namespace's prefix, and every store, `ExternalSecret` and `PushSecret` of the host chart and the release `zentrale` stays inside the prefix of its own namespace. Every line of `main.tf` that grants or bounds access is written out in the checker, so a change shows in review; an `erzeugen` entry without fields or with a `version` below 1 fails. `access_check_test.py` plants one counter-example per rule.

## Operation without a model, and outages

No step needs a model. If Secrets Manager or STS fails, the last written Kubernetes Secrets stay (`deletionPolicy: Retain`) and pods go on running; new values come after the outage. Cost *(proposal)*: 0.40 USD per secret and month.
