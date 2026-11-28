# Provider-free D17 / OD-NS-05 invariant guard and IAM policy builder for the off-host kernel-core replaying verifier
# and ML-DSA-44-ready C2SP witness. Zero providers so `tofu test` runs completely offline in `make pre-ci` without AWS
# credentials or mock providers.

terraform {
  required_version = ">= 1.11.0"
}

variable "witness_name" {
  type = string
}

variable "witnessed_installation" {
  type = string
}

variable "factory" {
  type = string
}

variable "typ" {
  type = string
}

variable "endet" {
  type    = bool
  default = false
}

variable "runtime" {
  type    = string
  default = "ecs"
}

variable "region" {
  type = string
}

variable "witnessed_region" {
  type = string
}

variable "witness_account_id" {
  type = string
}

variable "witnessed_account_id" {
  type = string
}

variable "allow_same_account_nonprod" {
  type    = bool
  default = false
}

variable "vpc_id" {
  type    = string
  default = null
}

variable "subnet_ids" {
  type    = list(string)
  default = []
}

variable "eks_cluster_arn" {
  type    = string
  default = null
}

variable "eks_oidc_provider_arn" {
  type    = string
  default = null
}

variable "eks_namespace" {
  type    = string
  default = null
}

variable "eks_service_account" {
  type    = string
  default = null
}

variable "witness_vpc_cidr" {
  type = string
}

variable "witnessed_vpc_cidr" {
  type = string
}

variable "witnessed_blobs_bucket_arn" {
  type = string
}

variable "witnessed_blobs_kms_key_arn" {
  type = string
}

variable "witnessed_signer_public_keys_hex" {
  type = list(string)
}

variable "schedules_ready" {
  type    = bool
  default = false
}

variable "replay_verifier_image" {
  type    = string
  default = null
}

variable "key_algorithm" {
  type = string
}

variable "checkpoint_format" {
  type = string
}

variable "cadence_minutes" {
  type = number
}

variable "daily_anchor_cron" {
  type = string
}

variable "daily_anchor_target_url" {
  type    = string
  default = null
}

variable "origin" {
  type = string
}

# Policy-builder inputs (concrete ARNs passed from infra/witness/main.tf or synthetic ARNs in guard.tftest.hcl).
variable "witness_archive_bucket_arn" {
  type = string
}

variable "witness_archive_kms_key_arn" {
  type = string
}

variable "witness_mldsa44_key_arn" {
  type    = string
  default = null
}

variable "witness_ed25519_key_arn" {
  type    = string
  default = null
}

