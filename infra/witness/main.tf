# Standalone off-host OpenTofu root for the deterministic kernel-core replaying verifier and ML-DSA-44-ready C2SP witness
# (OD-NS-05, D17, docs/SPEC.md 6.11).
#
# By design (D17), infra/witness/terragrunt.hcl never includes infra/root.hcl, uses an independent witness-account S3
# state bucket (WITNESS_STATE_BUCKET / WITNESS_STATE_REGION) with per-witness TF_WORKSPACE = <witness_name>, holds
# disjoint KMS witness signing custody (AWS KMS ML_DSA_44 with ML_DSA_SHAKE_256 and/or ECC_NIST_EDWARDS25519 with
# ED25519_SHA_512), reads the witnessed installation's WORM S3 kern_blobs strictly read-only, replays deterministic
# kernel-core state transitions across all historical/active signer keys, cosigns strictly 3-line C2SP checkpoints (zero
# extension lines) on an asynchronous 1..=5 minute schedule (proposal; never gating kernel /readyz), and anchors daily
# roots into its own WORM archive bucket and optional external HTTPS anchor.

terraform {
  required_version = ">= 1.11.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.69.1"
    }
  }
  # Independent witness-account S3 state backend configured via infra/witness/terragrunt.hcl
  # (WITNESS_STATE_BUCKET / WITNESS_STATE_REGION; never coupled to infra/root.hcl or the witnessed cell's state bucket).
  backend "s3" {
    key                  = "witness.tfstate"
    workspace_key_prefix = "witnesses"
    encrypt              = true
    use_lockfile         = true
  }
}

provider "aws" {
  region              = var.region
  allowed_account_ids = [var.witness_account_id]
  default_tags {
    tags = merge(yamldecode(templatefile("${path.module}/../tags.yaml", { eigner = "witness.${var.witness_name}" })), {
      "fabrik.example.org/installation"           = var.witness_name
      "fabrik.example.org/witnessed-installation" = var.witnessed_installation
      "fabrik.example.org/factory"                = var.factory
      "fabrik.example.org/typ"                    = var.typ
      "fabrik.example.org/stream"                 = "plattform"
      "fabrik.example.org/agent"                  = "witness"
    })
  }
}

locals {
  enable_mldsa44             = contains(["dual", "ml-dsa-44"], var.key_algorithm)
  enable_ed25519             = contains(["dual", "ed25519"], var.key_algorithm)
  is_ecs                     = var.runtime == "ecs"
  is_eks_pod_identity        = var.runtime == "eks_pod_identity"
  is_eks_irsa                = var.runtime == "eks_irsa"
  ecs_schedules              = local.is_ecs && var.schedules_ready
  eks_cluster_name           = local.is_eks_pod_identity && var.eks_cluster_arn != null ? split("/", var.eks_cluster_arn)[1] : null
  eks_oidc_issuer_hostpath   = local.is_eks_irsa && var.eks_oidc_provider_arn != null ? split(":oidc-provider/", var.eks_oidc_provider_arn)[1] : null
  replay_max_runtime_seconds = min(240, var.cadence_minutes * 60 - 30)
  verifier_role_name         = "${var.witness_name}-replay-verifier"
  verifier_role_arn          = "arn:aws:iam::${var.witness_account_id}:role/${local.verifier_role_name}"
  archive_bucket_name        = "${var.witness_name}-${var.witness_account_id}-witness-archive"
  permanent_prod             = var.typ == "prod" && !var.endet
  # CLI/environment contract for replay-verifier (proposal; unverified until upstream binary lands).
  verifier_base_env = concat(
    [
      { name = "WITNESS_ORIGIN", value = var.origin },
      { name = "WITNESS_CHECKPOINT_FORMAT", value = var.checkpoint_format },
      { name = "WITNESS_NO_CHECKPOINT_EXTENSIONS", value = "true" },
      { name = "WITNESS_KEY_ALGORITHM", value = var.key_algorithm },
      { name = "WITNESSED_INSTALLATION", value = var.witnessed_installation },
      { name = "WITNESSED_BLOBS_BUCKET_ARN", value = var.witnessed_blobs_bucket_arn },
      { name = "WITNESSED_BLOBS_REGION", value = var.witnessed_region },
      { name = "WITNESSED_SIGNER_PUBLIC_KEYS_HEX", value = join(",", var.witnessed_signer_public_keys_hex) },
      { name = "WITNESS_ARCHIVE_BUCKET", value = aws_s3_bucket.witness_archive.bucket },
      { name = "WITNESS_ARCHIVE_REGION", value = var.region },
    ],
    local.enable_mldsa44 ? [{ name = "WITNESS_KMS_MLDSA44_KEY_ARN", value = aws_kms_key.witness_mldsa44[0].arn }] : [],
    local.enable_ed25519 ? [{ name = "WITNESS_KMS_ED25519_KEY_ARN", value = aws_kms_key.witness_ed25519[0].arn }] : [],
    var.daily_anchor_target_url != null ? [{ name = "WITNESS_DAILY_ANCHOR_URL", value = var.daily_anchor_target_url }] : [],
  )
}

