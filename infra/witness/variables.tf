variable "witness_name" {
  type        = string
  description = "Short DNS-label name of this off-host witness deployment (injected from WITNESS_NAME / eingabe/<witness>.yaml; must differ from witnessed_installation per D17)."
}

variable "witnessed_installation" {
  type        = string
  description = "Name of the witnessed kernel installation whose immutable S3 tlog-tiles blobs are replayed."
}

variable "factory" {
  type        = string
  description = "Factory tag propagated onto off-host witness AWS resources."
}

variable "typ" {
  type        = string
  default     = "prod"
  description = "Deployment class (bau, exp, prod). prod enforces disjoint witness_account_id != witnessed_account_id, endet = false, and COMPLIANCE 365-day WORM retention (proposal)."
}

variable "endet" {
  type        = bool
  default     = false
  nullable    = false
  description = "Throw-away non-prod witness toggle (forbidden on typ = prod): true enables GOVERNANCE 1-day retention, force_destroy on non-KMS resources, and abbau_override.tf prevent_destroy lifting on witness_archive during teardown."
}

variable "runtime" {
  type        = string
  default     = "ecs"
  nullable    = false
  description = "Execution runtime for the off-host replay verifier: ecs (Fargate ARM64 + EventBridge Scheduler), eks_pod_identity (independent witness EKS cluster via EKS Pod Identity + infra/witness/chart), or eks_irsa (independent witness EKS cluster via IRSA + infra/witness/chart)."
}

variable "region" {
  type        = string
  description = "AWS region hosting this independent off-host witness account/VPC."
}

variable "witnessed_region" {
  type        = string
  description = "AWS region of the witnessed installation's kern_blobs S3 bucket and KMS blob key."
}

variable "witness_account_id" {
  type        = string
  description = "12-digit AWS account ID owning this off-host witness (must differ from witnessed_account_id on prod per D17)."
}

variable "witnessed_account_id" {
  type        = string
  description = "12-digit AWS account ID owning the witnessed installation."
}

variable "allow_same_account_nonprod" {
  type        = bool
  default     = false
  nullable    = false
  description = "Explicit non-prod-only escape hatch allowing bau/exp dry-runs in one account (strictly forbidden on typ = prod per D17)."
}

variable "vpc_id" {
  type        = string
  default     = null
  description = "Independent witness VPC ID (required when runtime = ecs; never the witnessed installation's host EKS VPC)."
}

variable "subnet_ids" {
  type        = list(string)
  default     = []
  description = "Private egress-capable subnet IDs inside the independent witness VPC for ECS Fargate tasks (required when runtime = ecs)."
}

variable "eks_cluster_arn" {
  type        = string
  default     = null
  description = "Independent witness EKS cluster ARN trusted by aws_iam_role.replay_verifier when runtime = eks_pod_identity (must belong to witness_account_id and never name witnessed_installation)."
}

variable "eks_oidc_provider_arn" {
  type        = string
  default     = null
  description = "IAM OIDC provider ARN of the independent witness EKS cluster trusted by aws_iam_role.replay_verifier when runtime = eks_irsa (its :oidc-provider/<hostpath> suffix also sets the IRSA :sub/:aud condition keys)."
}

variable "eks_namespace" {
  type        = string
  default     = null
  description = "Kubernetes namespace running infra/witness/chart on the independent witness EKS cluster (required for eks_pod_identity / eks_irsa)."
}

variable "eks_service_account" {
  type        = string
  default     = null
  description = "Kubernetes ServiceAccount running infra/witness/chart on the independent witness EKS cluster (required for eks_pod_identity / eks_irsa)."
}

variable "witness_vpc_cidr" {
  type        = string
  description = "CIDR block of the independent witness VPC (must not overlap witnessed_vpc_cidr per D17)."
}

variable "witnessed_vpc_cidr" {
  type        = string
  description = "CIDR block of the witnessed installation's VPC (checked for non-overlap per D17)."
}

variable "witnessed_blobs_bucket_arn" {
  type        = string
  description = "ARN of the witnessed installation's WORM S3 kern_blobs bucket (output witness_source.bucket_arn of infra/datenbank)."
}

variable "witnessed_blobs_kms_key_arn" {
  type        = string
  description = "ARN of the witnessed installation's KMS key encrypting kern_blobs (output witness_source.blob_kms_key_arn of infra/datenbank)."
}

variable "witnessed_signer_public_keys_hex" {
  type        = list(string)
  description = "Ordered non-empty list of unique raw 32-byte lowercase-hex Ed25519 kernel signer public keys (active + historical rotated keys from output witness_source.signer_public_key_hex and spec.core.keyList so full-history replay survives key rotation)."
}

variable "origin" {
  type        = string
  description = "C2SP checkpoint origin string identifying the witnessed transparency log (first line of every 3-line checkpoint)."
}

variable "schedules_ready" {
  type        = bool
  default     = false
  nullable    = false
  description = "Two-step bootstrap gate for runtime = ecs: false on Day-0 creates KMS keys, WORM archive bucket, and immutable ECR repository; set true on Day-1 after pushing the digest-pinned replay-verifier image to create ECS Fargate task definitions and EventBridge schedules."
}

variable "replay_verifier_image" {
  type        = string
  default     = null
  description = "Digest-pinned OCI image reference inside this witness's own ECR repository (<witness_account_id>.dkr.ecr.<region>.amazonaws.com/<witness_name>/spiegel/nexus-v2/replay-verifier:<non-latest-tag>@sha256:<64hex>); required when runtime = ecs and schedules_ready = true."
}

variable "key_algorithm" {
  type        = string
  default     = "dual"
  description = "Witness cosignature custody profile: dual (ML-DSA-44 FIPS 204 + Ed25519 transition; required while nexus_v2 spec.core.keyList admits scheme: ed25519 only), ml-dsa-44 (ML-DSA-44 only; unverified by Ed25519-only kernel keyList until upstream admits ML-DSA-44), or ed25519."
}

variable "checkpoint_format" {
  type        = string
  default     = "c2sp-3line-no-extensions"
  description = "Wire checkpoint format enforced by the witness: strictly c2sp-3line-no-extensions (zero extension lines per OD-NS-05)."
}

variable "cadence_minutes" {
  type        = number
  default     = 5
  description = "Asynchronous EventBridge Scheduler replay-and-cosign cadence in minutes (1..=5, proposal; never gates kernel /readyz)."
}

variable "daily_anchor_cron" {
  type        = string
  default     = "cron(5 0 * * ? *)"
  description = "UTC EventBridge Scheduler cron expression for daily-root external anchoring (default 00:05 UTC, proposal)."
}

variable "daily_anchor_target_url" {
  type        = string
  default     = null
  description = "Optional https:// external transparency anchor endpoint receiving the daily signed 3-line root checkpoint."
}
