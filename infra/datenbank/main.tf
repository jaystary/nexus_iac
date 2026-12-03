# The installation's database (SPEC 6.7): one RDS for PostgreSQL instance (single-AZ on bau/exp, Multi-AZ on prod) in private subnets.
# Class, engine version, size and backup days come from spec.datenbank of the manifest. The databases and owner roles
# (bootstrap.sql) are written by the Job datenbank-rollen of the release zentrale, the only one that reaches the instance.
terraform {
  required_version = ">= 1.11.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.69.1"
    }
  }
  # Bucket and region come from the unit (root.hcl); the workspace is the installation, so the state lands at
  # installations/<installation>/datenbank.tfstate.
  backend "s3" {
    key                  = "datenbank.tfstate"
    workspace_key_prefix = "installations"
    encrypt              = true
    use_lockfile         = true
  }
}

variable "installation" {
  type        = string
  description = "Installation name; the cluster, the network tags and every name below derive from it."
}

variable "endet" {
  type        = bool
  nullable    = false
  description = "A throw-away installation (root.hcl, endet): no deletion protection and no final snapshot."
}

locals {
  spec  = yamldecode(file("${path.module}/../installationen/${var.installation}.yaml")).spec
  konto = yamldecode(file("${path.module}/../konten/${local.spec.account}.yaml")).spec
  db    = local.spec.datenbank
  major = split(".", local.db.version)[0]
  # Days of automated backups, the window of a point-in-time restore (SPEC 6.7).
  tage                 = try(local.db.sicherungTage, 7)
  multi_az             = try(local.db.multiAz, local.spec.typ == "prod")
  gp3_iops             = try(local.db.gp3Iops, null)
  has_core             = try(local.spec.core, null) != null
  has_rule_store_db    = try(local.spec.core.ruleStore, null) != null
  kern_blobs_retention = try(local.spec.core.blobRetention, local.spec.typ == "prod")
  kernel_pin_doc       = jsondecode(file("${path.module}/../host/chart/ci/kernel-contract/PIN.json"))
  kernel_schema_file   = "${path.module}/../host/chart/ci/kernel-contract/values.schema.json"
  # 0.2.13+ proxy for S3 PutObject x-amz-checksum-sha256 (landed together with trustKeys in d3129b5); split if upstream ever separates them.
  kernel_supports_trust_keys           = try(filesha256(local.kernel_schema_file) == local.kernel_pin_doc.files["values.schema.json"], false) && try(can(keys(jsondecode(file(local.kernel_schema_file)).properties.trustKeys.properties.configMap)), false)
  kern_namespace                       = "core"
  kern_service_account                 = "nexus-kernel-node"
  kern_blobs_role_name                 = "${var.installation}-kern-blobs"
  kern_blobs_role_arn                  = "arn:aws:iam::${local.spec.account}:role/${local.kern_blobs_role_name}"
  kern_blobs_bucket_name               = "${var.installation}-${local.spec.account}-kern-blobs"
  kern_blobs_bucket_arn                = "arn:aws:s3:::${local.kern_blobs_bucket_name}"
  kern_deks_bucket_name                = "${var.installation}-${local.spec.account}-kern-deks"
  kern_deks_bucket_arn                 = "arn:aws:s3:::${local.kern_deks_bucket_name}"
  authority_store_cfg                  = try(local.spec.core.authorityStore, null)
  authority_store_prefix_re            = "^[a-z0-9][a-z0-9._-]{0,31}(/[a-z0-9][a-z0-9._-]{0,31}){0,3}$"
  authority_store_shape_valid          = local.authority_store_cfg == null || (can(keys(local.authority_store_cfg)) && length(setsubtract(keys(local.authority_store_cfg), ["enabled", "ready", "ledgerPrefix", "identityLinkPrefix", "dekPrefix"])) == 0 && contains(keys(local.authority_store_cfg), "enabled") && local.authority_store_cfg.enabled != null && try(local.authority_store_cfg.enabled == tobool(local.authority_store_cfg.enabled), false) && (!contains(keys(local.authority_store_cfg), "ready") || (local.authority_store_cfg.ready != null && try(local.authority_store_cfg.ready == tobool(local.authority_store_cfg.ready), false))))
  has_authority_store                  = local.has_core && local.authority_store_shape_valid && try(local.authority_store_cfg.enabled == true, false)
  authority_store_ready_valid          = !local.has_core || !local.authority_store_shape_valid || !try(local.authority_store_cfg.ready == true, false) || local.has_authority_store
  authority_store_ledger_prefix        = try(local.authority_store_cfg.ledgerPrefix, "epoche/befugnis")
  authority_store_identity_link_prefix = try(local.authority_store_cfg.identityLinkPrefix, "identity-links")
  authority_store_dek_prefix           = try(local.authority_store_cfg.dekPrefix, "subject-deks")
  authority_store_prefixes_valid = !local.has_authority_store || (
    try(local.authority_store_ledger_prefix == tostring(local.authority_store_ledger_prefix), false) &&
    try(local.authority_store_identity_link_prefix == tostring(local.authority_store_identity_link_prefix), false) &&
    try(local.authority_store_dek_prefix == tostring(local.authority_store_dek_prefix), false) &&
    length(local.authority_store_ledger_prefix) <= 96 &&
    length(local.authority_store_identity_link_prefix) <= 96 &&
    length(local.authority_store_dek_prefix) <= 96 &&
    can(regex(local.authority_store_prefix_re, local.authority_store_ledger_prefix)) &&
    can(regex(local.authority_store_prefix_re, local.authority_store_identity_link_prefix)) &&
    can(regex(local.authority_store_prefix_re, local.authority_store_dek_prefix)) &&
    !contains(["tlog-tiles", "checkpoints"], split("/", local.authority_store_ledger_prefix)[0]) &&
    !contains(["tlog-tiles", "checkpoints"], split("/", local.authority_store_identity_link_prefix)[0]) &&
    local.authority_store_ledger_prefix != local.authority_store_identity_link_prefix &&
    !startswith("${local.authority_store_ledger_prefix}/", "${local.authority_store_identity_link_prefix}/") &&
    !startswith("${local.authority_store_identity_link_prefix}/", "${local.authority_store_ledger_prefix}/") &&
    local.authority_store_dek_prefix != local.authority_store_ledger_prefix &&
    local.authority_store_dek_prefix != local.authority_store_identity_link_prefix &&
    !startswith("${local.authority_store_dek_prefix}/", "${local.authority_store_ledger_prefix}/") &&
    !startswith("${local.authority_store_ledger_prefix}/", "${local.authority_store_dek_prefix}/") &&
    !startswith("${local.authority_store_dek_prefix}/", "${local.authority_store_identity_link_prefix}/") &&
    !startswith("${local.authority_store_identity_link_prefix}/", "${local.authority_store_dek_prefix}/")
  )
  # Fourth logical database enterprise on the installation's RDS instance when a spec.core.adapters entry declares
  # kind: schema-pg-rds (SPEC 4.11, 6.7, Issue #119); bootstrapped by zentrale's datenbank-rollen Job.
  core_adapters_list_valid    = try(local.spec.core, null) == null || !contains(try(keys(local.spec.core), []), "adapters") || (can([for x in local.spec.core.adapters : x]) && !can(keys(local.spec.core.adapters)))
  enterprise_rds_adapters     = [for a in try([for x in local.spec.core.adapters : x], []) : a if try(a.kind, null) == "schema-pg-rds"]
  has_enterprise_db           = length(local.enterprise_rds_adapters) > 0
  enterprise_rds_adapter      = local.has_enterprise_db ? local.enterprise_rds_adapters[0] : null
  witness_verifier_role_arn   = try(local.spec.core.witness.verifierRoleArn, null)
  witness_account_id          = try(local.spec.core.witness.accountId, null)
  witness_allow_same_account  = try(local.spec.core.witness.allowSameAccountNonProd, false)
  witness_arn_matches_account = local.witness_verifier_role_arn == null ? true : can(regex("^arn:aws:iam::${local.witness_account_id}:role/", local.witness_verifier_role_arn))
}

