# Backup of the Zentrale's Forgejo repositories (SPEC 6.2): hourly DLM snapshots of the volume of the claim forgejo-data,
# 48 kept. Forgejo's database is RDS and keeps its own automated backups (infra/datenbank). The restore is a listed hand
# step (tools/ausrollen/ausserhalb-iac.md, B1). No workload credentials, no secret values.
terraform {
  required_version = ">= 1.11.0"
  required_providers {
    aws = { source = "hashicorp/aws", version = "6.69.1" }
  }
  # State in the installation's state bucket; only the bucket comes from `tofu init -backend-config=bucket=…`, so no account number lives here.
  backend "s3" {
    key                  = "forgejo-sicherung.tfstate"
    workspace_key_prefix = "installations"
    region               = "eu-central-1"
    encrypt              = true
    use_lockfile         = true
  }
}

variable "installation" {
  type = string
  validation {
    condition     = can(regex("^[a-z0-9-]+$", var.installation))
    error_message = "installation must be a repository installation manifest name."
  }
}

variable "endet" {
  type        = bool
  default     = false
  nullable    = false
  description = "true for a throw-away installation (root.hcl, endet); guards abbau = true against hand runs on permanent installations."
}

variable "abbau" {
  type        = bool
  default     = false
  nullable    = false
  description = "true only during throw-away teardown (root.hcl, abbau): skips the live EBS volume lookup so a destroy plan or partial-teardown rerun succeeds even after the Zentrale volume is gone."
}

locals {
  spec      = yamldecode(file("${path.module}/../installationen/${var.installation}.yaml")).spec
  region    = data.aws_region.current.region
  # Both branches carry the same two members: a conditional needs one type, and the data source's object has more.
  volume    = var.abbau ? { id = "", kms_key_id = "" } : { id = data.aws_ebs_volume.forgejo[0].id, kms_key_id = data.aws_ebs_volume.forgejo[0].kms_key_id }
  snapshots = "arn:aws:ec2:${local.region}::snapshot/*"
  # DLM targets by tag across the whole account and region, so a tag of our own selects exactly this volume; a volume
  # restored from a snapshot never carries it (copy_tags = false).
  target_key = "fabrik:forgejo-sicherung"
  source_key = "fabrik:forgejo-sicherung-quelle"
  tags = merge(yamldecode(templatefile("${path.module}/../tags.yaml", { eigner = "zentrale.${var.installation}" })), {
    "fabrik.example.org/installation" = var.installation
    "fabrik.example.org/typ"          = local.spec.typ
    "fabrik.example.org/factory"      = local.spec.factory
    "fabrik.example.org/stream"       = "plattform"
    "fabrik.example.org/task"         = "t-1106-forgejo-sicherung"
    "fabrik.example.org/agent"        = "forgejo-sicherung"
  })
  # The statements of the snapshot run, narrowed to this volume and its key.
  dlm_create = [
    { Sid = "Describe", Effect = "Allow", Action = ["ec2:DescribeVolumes", "ec2:DescribeInstances", "ec2:DescribeSnapshots", "ec2:DescribeTags"], Resource = "*", Condition = { StringEquals = { "aws:RequestedRegion" = local.region } } },
    { Sid = "SnapshotOnlyForgejoData", Effect = "Allow", Action = ["ec2:CreateSnapshot"], Resource = ["arn:aws:ec2:${local.region}:${local.spec.account}:volume/${local.volume.id}", local.snapshots] },
    { Sid = "TagSnapshots", Effect = "Allow", Action = ["ec2:CreateTags"], Resource = local.snapshots },
    { Sid = "DLMManagedSchedule", Effect = "Allow", Action = ["events:PutRule", "events:DeleteRule", "events:DescribeRule", "events:EnableRule", "events:DisableRule", "events:ListTargetsByRule", "events:PutTargets", "events:RemoveTargets"], Resource = "arn:aws:events:${local.region}:${local.spec.account}:rule/AwsDataLifecycleRule.managed-cwe.*" },
    { Sid = "VolumeKey", Effect = "Allow", Action = ["kms:Decrypt", "kms:DescribeKey", "kms:GenerateDataKey", "kms:GenerateDataKeyWithoutPlaintext", "kms:ReEncryptFrom", "kms:ReEncryptTo"], Resource = local.volume.kms_key_id, Condition = { StringEquals = { "kms:ViaService" = "ec2.${local.region}.amazonaws.com" } } },
    { Sid = "VolumeKeyGrant", Effect = "Allow", Action = ["kms:CreateGrant"], Resource = local.volume.kms_key_id, Condition = { Bool = { "kms:GrantIsForAWSResource" = "true" }, StringEquals = { "kms:ViaService" = "ec2.${local.region}.amazonaws.com" } } }
  ]
}

