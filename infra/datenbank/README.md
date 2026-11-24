# Database of the installation (RDS for PostgreSQL)

One instance for the Zentrale (SPEC 6.7): database and owner role `keycloak` and `forgejo`. The root finds the network and the cluster security group by the installation's tags, never by IDs.

**Creates:** a DB subnet group over the private subnets, a security group (5432 from the EKS cluster security group only), a parameter group with `rds.force_ssl=1`, and the instance: single-AZ, gp3, encrypted with the installation's key (output `ebs_key_arn` of `infra/cell`), not public, the master password managed by RDS in Secrets Manager. Deletion protection is on unless the installation has an end (`root.hcl`, `endet`); a destroy of a kept installation leaves the final snapshot `<installation>-zentrale-final-<creation time>`.

## Configuration

`spec.datenbank` of `infra/installationen/<installation>.yaml` (schema beside it): `klasse`, `version`, `speicherGb`, `sicherungTage`. `version` is the engine version at creation; RDS upgrades minors in its window, a major upgrade is its own change.

## Start and teardown

`INSTALLATION=<name> terragrunt apply` in this directory, after `infra/cell`. It is destroyed before `infra/cell`, because the subnet group holds the VPC.

## Databases and roles

`bootstrap.sql` creates the two roles and databases; a second run changes nothing. The Job `datenbank-rollen-<hash>` of the release `zentrale` (`infra/zentrale/templates/datenbank-rollen.yaml`) runs it as the RDS master with `sslmode=verify-full` against `rds-ca/<region>-bundle.pem`. The master login reaches the Job through an ExternalSecret; `rdsMaster: true` in the input of `infra/external-secrets` grants the read of exactly that secret.

`rds-ca/eu-central-1-bundle.pem` is AWS's certificate bundle of the region (<https://truststore.pki.rds.amazonaws.com/eu-central-1/eu-central-1-bundle.pem>).

## Mode C

No model takes part.