# Disjoint witness archive + CloudWatch Logs encryption key (symmetric, auto-rotated).
data "aws_iam_policy_document" "witness_archive_key" {
  statement {
    sid       = "EnableWitnessAccountIAMPermissions"
    actions   = ["kms:*"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${var.witness_account_id}:root"]
    }
  }
  dynamic "statement" {
    for_each = local.is_ecs ? [1] : []
    content {
      sid = "AllowCloudWatchLogsEncryption"
      # AWS CloudWatch Logs documented KMS key-policy action set (unlike S3, CloudWatch Logs requires kms:DescribeKey with aws:logs:arn).
      actions = [
        "kms:Encrypt",
        "kms:Decrypt",
        "kms:ReEncrypt*",
        "kms:GenerateDataKey*",
        "kms:DescribeKey",
      ]
      resources = ["*"]
      principals {
        type        = "Service"
        identifiers = ["logs.${var.region}.amazonaws.com"]
      }
      condition {
        test     = "ArnEquals"
        variable = "kms:EncryptionContext:aws:logs:arn"
        values   = ["arn:aws:logs:${var.region}:${var.witness_account_id}:log-group:/aws/ecs/${var.witness_name}-replay-verifier"]
      }
    }
  }
}

resource "aws_kms_key" "witness_archive" {
  description             = "Off-host witness WORM archive and log encryption key for ${var.witness_name} (witnessing ${var.witnessed_installation})"
  enable_key_rotation     = true
  deletion_window_in_days = 7
  policy                  = data.aws_iam_policy_document.witness_archive_key.json

  lifecycle {
    # Never lifted in abbau_override.tf; teardown excludes aws_kms_key.witness_archive via -exclude (terragrunt.hcl).
    prevent_destroy = true
    precondition {
      condition     = terraform.workspace == var.witness_name
      error_message = "The OpenTofu workspace (${terraform.workspace}) must equal var.witness_name (${var.witness_name}) so every witness holds its own state key."
    }
  }
}

# Disjoint FIPS 204 ML-DSA-44 witness cosignature key (OD-NS-05).
resource "aws_kms_key" "witness_mldsa44" {
  count                    = local.enable_mldsa44 ? 1 : 0
  description              = "Off-host ML-DSA-44 (FIPS 204) C2SP witness signing key for ${var.witness_name} (witnessing ${var.witnessed_installation})"
  customer_master_key_spec = "ML_DSA_44"
  key_usage                = "SIGN_VERIFY"

  lifecycle {
    # Never lifted in abbau_override.tf; teardown excludes aws_kms_key.witness_mldsa44 via -exclude (terragrunt.hcl).
    prevent_destroy = true
  }
}