provider "aws" {
  region              = local.spec.region
  allowed_account_ids = [local.spec.account]
  default_tags {
    tags = merge(yamldecode(templatefile("${path.module}/../tags.yaml", { eigner = "datenbank.${var.installation}" })), {
      "fabrik.example.org/installation" = var.installation
      "fabrik.example.org/typ"          = local.spec.typ
      "fabrik.example.org/factory"      = local.spec.factory
      "fabrik.example.org/stream"       = "plattform"
      "fabrik.example.org/task"         = "t-1031-zentrale"
      "fabrik.example.org/agent"        = "datenbank"
    })
  }
}

data "aws_vpc" "cell" {
  tags = { "fabrik.example.org/installation" = var.installation, Name = var.installation }
  lifecycle {
    precondition {
      condition     = terraform.workspace == var.installation
      error_message = "The workspace must be the installation; the state key binds the database to it."
    }
    # The schema's rules again, because tofu does not read the schema.
    precondition {
      condition     = can(regex("^db\\.(t4g\\.(micro|small|medium)|m7g\\.(large|xlarge|2xlarge|4xlarge))$", local.db.klasse)) && can(regex("^[0-9]+\\.[0-9]+$", local.db.version))
      error_message = "spec.datenbank.klasse must be db.t4g.{micro,small,medium} or db.m7g.{large,xlarge,2xlarge,4xlarge}; spec.datenbank.version is <major>.<minor>."
    }
    precondition {
      condition     = local.db.speicherGb >= 20 && local.db.speicherGb <= 16384
      error_message = "spec.datenbank.speicherGb must be between 20 and 16384 GiB."
    }
    precondition {
      condition     = local.spec.typ != "prod" || local.multi_az
      error_message = "spec.datenbank.multiAz: false is forbidden on spec.typ: prod installations; production databases must run Multi-AZ."
    }
    precondition {
      condition     = local.gp3_iops == null || (local.gp3_iops >= 12000 && local.gp3_iops <= 64000 && local.db.speicherGb >= 400)
      error_message = "spec.datenbank.gp3Iops must be in 12000..64000 and requires spec.datenbank.speicherGb >= 400."
    }
    # 0 would turn automated backups and point-in-time restore off.
    precondition {
      condition     = local.tage >= 1 && local.tage <= 35
      error_message = "spec.datenbank.sicherungTage is 1 to 35 days."
    }
    precondition {
      condition     = local.core_adapters_list_valid
      error_message = "spec.core.adapters must be a list when present."
    }
    precondition {
      condition     = length(local.enterprise_rds_adapters) <= 1
      error_message = "At most one spec.core.adapters entry may declare kind: schema-pg-rds for the shared RDS logical database enterprise."
    }
    precondition {
      condition     = !local.has_enterprise_db || tonumber(local.major) >= 18
      error_message = "kind: schema-pg-rds requires PostgreSQL 18 or newer (spec.datenbank.version >= 18) for btree_gist bitemporal tables."
    }
    precondition {
      condition     = !local.has_rule_store_db || tonumber(local.major) >= 18
      error_message = "spec.core.ruleStore requires PostgreSQL 18 or newer (spec.datenbank.version >= 18) for btree_gist bitemporal tables and FORCE ROW LEVEL SECURITY."
    }
    precondition {
      condition     = !local.has_core || local.spec.typ != "prod" || local.kern_blobs_retention
      error_message = "spec.core.blobRetention: false is forbidden on spec.typ: prod installations; production cells must enforce S3 Object Lock default retention."
    }
    precondition {
      condition     = !local.has_core || local.spec.typ != "prod" || !try(local.spec.core.kernelReady, false) || local.kernel_supports_trust_keys
      error_message = "spec.typ: prod with spec.core.kernelReady: true is refused until the pinned nexus-kernel sends x-amz-checksum-sha256 for S3 Object Lock default retention (Issue #136 / NC-0b)."
    }
    precondition {
      condition     = local.witness_verifier_role_arn == null || (local.has_core && local.witness_account_id != null && local.witness_arn_matches_account)
      error_message = "spec.core.witness.verifierRoleArn requires spec.core and must belong to spec.core.witness.accountId."
    }
    precondition {
      condition     = local.witness_verifier_role_arn == null || local.witness_account_id != local.spec.account || (local.spec.typ != "prod" && local.witness_allow_same_account)
      error_message = "D17: spec.core.witness.accountId must be disjoint from spec.account (allowSameAccountNonProd is non-prod only)."
    }
    precondition {
      condition     = local.authority_store_shape_valid
      error_message = "spec.core.authorityStore must be a mapping declaring boolean enabled."
    }
    precondition {
      condition     = local.authority_store_ready_valid
      error_message = "spec.core.authorityStore.ready: true requires spec.core.authorityStore.enabled: true."
    }
    precondition {
      condition     = local.authority_store_prefixes_valid
      error_message = "spec.core.authorityStore prefixes must be clean lowercase segments (<= 96 chars), non-reserved, and strictly prefix-disjoint (checked at plan time before provisioning KMS keys or S3 buckets)."
    }
  }
}

