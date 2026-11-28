output "verifier_role_arn" {
  description = "IAM role ARN of the off-host replay verifier to wire into the witnessed installation's spec.core.witness.verifierRoleArn."
  value       = aws_iam_role.replay_verifier.arn
}

output "witness_archive_bucket" {
  description = "WORM S3 archive bucket storing cosigned 3-line C2SP checkpoints and daily-root external anchors."
  value       = aws_s3_bucket.witness_archive.bucket
}

output "replay_verifier_ecr_url" {
  description = "Immutable ECR repository URL inside the witness account for the replay-verifier container image."
  value       = aws_ecr_repository.replay_verifier.repository_url
}

output "witness_mldsa44" {
  description = "Off-host ML-DSA-44 (FIPS 204) witness KMS key coordinates and SPKI DER base64 public key; null when key_algorithm is ed25519."
  value = local.enable_mldsa44 ? {
    key_id         = aws_kms_key.witness_mldsa44[0].key_id
    key_arn        = aws_kms_key.witness_mldsa44[0].arn
    region         = var.region
    public_key_b64 = data.aws_kms_public_key.witness_mldsa44[0].public_key
  } : null
}

output "witness_ed25519" {
  description = "Off-host Ed25519 C2SP witness KMS key coordinates, SPKI DER base64, and decoded 32-byte lowercase-hex public key (matching spec.core.keyList scheme: ed25519); null when key_algorithm is ml-dsa-44."
  value = local.enable_ed25519 ? {
    key_id         = aws_kms_key.witness_ed25519[0].key_id
    key_arn        = aws_kms_key.witness_ed25519[0].arn
    region         = var.region
    public_key_b64 = data.aws_kms_public_key.witness_ed25519[0].public_key
    public_key_hex = module.witness_ed25519_pubkey[0].public_key_hex
  } : null

  precondition {
    condition     = !local.enable_ed25519 || module.witness_ed25519_pubkey[0].valid
    error_message = "Failed to decode a valid non-zero 32-byte Ed25519 public key from aws_kms_public_key.witness_ed25519."
  }
}

output "checkpoint_contract" {
  description = "Enforced OD-NS-05 / D17 witness runtime contract."
  value = {
    checkpoint_format = var.checkpoint_format
    cadence_minutes   = var.cadence_minutes
    daily_anchor_cron = var.daily_anchor_cron
    key_algorithm     = var.key_algorithm
    origin            = var.origin
    schedules_ready   = var.schedules_ready
  }
}
