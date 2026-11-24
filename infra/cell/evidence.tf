# Evidence prerequisites for the single-account test profile (specs 05 and 27).

locals {
  installation_evidence_key    = local.disposable_installation ? aws_kms_key.evidence_disposable : aws_kms_key.evidence
  installation_evidence_bucket = local.disposable_installation ? aws_s3_bucket.evidence_disposable : aws_s3_bucket.evidence
  evidence_prefix              = "evidenz/${local.spec.factory}/"
  evidence_namespace           = "stellwerk"
  evidence_service_account     = "gate-service"
  # The Factory API files every Antrag here for the Agent Controller (statement Antraege of infra/ledger, spec 56 section
  # 11.7); the gate only lists and reads one key (spec 27, E21.172).
  antraege_prefix = "antraege/${local.spec.factory}/"
  # The bau-ci root owns this bucket; the gate only reads the CI evidence under nachweise/ (spec 51, E14.14t).
  ci_evidence_bucket_arn = "arn:aws:s3:::${local.name}-${local.spec.account}-bau-ci"
}

data "aws_iam_policy_document" "evidence_key" {
  statement {
    sid       = "EnableAccountIAMPermissions"
    actions   = ["kms:*"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${local.spec.account}:root"]
    }
  }
  # KeinTwin (Spec 11 "Prüfwurzel der Cell"): an identity that carries the Twin tag never signs with a production key; it
  # signs with the test root of the Cell alone (pruefwurzel.tf).
  statement {
    sid       = "KeinTwin"
    effect    = "Deny"
    actions   = ["kms:Sign"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["*"]
    }
    condition {
      test     = "Null"
      variable = "aws:PrincipalTag/fabrik.example.org/twin"
      values   = ["false"]
    }
  }
}

resource "aws_kms_key" "evidence" {
  description              = "Evidence signing for ${local.name}"
  key_usage                = "SIGN_VERIFY"
  customer_master_key_spec = "ECC_NIST_P256"
  policy                   = data.aws_iam_policy_document.evidence_key.json

  lifecycle {
    enabled         = !local.disposable_installation
    prevent_destroy = true
  }
}

resource "aws_kms_key" "evidence_disposable" {
  description              = "Disposable evidence signing for ${local.name}"
  key_usage                = "SIGN_VERIFY"
  customer_master_key_spec = "ECC_NIST_P256"
  deletion_window_in_days  = 7
  policy                   = data.aws_iam_policy_document.evidence_key.json

  lifecycle {
    enabled = local.disposable_installation
  }
}

# A Cell with an end loses its evidence with its teardown (decision of the owner, spec 11 "Abbau einer Cell"): force_destroy
# deletes every version and, the bucket having Object Lock, bypasses the GOVERNANCE retention (hashicorp/aws 6.69.1, s3 emptyBucket).
resource "aws_s3_bucket" "evidence" {
  bucket              = "${local.name}-${local.spec.account}-evidenz"
  object_lock_enabled = true
  force_destroy       = local.endet

  lifecycle {
    enabled         = !local.disposable_installation
    prevent_destroy = true
  }
}

resource "aws_s3_bucket" "evidence_disposable" {
  bucket              = "${local.name}-${local.spec.account}-evidenz"
  object_lock_enabled = true
  force_destroy       = local.endet

  lifecycle {
    enabled = local.disposable_installation
  }

  # Keep the disposable signing key until empty-bucket deletion has succeeded.
  depends_on = [aws_kms_key.evidence_disposable]
}

resource "aws_s3_bucket_versioning" "evidence" {
  bucket = local.installation_evidence_bucket.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_object_lock_configuration" "evidence" {
  bucket = local.installation_evidence_bucket.id
  rule {
    default_retention {
      mode = "GOVERNANCE"
      days = 1
    }
  }
  depends_on = [aws_s3_bucket_versioning.evidence]
}