data "aws_iam_policy_document" "witness_mldsa44_key" {
  count = local.enable_mldsa44 ? 1 : 0
  statement {
    sid       = "EnableWitnessAccountIAMPermissions"
    actions   = ["kms:*"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${var.witness_account_id}:root"]
    }
  }
  statement {
    sid       = "AllowReplayVerifierSignMlDsa44"
    actions   = ["kms:Sign"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${var.witness_account_id}:root"]
    }
    condition {
      test     = "ArnEquals"
      variable = "aws:PrincipalArn"
      values   = [local.verifier_role_arn]
    }
    condition {
      test     = "StringEquals"
      variable = "kms:SigningAlgorithm"
      values   = ["ML_DSA_SHAKE_256"]
    }
  }
  statement {
    sid       = "DenyNonWitnessSign"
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
      values   = [local.verifier_role_arn]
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

resource "aws_kms_key_policy" "witness_mldsa44" {
  count  = local.enable_mldsa44 ? 1 : 0
  key_id = aws_kms_key.witness_mldsa44[0].id
  policy = data.aws_iam_policy_document.witness_mldsa44_key[0].json

  lifecycle {
    # Never lifted in abbau_override.tf; teardown excludes aws_kms_key_policy.witness_mldsa44 via -exclude (terragrunt.hcl).
    prevent_destroy = true
  }
}

data "aws_kms_public_key" "witness_mldsa44" {
  count  = local.enable_mldsa44 ? 1 : 0
  key_id = aws_kms_key.witness_mldsa44[0].arn

  lifecycle {
    postcondition {
      condition     = self.customer_master_key_spec == "ML_DSA_44" && self.key_usage == "SIGN_VERIFY" && contains(self.signing_algorithms, "ML_DSA_SHAKE_256")
      error_message = "aws_kms_key.witness_mldsa44 must be an ML_DSA_44 SIGN_VERIFY key supporting ML_DSA_SHAKE_256."
    }
  }
}

# Disjoint Ed25519 C2SP witness cosignature key (transition compatibility alongside ML-DSA-44 and current Ed25519 kernel keyList).
resource "aws_kms_key" "witness_ed25519" {
  count                    = local.enable_ed25519 ? 1 : 0
  description              = "Off-host Ed25519 C2SP witness signing key for ${var.witness_name} (witnessing ${var.witnessed_installation})"
  customer_master_key_spec = "ECC_NIST_EDWARDS25519"
  key_usage                = "SIGN_VERIFY"

  lifecycle {
    # Never lifted in abbau_override.tf; teardown excludes aws_kms_key.witness_ed25519 via -exclude (terragrunt.hcl).
    prevent_destroy = true
  }
}

data "aws_iam_policy_document" "witness_ed25519_key" {
  count = local.enable_ed25519 ? 1 : 0
  statement {
    sid       = "EnableWitnessAccountIAMPermissions"
    actions   = ["kms:*"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${var.witness_account_id}:root"]
    }
  }
  statement {
    sid       = "AllowReplayVerifierSignEd25519"
    actions   = ["kms:Sign"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${var.witness_account_id}:root"]
    }
    condition {
      test     = "ArnEquals"
      variable = "aws:PrincipalArn"
      values   = [local.verifier_role_arn]
    }
    condition {
      test     = "StringEquals"
      variable = "kms:SigningAlgorithm"
      values   = ["ED25519_SHA_512"]
    }
  }
  statement {
    sid       = "DenyNonWitnessSign"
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
      values   = [local.verifier_role_arn]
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

resource "aws_kms_key_policy" "witness_ed25519" {
  count  = local.enable_ed25519 ? 1 : 0
  key_id = aws_kms_key.witness_ed25519[0].id
  policy = data.aws_iam_policy_document.witness_ed25519_key[0].json

  lifecycle {
    # Never lifted in abbau_override.tf; teardown excludes aws_kms_key_policy.witness_ed25519 via -exclude (terragrunt.hcl).
    prevent_destroy = true
  }
}

data "aws_kms_public_key" "witness_ed25519" {
  count  = local.enable_ed25519 ? 1 : 0
  key_id = aws_kms_key.witness_ed25519[0].arn

  lifecycle {
    postcondition {
      condition     = self.customer_master_key_spec == "ECC_NIST_EDWARDS25519" && self.key_usage == "SIGN_VERIFY" && contains(self.signing_algorithms, "ED25519_SHA_512")
      error_message = "aws_kms_key.witness_ed25519 must be an ECC_NIST_EDWARDS25519 SIGN_VERIFY key supporting ED25519_SHA_512."
    }
    postcondition {
      condition     = can(regex("^MCowBQYDK2VwAyEA[A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]=$", replace(self.public_key, "/\\s+/", "")))
      error_message = "aws_kms_public_key.witness_ed25519 did not return a canonical 44-byte Ed25519 SPKI DER public key."
    }
  }
}

module "witness_ed25519_pubkey" {
  count          = local.enable_ed25519 ? 1 : 0
  source         = "../datenbank/ed25519"
  public_key_b64 = data.aws_kms_public_key.witness_ed25519[0].public_key
}

# Off-host WORM S3 archive holding cosigned 3-line checkpoints, replayed GovernanceStateRoot attestations, and daily-root anchors.
resource "aws_s3_bucket" "witness_archive" {
  bucket        = local.archive_bucket_name
  force_destroy = var.endet

  lifecycle {
    # Lifted only by the generated abbau_override.tf of a throw-away non-prod witness teardown (terragrunt.hcl).
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_ownership_controls" "witness_archive" {
  bucket = aws_s3_bucket.witness_archive.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_public_access_block" "witness_archive" {
  bucket                  = aws_s3_bucket.witness_archive.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "witness_archive" {
  bucket = aws_s3_bucket.witness_archive.id
  versioning_configuration {
    status = "Enabled"
  }
}

# COMPLIANCE 365 days on permanent prod / GOVERNANCE 1 day on non-prod (proposal).
resource "aws_s3_bucket_object_lock_configuration" "witness_archive" {
  bucket              = aws_s3_bucket.witness_archive.id
  object_lock_enabled = "Enabled"
  rule {
    default_retention {
      mode = local.permanent_prod ? "COMPLIANCE" : "GOVERNANCE"
      days = local.permanent_prod ? 365 : 1
    }
  }
  depends_on = [aws_s3_bucket_versioning.witness_archive]
}

resource "aws_s3_bucket_server_side_encryption_configuration" "witness_archive" {
  bucket = aws_s3_bucket.witness_archive.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = aws_kms_key.witness_archive.arn
    }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_policy" "witness_archive" {
  bucket = aws_s3_bucket.witness_archive.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "DenyInsecureTransport"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource  = [aws_s3_bucket.witness_archive.arn, "${aws_s3_bucket.witness_archive.arn}/*"]
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      },
      {
        Sid       = "DenyPutObjectWithoutIfNoneMatch"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:PutObject"
        Resource  = "${aws_s3_bucket.witness_archive.arn}/*"
        Condition = { Null = { "s3:if-none-match" = "true" } }
      },
      {
        Sid       = "DenyPutObjectNonStarIfNoneMatch"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:PutObject"
        Resource  = "${aws_s3_bucket.witness_archive.arn}/*"
        Condition = { StringNotEquals = { "s3:if-none-match" = "*" } }
      },
      merge(
        {
          Sid       = "DenyArchiveDestruction"
          Effect    = "Deny"
          Principal = "*"
          Action = [
            "s3:DeleteObject",
            "s3:DeleteObjectVersion",
            "s3:BypassGovernanceRetention",
            "s3:PutObjectRetention",
            "s3:PutObjectLegalHold",
          ]
          Resource = "${aws_s3_bucket.witness_archive.arn}/*"
        },
        var.endet ? { Condition = { ArnEquals = { "aws:PrincipalArn" = local.verifier_role_arn } } } : {},
      ),
    ]
  })
}

# Immutable ECR repository inside the witness account for the replay-verifier container image (D17).
resource "aws_ecr_repository" "replay_verifier" {
  name                 = "${var.witness_name}/spiegel/nexus-v2/replay-verifier"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = var.endet
  image_scanning_configuration {
    scan_on_push = true
  }
}

# Provider-free guard + IAM policy builder (tested offline via `tofu test` in infra/witness/guard/guard.tftest.hcl).
module "guard" {
  source                           = "./guard"
  witness_name                     = var.witness_name
  witnessed_installation           = var.witnessed_installation
  factory                          = var.factory
  typ                              = var.typ
  endet                            = var.endet
  runtime                          = var.runtime
  region                           = var.region
  witnessed_region                 = var.witnessed_region
  witness_account_id               = var.witness_account_id
  witnessed_account_id             = var.witnessed_account_id
  allow_same_account_nonprod       = var.allow_same_account_nonprod
  vpc_id                           = var.vpc_id
  subnet_ids                       = var.subnet_ids
  eks_cluster_arn                  = var.eks_cluster_arn
  eks_oidc_provider_arn            = var.eks_oidc_provider_arn
  eks_namespace                    = var.eks_namespace
  eks_service_account              = var.eks_service_account
  witness_vpc_cidr                 = var.witness_vpc_cidr
  witnessed_vpc_cidr               = var.witnessed_vpc_cidr
  witnessed_blobs_bucket_arn       = var.witnessed_blobs_bucket_arn
  witnessed_blobs_kms_key_arn      = var.witnessed_blobs_kms_key_arn
  witnessed_signer_public_keys_hex = var.witnessed_signer_public_keys_hex
  schedules_ready                  = var.schedules_ready
  replay_verifier_image            = var.replay_verifier_image
  key_algorithm                    = var.key_algorithm
  checkpoint_format                = var.checkpoint_format
  cadence_minutes                  = var.cadence_minutes
  daily_anchor_cron                = var.daily_anchor_cron
  daily_anchor_target_url          = var.daily_anchor_target_url
  origin                           = var.origin
  witness_archive_bucket_arn       = aws_s3_bucket.witness_archive.arn
  witness_archive_kms_key_arn      = aws_kms_key.witness_archive.arn
  witness_mldsa44_key_arn          = try(aws_kms_key.witness_mldsa44[0].arn, null)
  witness_ed25519_key_arn          = try(aws_kms_key.witness_ed25519[0].arn, null)
}

# Least-privilege IAM policy (attached AND enforced as permissions boundary) generated by module.guard.
resource "aws_iam_policy" "verifier_boundary" {
  name   = "${var.witness_name}-replay-verifier-boundary"
  policy = module.guard.verifier_boundary_policy_json

  lifecycle {
    precondition {
      condition     = module.guard.valid
      error_message = "Off-host witness D17/OD-NS-05 guard failed: ${join("; ", module.guard.findings)}"
    }
  }
}

# Runtime-scoped trust policy for the single replay_verifier IAM role (ECS Fargate, independent EKS Pod Identity, or EKS IRSA).
data "aws_iam_policy_document" "replay_verifier_assume" {
  dynamic "statement" {
    for_each = local.is_ecs ? [1] : []
    content {
      sid     = "AllowWitnessEcsTasks"
      actions = ["sts:AssumeRole"]
      principals {
        type        = "Service"
        identifiers = ["ecs-tasks.amazonaws.com"]
      }
      condition {
        test     = "StringEquals"
        variable = "aws:SourceAccount"
        values   = [var.witness_account_id]
      }
      condition {
        test     = "ArnLike"
        variable = "aws:SourceArn"
        values   = ["arn:aws:ecs:${var.region}:${var.witness_account_id}:*"]
      }
    }
  }
  dynamic "statement" {
    for_each = local.is_eks_pod_identity ? [1] : []
    content {
      sid     = "AllowWitnessEksPodIdentity"
      actions = ["sts:AssumeRole", "sts:TagSession"]
      principals {
        type        = "Service"
        identifiers = ["pods.eks.amazonaws.com"]
      }
      condition {
        test     = "StringEquals"
        variable = "aws:RequestTag/eks-cluster-arn"
        values   = [var.eks_cluster_arn]
      }
      condition {
        test     = "StringEquals"
        variable = "aws:RequestTag/kubernetes-namespace"
        values   = [var.eks_namespace]
      }
      condition {
        test     = "StringEquals"
        variable = "aws:RequestTag/kubernetes-service-account"
        values   = [var.eks_service_account]
      }
    }
  }
  dynamic "statement" {
    for_each = local.is_eks_irsa ? [1] : []
    content {
      sid     = "AllowWitnessEksIrsa"
      actions = ["sts:AssumeRoleWithWebIdentity"]
      principals {
        type        = "Federated"
        identifiers = [var.eks_oidc_provider_arn]
      }
      condition {
        test     = "StringEquals"
        variable = "${local.eks_oidc_issuer_hostpath}:sub"
        values   = ["system:serviceaccount:${var.eks_namespace}:${var.eks_service_account}"]
      }
      condition {
        test     = "StringEquals"
        variable = "${local.eks_oidc_issuer_hostpath}:aud"
        values   = ["sts.amazonaws.com"]
      }
    }
  }
}

resource "aws_iam_role" "replay_verifier" {
  name                 = local.verifier_role_name
  permissions_boundary = aws_iam_policy.verifier_boundary.arn
  assume_role_policy   = data.aws_iam_policy_document.replay_verifier_assume.json

  lifecycle {
    postcondition {
      condition     = self.arn == local.verifier_role_arn
      error_message = "aws_iam_role.replay_verifier ARN must match local.verifier_role_arn used by witness KMS key policies."
    }
  }
}

resource "aws_iam_role_policy_attachment" "replay_verifier" {
  role       = aws_iam_role.replay_verifier.name
  policy_arn = aws_iam_policy.verifier_boundary.arn
}

# EKS Pod Identity association binding the independent witness EKS cluster ServiceAccount to aws_iam_role.replay_verifier.
resource "aws_eks_pod_identity_association" "replay_verifier" {
  count           = local.is_eks_pod_identity ? 1 : 0
  cluster_name    = local.eks_cluster_name
  namespace       = var.eks_namespace
  service_account = var.eks_service_account
  role_arn        = aws_iam_role.replay_verifier.arn
}

# Separate ECS execution role, KMS-encrypted log group, security group, cluster, task definitions, and EventBridge schedules
# (created strictly when runtime = ecs; omitted for independent-EKS witness clusters running infra/witness/chart).
resource "aws_cloudwatch_log_group" "replay_verifier" {
  count             = local.is_ecs ? 1 : 0
  name              = "/aws/ecs/${var.witness_name}-replay-verifier"
  retention_in_days = 90 # (proposal)
  kms_key_id        = aws_kms_key.witness_archive.arn
}

resource "aws_iam_policy" "ecs_execution" {
  count = local.is_ecs ? 1 : 0
  name  = "${var.witness_name}-replay-verifier-exec"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "EcrAuthToken"
        Effect   = "Allow"
        Action   = ["ecr:GetAuthorizationToken"]
        Resource = "*"
      },
      {
        Sid      = "PullReplayVerifierImage"
        Effect   = "Allow"
        Action   = ["ecr:BatchCheckLayerAvailability", "ecr:GetDownloadUrlForLayer", "ecr:BatchGetImage"]
        Resource = [aws_ecr_repository.replay_verifier.arn]
      },
      {
        Sid      = "WriteTaskLogs"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = ["${aws_cloudwatch_log_group.replay_verifier[0].arn}:*"]
      },
    ]
  })
}