data "aws_subnets" "private" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.cell.id]
  }
  tags = { "fabrik.example.org/installation" = var.installation, Name = "${var.installation}-private-*" }
}

# The installation's key (output ebs_key_arn of infra/cell; the teardown keeps KMS keys, so a kept snapshot stays readable)
# and the cluster security group EKS made (output cluster.security_group_id), which every node of the installation carries.
data "terraform_remote_state" "cell" {
  backend   = "s3"
  workspace = var.installation
  config = {
    bucket               = local.konto.stateBucket.name
    key                  = "cell.tfstate"
    workspace_key_prefix = "installations"
    region               = local.konto.region
  }
}

resource "aws_db_subnet_group" "zentrale" {
  name       = "${var.installation}-zentrale"
  subnet_ids = data.aws_subnets.private.ids
}

resource "aws_security_group" "rds" {
  name        = "${var.installation}-zentrale-rds"
  description = "PostgreSQL from cluster nodes only"
  vpc_id      = data.aws_vpc.cell.id
  ingress {
    description     = "postgres"
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [data.terraform_remote_state.cell.outputs.cluster.security_group_id]
  }
}

# Every connection is TLS; clients verify the server with rds-ca/<region>-bundle.pem. rds.force_ssl is static (pending-reboot).
# log_parameter_max_length* = 0 suppresses bind parameter values in RDS logs (SQL literals in statement text may still log on error); track_functions = all profiles SQL/PLpgSQL.
resource "aws_db_parameter_group" "zentrale" {
  name   = "${var.installation}-zentrale-pg${local.major}"
  family = "postgres${local.major}"
  parameter {
    name         = "rds.force_ssl"
    value        = "1"
    apply_method = "pending-reboot"
  }
  parameter {
    name         = "log_parameter_max_length"
    value        = "0"
    apply_method = "immediate"
  }
  parameter {
    name         = "log_parameter_max_length_on_error"
    value        = "0"
    apply_method = "immediate"
  }
  parameter {
    name         = "track_functions"
    value        = "all"
    apply_method = "immediate"
  }
  lifecycle {
    # A new major's group exists before the instance moves to it.
    create_before_destroy = true
  }
}

# Fixed at creation, so a rebuilt installation gets a new final snapshot name instead of colliding with the kept one.
resource "terraform_data" "created" {
  input = formatdate("YYYYMMDDHHmm", plantimestamp())
  lifecycle {
    ignore_changes = [input]
  }
}

resource "aws_db_instance" "zentrale" {
  identifier                  = "${var.installation}-zentrale"
  engine                      = "postgres"
  engine_version              = local.db.version
  auto_minor_version_upgrade  = true
  instance_class              = local.db.klasse
  allocated_storage           = local.db.speicherGb
  storage_type                = "gp3"
  iops                        = local.gp3_iops
  multi_az                    = local.multi_az
  storage_encrypted           = true
  kms_key_id                  = data.terraform_remote_state.cell.outputs.ebs_key_arn
  publicly_accessible         = false
  db_subnet_group_name        = aws_db_subnet_group.zentrale.name
  vpc_security_group_ids      = [aws_security_group.rds.id]
  parameter_group_name        = aws_db_parameter_group.zentrale.name
  username                    = "fabrik_admin"
  manage_master_user_password = true
  backup_retention_period     = local.tage
  copy_tags_to_snapshot       = true
  deletion_protection         = !var.endet
  skip_final_snapshot         = var.endet
  final_snapshot_identifier   = var.endet ? null : "${var.installation}-zentrale-final-${terraform_data.created.input}"
  # A durable installation keeps its automated backups beside the final snapshot.
  delete_automated_backups = var.endet
  lifecycle {
    # The input names the version at creation. RDS upgrades minors in its window; a major upgrade is its own change (SPEC 6.7).
    ignore_changes = [engine_version]
    # Lifted only by the generated abbau_override.tf of a throw-away installation's teardown (terragrunt.hcl).
    prevent_destroy = true
    # The parameter group follows spec.datenbank.version, which only names the version at creation (ignore_changes above):
    # a new major there would move the running instance to a group of the other family. The plan stops instead.
    postcondition {
      condition     = split(".", self.engine_version)[0] == local.major
      error_message = "spec.datenbank.version names another major than the instance runs; a major upgrade is its own change (SPEC 6.7)."
    }
  }
}