locals {
  dns_label_re   = "^[a-z][a-z0-9-]{0,19}[a-z0-9]$"
  k8s_label_re   = "^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$"
  factory_re     = "^[a-z][a-z0-9-]{0,62}$"
  region_re      = "^[a-z]{2}(?:-[a-z]+)+-[0-9]+$"
  account_re     = "^[0-9]{12}$"
  vpc_id_re      = "^vpc-[0-9a-f]{8,17}$"
  subnet_id_re   = "^subnet-[0-9a-f]{8,17}$"
  eks_cluster_re = "^arn:aws:eks:[a-z]{2}(?:-[a-z]+)+-[0-9]+:[0-9]{12}:cluster/[A-Za-z0-9][A-Za-z0-9_-]{0,99}$"
  oidc_arn_re    = "^arn:aws:iam::[0-9]{12}:oidc-provider/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)+$"
  ipv4_cidr_re   = "^([0-9]{1,3}\\.){3}[0-9]{1,3}/([0-9]|[1-2][0-9]|3[0-2])$"
  s3_bucket_re   = "^arn:aws:s3:::[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$"
  kms_key_arn_re = "^arn:aws:kms:[a-z]{2}(?:-[a-z]+)+-[0-9]+:[0-9]{12}:key/[0-9a-f-]{36}$"
  pubkey_hex_re  = "^[0-9a-f]{64}$"
  zero_hex       = "0000000000000000000000000000000000000000000000000000000000000000"

  is_ecs              = var.runtime == "ecs"
  is_eks_pod_identity = var.runtime == "eks_pod_identity"
  is_eks_irsa         = var.runtime == "eks_irsa"

  expected_ecr_prefix = "${var.witness_account_id}.dkr.ecr.${var.region}.amazonaws.com/${var.witness_name}/spiegel/nexus-v2/replay-verifier:"
  image_tag_digest_re = "^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}@sha256:[0-9a-f]{64}$"
  image_suffix        = var.replay_verifier_image != null && startswith(var.replay_verifier_image, local.expected_ecr_prefix) ? substr(var.replay_verifier_image, length(local.expected_ecr_prefix), -1) : ""
  image_valid = var.replay_verifier_image == null ? !(local.is_ecs && var.schedules_ready) : (
    startswith(var.replay_verifier_image, local.expected_ecr_prefix)
    && can(regex(local.image_tag_digest_re, local.image_suffix))
    && !startswith(local.image_suffix, "latest@")
    && !endswith(var.replay_verifier_image, "@sha256:${local.zero_hex}")
  )

  valid_witness_cidr   = can(regex(local.ipv4_cidr_re, var.witness_vpc_cidr)) && can(cidrhost(var.witness_vpc_cidr, 0))
  valid_witnessed_cidr = can(regex(local.ipv4_cidr_re, var.witnessed_vpc_cidr)) && can(cidrhost(var.witnessed_vpc_cidr, 0))

  w_prefix  = local.valid_witness_cidr ? tonumber(split("/", var.witness_vpc_cidr)[1]) : 32
  wd_prefix = local.valid_witnessed_cidr ? tonumber(split("/", var.witnessed_vpc_cidr)[1]) : 32
  cidrs_overlap = local.valid_witness_cidr && local.valid_witnessed_cidr ? (
    local.w_prefix <= local.wd_prefix
    ? cidrsubnet(var.witness_vpc_cidr, 0, 0) == cidrsubnet("${cidrhost(var.witnessed_vpc_cidr, 0)}/${local.w_prefix}", 0, 0)
    : cidrsubnet(var.witnessed_vpc_cidr, 0, 0) == cidrsubnet("${cidrhost(var.witness_vpc_cidr, 0)}/${local.wd_prefix}", 0, 0)
  ) : false

  kms_key_account = can(regex(local.kms_key_arn_re, var.witnessed_blobs_kms_key_arn)) ? split(":", var.witnessed_blobs_kms_key_arn)[4] : ""
  kms_key_region  = can(regex(local.kms_key_arn_re, var.witnessed_blobs_kms_key_arn)) ? split(":", var.witnessed_blobs_kms_key_arn)[3] : ""

  eks_cluster_region  = var.eks_cluster_arn != null && can(regex(local.eks_cluster_re, var.eks_cluster_arn)) ? split(":", var.eks_cluster_arn)[3] : ""
  eks_cluster_account = var.eks_cluster_arn != null && can(regex(local.eks_cluster_re, var.eks_cluster_arn)) ? split(":", var.eks_cluster_arn)[4] : ""
  eks_cluster_name    = var.eks_cluster_arn != null && can(regex(local.eks_cluster_re, var.eks_cluster_arn)) ? split("/", var.eks_cluster_arn)[1] : ""
  oidc_account        = var.eks_oidc_provider_arn != null && can(regex(local.oidc_arn_re, var.eks_oidc_provider_arn)) ? split(":", var.eks_oidc_provider_arn)[4] : ""

  pubkeys_valid = (
    length(var.witnessed_signer_public_keys_hex) >= 1
    && length(distinct(var.witnessed_signer_public_keys_hex)) == length(var.witnessed_signer_public_keys_hex)
    && alltrue([for k in var.witnessed_signer_public_keys_hex : can(regex(local.pubkey_hex_re, k)) && k != local.zero_hex])
  )

  subnets_valid = (
    length(var.subnet_ids) >= 1
    && length(distinct(var.subnet_ids)) == length(var.subnet_ids)
    && alltrue([for s in var.subnet_ids : can(regex(local.subnet_id_re, s))])
  )

  enable_mldsa44  = contains(["dual", "ml-dsa-44"], var.key_algorithm)
  enable_ed25519  = contains(["dual", "ed25519"], var.key_algorithm)
  allowed_regions = distinct([var.region, var.witnessed_region])

  findings = compact([
    can(regex(local.dns_label_re, var.witness_name)) ? "" : "witness_name must be 2..21 lowercase letters, digits, or hyphens starting with a letter",
    can(regex(local.dns_label_re, var.witnessed_installation)) ? "" : "witnessed_installation must be 2..21 lowercase letters, digits, or hyphens starting with a letter",
    var.witness_name != var.witnessed_installation ? "" : "D17: witness_name must differ from witnessed_installation (off-host isolation required)",
    can(regex(local.factory_re, var.factory)) ? "" : "factory must be a lowercase DNS-like slug",
    contains(["bau", "exp", "prod"], var.typ) ? "" : "typ must be bau, exp, or prod",
    contains(["ecs", "eks_pod_identity", "eks_irsa"], var.runtime) ? "" : "runtime must be ecs, eks_pod_identity, or eks_irsa",
    !(var.typ == "prod" && var.endet) ? "" : "typ = prod forbids endet = true (production witness archives must remain permanent COMPLIANCE WORM)",
    can(regex(local.region_re, var.region)) ? "" : "region must be a valid AWS region name",
    can(regex(local.region_re, var.witnessed_region)) ? "" : "witnessed_region must be a valid AWS region name",
    can(regex(local.account_re, var.witness_account_id)) ? "" : "witness_account_id must be a 12-digit AWS account ID",
    can(regex(local.account_re, var.witnessed_account_id)) ? "" : "witnessed_account_id must be a 12-digit AWS account ID",
    !(var.typ == "prod" && var.allow_same_account_nonprod) ? "" : "D17: allow_same_account_nonprod is forbidden when typ is prod",
    (var.witness_account_id != var.witnessed_account_id || (var.typ != "prod" && var.allow_same_account_nonprod)) ? "" : "D17: witness_account_id must be disjoint from witnessed_account_id (separate IAM/KMS account custody required)",
    (!local.is_ecs || (var.vpc_id != null && can(regex(local.vpc_id_re, var.vpc_id)))) ? "" : "vpc_id must match vpc-<hex> when runtime = ecs",
    (!local.is_ecs || local.subnets_valid) ? "" : "subnet_ids must be a non-empty list of unique subnet-<hex> IDs when runtime = ecs",
    (!local.is_eks_pod_identity || (var.eks_cluster_arn != null && can(regex(local.eks_cluster_re, var.eks_cluster_arn)))) ? "" : "eks_cluster_arn must be an EKS cluster ARN when runtime = eks_pod_identity",
    (!local.is_eks_pod_identity || local.eks_cluster_region == "" || local.eks_cluster_region == var.region) ? "" : "eks_cluster_arn region must match var.region",
    (!local.is_eks_pod_identity || local.eks_cluster_account == "" || local.eks_cluster_account == var.witness_account_id) ? "" : "D17: eks_cluster_arn must belong to witness_account_id",
    (!local.is_eks_pod_identity || local.eks_cluster_name == "" || local.eks_cluster_name != var.witnessed_installation) ? "" : "D17: eks_cluster_arn cluster name must never equal witnessed_installation",
    (!local.is_eks_irsa || (var.eks_oidc_provider_arn != null && can(regex(local.oidc_arn_re, var.eks_oidc_provider_arn)))) ? "" : "eks_oidc_provider_arn must be an IAM OIDC provider ARN with hostpath when runtime = eks_irsa",
    (!local.is_eks_irsa || local.oidc_account == "" || local.oidc_account == var.witness_account_id) ? "" : "D17: eks_oidc_provider_arn must belong to witness_account_id",
    (!(local.is_eks_pod_identity || local.is_eks_irsa) || (var.eks_namespace != null && can(regex(local.k8s_label_re, var.eks_namespace)))) ? "" : "eks_namespace must be a valid DNS label for EKS witness runtimes",
    (!(local.is_eks_pod_identity || local.is_eks_irsa) || (var.eks_service_account != null && can(regex(local.k8s_label_re, var.eks_service_account)))) ? "" : "eks_service_account must be a valid DNS label for EKS witness runtimes",
    local.valid_witness_cidr ? "" : "witness_vpc_cidr must be a valid IPv4 CIDR",
    local.valid_witnessed_cidr ? "" : "witnessed_vpc_cidr must be a valid IPv4 CIDR",
    !local.cidrs_overlap ? "" : "D17: witness_vpc_cidr must not overlap witnessed_vpc_cidr",
    can(regex(local.s3_bucket_re, var.witnessed_blobs_bucket_arn)) ? "" : "witnessed_blobs_bucket_arn must be an arn:aws:s3:::<bucket> ARN",
    can(regex(local.kms_key_arn_re, var.witnessed_blobs_kms_key_arn)) ? "" : "witnessed_blobs_kms_key_arn must be a KMS key ARN",
    (local.kms_key_account == "" || local.kms_key_account == var.witnessed_account_id) ? "" : "witnessed_blobs_kms_key_arn account must match witnessed_account_id",
    (local.kms_key_region == "" || local.kms_key_region == var.witnessed_region) ? "" : "witnessed_blobs_kms_key_arn region must match witnessed_region",
    local.pubkeys_valid ? "" : "witnessed_signer_public_keys_hex must be a non-empty list of unique non-zero 64-char lowercase hex Ed25519 public keys",
    local.image_valid ? "" : "replay_verifier_image (required when runtime = ecs and schedules_ready = true) must target ${local.expected_ecr_prefix}<non-latest-tag>@sha256:<non-zero-64hex>",
    contains(["dual", "ml-dsa-44", "ed25519"], var.key_algorithm) ? "" : "key_algorithm must be dual, ml-dsa-44, or ed25519",
    var.checkpoint_format == "c2sp-3line-no-extensions" ? "" : "OD-NS-05: checkpoint_format must be c2sp-3line-no-extensions (zero checkpoint extension lines)",
    (floor(var.cadence_minutes) == var.cadence_minutes && var.cadence_minutes >= 1 && var.cadence_minutes <= 5) ? "" : "OD-NS-05: cadence_minutes must be an integer between 1 and 5 (asynchronous replay cadence, never gating kernel /readyz)",
    can(regex("^cron\\(.+\\)$", var.daily_anchor_cron)) ? "" : "daily_anchor_cron must be an EventBridge cron(...) expression",
    (var.daily_anchor_target_url == null || can(regex("^https://[a-z0-9.-]+(?::[0-9]{1,5})?(?:/[^\\s]*)?$", var.daily_anchor_target_url))) ? "" : "daily_anchor_target_url must be null or an https:// URL",
    (length(trimspace(var.origin)) > 0 && !can(regex("\\s", var.origin))) ? "" : "origin must be a non-empty C2SP checkpoint origin with no whitespace",
  ])

  # Built in this provider-free module so `tofu test` verifies exact least-privilege IAM statements offline:
  # - strictly read-only on witnessed kern_blobs (scoped with s3:ResourceAccount = witnessed_account_id, exact ListBucket/GetObject);
  # - strictly kms:Decrypt via S3 + EncryptionContext aws:s3:arn on witnessed blob KMS key (no DescribeKey under EncryptionContext);
  # - write-once (s3:if-none-match = *, s3:ResourceAccount = witness_account_id) on witness_archive;
  # - kms:Sign strictly on witness-owned ML-DSA-44 (ML_DSA_SHAKE_256) and/or Ed25519 (ED25519_SHA_512) keys.
  verifier_boundary_statements = concat(
    [
      {
        Sid       = "WitnessedBlobsReadOnlyList"
        Effect    = "Allow"
        Action    = ["s3:ListBucket"]
        Resource  = [var.witnessed_blobs_bucket_arn]
        Condition = { StringEquals = { "s3:ResourceAccount" = var.witnessed_account_id } }
      },
      {
        Sid       = "WitnessedBlobsReadOnlyGet"
        Effect    = "Allow"
        Action    = ["s3:GetObject"]
        Resource  = ["${var.witnessed_blobs_bucket_arn}/*"]
        Condition = { StringEquals = { "s3:ResourceAccount" = var.witnessed_account_id } }
      },
      {
        Sid      = "WitnessedBlobsKmsDecryptViaS3"
        Effect   = "Allow"
        Action   = ["kms:Decrypt"]
        Resource = [var.witnessed_blobs_kms_key_arn]
        Condition = {
          StringEquals = {
            "kms:ViaService"                   = "s3.${var.witnessed_region}.amazonaws.com"
            "kms:EncryptionContext:aws:s3:arn" = var.witnessed_blobs_bucket_arn
          }
        }
      },
      {
        Sid       = "WitnessArchiveList"
        Effect    = "Allow"
        Action    = ["s3:ListBucket"]
        Resource  = [var.witness_archive_bucket_arn]
        Condition = { StringEquals = { "s3:ResourceAccount" = var.witness_account_id } }
      },
      {
        Sid       = "WitnessArchiveRead"
        Effect    = "Allow"
        Action    = ["s3:GetObject"]
        Resource  = ["${var.witness_archive_bucket_arn}/*"]
        Condition = { StringEquals = { "s3:ResourceAccount" = var.witness_account_id } }
      },
      {
        Sid      = "WitnessArchiveWriteOnce"
        Effect   = "Allow"
        Action   = ["s3:PutObject"]
        Resource = ["${var.witness_archive_bucket_arn}/*"]
        Condition = {
          StringEquals = {
            "s3:if-none-match"   = "*"
            "s3:ResourceAccount" = var.witness_account_id
          }
        }
      },
      {
        Sid      = "WitnessArchiveKmsViaS3"
        Effect   = "Allow"
        Action   = ["kms:Decrypt", "kms:GenerateDataKey*"]
        Resource = [var.witness_archive_kms_key_arn]
        Condition = {
          StringEquals = {
            "kms:ViaService"                   = "s3.${var.region}.amazonaws.com"
            "kms:EncryptionContext:aws:s3:arn" = var.witness_archive_bucket_arn
          }
        }
      },
    ],
    local.enable_mldsa44 && var.witness_mldsa44_key_arn != null ? [{
      Sid       = "WitnessSignMlDsa44"
      Effect    = "Allow"
      Action    = ["kms:Sign"]
      Resource  = [var.witness_mldsa44_key_arn]
      Condition = { StringEquals = { "kms:SigningAlgorithm" = "ML_DSA_SHAKE_256" } }
    }] : [],
    local.enable_ed25519 && var.witness_ed25519_key_arn != null ? [{
      Sid       = "WitnessSignEd25519"
      Effect    = "Allow"
      Action    = ["kms:Sign"]
      Resource  = [var.witness_ed25519_key_arn]
      Condition = { StringEquals = { "kms:SigningAlgorithm" = "ED25519_SHA_512" } }
    }] : [],
    [
      {
        Sid       = "DenyOutsideAllowedRegions"
        Effect    = "Deny"
        Action    = ["*"]
        Resource  = "*"
        Condition = { StringNotEquals = { "aws:RequestedRegion" = local.allowed_regions } }
      },
    ],
  )
}

output "valid" {
  value = length(local.findings) == 0
}

output "findings" {
  value = local.findings
}

output "verifier_boundary_policy_json" {
  value = jsonencode({
    Version   = "2012-10-17"
    Statement = local.verifier_boundary_statements
  })
}