resource "aws_iam_role" "ecs_execution" {
  count                = local.is_ecs ? 1 : 0
  name                 = "${var.witness_name}-replay-verifier-exec"
  permissions_boundary = aws_iam_policy.ecs_execution[0].arn
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Condition = {
        StringEquals = { "aws:SourceAccount" = var.witness_account_id }
        ArnLike      = { "aws:SourceArn" = "arn:aws:ecs:${var.region}:${var.witness_account_id}:*" }
      }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "ecs_execution" {
  count      = local.is_ecs ? 1 : 0
  role       = aws_iam_role.ecs_execution[0].name
  policy_arn = aws_iam_policy.ecs_execution[0].arn
}

resource "aws_security_group" "replay_verifier" {
  count       = local.is_ecs ? 1 : 0
  name        = "${var.witness_name}-replay-verifier"
  description = "Off-host replay verifier and C2SP witness: HTTPS egress only, zero ingress"
  vpc_id      = var.vpc_id

  egress {
    description = "HTTPS egress to S3, KMS, ECR, CloudWatch, and optional external anchor"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_ecs_cluster" "witness" {
  count = local.is_ecs ? 1 : 0
  name  = "${var.witness_name}-witness"

  setting {
    name  = "containerInsights"
    value = "enabled"
  }
}

resource "aws_ecs_task_definition" "replay_verifier" {
  count                    = local.ecs_schedules ? 1 : 0
  family                   = "${var.witness_name}-replay-verifier"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = "512"
  memory                   = "1024"
  execution_role_arn       = aws_iam_role.ecs_execution[0].arn
  task_role_arn            = aws_iam_role.replay_verifier.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64"
  }

  volume {
    name = "tmp"
  }

  container_definitions = jsonencode([
    {
      name                   = "replay-verifier"
      image                  = var.replay_verifier_image
      essential              = true
      readonlyRootFilesystem = true
      privileged             = false
      user                   = "65532:65532"
      mountPoints = [
        {
          sourceVolume  = "tmp"
          containerPath = "/tmp"
          readOnly      = false
        },
      ]
      linuxParameters = {
        capabilities = {
          drop = ["ALL"]
        }
      }
      # Cadence-bounded self-deadline min(240, cadence_minutes*60 - 30) (proposal; keeps EventBridge runs non-overlapping).
      command = [
        "--mode=replay-and-cosign",
        "--checkpoint-format=c2sp-3line-no-extensions",
        "--no-checkpoint-extensions",
        "--max-runtime-seconds=${local.replay_max_runtime_seconds}",
      ]
      environment = local.verifier_base_env
      logConfiguration = {
        logDriver = "awslogs"
        options = {
          "awslogs-group"         = aws_cloudwatch_log_group.replay_verifier[0].name
          "awslogs-region"        = var.region
          "awslogs-stream-prefix" = "replay"
        }
      }
    },
  ])
}

resource "aws_ecs_task_definition" "daily_root_anchor" {
  count                    = local.ecs_schedules ? 1 : 0
  family                   = "${var.witness_name}-daily-root-anchor"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = "256"
  memory                   = "512"
  execution_role_arn       = aws_iam_role.ecs_execution[0].arn
  task_role_arn            = aws_iam_role.replay_verifier.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64"
  }

  volume {
    name = "tmp"
  }

  container_definitions = jsonencode([
    {
      name                   = "daily-root-anchor"
      image                  = var.replay_verifier_image
      essential              = true
      readonlyRootFilesystem = true
      privileged             = false
      user                   = "65532:65532"
      mountPoints = [
        {
          sourceVolume  = "tmp"
          containerPath = "/tmp"
          readOnly      = false
        },
      ]
      linuxParameters = {
        capabilities = {
          drop = ["ALL"]
        }
      }
      command = [
        "--mode=daily-root-anchor",
        "--checkpoint-format=c2sp-3line-no-extensions",
        "--no-checkpoint-extensions",
        "--max-runtime-seconds=240",
      ]
      environment = local.verifier_base_env
      logConfiguration = {
        logDriver = "awslogs"
        options = {
          "awslogs-group"         = aws_cloudwatch_log_group.replay_verifier[0].name
          "awslogs-region"        = var.region
          "awslogs-stream-prefix" = "daily-anchor"
        }
      }
    },
  ])
}