resource "aws_s3_bucket_ownership_controls" "evidence" {
  bucket = local.installation_evidence_bucket.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_public_access_block" "evidence" {
  bucket                  = local.installation_evidence_bucket.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "evidence" {
  bucket = local.installation_evidence_bucket.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

data "aws_iam_policy_document" "evidence_bucket" {
  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [local.installation_evidence_bucket.arn, "${local.installation_evidence_bucket.arn}/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
    condition {
      test     = "Bool"
      variable = "aws:PrincipalIsAWSService"
      values   = ["false"]
    }
  }

  statement {
    sid       = "RequireCreateOnlyWrites"
    effect    = "Deny"
    actions   = ["s3:PutObject"]
    resources = ["${local.installation_evidence_bucket.arn}/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "StringNotEquals"
      variable = "s3:if-none-match"
      values   = ["*"]
    }
  }
}

resource "aws_s3_bucket_policy" "evidence" {
  bucket = local.installation_evidence_bucket.id
  policy = data.aws_iam_policy_document.evidence_bucket.json
}

data "aws_iam_policy_document" "evidence_writer_permissions" {
  statement {
    sid       = "ListFactoryEvidence"
    actions   = ["s3:ListBucket"]
    resources = [local.installation_evidence_bucket.arn]
    condition {
      test     = "StringEquals"
      variable = "s3:prefix"
      values   = [local.evidence_prefix]
    }
  }

  statement {
    sid       = "ReadFactoryEvidence"
    actions   = ["s3:GetObject"]
    resources = ["${local.installation_evidence_bucket.arn}/${local.evidence_prefix}*"]
  }

  statement {
    sid       = "CreateFactoryEvidence"
    actions   = ["s3:PutObject"]
    resources = ["${local.installation_evidence_bucket.arn}/${local.evidence_prefix}*"]
    condition {
      test     = "StringEquals"
      variable = "s3:if-none-match"
      values   = ["*"]
    }
  }

  statement {
    sid       = "ListAntraege"
    actions   = ["s3:ListBucket"]
    resources = [local.installation_evidence_bucket.arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["${local.antraege_prefix}*"]
    }
  }

  statement {
    sid       = "ReadAntraege"
    actions   = ["s3:GetObject"]
    resources = ["${local.installation_evidence_bucket.arn}/${local.antraege_prefix}*"]
  }

  statement {
    sid       = "ListCiEvidence"
    actions   = ["s3:ListBucket"]
    resources = [local.ci_evidence_bucket_arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["nachweise/*"]
    }
  }

  statement {
    sid       = "ReadCiEvidence"
    actions   = ["s3:GetObject"]
    resources = ["${local.ci_evidence_bucket_arn}/nachweise/*"]
  }

  statement {
    sid       = "SignEvidence"
    actions   = ["kms:Sign"]
    resources = [local.installation_evidence_key.arn]
    condition {
      test     = "StringEquals"
      variable = "kms:SigningAlgorithm"
      values   = ["ECDSA_SHA_256"]
    }
  }

  statement {
    sid       = "ReadSigningPublicKey"
    actions   = ["kms:GetPublicKey", "kms:DescribeKey"]
    resources = [local.installation_evidence_key.arn]
  }
}

resource "aws_iam_policy" "evidence_writer" {
  name        = "${local.name}-evidence-writer"
  description = "Evidence writer permissions and boundary for ${local.spec.factory}"
  policy      = data.aws_iam_policy_document.evidence_writer_permissions.json
}

data "aws_iam_policy_document" "evidence_writer_assume" {
  statement {
    actions = ["sts:AssumeRole", "sts:TagSession"]
    principals {
      type        = "Service"
      identifiers = ["pods.eks.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/eks-cluster-arn"
      values   = [aws_eks_cluster.cell.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/kubernetes-namespace"
      values   = [local.evidence_namespace]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/kubernetes-service-account"
      values   = [local.evidence_service_account]
    }
  }
}

resource "aws_iam_role" "evidence_writer" {
  name                 = "${local.name}-evidence-writer"
  assume_role_policy   = data.aws_iam_policy_document.evidence_writer_assume.json
  permissions_boundary = aws_iam_policy.evidence_writer.arn
}

resource "aws_iam_role_policy_attachment" "evidence_writer" {
  role       = aws_iam_role.evidence_writer.name
  policy_arn = aws_iam_policy.evidence_writer.arn
}

resource "aws_eks_pod_identity_association" "evidence_writer" {
  cluster_name         = aws_eks_cluster.cell.name
  namespace            = local.evidence_namespace
  service_account      = local.evidence_service_account
  role_arn             = aws_iam_role.evidence_writer.arn
  disable_session_tags = false

  depends_on = [aws_iam_role_policy_attachment.evidence_writer]
}

# Public half of the evidence key for the trust file of the Cell's directory (tools/cell_host/render.py, SOURCES). The
# disposable Cell reads none: its key ends scheduled for deletion, where the read fails.
data "aws_kms_public_key" "evidence" {
  count  = local.disposable_installation ? 0 : 1
  key_id = local.installation_evidence_key.key_id
}

output "evidence" {
  value = {
    bucket          = local.installation_evidence_bucket.id
    prefix          = local.evidence_prefix
    key_arn         = local.installation_evidence_key.arn
    writer_role_arn = aws_iam_role.evidence_writer.arn
    namespace       = local.evidence_namespace
    service_account = local.evidence_service_account
    public_key_pem  = one(data.aws_kms_public_key.evidence[*].public_key_pem)
  }
}