output "database" {
  description = "Address, port, master secret ARN and final snapshot name of the instance; never a value of a secret."
  value = {
    address        = aws_db_instance.zentrale.address
    port           = aws_db_instance.zentrale.port
    master_secret  = one(aws_db_instance.zentrale.master_user_secret[*].secret_arn)
    final_snapshot = aws_db_instance.zentrale.final_snapshot_identifier
  }
}

# Kernel blob store (SPEC 4.11, 6.11, Issue #13): versioned, KMS-encrypted S3 bucket and EKS Pod Identity role scoped
# strictly to core/nexus-kernel-node. Created only when spec.core is declared; zero static S3 access keys.
data "aws_eks_cluster" "cell" {
  count = local.has_core ? 1 : 0
  name  = var.installation
}

resource "aws_s3_bucket" "kern_blobs" {
  count         = local.has_core ? 1 : 0
  bucket        = local.kern_blobs_bucket_name
  force_destroy = var.endet

  lifecycle {
    # Lifted only by the generated abbau_override.tf of a throw-away installation's teardown (terragrunt.hcl).
    prevent_destroy = true
    postcondition {
      condition     = self.arn == local.kern_blobs_bucket_arn
      error_message = "aws_s3_bucket.kern_blobs ARN must match local.kern_blobs_bucket_arn used by module.store2_policy."
    }
  }
}

resource "aws_s3_bucket_ownership_controls" "kern_blobs" {
  count  = local.has_core ? 1 : 0
  bucket = aws_s3_bucket.kern_blobs[0].id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_public_access_block" "kern_blobs" {
  count                   = local.has_core ? 1 : 0
  bucket                  = aws_s3_bucket.kern_blobs[0].id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "kern_blobs" {
  count  = local.has_core ? 1 : 0
  bucket = aws_s3_bucket.kern_blobs[0].id
  versioning_configuration {
    status = "Enabled"
  }
}

# Standalone Object Lock config (keeps existing buckets in place; COMPLIANCE 365d on permanent prod, GOVERNANCE 1d otherwise; Issue #136).
resource "aws_s3_bucket_object_lock_configuration" "kern_blobs" {
  count               = local.has_core ? 1 : 0
  bucket              = aws_s3_bucket.kern_blobs[0].id
  object_lock_enabled = "Enabled"
  dynamic "rule" {
    for_each = local.kern_blobs_retention ? [1] : []
    content {
      default_retention {
        mode = (local.spec.typ == "prod" && !var.endet) ? "COMPLIANCE" : "GOVERNANCE"
        days = (local.spec.typ == "prod" && !var.endet) ? 365 : 1
      }
    }
  }
  depends_on = [aws_s3_bucket_versioning.kern_blobs]
}

resource "aws_s3_bucket_server_side_encryption_configuration" "kern_blobs" {
  count  = local.has_core ? 1 : 0
  bucket = aws_s3_bucket.kern_blobs[0].id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = data.terraform_remote_state.cell.outputs.ebs_key_arn
    }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_policy" "kern_blobs" {
  count  = local.has_core ? 1 : 0
  bucket = aws_s3_bucket.kern_blobs[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat(
      [
        {
          Sid       = "DenyInsecureTransport"
          Effect    = "Deny"
          Principal = "*"
          Action    = "s3:*"
          Resource  = [aws_s3_bucket.kern_blobs[0].arn, "${aws_s3_bucket.kern_blobs[0].arn}/*"]
          Condition = { Bool = { "aws:SecureTransport" = "false" } }
        },
        # Both statements are required in AWS IAM: StringNotEquals (without IfExists) evaluates to false when the
        # s3:if-none-match key is absent, so Null: true blocks unconditioned PutObject while StringNotEquals blocks
        # any non-"*" header (also intentionally blocking multipart uploads; max kernel blob is 786,423 bytes).
        {
          Sid       = "DenyPutObjectWithoutIfNoneMatch"
          Effect    = "Deny"
          Principal = "*"
          Action    = "s3:PutObject"
          Resource  = "${aws_s3_bucket.kern_blobs[0].arn}/*"
          Condition = { Null = { "s3:if-none-match" = "true" } }
        },
        {
          Sid       = "DenyPutObjectNonStarIfNoneMatch"
          Effect    = "Deny"
          Principal = "*"
          Action    = "s3:PutObject"
          Resource  = "${aws_s3_bucket.kern_blobs[0].arn}/*"
          Condition = { StringNotEquals = { "s3:if-none-match" = "*" } }
        },
        # On permanent installations (!var.endet), deny delete/delete-marker/retention tampering for ALL principals
        # (preventing delete-marker shadowing followed by If-None-Match: * overwrite); on throw-away installations
        # (var.endet), scope the deny to the kernel pod role so teardown force_destroy works cleanly.
        merge(
          {
            Sid       = "DenyBlobDestruction"
            Effect    = "Deny"
            Principal = "*"
            Action = [
              "s3:DeleteObject",
              "s3:DeleteObjectVersion",
              "s3:BypassGovernanceRetention",
              "s3:PutObjectRetention",
              "s3:PutObjectLegalHold",
            ]
            Resource = "${aws_s3_bucket.kern_blobs[0].arn}/*"
          },
          var.endet ? { Condition = { ArnEquals = { "aws:PrincipalArn" = local.kern_blobs_role_arn } } } : {},
        ),
      ],
      # Opt-in strictly read-only cross-account grant for the off-host kernel-core replaying verifier (OD-NS-05, D17).
      # Never grants PutObject, DeleteObject, or kms:Sign on witnessed keys; omitted when spec.core.witness is absent.
      local.witness_verifier_role_arn != null ? [
        {
          Sid       = "AllowOffHostWitnessListBlobs"
          Effect    = "Allow"
          Principal = { AWS = local.witness_verifier_role_arn }
          Action    = ["s3:ListBucket"]
          Resource  = aws_s3_bucket.kern_blobs[0].arn
          Condition = { Bool = { "aws:SecureTransport" = "true" } }
        },
        {
          Sid       = "AllowOffHostWitnessGetBlobs"
          Effect    = "Allow"
          Principal = { AWS = local.witness_verifier_role_arn }
          Action    = ["s3:GetObject"]
          Resource  = "${aws_s3_bucket.kern_blobs[0].arn}/*"
          Condition = { Bool = { "aws:SecureTransport" = "true" } }
        },
      ] : [],
      # Opt-in Store-2 prefix separation (Issue #189, MF-8, OD-5): isolates crypto-shreddable IdentityLinkBlob (#294)
      # from clear pseudonymous AccountLedger (#352) so off-host D17 witness reads AccountLedger while never reading
      # or listing IdentityLinkBlob. Omitted when spec.core.authorityStore.enabled is false or absent (zero drift).
      local.has_authority_store ? module.store2_policy[0].blobs_bucket_store2_deny_statements : [],
    )
  })

  lifecycle {
    precondition {
      condition     = !local.has_authority_store || module.store2_policy[0].valid
      error_message = local.has_authority_store ? "Store-2 Authority Store policy invariants failed: ${join("; ", module.store2_policy[0].findings)}" : ""
    }
  }
}