resource "aws_iam_policy" "scheduler" {
  count = local.ecs_schedules ? 1 : 0
  name  = "${var.witness_name}-witness-scheduler"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "RunWitnessTasks"
        Effect   = "Allow"
        Action   = ["ecs:RunTask"]
        Resource = [aws_ecs_task_definition.replay_verifier[0].arn, aws_ecs_task_definition.daily_root_anchor[0].arn]
        Condition = {
          ArnEquals = { "ecs:cluster" = aws_ecs_cluster.witness[0].arn }
        }
      },
      {
        Sid      = "PassWitnessTaskRoles"
        Effect   = "Allow"
        Action   = ["iam:PassRole"]
        Resource = [aws_iam_role.replay_verifier.arn, aws_iam_role.ecs_execution[0].arn]
        Condition = {
          StringEquals = { "iam:PassedToService" = "ecs-tasks.amazonaws.com" }
        }
      },
    ]
  })
}

resource "aws_iam_role" "scheduler" {
  count                = local.ecs_schedules ? 1 : 0
  name                 = "${var.witness_name}-witness-scheduler"
  permissions_boundary = aws_iam_policy.scheduler[0].arn
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "scheduler.amazonaws.com" }
      Condition = {
        StringEquals = { "aws:SourceAccount" = var.witness_account_id }
        ArnLike      = { "aws:SourceArn" = "arn:aws:scheduler:${var.region}:${var.witness_account_id}:schedule/default/${var.witness_name}-*" }
      }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "scheduler" {
  count      = local.ecs_schedules ? 1 : 0
  role       = aws_iam_role.scheduler[0].name
  policy_arn = aws_iam_policy.scheduler[0].arn
}

