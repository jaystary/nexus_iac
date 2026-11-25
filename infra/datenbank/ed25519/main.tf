# Pure-HCL decoder for AWS KMS Ed25519 SubjectPublicKeyInfo DER public keys (RFC 8410, Issue #45).
# AWS KMS GetPublicKey returns the 44-byte SPKI DER in base64: a fixed 12-byte ASN.1 Ed25519 header
# (302a300506032b6570032100 = "MCowBQYDK2VwAyEA") followed by the 32-byte raw Ed25519 public key (44 base64 chars).
# Decodes those last 32 bytes into 64 lowercase hex characters and fails closed on any non-Ed25519, truncated,
# non-canonical-padding, or all-zero input. Checked offline by ed25519.tftest.hcl.

variable "public_key_b64" {
  type        = string
  description = "Base64-encoded 44-byte Ed25519 SubjectPublicKeyInfo DER from data.aws_kms_public_key.public_key."
}

locals {
  clean = var.public_key_b64 != null ? replace(var.public_key_b64, "/\\s+/", "") : ""
  # Exact 12-byte Ed25519 SPKI header (OID 1.3.101.112, 33-byte BIT STRING with 0 unused bits) + 32 raw bytes in
  # canonical RFC 4648 base64 (42 full chars + 1 char with zeroed low 2 bits + single '=' pad).
  shape_ok = can(regex("^MCowBQYDK2VwAyEA[A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]=$", local.clean))
  body     = local.shape_ok ? substr(local.clean, 16, 44) : ""
  alphabet = split("", "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/")
  b64_val  = tomap({ for idx, ch in local.alphabet : ch => idx })
  decoded_hex = local.shape_ok ? join("", concat(
    [for g in range(10) : format("%06x",
      local.b64_val[substr(local.body, g * 4, 1)] * 262144 +
      local.b64_val[substr(local.body, g * 4 + 1, 1)] * 4096 +
      local.b64_val[substr(local.body, g * 4 + 2, 1)] * 64 +
      local.b64_val[substr(local.body, g * 4 + 3, 1)]
    )],
    [format("%04x", floor((
      local.b64_val[substr(local.body, 40, 1)] * 4096 +
      local.b64_val[substr(local.body, 41, 1)] * 64 +
      local.b64_val[substr(local.body, 42, 1)]
    ) / 4))]
  )) : null
  non_zero = local.decoded_hex != null ? local.decoded_hex != "0000000000000000000000000000000000000000000000000000000000000000" : false
  valid    = local.shape_ok && local.non_zero
}

output "valid" {
  description = "true when public_key_b64 is a canonical non-zero 44-byte Ed25519 SPKI DER."
  value       = local.valid
}

output "public_key_hex" {
  description = "Last 32 bytes of the Ed25519 SPKI DER in 64 lowercase hex characters, or null when invalid."
  value       = local.valid ? local.decoded_hex : null
}