provider "aws" {
  region              = local.spec.region
  allowed_account_ids = [local.spec.account]
  default_tags { tags = local.tags }
}

# Pure in-memory AWS provider lookup (zero network calls) so workspace and throw-away preconditions stay enforced even
# when var.abbau = true skips data.aws_ebs_volume.forgejo.
data "aws_region" "current" {
  lifecycle {
    precondition {
      # A hand run in another installation's workspace would plan against that installation's state.
      condition     = terraform.workspace == var.installation
      error_message = "The workspace is the installation itself."
    }
    precondition {
      condition     = !var.abbau || var.endet
      error_message = "abbau is true only for a throw-away installation (endet = true)."
    }
  }
}

# Found by its claim, never by a pinned ID. Only the attached volume: after a restore into a new claim the original stays
# detached beside it (reclaim policy Retain), and the next apply moves the policy to the restored one. A second match stops
# the plan.
data "aws_ebs_volume" "forgejo" {
  count = var.abbau ? 0 : 1
  filter {
    name   = "tag:kubernetes.io/created-for/pvc/namespace"
    values = ["zentrale"]
  }
  filter {
    name   = "tag:kubernetes.io/created-for/pvc/name"
    values = ["forgejo-data"]
  }
  filter {
    name   = "tag:kubernetes.io/cluster/${var.installation}"
    values = ["owned"]
  }
  filter {
    name   = "status"
    values = ["in-use"]
  }
  lifecycle {
    precondition {
      # A hand run in another installation's workspace would plan against that installation's state.
      condition     = terraform.workspace == var.installation
      error_message = "The workspace is the installation itself."
    }
    postcondition {
      condition     = self.encrypted && self.volume_type == "gp3" && try(self.tags[local.target_key], self.id) == self.id
      error_message = "Only the encrypted gp3 forgejo-data volume may be targeted, and a foreign target tag is never adopted."
    }
  }
}

resource "aws_ec2_tag" "ziel" {
  resource_id = local.volume.id
  key         = local.target_key
  value       = local.volume.id
  lifecycle {
    precondition {
      condition     = !var.abbau
      error_message = "abbau=true is allowed only on throw-away teardown (destroy), never on apply."
    }
  }
}

resource "aws_iam_role" "dlm" {
  name                 = "${var.installation}-forgejo-dlm"
  permissions_boundary = aws_iam_policy.dlm_boundary.arn
  assume_role_policy = jsonencode({ Version = "2012-10-17", Statement = [{
    Effect = "Allow", Principal = { Service = "dlm.amazonaws.com" }, Action = "sts:AssumeRole"
  }] })
}

resource "aws_iam_role_policy" "dlm_create" {
  name   = "forgejo-data-snapshot"
  role   = aws_iam_role.dlm.id
  policy = jsonencode({ Version = "2012-10-17", Statement = local.dlm_create })
}

