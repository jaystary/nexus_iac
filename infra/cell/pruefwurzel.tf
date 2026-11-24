# The test root of the Cell (Spec 11 "Prüfwurzel der Cell", E23.324): the one key Twins sign their Charter and receipts with.
# P-256, sign only; the private key never leaves KMS (Invariant 3). Only an identity that carries the tag
# fabrik.example.org/twin signs, and every production signing key denies exactly those identities (KeinTwin), so AWS itself
# keeps the two apart. The account administers and reads the key without kms:Sign, kms:* or a grant, so no IAM policy and no
# grant opens a signature outside a Twin. Every value of the policy is known at plan time (check_signing_trust refuses an
# unknown key policy). A disposable Cell has no test root and so no Twin, like it has no permanent evidence key.

resource "aws_kms_key" "pruefwurzel" {
  description              = "Test root for ${local.name}: only Twins sign with it"
  key_usage                = "SIGN_VERIFY"
  customer_master_key_spec = "ECC_NIST_P256"
  tags                     = { "fabrik.example.org/vertrauen" = "pruefwurzel" }
  # Inline and no policy document: a data source would also be read in a disposable Cell, whose empty State the rebuild
  # guard binds to a fixed set of data sources (infra/cell_rebuild.py, "Native empty State refresh").
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "Verwaltung"
        Effect    = "Allow"
        Principal = { AWS = "arn:aws:iam::${local.spec.account}:root" }
        Action = [
          "kms:DescribeKey", "kms:GetKeyPolicy", "kms:GetKeyRotationStatus", "kms:ListResourceTags", "kms:PutKeyPolicy",
          "kms:TagResource", "kms:UntagResource", "kms:UpdateKeyDescription", "kms:EnableKey", "kms:DisableKey",
          "kms:ScheduleKeyDeletion", "kms:CancelKeyDeletion", "kms:CreateAlias", "kms:UpdateAlias", "kms:DeleteAlias",
        ]
        Resource = "*"
      },
      {
        Sid       = "Unterschrift"
        Effect    = "Allow"
        Principal = { AWS = "arn:aws:iam::${local.spec.account}:root" }
        Action    = "kms:Sign"
        Resource  = "*"
        # A session tag also satisfies the tag condition; the ARN binds the signature to the roles of twin.tf (AK-11-79).
        Condition = {
          StringLike   = { "aws:PrincipalTag/fabrik.example.org/twin" = "?*" }
          StringEquals = { "kms:SigningAlgorithm" = "ECDSA_SHA_256" }
          ArnLike      = { "aws:PrincipalArn" = "arn:aws:iam::${local.spec.account}:role/${local.name}-twin-*" }
        }
      },
      {
        Sid       = "OeffentlicherSchluessel"
        Effect    = "Allow"
        Principal = { AWS = "arn:aws:iam::${local.spec.account}:root" }
        Action    = "kms:GetPublicKey"
        Resource  = "*"
      },
    ]
  })

  lifecycle {
    # Never deleted (E-311): a lost test root orphans every Twin signature of the Cell.
    enabled         = !local.disposable_installation
    prevent_destroy = true
  }
}

# The name is account-wide, so it carries the Cell.
resource "aws_kms_alias" "pruefwurzel" {
  name          = "alias/${local.name}-pruefwurzel"
  target_key_id = aws_kms_key.pruefwurzel.key_id

  lifecycle {
    enabled = !local.disposable_installation
  }
}

data "aws_kms_public_key" "pruefwurzel" {
  count  = local.disposable_installation ? 0 : 1
  key_id = aws_kms_key.pruefwurzel.arn
}

output "pruefwurzel" {
  description = "The test root of the Cell: key ARN, alias and public key (PEM); null in a disposable Cell."
  value = one([for k in data.aws_kms_public_key.pruefwurzel : {
    arn        = k.arn
    alias      = aws_kms_alias.pruefwurzel.name
    public_key = k.public_key_pem
  }])
}