data "aws_iam_policy_document" "kern_blobs_assume" {
  count = local.has_core ? 1 : 0
  statement {
    actions = ["sts:AssumeRole", "sts:TagSession"]
    principals {
      type        = "Service"
      identifiers = ["pods.eks.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/eks-cluster-arn"
      values   = [data.aws_eks_cluster.cell[0].arn]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/kubernetes-namespace"
      values   = [local.kern_namespace]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/kubernetes-service-account"
      values   = [local.kern_service_account]
    }
  }
}

# Kernel Ed25519 KMS signing key (SPEC 4.11, 6.11, Issue #45): asymmetric ECC_NIST_EDWARDS25519 SIGN_VERIFY key.
# Created only when spec.core is declared; neither the key nor aws_kms_key_policy.kern_signer is ever lifted in
# abbau_override.tf, and both are excluded on teardown (terragrunt.hcl; deletion is scheduled by hand in step 5).
resource "aws_kms_key" "kern_signer" {
  count                    = local.has_core ? 1 : 0
  description              = "Kernel Ed25519 signing key for ${var.installation}"
  customer_master_key_spec = "ECC_NIST_EDWARDS25519"
  key_usage                = "SIGN_VERIFY"
  # Asymmetric KMS keys do not support automatic key rotation.

  lifecycle {
    # Never lifted in abbau_override.tf; teardown excludes aws_kms_key.kern_signer via -exclude (terragrunt.hcl).
    prevent_destroy = true
  }
}

data "aws_kms_public_key" "kern_signer" {
  count  = local.has_core ? 1 : 0
  key_id = aws_kms_key.kern_signer[0].arn

  lifecycle {
    postcondition {
      condition     = self.customer_master_key_spec == "ECC_NIST_EDWARDS25519" && self.key_usage == "SIGN_VERIFY" && contains(self.signing_algorithms, "ED25519_SHA_512")
      error_message = "aws_kms_key.kern_signer must be an ECC_NIST_EDWARDS25519 SIGN_VERIFY key supporting ED25519_SHA_512."
    }
    postcondition {
      condition     = can(regex("^MCowBQYDK2VwAyEA[A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]=$", replace(self.public_key, "/\\s+/", "")))
      error_message = "aws_kms_public_key.kern_signer did not return a canonical 44-byte Ed25519 SPKI DER public key."
    }
  }
}

module "kern_signer_pubkey" {
  count          = local.has_core ? 1 : 0
  source         = "./ed25519"
  public_key_b64 = data.aws_kms_public_key.kern_signer[0].public_key
}

# Least-privilege S3 blob + KMS Ed25519 signing policy (used as both policy and permissions boundary, Issues #13/#45):
# content-addressed blobs are write-once (If-None-Match: *) and read by digest, never deleted by the node; s3:ListBucket lets
# S3 answer 404 NoSuchKey instead of 403 AccessDenied for a missing blob (nexus_v2 kernel-node s3.rs); kms:Sign is scoped
# solely to aws_kms_key.kern_signer with ED25519_SHA_512 (zero kms:GetPublicKey or wildcard resources on the pod role).
resource "aws_iam_policy" "kern_blobs" {
  count = local.has_core ? 1 : 0
  name  = "${var.installation}-kern-blobs"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat(
      [
        {
          Sid      = "BlobBucketListForNotFound"
          Effect   = "Allow"
          Action   = ["s3:ListBucket"]
          Resource = [aws_s3_bucket.kern_blobs[0].arn]
        },
        {
          Sid      = "BlobObjectsRead"
          Effect   = "Allow"
          Action   = ["s3:GetObject"]
          Resource = ["${aws_s3_bucket.kern_blobs[0].arn}/*"]
        },
        {
          Sid       = "BlobObjectsWriteOnce"
          Effect    = "Allow"
          Action    = ["s3:PutObject"]
          Resource  = ["${aws_s3_bucket.kern_blobs[0].arn}/*"]
          Condition = { StringEquals = { "s3:if-none-match" = "*" } }
        },
        {
          Sid       = "BlobKmsKeyViaS3"
          Effect    = "Allow"
          Action    = ["kms:Decrypt", "kms:GenerateDataKey*", "kms:DescribeKey"]
          Resource  = [data.terraform_remote_state.cell.outputs.ebs_key_arn]
          Condition = { StringEquals = { "kms:ViaService" = "s3.${local.spec.region}.amazonaws.com" } }
        },
        {
          Sid       = "KernelSignerKmsSign"
          Effect    = "Allow"
          Action    = ["kms:Sign"]
          Resource  = [aws_kms_key.kern_signer[0].arn]
          Condition = { StringEquals = { "kms:SigningAlgorithm" = "ED25519_SHA_512" } }
        },
      ],
      local.has_authority_store ? module.store2_policy[0].kernel_store2_iam_statements : [],
    )
  })

  lifecycle {
    precondition {
      condition     = !local.has_authority_store || module.store2_policy[0].valid
      error_message = local.has_authority_store ? "Store-2 Authority Store policy invariants failed: ${join("; ", module.store2_policy[0].findings)}" : ""
    }
  }
}