# Boundary only, never attached: with it the retention grant below cannot widen beyond this volume.
resource "aws_iam_policy" "dlm_boundary" {
  name = "${var.installation}-forgejo-dlm-boundary"
  policy = jsonencode({ Version = "2012-10-17", Statement = concat(local.dlm_create, [
    { Sid = "DeleteOnlySnapshotsOfThisVolume", Effect = "Allow", Action = ["ec2:DeleteSnapshot"], Resource = local.snapshots, Condition = { StringEquals = { "ec2:ResourceTag/${local.source_key}" = local.volume.id } } }
  ]) })
}

# Enabled in every installation, a probe too, because the restore drill is part of its proof; DLM keeps the snapshots when
# the policy goes, so a probe's teardown deletes them by the listed step.
resource "aws_dlm_lifecycle_policy" "forgejo" {
  description        = "Forgejo data hourly latest 48 own snapshots"
  execution_role_arn = aws_iam_role.dlm.arn
  state              = "ENABLED"
  policy_details {
    policy_type    = "EBS_SNAPSHOT_MANAGEMENT"
    resource_types = ["VOLUME"]
    target_tags    = { (local.target_key) = local.volume.id }
    schedule {
      name = "stuendlich-48"
      # DLM may start a run up to an hour after this time.
      create_rule {
        interval      = 1
        interval_unit = "HOURS"
        times         = ["00:45"]
      }
      retain_rule { count = 48 }
      copy_tags = false
      # The claim's name too, so a snapshot is found by its claim like the volume (docs/SPEC.md 6.2).
      tags_to_add = merge(local.tags, { (local.source_key) = local.volume.id, "kubernetes.io/created-for/pvc/name" = "forgejo-data" })
    }
  }
  depends_on = [aws_iam_role_policy.dlm_create, aws_ec2_tag.ziel]
  lifecycle {
    precondition {
      condition     = !var.abbau
      error_message = "abbau=true is allowed only on throw-away teardown (destroy), never on apply."
    }
  }
}

# The policy ID exists only after creation; retention may delete nothing but this policy's snapshots of this volume.
resource "aws_iam_role_policy" "dlm_delete" {
  name = "own-policy-snapshot-retention"
  role = aws_iam_role.dlm.id
  policy = jsonencode({ Version = "2012-10-17", Statement = [{
    Sid = "OnlyOwnPolicySnapshots", Effect = "Allow", Action = ["ec2:DeleteSnapshot"], Resource = local.snapshots,
    Condition = { StringEquals = {
      "ec2:ResourceTag/aws:dlm:lifecycle-policy-id" = aws_dlm_lifecycle_policy.forgejo.id
      "ec2:ResourceTag/${local.source_key}"         = local.volume.id
    } }
  }] })
}

# The former backup bucket with its settings and key (the key only with spec.verschluesselung je-dienst): a state that
# holds them lets them go without a deletion, so dumps, their protection and the key stay in the account. tofu destroy
# ignores removed blocks: the unit keeps the key out of every teardown (terragrunt.hcl), and only a throw-away
# installation is torn down at all (root.hcl).
removed {
  from = aws_kms_key.sicherung
  lifecycle {
    destroy = false
  }
}
removed {
  from = aws_s3_bucket.sicherung
  lifecycle {
    destroy = false
  }
}
removed {
  from = aws_s3_bucket_ownership_controls.sicherung
  lifecycle {
    destroy = false
  }
}
removed {
  from = aws_s3_bucket_public_access_block.sicherung
  lifecycle {
    destroy = false
  }
}
removed {
  from = aws_s3_bucket_versioning.sicherung
  lifecycle {
    destroy = false
  }
}
removed {
  from = aws_s3_bucket_server_side_encryption_configuration.sicherung
  lifecycle {
    destroy = false
  }
}
removed {
  from = aws_s3_bucket_lifecycle_configuration.sicherung
  lifecycle {
    destroy = false
  }
}
removed {
  from = aws_s3_bucket_policy.sicherung
  lifecycle {
    destroy = false
  }
}

output "sicherung" {
  value = {
    region        = local.spec.region
    volume_id     = local.volume.id
    dlm_policy_id = aws_dlm_lifecycle_policy.forgejo.id
  }
}