resource "aws_scheduler_schedule" "replay_cadence" {
  count      = local.ecs_schedules ? 1 : 0
  name       = "${var.witness_name}-replay-cadence"
  group_name = "default"

  flexible_time_window {
    mode = "OFF"
  }

  schedule_expression = "rate(${var.cadence_minutes} ${var.cadence_minutes == 1 ? "minute" : "minutes"})"

  target {
    arn      = aws_ecs_cluster.witness[0].arn
    role_arn = aws_iam_role.scheduler[0].arn

    ecs_parameters {
      task_definition_arn = aws_ecs_task_definition.replay_verifier[0].arn
      launch_type         = "FARGATE"
      task_count          = 1

      network_configuration {
        subnets          = var.subnet_ids
        security_groups  = [aws_security_group.replay_verifier[0].id]
        assign_public_ip = false
      }
    }
  }
}

resource "aws_scheduler_schedule" "daily_root_anchor" {
  count      = local.ecs_schedules ? 1 : 0
  name       = "${var.witness_name}-daily-root-anchor"
  group_name = "default"

  flexible_time_window {
    mode = "OFF"
  }

  schedule_expression          = var.daily_anchor_cron
  schedule_expression_timezone = "UTC"

  target {
    arn      = aws_ecs_cluster.witness[0].arn
    role_arn = aws_iam_role.scheduler[0].arn

    ecs_parameters {
      task_definition_arn = aws_ecs_task_definition.daily_root_anchor[0].arn
      launch_type         = "FARGATE"
      task_count          = 1

      network_configuration {
        subnets          = var.subnet_ids
        security_groups  = [aws_security_group.replay_verifier[0].id]
        assign_public_ip = false
      }
    }
  }
}