resource "aws_iam_role" "kern_blobs" {
  count                = local.has_core ? 1 : 0
  name                 = local.kern_blobs_role_name
  assume_role_policy   = data.aws_iam_policy_document.kern_blobs_assume[0].json
  permissions_boundary = aws_iam_policy.kern_blobs[0].arn

  lifecycle {
    postcondition {
      condition     = self.arn == local.kern_blobs_role_arn
      error_message = "aws_iam_role.kern_blobs ARN must match local.kern_blobs_role_arn used by aws_kms_key_policy.kern_signer."
    }
  }
}

resource "aws_iam_role_policy_attachment" "kern_blobs" {
  count      = local.has_core ? 1 : 0
  role       = aws_iam_role.kern_blobs[0].name
  policy_arn = aws_iam_policy.kern_blobs[0].arn
}

# Key policy keeps account root for key administration while denying kms:Sign for every principal except
# local.kern_blobs_role_arn and unconditionally denying kms:CreateGrant; scoping via :root + aws:PrincipalArn keeps
# aws_kms_key_policy.kern_signer independent of aws_iam_role.kern_blobs so excluding it on teardown still destroys the
# role, policy, and S3 bucket and avoids IAM creation races or stale AROA principals on role deletion.
data "aws_iam_policy_document" "kern_signer_key" {
  count = local.has_core ? 1 : 0
  statement {
    sid       = "EnableAccountIAMPermissions"
    actions   = ["kms:*"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${local.spec.account}:root"]
    }
  }
  statement {
    sid       = "AllowKernelNodeSign"
    actions   = ["kms:Sign"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${local.spec.account}:root"]
    }
    condition {
      test     = "ArnEquals"
      variable = "aws:PrincipalArn"
      values   = [local.kern_blobs_role_arn]
    }
    condition {
      test     = "StringEquals"
      variable = "kms:SigningAlgorithm"
      values   = ["ED25519_SHA_512"]
    }
  }
  statement {
    sid       = "DenyNonKernelNodeSign"
    effect    = "Deny"
    actions   = ["kms:Sign"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["*"]
    }
    condition {
      test     = "ArnNotEquals"
      variable = "aws:PrincipalArn"
      values   = [local.kern_blobs_role_arn]
    }
  }
  statement {
    sid       = "DenyCreateGrant"
    effect    = "Deny"
    actions   = ["kms:CreateGrant"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["*"]
    }
  }
}

resource "aws_kms_key_policy" "kern_signer" {
  count  = local.has_core ? 1 : 0
  key_id = aws_kms_key.kern_signer[0].id
  policy = data.aws_iam_policy_document.kern_signer_key[0].json

  lifecycle {
    # Never lifted in abbau_override.tf; teardown excludes aws_kms_key_policy.kern_signer with its key (terragrunt.hcl).
    prevent_destroy = true
  }
}

# Store-2 Authority Store per-subject DEK infrastructure (Issue #189, MF-8, OD-5):
# - Dedicated symmetric KMS wrapping key (aws_kms_key.kern_identity_link_dek) with automatic rotation, excluded on
#   teardown (terragrunt.hcl) and completely separated from ebs_key_arn and kern_signer.
# - Dedicated non-WORM, unversioned S3 bucket (aws_s3_bucket.kern_subject_deks) storing KMS-wrapped per-subject DEK
#   envelopes so GDPR Art. 17 crypto-shredding (s3:DeleteObject) permanently destroys a subject's DEK while WORM
#   kern_blobs retains AccountLedger intact for D17 off-host replay.
# - Created strictly when spec.core.authorityStore.enabled is true (zero drift on standing installations).
resource "aws_kms_key" "kern_identity_link_dek" {
  count                    = local.has_authority_store ? 1 : 0
  description              = "Store-2 IdentityLinkBlob per-subject DEK wrapping key for ${var.installation}"
  customer_master_key_spec = "SYMMETRIC_DEFAULT"
  key_usage                = "ENCRYPT_DECRYPT"
  enable_key_rotation      = true

  lifecycle {
    # Never lifted in abbau_override.tf; teardown excludes aws_kms_key.kern_identity_link_dek via -exclude (terragrunt.hcl).
    prevent_destroy = true
  }
}

