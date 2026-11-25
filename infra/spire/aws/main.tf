terraform {
  required_version = ">= 1.11.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.69.1"
    }
  }
  # State in the installation state bucket; only the bucket comes from Terragrunt, so no account number lives here.
  backend "s3" {
    key                  = "spire-aws.tfstate"
    workspace_key_prefix = "installations"
    region               = "eu-central-1"
    encrypt              = true
    use_lockfile         = true
  }
}

# The workspace is the installation; account, region, factory and trust domain come from its manifest, no literals.
variable "endet" {
  type        = bool
  nullable    = false
  description = "true for a throw-away installation (infra/installationen/check.py ende_grund); false for a permanent one."
}

locals {
  manifest     = yamldecode(file("${path.module}/../../installationen/${terraform.workspace}.yaml"))
  spec         = local.manifest.spec
  account      = local.spec.account
  region       = local.spec.region
  installation = local.manifest.metadata.name
  permanent    = !contains(keys(local.spec), "wiederaufbauVon")
  # A disposable rebuild keeps its owner's trust domain and SPIRE key mode.
  owner      = local.permanent ? null : yamldecode(file("${path.module}/../../installationen/${local.spec.wiederaufbauVon}.yaml")).spec
  trust      = local.permanent ? local.spec.trustDomain : local.owner.trustDomain
  schluessel = try(local.spec.spireSchluessel, local.permanent ? "disk" : try(local.owner.spireSchluessel, "disk"))
  konto      = yamldecode(file("${path.module}/../../konten/${local.account}.yaml"))
  # Matches the PVC name rendered by the hardened spire chart and StorageClass gp3-retain's tagSpecification_1.
  pvc_name  = "spire-data-spire-server-0"
  pvc_tag   = "${local.installation}/spire/${local.pvc_name}"
  snapshots = "arn:aws:ec2:${local.region}::snapshot/*"
  ebs_key   = data.terraform_remote_state.cell.outputs.ebs_kms_key_arn
  tags = merge(yamldecode(templatefile("${path.module}/../../tags.yaml", { eigner = "installation.${local.installation}" })), {
    "fabrik.example.org/installation" = local.installation
    "fabrik.example.org/typ"          = local.spec.typ
    "fabrik.example.org/factory"      = local.spec.factory
    "fabrik.example.org/stream"       = "plattform"
    "fabrik.example.org/trust-domain" = local.trust
  })
  # DLM statements narrowed to this installation's spire-server-0 PVC volume and snapshot tags, plus KMS grants on its EBS key.
  dlm_create = [
    {
      Sid       = "Describe"
      Effect    = "Allow"
      Action    = ["ec2:DescribeVolumes", "ec2:DescribeInstances", "ec2:DescribeSnapshots", "ec2:DescribeTags"]
      Resource  = "*"
      Condition = { StringEquals = { "aws:RequestedRegion" = local.region } }
    },
    {
      Sid      = "SnapshotOnlyInstallationSpireVolume"
      Effect   = "Allow"
      Action   = ["ec2:CreateSnapshot"]
      Resource = "arn:aws:ec2:${local.region}:${local.account}:volume/*"
      Condition = { StringEquals = {
        "ec2:ResourceTag/fabrik.example.org/installation"         = local.installation
        "ec2:ResourceTag/fabrik.example.org/installation-pvc"     = local.pvc_tag
        "ec2:ResourceTag/kubernetes.io/created-for/pvc/namespace" = "spire"
        "ec2:ResourceTag/kubernetes.io/created-for/pvc/name"      = local.pvc_name
      } }
    },
    {
      Sid       = "CreateSpireSnapshot"
      Effect    = "Allow"
      Action    = ["ec2:CreateSnapshot"]
      Resource  = local.snapshots
      Condition = { StringEquals = { "aws:RequestTag/fabrik.example.org/installation" = local.installation } }
    },
    {
      # Inline tagging during CreateSnapshot only, so the role can never overwrite tags on foreign snapshots in a shared account.
      Sid      = "TagSnapshots"
      Effect   = "Allow"
      Action   = ["ec2:CreateTags"]
      Resource = local.snapshots
      Condition = { StringEquals = {
        "ec2:CreateAction"                               = "CreateSnapshot"
        "aws:RequestTag/fabrik.example.org/installation" = local.installation
      } }
    },
    {
      Sid      = "DLMManagedSchedule"
      Effect   = "Allow"
      Action   = ["events:PutRule", "events:DeleteRule", "events:DescribeRule", "events:EnableRule", "events:DisableRule", "events:ListTargetsByRule", "events:PutTargets", "events:RemoveTargets"]
      Resource = "arn:aws:events:${local.region}:${local.account}:rule/AwsDataLifecycleRule.managed-cwe.*"
    },
    {
      Sid       = "VolumeKey"
      Effect    = "Allow"
      Action    = ["kms:Decrypt", "kms:DescribeKey", "kms:GenerateDataKey", "kms:GenerateDataKeyWithoutPlaintext", "kms:ReEncryptFrom", "kms:ReEncryptTo"]
      Resource  = local.ebs_key
      Condition = { StringEquals = { "kms:ViaService" = "ec2.${local.region}.amazonaws.com" } }
    },
    {
      Sid      = "VolumeKeyGrant"
      Effect   = "Allow"
      Action   = ["kms:CreateGrant"]
      Resource = local.ebs_key
      Condition = {
        Bool         = { "kms:GrantIsForAWSResource" = "true" }
        StringEquals = { "kms:ViaService" = "ec2.${local.region}.amazonaws.com" }
      }
    },
  ]
}

