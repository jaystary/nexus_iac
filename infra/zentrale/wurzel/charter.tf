# The Charter key of the declared organisation (spec 12 "Stream Lead und Charter des Streams unternehmen", E23.21; spec 59
# question Q1, E-336 point 1): the synthetic Stream Lead of keycloak.organisation signs the Charter of its one stream with this
# key. P-256, sign only; the private key never leaves KMS (Invariant 3). Exactly the one admin of the cell manifest may sign,
# and only a SHA-256 digest with ECDSA_SHA_256; the account may administer and read the key, never sign or grant. No identity
# that carries the Twin tag ever signs with it (KeinTwin, spec 11 "Prüfwurzel der Cell"). Trust comes from the binding of
# that one stream in blaupause/factories/<factory>/charter-trust, never from the key itself.
resource "aws_kms_key" "charter" {
  count                    = local.organisation == null ? 0 : 1
  description              = "charter-${local.organisation.stream}: the synthetic Stream Lead signs the Charter of stream ${local.organisation.stream} (spec 59 Q1)"
  customer_master_key_spec = "ECC_NIST_P256"
  key_usage                = "SIGN_VERIFY"
  deletion_window_in_days  = 30
  is_enabled               = true
  multi_region             = false
  tags                     = { "fabrik.example.org/stream" = local.organisation.stream }
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "Verwaltung"
        Effect    = "Allow"
        Principal = { AWS = "arn:aws:iam::${local.spec.account}:root" }
        Action = ["kms:DescribeKey", "kms:GetPublicKey", "kms:GetKeyPolicy", "kms:ListResourceTags", "kms:PutKeyPolicy", "kms:TagResource",
          "kms:UntagResource", "kms:UpdateKeyDescription", "kms:EnableKey", "kms:DisableKey", "kms:ScheduleKeyDeletion", "kms:CancelKeyDeletion",
        "kms:GetKeyRotationStatus"]
        Resource = "*"
      },
      {
        Sid       = "Unterschrift"
        Effect    = "Allow"
        Principal = { AWS = local.spec.zugang.admins[0] }
        Action    = "kms:Sign"
        Resource  = "*"
        Condition = { StringEquals = { "kms:SigningAlgorithm" = "ECDSA_SHA_256", "kms:MessageType" = "DIGEST" } }
      },
      {
        Sid       = "KeinTwin"
        Effect    = "Deny"
        Principal = { AWS = "*" }
        Action    = "kms:Sign"
        Resource  = "*"
        Condition = { Null = { "aws:PrincipalTag/fabrik.example.org/twin" = "false" } }
      },
    ]
  })
  lifecycle {
    # This root never deletes: a lost key orphans every Charter it signed. The teardown of a Cell with an end leaves the key and
    # its state entry out (decision of the owner, spec 11 "Abbau einer Cell"; terragrunt.hcl).
    prevent_destroy = true
    precondition {
      condition     = length(local.spec.zugang.admins) == 1
      error_message = "The Charter key has exactly one signer: the cell manifest must name exactly one admin in zugang.admins."
    }
  }
}

data "aws_kms_public_key" "charter" {
  count  = length(aws_kms_key.charter)
  key_id = aws_kms_key.charter[0].arn
}

output "charter" {
  description = "The Charter key of the declared organisation: stream, key ARN and public key (PEM); null without keycloak.organisation."
  value = one([for k in data.aws_kms_public_key.charter : {
    stream     = local.organisation.stream
    arn        = k.arn
    public_key = k.public_key_pem
  }])
}
