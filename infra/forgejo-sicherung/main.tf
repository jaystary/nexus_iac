# Backup of the Zentrale's Forgejo (Spec 48 section 7) and CNPG (Spec 51 Phase 0): hourly DLM snapshots of forgejo-data and of the
# CNPG volume, bucket for the daily copy, the nightly ticket export and the nightly dump of every database, one Pod Identity role
# per job. No workload credentials, no secret values.
terraform {
  required_version = ">= 1.11.0"
  required_providers {
    aws = { source = "hashicorp/aws", version = "6.69.1" }
  }
  # State in the cell state bucket; only the bucket comes from `tofu init -backend-config=bucket=…`, so no account number lives here.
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
    error_message = "cell must be a repository Cell manifest name."
  }
}

variable "endet" {
  type        = bool
  nullable    = false
  description = "true for a throw-away Cell (spec 11, \"Abbau einer Cell\"): the roll-out runner passes the one decision of infra/installationen/check.py (ende_grund). It sets the protection AWS keeps beside prevent_destroy at birth, so the teardown can delete; Cell 01 passes false and keeps it."
}

locals {
  spec       = yamldecode(file("${path.module}/../installationen/${var.installation}.yaml")).spec
  bucket     = "${var.installation}-${local.spec.account}-forgejo-sicherung"
  bucket_arn = "arn:aws:s3:::${local.bucket}"
  volume     = data.aws_ebs_volume.forgejo
  snapshots  = "arn:aws:ec2:${local.spec.region}::snapshot/*"
  # DLM ORs target tags, so exactly one tag selects exactly this volume; restored volumes never carry it (copy_tags = false).
  target_key    = "fabrik:forgejo-sicherung"
  source_key    = "fabrik:forgejo-sicherung-quelle"
  pg_volume     = data.aws_ebs_volume.postgres
  pg_target_key = "fabrik:postgres-sicherung"
  pg_source_key = "fabrik:postgres-sicherung-quelle"
  pg_tags       = merge(local.tags, { "fabrik.example.org/task" = "t-1107-postgres-sicherung", "fabrik.example.org/agent" = "postgres-sicherung" })
  # Opt-in vCluster S3 snapshot readiness from the Cell manifest (E13.147, E14.36); off by default for zero drift.
  vcluster_sicherung_aktiv = var.vcluster_sicherung_aktiv_override != null ? var.vcluster_sicherung_aktiv_override : try(local.spec.vclusterSicherung.aktiv, false) == true
  tags = merge(yamldecode(templatefile("${path.module}/../tags.yaml", { eigner = "zentrale.${var.installation}" })), {
    "fabrik.example.org/installation" = var.installation
    "fabrik.example.org/typ"          = local.spec.typ
    "fabrik.example.org/factory"      = local.spec.factory
    "fabrik.example.org/stream"       = "plattform"
    "fabrik.example.org/task"         = "t-1106-forgejo-sicherung"
    "fabrik.example.org/agent"        = "forgejo-sicherung"
  })
  # One statement set per snapshotted volume, each narrowed to that volume and its key.
  dlm_create = { for name, volume in { forgejo = local.volume, postgres = local.pg_volume } : name => [
    { Sid = "Describe", Effect = "Allow", Action = ["ec2:DescribeVolumes", "ec2:DescribeInstances", "ec2:DescribeSnapshots", "ec2:DescribeTags"], Resource = "*", Condition = { StringEquals = { "aws:RequestedRegion" = local.spec.region } } },
    { Sid = "SnapshotOnly${title(name)}Data", Effect = "Allow", Action = ["ec2:CreateSnapshot"], Resource = ["arn:aws:ec2:${local.spec.region}:${local.spec.account}:volume/${volume.id}", local.snapshots] },
    { Sid = "TagSnapshots", Effect = "Allow", Action = ["ec2:CreateTags"], Resource = local.snapshots },
    { Sid = "DLMManagedSchedule", Effect = "Allow", Action = ["events:PutRule", "events:DeleteRule", "events:DescribeRule", "events:EnableRule", "events:DisableRule", "events:ListTargetsByRule", "events:PutTargets", "events:RemoveTargets"], Resource = "arn:aws:events:${local.spec.region}:${local.spec.account}:rule/AwsDataLifecycleRule.managed-cwe.*" },
    { Sid = "VolumeKey", Effect = "Allow", Action = ["kms:Decrypt", "kms:DescribeKey", "kms:GenerateDataKey", "kms:GenerateDataKeyWithoutPlaintext", "kms:ReEncryptFrom", "kms:ReEncryptTo"], Resource = volume.kms_key_id, Condition = { StringEquals = { "kms:ViaService" = "ec2.${local.spec.region}.amazonaws.com" } } },
    { Sid = "VolumeKeyGrant", Effect = "Allow", Action = ["kms:CreateGrant"], Resource = volume.kms_key_id, Condition = { Bool = { "kms:GrantIsForAWSResource" = "true" }, StringEquals = { "kms:ViaService" = "ec2.${local.spec.region}.amazonaws.com" } } }
  ] }
  writer = ["kms:GenerateDataKey", "kms:Decrypt"]
  # spec.verschluesselung (infra/installationen/installation.schema.json, default zellschluessel): the bucket takes the Cell's one key from
  # infra/cell; je-dienst (Cell 01) keeps aws_kms_key.sicherung (spec 11, Schlüssel der Cell).
  # A rebuild probe without the field takes its owner's, as for spireSchluessel.
  zellschluessel = "zellschluessel" == try(local.spec.verschluesselung, try(yamldecode(file("${path.module}/../installationen/${local.spec.wiederaufbauVon}.yaml")).spec.verschluesselung, "zellschluessel"))
  schluessel     = local.zellschluessel ? one(data.terraform_remote_state.cell[*].outputs.ebs_key_arn) : aws_kms_key.sicherung.arn
  # Role and policy names are the ServiceAccount names, so each role says which pod holds it.
  pods = merge({
    sicherung          = { namespace = "zentrale", service_account = "forgejo-sicherung", actions = ["s3:PutObject"], keys = ["forgejo/aktuell.tar.gz"], kms = local.writer }
    export             = { namespace = "zentrale", service_account = "forgejo-export", actions = ["s3:PutObject"], keys = ["export/aktuell.json"], kms = local.writer }
    probe              = { namespace = "zentrale-probe", service_account = "forgejo-probe", actions = ["s3:GetObject"], keys = ["forgejo/aktuell.tar.gz", "export/aktuell.json"], kms = ["kms:Decrypt"] }
    postgres-sicherung = { namespace = "zentrale", service_account = "postgres-sicherung", actions = ["s3:PutObject"], keys = ["postgres/aktuell.tar.gz"], kms = local.writer }
    postgres-probe     = { namespace = "zentrale-probe", service_account = "postgres-probe", actions = ["s3:GetObject"], keys = ["postgres/aktuell.tar.gz"], kms = ["kms:Decrypt"] }
    }, local.vcluster_sicherung_aktiv ? {
    vcluster-sicherung = { namespace = "fab-${local.spec.factory}", service_account = "vcluster-sicherung", actions = ["s3:PutObject"], keys = ["vcluster/${local.spec.factory}/aktuell.tar.gz"], kms = local.writer }
  } : {})
}

