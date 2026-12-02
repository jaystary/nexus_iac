# Database of the installation (RDS for PostgreSQL)

One instance for the Zentrale (SPEC 6.7): database and owner roles for `keycloak` and `forgejo`, plus optional logical databases `kern`, `enterprise`, and `rule_store` when enabled under `spec.core`. The root finds the network by the installation's tags and the cluster security group as output `cluster.security_group_id` of `infra/cell`, never by IDs in the input.

**Creates:** a DB subnet group over the private subnets, a security group (5432 from the EKS cluster security group only), a parameter group with `rds.force_ssl=1` (`pending-reboot`: a static parameter; created before the one it replaces), and the instance: Multi-AZ by default on `prod` (`multiAz: false` is refused on `prod`; single-AZ by default on `bau`/`exp`), gp3 (optional `gp3Iops`), encrypted with the installation's key (output `ebs_key_arn` of `infra/cell`), not public, the master password managed by RDS in Secrets Manager. Deletion protection is on unless the installation has an end (`root.hcl`, `endet`); a destroy of a kept installation leaves the final snapshot `<installation>-zentrale-final-<creation time, UTC, 24 h>` and the automated backups; one with an end takes neither. OpenTofu holds the instance with `prevent_destroy`, which only the generated `abbau_override.tf` of a throw-away installation's teardown lifts (`terragrunt.hcl`), so a plan that would replace it stops.

When `spec.core` is declared in the installation manifest (omitted in standalone mode), the root additionally creates:
- the versioned, KMS-encrypted S3 blob bucket `aws_s3_bucket.kern_blobs` (`prevent_destroy = true`, lifted only in `abbau_override.tf` during throw-away teardown);
- the asymmetric Ed25519 KMS signing key `aws_kms_key.kern_signer` (`ECC_NIST_EDWARDS25519`, `SIGN_VERIFY`) and its `aws_kms_key_policy.kern_signer` (both with `prevent_destroy = true`, never lifted in `abbau_override.tf`, and always excluded via `-exclude=aws_kms_key.kern_signer` and `-exclude=aws_kms_key_policy.kern_signer` during teardown so the kept key retains both Deny statements until deletion is scheduled manually in Teardown step 7 like existing KMS keys; the key policy keeps account root for key administration, admits `local.kern_blobs_role_arn` for `kms:Sign` via `:root` + `ArnEquals aws:PrincipalArn`, explicitly denies `kms:Sign` to all other principals via `ArnNotEquals aws:PrincipalArn`, and denies `kms:CreateGrant` unconditionally without creating a destroy-time dependency onto `aws_iam_role.kern_blobs`, `aws_iam_policy.kern_blobs`, or `aws_s3_bucket.kern_blobs`), plus `data.aws_kms_public_key.kern_signer` decoded by `./ed25519` into `output "kern_signer"` (`key_id`, `key_arn`, `region`, `public_key_hex`);
- the least-privilege EKS Pod Identity role (`<installation>-kern-blobs`) and association for `core/nexus-kernel-node` granting S3 blob read/write (no `s3:DeleteObject`) and `kms:Sign` (`ED25519_SHA_512`) strictly on `aws_kms_key.kern_signer` (zero static credentials).

## Configuration

`spec.datenbank` of `infra/installationen/<installation>.yaml` (schema beside it): `klasse`, `version` (`18+` required when `kind: schema-pg-rds` or `spec.core.ruleStore` is enabled), `speicherGb`, `gp3Iops`, `multiAz` (default `true` on `prod`, `false` on `bau`/`exp`; `false` forbidden on `prod`), and `sicherungTage` (days of automated backups and the window of a point-in-time restore, 1 to 35, default 7). `endpunkt` is not read here: it names an instance restored to a point in time, which `infra/zentrale/wurzel` then reads instead of this one (`tools/ausrollen/ausserhalb-iac.md`, B1). `version` is the engine version at creation; RDS upgrades minors in its window, a major upgrade is its own change: a plan with another major than the instance runs stops.

## Start and teardown

Part of `make ausrollen`, after `infra/cell` and `infra/cell-addons`, before `infra/zentrale/wurzel`. It is destroyed after the Zentrale and before `infra/cell-addons` and `infra/cell`, because the subnet group holds the VPC.

## Databases and roles

The Job `datenbank-rollen-<hash>` of the release `zentrale` (`infra/zentrale/templates/datenbank-rollen.yaml`) runs the applicable SQL scripts below idempotently as the RDS master with `sslmode=verify-full` against `rds-ca/<region>-bundle.pem`, keeping RDS master credentials strictly inside namespace `zentrale`. The master login reaches the Job through an ExternalSecret, and both are Helm hooks, so the login is in the cluster only while the Job runs; `rdsMaster: true` in the input of `infra/external-secrets` grants the read of exactly that secret, found by the tag RDS gives it.

Scripts executed by `datenbank-rollen`:

- `bootstrap.sql`: creates the `keycloak` and `forgejo` databases and owner roles.
- `bootstrap-kern.sql` (when `spec.core` is declared): creates logical database `kern` and separate roles `kern_owner` (schema migrations) and `kern_node` (least-privilege runtime role).
- `bootstrap-enterprise.sql` (when `spec.core.adapters[]` declares `kind: schema-pg-rds`, PostgreSQL 18+ with `btree_gist`): creates logical database `enterprise` and its five least-privilege roles — `enterprise_owner` (owner with non-inherited `SET` membership in `siegel_eigner` for `schema-migrate`), `enterprise_api` (`NOBYPASSRLS`, zero `DELETE`/`TRUNCATE` grants), `catalog_writer` (`NOBYPASSRLS`, zero `DELETE`/`TRUNCATE` grants), NOLOGIN `outbox_worker` (`rolcanlogin = false`, `rolbypassrls = false`, `NOINHERIT`, zero `DELETE`/`TRUNCATE` grants, zero login password; exported in `output "enterprise_database"` as `outbox_worker_role`), and NOLOGIN `siegel_eigner` (owner of `SECURITY DEFINER` transaction-seal functions).
- `bootstrap-rule-store.sql` (when `spec.core.ruleStore` is declared, PostgreSQL 18+ with `btree_gist`): creates unified logical database `rule_store` (Slice 1 + Track 6) with its 18 NOLOGIN managed roles, 13 disjoint 1:1 runtime LOGIN roles, DDL applier `rule_store_migrator`, and read-only catalog auditor `rule_store_auditor`.

`rds-ca/eu-central-1-bundle.pem` is AWS's certificate bundle of the region (<https://truststore.pki.rds.amazonaws.com/eu-central-1/eu-central-1-bundle.pem>).

## Operation without a model

No model takes part.
