# Provider-free Store-2 Authority Store policy builder and invariant guard (Issue #189, MF-8, OD-5).
# Separates crypto-shreddable per-subject IdentityLinkBlob envelopes (#294) from clear pseudonymous AccountLedger
# snapshots (#352) across WORM kern_blobs and unversioned non-WORM kern_subject_deks, with a dedicated symmetric KMS
# wrapping key (zero kms:* actions, zero wildcard IAM resources). Zero providers so `tofu test` runs offline in pre-ci.

terraform {
  required_version = ">= 1.11.0"
}

variable "installation" {
  type = string
}

variable "factory" {
  type = string
}

variable "account_id" {
  type = string
}

variable "region" {
  type = string
}

variable "typ" {
  type = string
}

variable "endet" {
  type    = bool
  default = false
}

variable "blob_retention" {
  type    = bool
  default = false
}

variable "blobs_bucket_arn" {
  type = string
}

variable "deks_bucket_arn" {
  type = string
}

variable "kernel_role_arn" {
  type = string
}

variable "ebs_key_arn" {
  type = string
}

variable "signer_kms_key_arn" {
  type = string
}

variable "dek_kms_key_arn" {
  type = string
}

variable "witness_role_arn" {
  type    = string
  default = null
}

variable "ledger_prefix" {
  type    = string
  default = "epoche/befugnis"
}

variable "identity_link_prefix" {
  type    = string
  default = "identity-links"
}

variable "dek_prefix" {
  type    = string
  default = "subject-deks"
}