provider "aws" {
  region              = local.region
  allowed_account_ids = [local.account]
  default_tags { tags = local.tags }
}

data "terraform_remote_state" "cell" {
  backend   = "s3"
  workspace = local.installation
  config = {
    bucket               = local.konto.spec.stateBucket.name
    key                  = "cell.tfstate"
    workspace_key_prefix = "installations"
    region               = local.konto.spec.region
  }
  # On the data source so preconditions also run during plan -destroy and before planning resources.
  lifecycle {
    precondition {
      condition     = local.installation == terraform.workspace
      error_message = "The workspace must be the installation its manifest names."
    }
    precondition {
      condition     = !var.endet || (local.spec.lebensdauer != "dauerhaft" && !contains(keys(local.spec), "wiederaufbauVon"))
      error_message = "endet is true only for a throw-away installation; this manifest says lebensdauer: dauerhaft or wiederaufbauVon."
    }
    precondition {
      condition     = local.schluessel == "disk"
      error_message = "Only spec.spireSchluessel = disk is supported for single-server SPIRE (decision 4)."
    }
  }
}

# Kept disabled with prevent_destroy so a state that ever held a SPIRE root key keeps it and every destroy excludes it.
resource "aws_kms_key" "secrets" {
  description             = "SPIRE root secrets for ${local.installation}; separate from EBS"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "EnableAccountIAMPermissions"
      Effect    = "Allow"
      Principal = { AWS = "arn:aws:iam::${local.account}:root" }
      Action    = "kms:*"
      Resource  = "*"
    }]
  })
  lifecycle {
    enabled         = false
    prevent_destroy = true
  }
}

# Boundary only, never attached: keeps snapshot creation and deletion within this installation's SPIRE volume and trust-domain snapshots.
resource "aws_iam_policy" "dlm_boundary" {
  name = "${local.installation}-spire-dlm-boundary"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat(local.dlm_create, [{
      Sid      = "DeleteOnlyInstallationSpireSnapshots"
      Effect   = "Allow"
      Action   = ["ec2:DeleteSnapshot"]
      Resource = local.snapshots
      Condition = { StringEquals = {
        "ec2:ResourceTag/fabrik.example.org/installation" = local.installation
        "ec2:ResourceTag/fabrik.example.org/trust-domain" = local.trust
      } }
    }])
  })
}

resource "aws_iam_role" "dlm" {
  name                 = "${local.installation}-spire-dlm"
  permissions_boundary = aws_iam_policy.dlm_boundary.arn
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "dlm.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = {
        StringEquals = { "aws:SourceAccount" = local.account }
        # Cannot narrow to aws_dlm_lifecycle_policy.spire.arn: DLM assigns the policy ID at creation, which needs this role's ARN first (cycle).
        ArnLike = { "aws:SourceArn" = "arn:aws:dlm:${local.region}:${local.account}:policy/*" }
      }
    }]
  })
}

resource "aws_iam_role_policy" "dlm_create" {
  name   = "spire-data-snapshot"
  role   = aws_iam_role.dlm.id
  policy = jsonencode({ Version = "2012-10-17", Statement = local.dlm_create })
}

resource "aws_dlm_lifecycle_policy" "spire" {
  description        = "SPIRE server data ${local.installation} hourly latest 48 own snapshots"
  execution_role_arn = aws_iam_role.dlm.arn
  # Active for permanent installations and throw-away probes; disabled for legacy wiederaufbauVon rebuilds without a host chart.
  state = local.permanent ? "ENABLED" : "DISABLED"
  policy_details {
    policy_type    = "EBS_SNAPSHOT_MANAGEMENT"
    resource_types = ["VOLUME"]
    # DLM ORs target_tags; one installation-unique tag (from gp3-retain tagSpecification_1) matches only this installation's SPIRE PVC.
    target_tags = { "fabrik.example.org/installation-pvc" = local.pvc_tag }
    schedule {
      name = "hourly-48"
      create_rule {
        interval      = 1
        interval_unit = "HOURS"
        times         = ["00:30"]
      }
      retain_rule { count = 48 }
      copy_tags   = false
      tags_to_add = local.tags
    }
  }
  depends_on = [aws_iam_role_policy.dlm_create]
}

# The policy ID exists only after creation; retention may delete nothing but this policy's snapshots of this installation.
resource "aws_iam_role_policy" "dlm_delete" {
  name = "own-policy-snapshot-retention"
  role = aws_iam_role.dlm.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid      = "OnlyOwnPolicySnapshots"
      Effect   = "Allow"
      Action   = ["ec2:DeleteSnapshot"]
      Resource = local.snapshots
      Condition = { StringEquals = {
        "ec2:ResourceTag/aws:dlm:lifecycle-policy-id"     = aws_dlm_lifecycle_policy.spire.id
        "ec2:ResourceTag/fabrik.example.org/installation" = local.installation
        "ec2:ResourceTag/fabrik.example.org/trust-domain" = local.trust
      } }
    }]
  })
}

output "trust_domain" {
  value = local.trust
}

output "bundle_configmap" {
  value = "spire/spire-bundle"
}

output "dlm_policy_id" {
  value = aws_dlm_lifecycle_policy.spire.id
}