provider "aws" {
  region              = local.spec.region
  allowed_account_ids = [local.spec.account]
  default_tags { tags = local.tags }
}

data "aws_eks_cluster" "cell" {
  name = var.installation
  lifecycle {
    precondition {
      # Review 17.11.: a hand run in another Cell's workspace would plan against that Cell's state (spec 11).
      condition     = terraform.workspace == var.installation
      error_message = "The workspace is the installation itself."
    }
    # A hand-typed -var endet=true never lowers a permanent Cell or a rebuild probe (review 18.11., L1, N2 a); the runner passes ende_grund.
    precondition {
      condition     = !var.endet || (local.spec.lebensdauer != "dauerhaft" && !contains(keys(local.spec), "wiederaufbauVon"))
      error_message = "endet is true only for a throw-away Cell; this Cell's manifest says lebensdauer: dauerhaft or wiederaufbauVon (a rebuild probe ends by infra/cell.sh)."
    }
  }
}

# Found by its claim, never by a pinned ID; a second match stops the plan.
data "aws_ebs_volume" "forgejo" {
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
  lifecycle {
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
}

resource "aws_iam_role" "dlm" {
  name                 = "${var.installation}-forgejo-dlm"
  permissions_boundary = aws_iam_policy.dlm_boundary.arn
  assume_role_policy = jsonencode({ Version = "2012-10-17", Statement = [{
    Effect = "Allow", Principal = { Service = "dlm.amazonaws.com" }, Action = "sts:AssumeRole"
  }] })
}

# Statements as in the working E-51 policy, narrowed to this volume and its key.
resource "aws_iam_role_policy" "dlm_create" {
  name   = "forgejo-data-snapshot"
  role   = aws_iam_role.dlm.id
  policy = jsonencode({ Version = "2012-10-17", Statement = local.dlm_create.forgejo })
}

# Boundary only, never attached (spec 05): with it the retention grant below cannot widen beyond this volume.
resource "aws_iam_policy" "dlm_boundary" {
  name = "${var.installation}-forgejo-dlm-boundary"
  policy = jsonencode({ Version = "2012-10-17", Statement = concat(local.dlm_create.forgejo, [
    { Sid = "DeleteOnlySnapshotsOfThisVolume", Effect = "Allow", Action = ["ec2:DeleteSnapshot"], Resource = local.snapshots, Condition = { StringEquals = { "ec2:ResourceTag/${local.source_key}" = local.volume.id } } }
  ]) })
}

resource "aws_dlm_lifecycle_policy" "forgejo" {
  description        = "Forgejo data hourly latest 48 own snapshots"
  execution_role_arn = aws_iam_role.dlm.arn
  # A Cell with an end takes no snapshots: nothing deletes them when its policy goes (spec 11 "Abbau einer Cell").
  state = var.endet ? "DISABLED" : "ENABLED"
  policy_details {
    policy_type    = "EBS_SNAPSHOT_MANAGEMENT"
    resource_types = ["VOLUME"]
    target_tags    = { (local.target_key) = local.volume.id }
    schedule {
      name = "stuendlich-48"
      # DLM may start up to an hour after this time; the 15-minute pg_dump CronJob keeps every snapshot's dump fresh anyway.
      create_rule {
        interval      = 1
        interval_unit = "HOURS"
        times         = ["00:45"]
      }
      retain_rule { count = 48 }
      copy_tags   = false
      tags_to_add = merge(local.tags, { (local.source_key) = local.volume.id })
    }
  }
  depends_on = [aws_iam_role_policy.dlm_create, aws_ec2_tag.ziel]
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

# CNPG volume of the Zentrale (Spec 51 Phase 0): data and WAL on one volume, so a snapshot is crash-consistent and PostgreSQL
# replays the WAL on start. CNPG names the claim postgres-<serial>; the wildcard follows a replaced instance, a second match stops the plan.
# shortcut: a replaced instance's new volume gets the target tag only at the next tofu apply; replace with RDS (E5.2c).
data "aws_ebs_volume" "postgres" {
  filter {
    name   = "tag:kubernetes.io/created-for/pvc/namespace"
    values = ["zentrale"]
  }
  filter {
    name   = "tag:kubernetes.io/created-for/pvc/name"
    values = ["postgres-*"]
  }
  filter {
    name   = "tag:kubernetes.io/cluster/${var.installation}"
    values = ["owned"]
  }
  lifecycle {
    postcondition {
      condition     = self.encrypted && self.volume_type == "gp3" && try(self.tags[local.pg_target_key], self.id) == self.id
      error_message = "Only the encrypted gp3 CNPG volume may be targeted, and a foreign target tag is never adopted."
    }
  }
}

resource "aws_ec2_tag" "postgres" {
  resource_id = local.pg_volume.id
  key         = local.pg_target_key
  value       = local.pg_volume.id
}

resource "aws_iam_role" "dlm_postgres" {
  name                 = "${var.installation}-postgres-dlm"
  permissions_boundary = aws_iam_policy.dlm_postgres_boundary.arn
  tags                 = local.pg_tags
  assume_role_policy = jsonencode({ Version = "2012-10-17", Statement = [{
    Effect = "Allow", Principal = { Service = "dlm.amazonaws.com" }, Action = "sts:AssumeRole"
  }] })
}

resource "aws_iam_role_policy" "dlm_postgres_create" {
  name   = "postgres-snapshot"
  role   = aws_iam_role.dlm_postgres.id
  policy = jsonencode({ Version = "2012-10-17", Statement = local.dlm_create.postgres })
}

resource "aws_iam_policy" "dlm_postgres_boundary" {
  name = "${var.installation}-postgres-dlm-boundary"
  tags = local.pg_tags
  policy = jsonencode({ Version = "2012-10-17", Statement = concat(local.dlm_create.postgres, [
    { Sid = "DeleteOnlySnapshotsOfThisVolume", Effect = "Allow", Action = ["ec2:DeleteSnapshot"], Resource = local.snapshots, Condition = { StringEquals = { "ec2:ResourceTag/${local.pg_source_key}" = local.pg_volume.id } } }
  ]) })
}

resource "aws_dlm_lifecycle_policy" "postgres" {
  description        = "CNPG Zentrale hourly latest 48 own snapshots"
  execution_role_arn = aws_iam_role.dlm_postgres.arn
  # A Cell with an end takes no snapshots: nothing deletes them when its policy goes (spec 11 "Abbau einer Cell").
  state = var.endet ? "DISABLED" : "ENABLED"
  tags  = local.pg_tags
  policy_details {
    policy_type    = "EBS_SNAPSHOT_MANAGEMENT"
    resource_types = ["VOLUME"]
    target_tags    = { (local.pg_target_key) = local.pg_volume.id }
    schedule {
      name = "stuendlich-48"
      create_rule {
        interval      = 1
        interval_unit = "HOURS"
        times         = ["00:15"]
      }
      retain_rule { count = 48 }
      copy_tags   = false
      tags_to_add = merge(local.pg_tags, { (local.pg_source_key) = local.pg_volume.id })
    }
  }
  depends_on = [aws_iam_role_policy.dlm_postgres_create, aws_ec2_tag.postgres]
}

resource "aws_iam_role_policy" "dlm_postgres_delete" {
  name = "own-policy-snapshot-retention"
  role = aws_iam_role.dlm_postgres.id
  policy = jsonencode({ Version = "2012-10-17", Statement = [{
    Sid = "OnlyOwnPolicySnapshots", Effect = "Allow", Action = ["ec2:DeleteSnapshot"], Resource = local.snapshots,
    Condition = { StringEquals = {
      "ec2:ResourceTag/aws:dlm:lifecycle-policy-id" = aws_dlm_lifecycle_policy.postgres.id
      "ec2:ResourceTag/${local.pg_source_key}"      = local.pg_volume.id
    } }
  }] })
}

resource "aws_kms_key" "sicherung" {
  description             = "Forgejo backup bucket ${var.installation}"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  lifecycle {
    enabled         = !local.zellschluessel
    prevent_destroy = true
  }
}

data "terraform_remote_state" "cell" {
  count     = local.zellschluessel ? 1 : 0
  backend   = "s3"
  workspace = var.installation
  config = {
    bucket               = yamldecode(file("${path.module}/../konten/${local.spec.account}.yaml")).spec.stateBucket.name
    key                  = "cell.tfstate"
    workspace_key_prefix = "installations"
    region               = local.spec.region
  }
}

resource "aws_s3_bucket" "sicherung" {
  bucket        = local.bucket
  force_destroy = var.endet
  lifecycle { prevent_destroy = true }
}

resource "aws_s3_bucket_ownership_controls" "sicherung" {
  bucket = aws_s3_bucket.sicherung.id
  rule { object_ownership = "BucketOwnerEnforced" }
}

resource "aws_s3_bucket_public_access_block" "sicherung" {
  bucket                  = aws_s3_bucket.sicherung.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "sicherung" {
  bucket = aws_s3_bucket.sicherung.id
  versioning_configuration { status = "Enabled" }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "sicherung" {
  bucket = aws_s3_bucket.sicherung.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = local.schluessel
    }
    bucket_key_enabled = true
  }
}

# The jobs overwrite one fixed key each; history lives in versions. The current version never expires,
# so the latest copy survives even if the jobs stop.
resource "aws_s3_bucket_lifecycle_configuration" "sicherung" {
  bucket = aws_s3_bucket.sicherung.id
  rule {
    id     = "forgejo"
    status = "Enabled"
    filter { prefix = "forgejo/" }
    noncurrent_version_expiration { noncurrent_days = 30 }
    abort_incomplete_multipart_upload { days_after_initiation = 1 }
  }
  rule {
    id     = "export"
    status = "Enabled"
    filter { prefix = "export/" }
    noncurrent_version_expiration { noncurrent_days = 90 }
    abort_incomplete_multipart_upload { days_after_initiation = 1 }
  }
  rule {
    id     = "postgres"
    status = "Enabled"
    filter { prefix = "postgres/" }
    noncurrent_version_expiration { noncurrent_days = 30 }
    abort_incomplete_multipart_upload { days_after_initiation = 1 }
  }
  dynamic "rule" {
    for_each = local.vcluster_sicherung_aktiv ? [1] : []
    content {
      id     = "vcluster"
      status = "Enabled"
      filter { prefix = "vcluster/" }
      noncurrent_version_expiration { noncurrent_days = 30 }
      abort_incomplete_multipart_upload { days_after_initiation = 1 }
    }
  }
  depends_on = [aws_s3_bucket_versioning.sicherung]
}

resource "aws_s3_bucket_policy" "sicherung" {
  bucket = aws_s3_bucket.sicherung.id
  policy = jsonencode({ Version = "2012-10-17", Statement = [
    { Sid = "TlsOnly", Effect = "Deny", Principal = "*", Action = "s3:*", Resource = [local.bucket_arn, "${local.bucket_arn}/*"], Condition = { Bool = { "aws:SecureTransport" = "false" } } },
    {
      Sid       = "OnlyCellAdminsDeleteOrLoosen", Effect = "Deny", Principal = "*",
      Action    = ["s3:DeleteObject", "s3:DeleteObjectVersion", "s3:DeleteBucket", "s3:PutBucketVersioning", "s3:PutLifecycleConfiguration", "s3:PutBucketPolicy", "s3:DeleteBucketPolicy", "s3:PutEncryptionConfiguration"],
      Resource  = [local.bucket_arn, "${local.bucket_arn}/*"],
      Condition = { ArnNotEquals = { "aws:PrincipalArn" = local.spec.zugang.admins } }
    }
  ] })
  depends_on = [aws_s3_bucket_public_access_block.sicherung]
}

resource "aws_iam_role" "pod" {
  for_each             = local.pods
  name                 = "${var.installation}-${each.value.service_account}"
  permissions_boundary = aws_iam_policy.pod[each.key].arn
  assume_role_policy = jsonencode({ Version = "2012-10-17", Statement = [{
    Effect = "Allow", Action = ["sts:AssumeRole", "sts:TagSession"], Principal = { Service = "pods.eks.amazonaws.com" },
    Condition = { StringEquals = {
      "aws:RequestTag/eks-cluster-arn"            = data.aws_eks_cluster.cell.arn
      "aws:RequestTag/kubernetes-namespace"       = each.value.namespace
      "aws:RequestTag/kubernetes-service-account" = each.value.service_account
    } }
  }] })
}

# Permissions and boundary in one document, as for the other Pod Identity roles.
resource "aws_iam_policy" "pod" {
  for_each = local.pods
  name     = "${var.installation}-${each.value.service_account}"
  policy = jsonencode({ Version = "2012-10-17", Statement = concat([
    { Sid = "OwnKeys", Effect = "Allow", Action = each.value.actions, Resource = [for key in each.value.keys : "${local.bucket_arn}/${key}"] },
    { Sid = "BucketKeyThroughS3", Effect = "Allow", Action = each.value.kms, Resource = local.schluessel, Condition = { StringEquals = { "kms:ViaService" = "s3.${local.spec.region}.amazonaws.com" } } }
    ],
    # Without ListBucket S3 answers a missing key with 403, and the probe cannot tell "no export yet" from a denied read.
    contains(each.value.actions, "s3:GetObject") ? [
      { Sid = "SeeMissingOwnKeys", Effect = "Allow", Action = "s3:ListBucket", Resource = local.bucket_arn, Condition = { StringEquals = { "s3:prefix" = each.value.keys } } }
  ] : []) })
}

resource "aws_iam_role_policy_attachment" "pod" {
  for_each   = local.pods
  role       = aws_iam_role.pod[each.key].name
  policy_arn = aws_iam_policy.pod[each.key].arn
}

resource "aws_eks_pod_identity_association" "pod" {
  for_each        = local.pods
  cluster_name    = data.aws_eks_cluster.cell.name
  namespace       = each.value.namespace
  service_account = each.value.service_account
  role_arn        = aws_iam_role.pod[each.key].arn
  depends_on      = [aws_iam_role_policy_attachment.pod]
}

output "sicherung" {
  value = {
    bucket        = aws_s3_bucket.sicherung.bucket
    region        = local.spec.region
    volume_id     = local.volume.id
    dlm_policy_id = aws_dlm_lifecycle_policy.forgejo.id
    kms_key_arn   = local.schluessel
    postgres      = { volume_id = local.pg_volume.id, dlm_policy_id = aws_dlm_lifecycle_policy.postgres.id }
  }
}