# Deterministic string ARNs for blobs/deks buckets and kernel IAM role keep aws_kms_key_policy.kern_identity_link_dek
# completely decoupled from non-KMS resources in OpenTofu's teardown graph so -exclude never retains buckets or roles.
module "store2_policy" {
  count                = local.has_authority_store ? 1 : 0
  source               = "./store2_policy"
  installation         = var.installation
  factory              = local.spec.factory
  account_id           = local.spec.account
  region               = local.spec.region
  typ                  = local.spec.typ
  endet                = var.endet
  blob_retention       = local.kern_blobs_retention
  blobs_bucket_arn     = local.kern_blobs_bucket_arn
  deks_bucket_arn      = local.kern_deks_bucket_arn
  kernel_role_arn      = local.kern_blobs_role_arn
  ebs_key_arn          = data.terraform_remote_state.cell.outputs.ebs_key_arn
  signer_kms_key_arn   = aws_kms_key.kern_signer[0].arn
  dek_kms_key_arn      = aws_kms_key.kern_identity_link_dek[0].arn
  witness_role_arn     = local.witness_verifier_role_arn
  ledger_prefix        = local.authority_store_ledger_prefix
  identity_link_prefix = local.authority_store_identity_link_prefix
  dek_prefix           = local.authority_store_dek_prefix
}

resource "aws_kms_key_policy" "kern_identity_link_dek" {
  count  = local.has_authority_store ? 1 : 0
  key_id = aws_kms_key.kern_identity_link_dek[0].id
  policy = module.store2_policy[0].dek_kms_key_policy_json

  lifecycle {
    # Never lifted in abbau_override.tf; teardown excludes aws_kms_key_policy.kern_identity_link_dek with its key (terragrunt.hcl).
    prevent_destroy = true
    precondition {
      condition     = module.store2_policy[0].valid
      error_message = "Store-2 Authority Store policy invariants failed: ${join("; ", module.store2_policy[0].findings)}"
    }
  }
}

# Intentionally unversioned and non-WORM (no aws_s3_bucket_versioning or aws_s3_bucket_object_lock_configuration, and
# aws_s3_bucket_policy.kern_subject_deks explicitly denies enabling either) so s3:DeleteObject permanently shreds DEKs.
resource "aws_s3_bucket" "kern_subject_deks" {
  count         = local.has_authority_store ? 1 : 0
  bucket        = local.kern_deks_bucket_name
  force_destroy = var.endet

  lifecycle {
    # Lifted only by the generated abbau_override.tf of a throw-away installation's teardown (terragrunt.hcl).
    prevent_destroy = true
    postcondition {
      condition     = self.arn == local.kern_deks_bucket_arn
      error_message = "aws_s3_bucket.kern_subject_deks ARN must match local.kern_deks_bucket_arn used by module.store2_policy."
    }
  }
}

