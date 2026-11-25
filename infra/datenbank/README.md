# Database of the installation (RDS for PostgreSQL)

One instance for the Zentrale (SPEC 6.7): database and owner role `keycloak` and `forgejo`. The root finds the network by the installation's tags and the cluster security group as output `cluster.security_group_id` of `infra/cell`, never by IDs in the input.

**Creates:** a DB subnet group over the private subnets, a security group (5432 from the EKS cluster security group only), a parameter group with `rds.force_ssl=1` (`pending-reboot`: a static parameter; created before the one it replaces), and the instance: single-AZ, gp3, encrypted with the installation's key (output `ebs_key_arn` of `infra/cell`), not public, the master password managed by RDS in Secrets Manager. Deletion protection is on unless the installation has an end (`root.hcl`, `endet`); a destroy of a kept installation leaves the final snapshot `<installation>-zentrale-final-<creation time, UTC, 24 h>` and the automated backups; one with an end takes neither. OpenTofu holds the instance with `prevent_destroy`, which only the generated `abbau_override.tf` of a throw-away installation's teardown lifts (`terragrunt.hcl`), so a plan that would replace it stops.

## Configuration

`spec.datenbank` of `infra/installationen/<installation>.yaml` (schema beside it): `klasse`, `version`, `speicherGb`, `sicherungTage` (days of automated backups and the window of a point-in-time restore, 1 to 35, default 7). `endpunkt` is not read here: it names an instance restored to a point in time, which `infra/zentrale/wurzel` then reads instead of this one (`tools/ausrollen/ausserhalb-iac.md`, B1). `version` is the engine version at creation; RDS upgrades minors in its window, a major upgrade is its own change: a plan with another major than the instance runs stops.

## Start and teardown

Part of `make ausrollen`, after `infra/cell` and `infra/cell-addons`, before `infra/zentrale/wurzel`. It is destroyed after the Zentrale and before `infra/cell-addons` and `infra/cell`, because the subnet group holds the VPC.

## Databases and roles

`bootstrap.sql` creates the two roles and databases; a second run changes nothing. The Job `datenbank-rollen-<hash>` of the release `zentrale` (`infra/zentrale/templates/datenbank-rollen.yaml`) runs it as the RDS master with `sslmode=verify-full` against `rds-ca/<region>-bundle.pem`. The master login reaches the Job through an ExternalSecret, and both are Helm hooks, so the login is in the cluster only while the Job runs; `rdsMaster: true` in the input of `infra/external-secrets` grants the read of exactly that secret, found by the tag RDS gives it.

`rds-ca/eu-central-1-bundle.pem` is AWS's certificate bundle of the region (<https://truststore.pki.rds.amazonaws.com/eu-central-1/eu-central-1-bundle.pem>).

## Mode C

No model takes part.