locals {
  encryption_context_purpose = "store2-identity-link-dek"
  prefix_re                  = "^[a-z0-9][a-z0-9._-]{0,31}(/[a-z0-9][a-z0-9._-]{0,31}){0,3}$"
  bucket_arn_re              = "^arn:aws:s3:::[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$"
  kms_key_arn_re             = "^arn:aws:kms:${var.region}:${var.account_id}:key/[0-9a-f-]{36}$"
  reserved_blob_roots        = toset(["tlog-tiles", "checkpoints"])

  ledger_valid        = can(regex(local.prefix_re, var.ledger_prefix)) && length(var.ledger_prefix) <= 96
  identity_link_valid = can(regex(local.prefix_re, var.identity_link_prefix)) && length(var.identity_link_prefix) <= 96
  dek_valid           = can(regex(local.prefix_re, var.dek_prefix)) && length(var.dek_prefix) <= 96

  ledger_root        = local.ledger_valid ? split("/", var.ledger_prefix)[0] : ""
  identity_link_root = local.identity_link_valid ? split("/", var.identity_link_prefix)[0] : ""
  dek_root           = local.dek_valid ? split("/", var.dek_prefix)[0] : ""

  ledger_full_prefix        = "${var.ledger_prefix}/${var.factory}/"
  identity_link_full_prefix = "${var.identity_link_prefix}/${var.factory}/"
  dek_full_prefix           = "${var.dek_prefix}/${var.factory}/"

  ledger_overlaps_identity = (
    var.ledger_prefix == var.identity_link_prefix
    || startswith("${var.ledger_prefix}/", "${var.identity_link_prefix}/")
    || startswith("${var.identity_link_prefix}/", "${var.ledger_prefix}/")
  )
  dek_overlaps_blobs_prefixes = (
    var.dek_prefix == var.ledger_prefix
    || var.dek_prefix == var.identity_link_prefix
    || startswith("${var.dek_prefix}/", "${var.ledger_prefix}/")
    || startswith("${var.ledger_prefix}/", "${var.dek_prefix}/")
    || startswith("${var.dek_prefix}/", "${var.identity_link_prefix}/")
    || startswith("${var.identity_link_prefix}/", "${var.dek_prefix}/")
  )

  findings = compact([
    can(regex("^[a-z][a-z0-9-]{0,19}[a-z0-9]$", var.installation)) ? null : "installation must be a 2..=21 char DNS label",
    can(regex("^[a-z][a-z0-9-]*$", var.factory)) ? null : "factory must match ^[a-z][a-z0-9-]*$",
    can(regex("^[0-9]{12}$", var.account_id)) ? null : "account_id must be a 12-digit AWS account id",
    can(regex("^[a-z]{2}(-[a-z]+)+-[0-9]+$", var.region)) ? null : "region must be a canonical AWS region",
    contains(["bau", "exp", "prod"], var.typ) ? null : "typ must be bau, exp, or prod",
    (var.typ == "prod" && !var.blob_retention) ? "spec.typ: prod requires blob_retention = true so AccountLedger stays WORM COMPLIANCE" : null,
    local.ledger_valid ? null : "ledger_prefix must be 1..=4 clean lowercase path segments (<= 96 chars)",
    local.identity_link_valid ? null : "identity_link_prefix must be 1..=4 clean lowercase path segments (<= 96 chars)",
    local.dek_valid ? null : "dek_prefix must be 1..=4 clean lowercase path segments (<= 96 chars)",
    (local.ledger_valid && contains(local.reserved_blob_roots, local.ledger_root)) ? "ledger_prefix must not collide with reserved kern_blobs root (${local.ledger_root})" : null,
    (local.identity_link_valid && contains(local.reserved_blob_roots, local.identity_link_root)) ? "identity_link_prefix must not collide with reserved kern_blobs root (${local.identity_link_root})" : null,
    (local.ledger_valid && local.identity_link_valid && local.ledger_overlaps_identity) ? "ledger_prefix (${var.ledger_prefix}) and identity_link_prefix (${var.identity_link_prefix}) must be strictly prefix-disjoint" : null,
    (local.ledger_valid && local.identity_link_valid && local.dek_valid && local.dek_overlaps_blobs_prefixes) ? "dek_prefix (${var.dek_prefix}) must be distinct from ledger_prefix and identity_link_prefix" : null,
    can(regex(local.bucket_arn_re, var.blobs_bucket_arn)) ? null : "blobs_bucket_arn must be a valid S3 bucket ARN",
    can(regex(local.bucket_arn_re, var.deks_bucket_arn)) ? null : "deks_bucket_arn must be a valid S3 bucket ARN",
    var.deks_bucket_arn == var.blobs_bucket_arn ? "deks_bucket_arn must be a dedicated non-WORM bucket distinct from blobs_bucket_arn" : null,
    can(regex("^arn:aws:iam::${var.account_id}:role/[A-Za-z0-9+=,.@/_-]+$", var.kernel_role_arn)) ? null : "kernel_role_arn must be an IAM role ARN in account_id",
    (var.witness_role_arn != null && !can(regex("^arn:aws:iam::[0-9]{12}:role/[A-Za-z0-9+=,.@/_-]+$", var.witness_role_arn))) ? "witness_role_arn must be a valid IAM role ARN when set" : null,
    (var.witness_role_arn != null && var.witness_role_arn == var.kernel_role_arn) ? "witness_role_arn must be distinct from kernel_role_arn" : null,
    can(regex(local.kms_key_arn_re, var.ebs_key_arn)) ? null : "ebs_key_arn must be a KMS key ARN in region and account_id",
    can(regex(local.kms_key_arn_re, var.signer_kms_key_arn)) ? null : "signer_kms_key_arn must be a KMS key ARN in region and account_id",
    can(regex(local.kms_key_arn_re, var.dek_kms_key_arn)) ? null : "dek_kms_key_arn must be a KMS key ARN in region and account_id",
    var.dek_kms_key_arn == var.ebs_key_arn ? "dek_kms_key_arn must be a dedicated KMS key distinct from ebs_key_arn" : null,
    var.dek_kms_key_arn == var.signer_kms_key_arn ? "dek_kms_key_arn must be a dedicated KMS key distinct from signer_kms_key_arn" : null,
    var.ebs_key_arn == var.signer_kms_key_arn ? "ebs_key_arn must be distinct from signer_kms_key_arn" : null,
  ])

  # Dedicated KMS key policy for aws_kms_key.kern_identity_link_dek:
  # - Zero kms:* or wildcard KMS actions anywhere.
  # - Account root holds explicit administrative/lifecycle actions only (zero crypto actions).
  # - Only local.kern_blobs_role_arn (scoped via :root + aws:PrincipalArn to avoid OpenTofu teardown graph edges
  #   and AWS stale AROA principals) may call kms:GenerateDataKey / kms:Decrypt, and only directly (no ViaService)
  #   with the mandatory 4-key EncryptionContext (nexus:purpose, nexus:installation, nexus:factory, nexus:subject).
  # - Each negative condition lives in its own Deny statement (AWS ANDs conditions within a single statement).
  dek_kms_key_policy_statements = [
    {
      Sid       = "AllowAccountKeyAdministration"
      Effect    = "Allow"
      Principal = { AWS = "arn:aws:iam::${var.account_id}:root" }
      Action = [
        "kms:CancelKeyDeletion",
        "kms:CreateAlias",
        "kms:DeleteAlias",
        "kms:DescribeKey",
        "kms:DisableKey",
        "kms:DisableKeyRotation",
        "kms:EnableKey",
        "kms:EnableKeyRotation",
        "kms:GetKeyPolicy",
        "kms:GetKeyRotationStatus",
        "kms:ListAliases",
        "kms:ListGrants",
        "kms:ListKeyPolicies",
        "kms:ListKeyRotations",
        "kms:ListResourceTags",
        "kms:PutKeyPolicy",
        "kms:RetireGrant",
        "kms:RevokeGrant",
        "kms:ScheduleKeyDeletion",
        "kms:TagResource",
        "kms:UntagResource",
        "kms:UpdateAlias",
        "kms:UpdateKeyDescription",
      ]
      Resource = "*"
    },
    {
      Sid       = "AllowKernelNodeIdentityLinkDek"
      Effect    = "Allow"
      Principal = { AWS = "arn:aws:iam::${var.account_id}:root" }
      Action    = ["kms:GenerateDataKey", "kms:Decrypt"]
      Resource  = "*"
      Condition = {
        ArnEquals = {
          "aws:PrincipalArn" = var.kernel_role_arn
        }
        StringEquals = {
          "kms:EncryptionContext:nexus:purpose"      = local.encryption_context_purpose
          "kms:EncryptionContext:nexus:installation" = var.installation
          "kms:EncryptionContext:nexus:factory"      = var.factory
        }
        StringLike = {
          "kms:EncryptionContext:nexus:subject" = "?*"
        }
        Null = {
          "kms:ViaService" = "true"
        }
      }
    },
    {
      Sid       = "DenyNonKernelNodeDekCrypto"
      Effect    = "Deny"
      Principal = { AWS = "*" }
      Action    = ["kms:GenerateDataKey", "kms:Decrypt"]
      Resource  = "*"
      Condition = {
        ArnNotEquals = {
          "aws:PrincipalArn" = var.kernel_role_arn
        }
      }
    },
    {
      Sid       = "DenyViaServiceOnDekKey"
      Effect    = "Deny"
      Principal = { AWS = "*" }
      Action    = ["kms:GenerateDataKey", "kms:Decrypt"]
      Resource  = "*"
      Condition = {
        Null = {
          "kms:ViaService" = "false"
        }
      }
    },
    {
      Sid       = "DenyDisallowedDekCryptoActions"
      Effect    = "Deny"
      Principal = { AWS = "*" }
      Action = [
        "kms:DeriveSharedSecret",
        "kms:Encrypt",
        "kms:GenerateDataKeyPair",
        "kms:GenerateDataKeyPairWithoutPlaintext",
        "kms:GenerateDataKeyWithoutPlaintext",
        "kms:GenerateMac",
        "kms:ReEncryptFrom",
        "kms:ReEncryptTo",
        "kms:Sign",
        "kms:Verify",
        "kms:VerifyMac",
      ]
      Resource = "*"
    },
    {
      Sid       = "DenyCreateGrant"
      Effect    = "Deny"
      Principal = { AWS = "*" }
      Action    = ["kms:CreateGrant"]
      Resource  = "*"
    },
    {
      Sid       = "DenyDekMissingPurpose"
      Effect    = "Deny"
      Principal = { AWS = "*" }
      Action    = ["kms:GenerateDataKey", "kms:Decrypt"]
      Resource  = "*"
      Condition = {
        Null = {
          "kms:EncryptionContext:nexus:purpose" = "true"
        }
      }
    },
    {
      Sid       = "DenyDekWrongPurpose"
      Effect    = "Deny"
      Principal = { AWS = "*" }
      Action    = ["kms:GenerateDataKey", "kms:Decrypt"]
      Resource  = "*"
      Condition = {
        StringNotEqualsIfExists = {
          "kms:EncryptionContext:nexus:purpose" = local.encryption_context_purpose
        }
      }
    },
    {
      Sid       = "DenyDekMissingInstallation"
      Effect    = "Deny"
      Principal = { AWS = "*" }
      Action    = ["kms:GenerateDataKey", "kms:Decrypt"]
      Resource  = "*"
      Condition = {
        Null = {
          "kms:EncryptionContext:nexus:installation" = "true"
        }
      }
    },
    {
      Sid       = "DenyDekWrongInstallation"
      Effect    = "Deny"
      Principal = { AWS = "*" }
      Action    = ["kms:GenerateDataKey", "kms:Decrypt"]
      Resource  = "*"
      Condition = {
        StringNotEqualsIfExists = {
          "kms:EncryptionContext:nexus:installation" = var.installation
        }
      }
    },
    {
      Sid       = "DenyDekMissingFactory"
      Effect    = "Deny"
      Principal = { AWS = "*" }
      Action    = ["kms:GenerateDataKey", "kms:Decrypt"]
      Resource  = "*"
      Condition = {
        Null = {
          "kms:EncryptionContext:nexus:factory" = "true"
        }
      }
    },
    {
      Sid       = "DenyDekWrongFactory"
      Effect    = "Deny"
      Principal = { AWS = "*" }
      Action    = ["kms:GenerateDataKey", "kms:Decrypt"]
      Resource  = "*"
      Condition = {
        StringNotEqualsIfExists = {
          "kms:EncryptionContext:nexus:factory" = var.factory
        }
      }
    },
    {
      Sid       = "DenyDekMissingSubject"
      Effect    = "Deny"
      Principal = { AWS = "*" }
      Action    = ["kms:GenerateDataKey", "kms:Decrypt"]
      Resource  = "*"
      Condition = {
        Null = {
          "kms:EncryptionContext:nexus:subject" = "true"
        }
      }
    },
    {
      Sid       = "DenyDekEmptySubject"
      Effect    = "Deny"
      Principal = { AWS = "*" }
      Action    = ["kms:GenerateDataKey", "kms:Decrypt"]
      Resource  = "*"
      Condition = {
        StringNotLikeIfExists = {
          "kms:EncryptionContext:nexus:subject" = "?*"
        }
      }
    },
  ]

  # Least-privilege IAM identity statements appended to aws_iam_policy.kern_blobs (which is also the role's
  # permissions_boundary): zero kms:* or kms:...* wildcards, zero Resource: "*", and explicit Deny on WORM
  # kern_blobs object destruction while allowing s3:DeleteObject solely on kern_subject_deks/<dek_prefix>/<factory>/*.
  kernel_store2_iam_statements = [
    {
      # Unconditioned s3:ListBucket on the dedicated DEK bucket (matching BlobBucketListForNotFound on kern_blobs)
      # lets S3 answer 404 NoSuchKey instead of 403 AccessDenied when kernel-node reads a shredded DEK via GetObject
      # (GetObject carries no s3:prefix condition key).
      Sid      = "Store2SubjectDekBucketList"
      Effect   = "Allow"
      Action   = ["s3:ListBucket"]
      Resource = [var.deks_bucket_arn]
      Condition = {
        StringEquals = {
          "s3:ResourceAccount" = var.account_id
        }
      }
    },
    {
      Sid      = "Store2SubjectDekObjectsRead"
      Effect   = "Allow"
      Action   = ["s3:GetObject"]
      Resource = ["${var.deks_bucket_arn}/${local.dek_full_prefix}*"]
      Condition = {
        StringEquals = {
          "s3:ResourceAccount" = var.account_id
        }
      }
    },
    {
      Sid      = "Store2SubjectDekObjectsWriteOnce"
      Effect   = "Allow"
      Action   = ["s3:PutObject"]
      Resource = ["${var.deks_bucket_arn}/${local.dek_full_prefix}*"]
      Condition = {
        StringEquals = {
          "s3:if-none-match"   = "*"
          "s3:ResourceAccount" = var.account_id
        }
      }
    },
    {
      Sid      = "Store2SubjectDekObjectsShred"
      Effect   = "Allow"
      Action   = ["s3:DeleteObject"]
      Resource = ["${var.deks_bucket_arn}/${local.dek_full_prefix}*"]
      Condition = {
        StringEquals = {
          "s3:ResourceAccount" = var.account_id
        }
      }
    },
    {
      Sid      = "Store2SubjectDekBucketKmsViaS3"
      Effect   = "Allow"
      Action   = ["kms:Decrypt", "kms:GenerateDataKey"]
      Resource = [var.ebs_key_arn]
      Condition = {
        StringEquals = {
          "kms:ViaService"                   = "s3.${var.region}.amazonaws.com"
          "kms:EncryptionContext:aws:s3:arn" = var.deks_bucket_arn
        }
      }
    },
    {
      Sid      = "Store2IdentityLinkDekGenerate"
      Effect   = "Allow"
      Action   = ["kms:GenerateDataKey"]
      Resource = [var.dek_kms_key_arn]
      Condition = {
        StringEquals = {
          "kms:EncryptionContext:nexus:purpose"      = local.encryption_context_purpose
          "kms:EncryptionContext:nexus:installation" = var.installation
          "kms:EncryptionContext:nexus:factory"      = var.factory
        }
        StringLike = {
          "kms:EncryptionContext:nexus:subject" = "?*"
        }
        Null = {
          "kms:ViaService" = "true"
        }
      }
    },
    {
      Sid      = "Store2IdentityLinkDekDecrypt"
      Effect   = "Allow"
      Action   = ["kms:Decrypt"]
      Resource = [var.dek_kms_key_arn]
      Condition = {
        StringEquals = {
          "kms:EncryptionContext:nexus:purpose"      = local.encryption_context_purpose
          "kms:EncryptionContext:nexus:installation" = var.installation
          "kms:EncryptionContext:nexus:factory"      = var.factory
        }
        StringLike = {
          "kms:EncryptionContext:nexus:subject" = "?*"
        }
        Null = {
          "kms:ViaService" = "true"
        }
      }
    },
    {
      Sid    = "Store2DenyKernelBlobDestruction"
      Effect = "Deny"
      Action = [
        "s3:DeleteObject",
        "s3:DeleteObjectVersion",
        "s3:BypassGovernanceRetention",
        "s3:PutObjectRetention",
        "s3:PutObjectLegalHold",
      ]
      Resource = ["${var.blobs_bucket_arn}/*"]
    },
  ]

  # Prefix-separation Deny statements appended to WORM aws_s3_bucket_policy.kern_blobs:
  # - AccountLedger (<ledger_prefix>/<factory>/*) stays readable by both kernel-node and off-host D17 witness.
  # - IdentityLinkBlob (<identity_link_prefix>/<factory>/*) is explicitly denied for all GetObject* reads (including
  #   GetObjectVersion) to every principal except kernel-node; witness ListBucket is restricted strictly to the public
  #   D17 prefixes (tlog-tiles, checkpoints, <ledger_prefix>) so neither unprefixed nor prefix-shaving listing ("i")
  #   can enumerate IdentityLinkBlob keys.
  blobs_bucket_store2_deny_statements = concat(
    [
      {
        Sid       = "DenyNonKernelReadIdentityLinks"
        Effect    = "Deny"
        Principal = "*"
        Action    = ["s3:GetObject*"]
        Resource  = ["${var.blobs_bucket_arn}/${var.identity_link_prefix}/*"]
        Condition = {
          ArnNotEquals = {
            "aws:PrincipalArn" = [var.kernel_role_arn]
          }
        }
      },
      {
        Sid       = "DenyNonKernelListIdentityLinks"
        Effect    = "Deny"
        Principal = "*"
        Action    = ["s3:ListBucket", "s3:ListBucketVersions"]
        Resource  = [var.blobs_bucket_arn]
        Condition = {
          ArnNotEquals = {
            "aws:PrincipalArn" = [var.kernel_role_arn]
          }
          StringLike = {
            "s3:prefix" = [var.identity_link_prefix, "${var.identity_link_prefix}/*"]
          }
        }
      },
      {
        Sid       = "DenyNonKernelWriteStore2Prefixes"
        Effect    = "Deny"
        Principal = "*"
        Action = [
          "s3:PutObject",
          "s3:PutObjectTagging",
          "s3:PutObjectAcl",
          "s3:AbortMultipartUpload",
        ]
        Resource = [
          "${var.blobs_bucket_arn}/${var.ledger_prefix}/*",
          "${var.blobs_bucket_arn}/${var.identity_link_prefix}/*",
        ]
        Condition = {
          ArnNotEquals = {
            "aws:PrincipalArn" = [var.kernel_role_arn]
          }
        }
      },
      {
        Sid       = "DenyStore2SseDowngrade"
        Effect    = "Deny"
        Principal = "*"
        Action    = ["s3:PutObject"]
        Resource = [
          "${var.blobs_bucket_arn}/${var.ledger_prefix}/*",
          "${var.blobs_bucket_arn}/${var.identity_link_prefix}/*",
        ]
        Condition = {
          # Pair Null=false with StringNotEquals: in AWS IAM, negated operators evaluate to true when a key is absent,
          # so Null=false guarantees PutObject omitting the header uses bucket default SSE-KMS while any explicit
          # non-aws:kms header (e.g. AES256) is explicitly denied.
          Null = {
            "s3:x-amz-server-side-encryption" = "false"
          }
          StringNotEquals = {
            "s3:x-amz-server-side-encryption" = "aws:kms"
          }
        }
      },
      {
        Sid       = "DenyStore2WrongKmsKey"
        Effect    = "Deny"
        Principal = "*"
        Action    = ["s3:PutObject"]
        Resource = [
          "${var.blobs_bucket_arn}/${var.ledger_prefix}/*",
          "${var.blobs_bucket_arn}/${var.identity_link_prefix}/*",
        ]
        Condition = {
          Null = {
            "s3:x-amz-server-side-encryption-aws-kms-key-id" = "false"
          }
          StringNotEquals = {
            "s3:x-amz-server-side-encryption-aws-kms-key-id" = var.ebs_key_arn
          }
        }
      },
    ],
    var.witness_role_arn != null ? [
      {
        Sid       = "DenyWitnessListBlobsWithoutPrefix"
        Effect    = "Deny"
        Principal = "*"
        Action    = ["s3:ListBucket", "s3:ListBucketVersions"]
        Resource  = [var.blobs_bucket_arn]
        Condition = {
          ArnEquals = {
            "aws:PrincipalArn" = [var.witness_role_arn]
          }
          Null = {
            "s3:prefix" = "true"
          }
        }
      },
    ] : [],
    var.witness_role_arn != null ? [
      {
        Sid       = "DenyWitnessListBlobsDisallowedPrefix"
        Effect    = "Deny"
        Principal = "*"
        Action    = ["s3:ListBucket", "s3:ListBucketVersions"]
        Resource  = [var.blobs_bucket_arn]
        Condition = {
          ArnEquals = {
            "aws:PrincipalArn" = [var.witness_role_arn]
          }
          StringNotLike = {
            "s3:prefix" = [
              "tlog-tiles",
              "tlog-tiles/*",
              "checkpoints",
              "checkpoints/*",
              var.ledger_prefix,
              "${var.ledger_prefix}/*",
            ]
          }
        }
      },
    ] : [],
  )

  # Bucket policy for non-WORM, unversioned per-subject DEK envelope bucket (aws_s3_bucket.kern_subject_deks):
  # - Explicitly blocks enabling versioning or Object Lock so s3:DeleteObject permanently shreds DEKs (GDPR Art. 17).
  # - Enforces If-None-Match: * on PutObject to prevent concurrent-replica silent DEK overwrite.
  # - Confines all DEK object reads/writes/deletes to <dek_prefix>/<factory>/* and kernel-node role.
  # - Uses s3:prefix condition on ListBucket Deny so OpenTofu HeadBucket refresh never hits 403.
  deks_bucket_policy_statements = concat(
    [
      {
        Sid       = "DenyInsecureTransport"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource  = [var.deks_bucket_arn, "${var.deks_bucket_arn}/*"]
        Condition = {
          Bool = {
            "aws:SecureTransport" = "false"
          }
        }
      },
      {
        Sid       = "DenyEnablingVersioningOrObjectLock"
        Effect    = "Deny"
        Principal = "*"
        Action = [
          "s3:PutBucketVersioning",
          "s3:PutBucketObjectLockConfiguration",
          "s3:PutObjectRetention",
          "s3:PutObjectLegalHold",
        ]
        Resource = [var.deks_bucket_arn, "${var.deks_bucket_arn}/*"]
      },
      {
        Sid       = "DenyPutObjectWithoutIfNoneMatch"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:PutObject"
        Resource  = "${var.deks_bucket_arn}/*"
        Condition = {
          Null = {
            "s3:if-none-match" = "true"
          }
        }
      },
      {
        Sid       = "DenyPutObjectNonStarIfNoneMatch"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:PutObject"
        Resource  = "${var.deks_bucket_arn}/*"
        Condition = {
          StringNotEquals = {
            "s3:if-none-match" = "*"
          }
        }
      },
      {
        Sid         = "DenyDekOutsideFactoryPrefix"
        Effect      = "Deny"
        Principal   = "*"
        Action      = var.endet ? tolist(["s3:PutObject", "s3:GetObject"]) : tolist(["s3:PutObject", "s3:GetObject", "s3:DeleteObject"])
        NotResource = ["${var.deks_bucket_arn}/${local.dek_full_prefix}*"]
      },
      {
        Sid       = "DenyDekSseDowngrade"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:PutObject"
        Resource  = "${var.deks_bucket_arn}/*"
        Condition = {
          # Pair Null=false with StringNotEquals so omitted header inherits bucket default SSE-KMS while AES256 is denied.
          Null = {
            "s3:x-amz-server-side-encryption" = "false"
          }
          StringNotEquals = {
            "s3:x-amz-server-side-encryption" = "aws:kms"
          }
        }
      },
      {
        Sid       = "DenyDekWrongKmsKey"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:PutObject"
        Resource  = "${var.deks_bucket_arn}/*"
        Condition = {
          Null = {
            "s3:x-amz-server-side-encryption-aws-kms-key-id" = "false"
          }
          StringNotEquals = {
            "s3:x-amz-server-side-encryption-aws-kms-key-id" = var.ebs_key_arn
          }
        }
      },
      {
        Sid       = "DenyNonKernelDekObjectAccess"
        Effect    = "Deny"
        Principal = "*"
        Action = [
          "s3:GetObject*",
          "s3:PutObject",
          "s3:PutObjectTagging",
          "s3:PutObjectAcl",
          "s3:AbortMultipartUpload",
        ]
        Resource = "${var.deks_bucket_arn}/*"
        Condition = {
          ArnNotEquals = {
            "aws:PrincipalArn" = [var.kernel_role_arn]
          }
        }
      },
    ],
    var.endet ? [
      {
        Sid         = "DenyKernelDekDeleteOutsideFactoryPrefix"
        Effect      = "Deny"
        Principal   = "*"
        Action      = ["s3:DeleteObject"]
        NotResource = ["${var.deks_bucket_arn}/${local.dek_full_prefix}*"]
        Condition = {
          ArnEquals = {
            "aws:PrincipalArn" = [var.kernel_role_arn]
          }
        }
      },
    ] : [],
    !var.endet ? [
      {
        # Block any non-kernel ListBucket/ListBucketVersions carrying ANY s3:prefix (including "" or short prefixes
        # like "s") on permanent installations while leaving OpenTofu HeadBucket (s3:prefix absent/Null=true) intact.
        Sid       = "DenyNonKernelDekListWithPrefix"
        Effect    = "Deny"
        Principal = "*"
        Action    = ["s3:ListBucket", "s3:ListBucketVersions"]
        Resource  = var.deks_bucket_arn
        Condition = {
          ArnNotEquals = {
            "aws:PrincipalArn" = [var.kernel_role_arn]
          }
          Null = {
            "s3:prefix" = "false"
          }
        }
      },
    ] : [],
    !var.endet ? [
      {
        Sid       = "DenyNonKernelDekDelete"
        Effect    = "Deny"
        Principal = "*"
        Action    = ["s3:DeleteObject", "s3:DeleteObjectVersion"]
        Resource  = "${var.deks_bucket_arn}/*"
        Condition = {
          ArnNotEquals = {
            "aws:PrincipalArn" = [var.kernel_role_arn]
          }
        }
      },
    ] : [],
    var.witness_role_arn != null ? [
      {
        Sid       = "DenyWitnessDekBucketAll"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource  = [var.deks_bucket_arn, "${var.deks_bucket_arn}/*"]
        Condition = {
          ArnEquals = {
            "aws:PrincipalArn" = [var.witness_role_arn]
          }
        }
      },
    ] : [],
  )
}

output "valid" {
  value = length(local.findings) == 0
}

output "findings" {
  value = local.findings
}

output "encryption_context_purpose" {
  value = local.encryption_context_purpose
}

output "ledger_full_prefix" {
  value = local.ledger_full_prefix
}

output "identity_link_full_prefix" {
  value = local.identity_link_full_prefix
}

output "dek_full_prefix" {
  value = local.dek_full_prefix
}

output "dek_kms_key_policy_json" {
  value = jsonencode({
    Version   = "2012-10-17"
    Statement = local.dek_kms_key_policy_statements
  })
}

output "kernel_store2_iam_statements" {
  value = local.kernel_store2_iam_statements
}

output "blobs_bucket_store2_deny_statements" {
  value = local.blobs_bucket_store2_deny_statements
}

output "deks_bucket_policy_json" {
  value = jsonencode({
    Version   = "2012-10-17"
    Statement = local.deks_bucket_policy_statements
  })
}