resource "aws_s3_bucket_ownership_controls" "kern_subject_deks" {
  count  = local.has_authority_store ? 1 : 0
  bucket = aws_s3_bucket.kern_subject_deks[0].id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_public_access_block" "kern_subject_deks" {
  count                   = local.has_authority_store ? 1 : 0
  bucket                  = aws_s3_bucket.kern_subject_deks[0].id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "kern_subject_deks" {
  count  = local.has_authority_store ? 1 : 0
  bucket = aws_s3_bucket.kern_subject_deks[0].id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = data.terraform_remote_state.cell.outputs.ebs_key_arn
    }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "kern_subject_deks" {
  count  = local.has_authority_store ? 1 : 0
  bucket = aws_s3_bucket.kern_subject_deks[0].id
  rule {
    id     = "abort-incomplete-multipart-uploads"
    status = "Enabled"
    filter {}
    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
}

resource "aws_s3_bucket_policy" "kern_subject_deks" {
  count  = local.has_authority_store ? 1 : 0
  bucket = aws_s3_bucket.kern_subject_deks[0].id
  policy = module.store2_policy[0].deks_bucket_policy_json

  depends_on = [
    aws_s3_bucket_ownership_controls.kern_subject_deks,
    aws_s3_bucket_public_access_block.kern_subject_deks,
  ]

  lifecycle {
    precondition {
      condition     = module.store2_policy[0].valid
      error_message = "Store-2 Authority Store policy invariants failed: ${join("; ", module.store2_policy[0].findings)}"
    }
  }
}

resource "aws_eks_pod_identity_association" "kern_blobs" {
  count           = local.has_core ? 1 : 0
  cluster_name    = data.terraform_remote_state.cell.outputs.cluster_name
  namespace       = local.kern_namespace
  service_account = local.kern_service_account
  role_arn        = aws_iam_role.kern_blobs[0].arn
}

output "kern_blobs" {
  description = "Kernel blob bucket and EKS Pod Identity binding when spec.core is declared; null in standalone mode."
  value = local.has_core ? {
    bucket          = aws_s3_bucket.kern_blobs[0].bucket
    region          = local.spec.region
    endpoint        = "https://s3.${local.spec.region}.amazonaws.com"
    role_arn        = aws_iam_role.kern_blobs[0].arn
    namespace       = local.kern_namespace
    service_account = local.kern_service_account
  } : null
}

output "kern_signer" {
  description = "Kernel Ed25519 KMS signing key coordinates and raw 32-byte lowercase-hex public key when spec.core is declared; null in standalone mode."
  value = local.has_core ? {
    key_id         = aws_kms_key.kern_signer[0].key_id
    key_arn        = aws_kms_key.kern_signer[0].arn
    region         = local.spec.region
    public_key_hex = module.kern_signer_pubkey[0].public_key_hex
  } : null

  precondition {
    condition     = !local.has_core || module.kern_signer_pubkey[0].valid
    error_message = "Failed to decode a valid non-zero 32-byte Ed25519 public key from aws_kms_public_key.kern_signer."
  }
}

output "kern_authority_store" {
  description = "Store-2 Authority Store S3 prefix separation and per-subject DEK wrapping KMS key coordinates (Issue #189, MF-8, OD-5); null when spec.core.authorityStore.enabled is false or absent."
  value = local.has_authority_store ? {
    ledger_prefix                       = module.store2_policy[0].ledger_full_prefix
    identity_link_prefix                = module.store2_policy[0].identity_link_full_prefix
    blobs_bucket                        = aws_s3_bucket.kern_blobs[0].bucket
    blobs_bucket_arn                    = aws_s3_bucket.kern_blobs[0].arn
    dek_bucket                          = aws_s3_bucket.kern_subject_deks[0].bucket
    dek_bucket_arn                      = aws_s3_bucket.kern_subject_deks[0].arn
    dek_endpoint                        = "https://s3.${local.spec.region}.amazonaws.com"
    dek_region                          = local.spec.region
    dek_prefix                          = module.store2_policy[0].dek_full_prefix
    dek_kms_key_id                      = aws_kms_key.kern_identity_link_dek[0].key_id
    dek_kms_key_arn                     = aws_kms_key.kern_identity_link_dek[0].arn
    dek_encryption_context_purpose      = module.store2_policy[0].encryption_context_purpose
    dek_encryption_context_installation = var.installation
    dek_encryption_context_factory      = local.spec.factory
  } : null

  precondition {
    condition     = !local.has_authority_store || module.store2_policy[0].valid
    error_message = local.has_authority_store ? "Store-2 Authority Store policy invariants failed: ${join("; ", module.store2_policy[0].findings)}" : ""
  }
}

output "witness_source" {
  description = "Read-only witnessed-cell coordinates fed into the independent off-host infra/witness root (OD-NS-05, D17); null in standalone mode."
  value = local.has_core ? {
    witnessed_installation = var.installation
    witnessed_account_id   = local.spec.account
    region                 = local.spec.region
    bucket                 = aws_s3_bucket.kern_blobs[0].bucket
    bucket_arn             = aws_s3_bucket.kern_blobs[0].arn
    blob_kms_key_arn       = data.terraform_remote_state.cell.outputs.ebs_key_arn
    signer_key_id          = aws_kms_key.kern_signer[0].key_id
    signer_public_key_hex  = module.kern_signer_pubkey[0].public_key_hex
  } : null
}

output "enterprise_database" {
  description = "Logical enterprise database contract on the installation's RDS instance when a spec.core.adapters entry declares kind: schema-pg-rds; null otherwise (never holds credentials)."
  value = local.has_enterprise_db ? {
    database             = "enterprise"
    adapter_name         = local.enterprise_rds_adapter.name
    adapter_namespace    = "adapter-${local.enterprise_rds_adapter.name}"
    secret_prefix        = "fabrik/${local.spec.factory}/${var.installation}/adapter-${local.enterprise_rds_adapter.name}"
    extensions           = ["btree_gist"]
    owner_role           = "enterprise_owner"
    api_role             = "enterprise_api"
    catalog_writer_role  = "catalog_writer"
    outbox_worker_role   = "outbox_worker"
    seal_owner_role      = "siegel_eigner"
    address              = aws_db_instance.zentrale.address
    port                 = aws_db_instance.zentrale.port
    bootstrap_sql_sha256 = filesha256("${path.module}/bootstrap-enterprise.sql")
  } : null
}

output "rule_store_database" {
  description = "Unified logical rule_store database contract (Slice 1 + Track 6) on the installation's RDS instance when spec.core.ruleStore is declared; null otherwise (never holds credentials)."
  value = local.has_rule_store_db ? {
    database      = "rule_store"
    namespace     = "rule-store"
    secret_prefix = "fabrik/${local.spec.factory}/${var.installation}/rule-store"
    extensions    = ["btree_gist"]
    migrator_role = "rule_store_migrator"
    auditor_role  = "rule_store_auditor"
    owner_roles = [
      "rule_store_owner",
      "siegel_rs_eigner",
      "rule_store_t6_owner",
      "siegel_t6_eigner",
      "vertrag_owner",
    ]
    runtime_login_roles = {
      rs_writer_login         = "rule_store_writer"
      rs_reader_login         = "rule_store_reader"
      rs_idp_sync_login       = "idp_membership_sync"
      rs_declass_login        = "declass_registrar"
      t6_rs_writer_login      = "rule_store_t6_writer"
      t6_rs_reader_login      = "rule_store_t6_reader"
      t6_declass_login        = "declass_t6_registrar"
      vertrag_writer_login    = "vertrag_writer"
      vertrag_reader_login    = "vertrag_reader"
      receipt_registrar_login = "receipt_registrar"
      cohort_publisher_login  = "cohort_publisher"
      gate_batch_prover_login = "gate_batch_prover"
      audit_verifikator_login = "audit_verifikator"
    }
    address              = aws_db_instance.zentrale.address
    port                 = aws_db_instance.zentrale.port
    bootstrap_sql_sha256 = filesha256("${path.module}/bootstrap-rule-store.sql")
  } : null
}
