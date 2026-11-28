# Persistent host storage; lifecycle never deletes retained application data.
locals {
  installation_ebs_key = local.disposable_installation ? aws_kms_key.ebs_disposable : aws_kms_key.ebs
  # spec.verschluesselung (installation.schema.json, default zellschluessel): this key is the Cell's one encryption key (output
  # ebs_key_arn); je-dienst keeps their own keys.
  zellschluessel = "zellschluessel" == try(local.spec.verschluesselung, try(local.shared_manifest.spec.verschluesselung, "zellschluessel"))
  # The provider's default_tags for the writers they never reach: launch templates, EFS, EBS CSI, VPC CNI, NAT root.
  installation_volume_tags = merge(yamldecode(templatefile("${path.module}/../tags.yaml", { eigner = "installation.${local.name}" })), {
    "fabrik.example.org/installation" = local.name
    "fabrik.example.org/factory"      = local.spec.factory
    "fabrik.example.org/typ"          = local.spec.typ
  })
  ec2_resource_prefix         = "arn:aws:ec2:${local.spec.region}:${local.spec.account}"
  ec2_snapshots               = "arn:aws:ec2:${local.spec.region}::snapshot/*"
  witness_verifier_role_arn   = try(local.spec.core.witness.verifierRoleArn, null)
  witness_account_id          = try(local.spec.core.witness.accountId, null)
  witness_allow_same_account  = try(local.spec.core.witness.allowSameAccountNonProd, false)
  witness_arn_matches_account = local.witness_verifier_role_arn == null ? true : can(regex("^arn:aws:iam::${local.witness_account_id}:role/", local.witness_verifier_role_arn))
}

resource "aws_kms_key" "ebs" {
  description             = local.zellschluessel ? "Encryption for ${local.name}: EBS volumes and their snapshots" : "Persistent EBS volumes for ${local.name}"
  enable_key_rotation     = true
  deletion_window_in_days = 7
  policy                  = data.aws_iam_policy_document.ebs_key.json
  lifecycle {
    enabled         = !local.disposable_installation
    prevent_destroy = true
  }
}

resource "aws_kms_key" "ebs_disposable" {
  description             = "Disposable EBS volumes for ${local.name}"
  enable_key_rotation     = true
  deletion_window_in_days = 7
  policy                  = data.aws_iam_policy_document.ebs_key.json
  lifecycle {
    enabled = local.disposable_installation
  }
}

data "aws_iam_policy_document" "ebs_key" {
  statement {
    sid       = "EnableAccountIAMPermissions"
    actions   = ["kms:*"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${local.spec.account}:root"]
    }
  }
  statement {
    sid       = "EncryptAutoScalingRootVolumes"
    actions   = ["kms:Encrypt", "kms:Decrypt", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:DescribeKey"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${local.spec.account}:role/aws-service-role/autoscaling.amazonaws.com/AWSServiceRoleForAutoScaling"]
    }
  }
  statement {
    sid       = "GrantAutoScalingRootVolumes"
    actions   = ["kms:CreateGrant"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${local.spec.account}:role/aws-service-role/autoscaling.amazonaws.com/AWSServiceRoleForAutoScaling"]
    }
    condition {
      test     = "Bool"
      variable = "kms:GrantIsForAWSResource"
      values   = ["true"]
    }
  }
  # Opt-in read-only S3 decrypt grant for an off-host replay verifier (OD-NS-05, D17, docs/SPEC.md 6.11).
  # Absent when spec.core.witness is omitted (zero drift on standing cells); never grants Encrypt, GenerateDataKey, or CreateGrant.
  dynamic "statement" {
    for_each = local.witness_verifier_role_arn != null ? [1] : []
    content {
      sid       = "AllowOffHostWitnessReadBlobsViaS3"
      actions   = ["kms:Decrypt"]
      resources = ["*"]
      principals {
        type        = "AWS"
        identifiers = [local.witness_verifier_role_arn]
      }
      condition {
        test     = "StringEquals"
        variable = "kms:ViaService"
        values   = ["s3.${local.spec.region}.amazonaws.com"]
      }
      # Bucket keys are enabled on kern_blobs (infra/datenbank/main.tf), so S3 passes the bucket ARN as aws:s3:arn.
      condition {
        test     = "StringEquals"
        variable = "kms:EncryptionContext:aws:s3:arn"
        values   = ["arn:aws:s3:::${local.name}-${local.spec.account}-kern-blobs"]
      }
    }
  }

  lifecycle {
    precondition {
      condition     = local.witness_verifier_role_arn == null || (local.witness_account_id != null && local.witness_arn_matches_account)
      error_message = "spec.core.witness.verifierRoleArn must belong to spec.core.witness.accountId."
    }
    precondition {
      condition     = local.witness_verifier_role_arn == null || local.witness_account_id != local.spec.account || (local.spec.typ != "prod" && local.witness_allow_same_account)
      error_message = "D17: spec.core.witness.accountId must be disjoint from spec.account (allowSameAccountNonProd is non-prod only)."
    }
  }
}

data "aws_iam_policy_document" "ebs_assume" {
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
      values   = ["kube-system"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/kubernetes-service-account"
      values   = ["ebs-csi-controller-sa"]
    }
  }
}

# This boundary narrows AWS's maintained driver policy to this Cell and key.
resource "aws_iam_policy" "ebs_boundary" {
  name = "${local.name}-ebs-boundary"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "ec2:DescribeAvailabilityZones", "ec2:DescribeInstances", "ec2:DescribeInstanceTypes",
          "ec2:DescribeSnapshots", "ec2:DescribeVolumes", "ec2:DescribeVolumesModifications", "ec2:DescribeVolumeStatus",
        ]
        Resource  = "*"
        Condition = { StringEquals = { "aws:RequestedRegion" = local.spec.region } }
      },
      {
        Effect    = "Allow"
        Action    = "ec2:CreateVolume"
        Resource  = "${local.ec2_resource_prefix}:volume/*"
        Condition = { StringEquals = { "aws:RequestTag/fabrik.example.org/installation" = local.name } }
      },
      {
        Effect    = "Allow"
        Action    = "ec2:CreateTags"
        Resource  = "${local.ec2_resource_prefix}:volume/*"
        Condition = { StringEquals = { "ec2:CreateAction" = "CreateVolume" } }
      },
      {
        Effect    = "Allow"
        Action    = ["ec2:ModifyVolume", "ec2:AttachVolume", "ec2:DetachVolume", "ec2:DeleteVolume"]
        Resource  = "${local.ec2_resource_prefix}:volume/*"
        Condition = { StringEquals = { "ec2:ResourceTag/fabrik.example.org/installation" = local.name } }
      },
      {
        Effect    = "Allow"
        Action    = ["ec2:AttachVolume", "ec2:DetachVolume"]
        Resource  = "${local.ec2_resource_prefix}:instance/*"
        Condition = { StringEquals = { "ec2:ResourceTag/eks:cluster-name" = local.name } }
      },
      {
        Effect   = "Allow"
        Action   = ["kms:Encrypt", "kms:Decrypt", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:DescribeKey"]
        Resource = local.installation_ebs_key.arn
      },
      {
        Effect    = "Allow"
        Action    = ["kms:CreateGrant", "kms:ListGrants", "kms:RevokeGrant"]
        Resource  = local.installation_ebs_key.arn
        Condition = { Bool = { "kms:GrantIsForAWSResource" = "true" } }
      },
      {
        # Snapshots (docs/SPEC.md 4.3): the driver tags what it creates with extraVolumeTags, so the installation tag
        # limits each action; a snapshot's ARN carries no account.
        Effect    = "Allow"
        Action    = "ec2:CreateSnapshot"
        Resource  = "${local.ec2_resource_prefix}:volume/*"
        Condition = { StringEquals = { "ec2:ResourceTag/fabrik.example.org/installation" = local.name } }
      },
      {
        Effect    = "Allow"
        Action    = "ec2:CreateSnapshot"
        Resource  = local.ec2_snapshots
        Condition = { StringEquals = { "aws:RequestTag/fabrik.example.org/installation" = local.name } }
      },
      {
        Effect    = "Allow"
        Action    = "ec2:CreateTags"
        Resource  = local.ec2_snapshots
        Condition = { StringEquals = { "ec2:CreateAction" = "CreateSnapshot" } }
      },
      {
        # DeleteSnapshot prunes; CreateVolume from a snapshot is the restore.
        Effect    = "Allow"
        Action    = ["ec2:DeleteSnapshot", "ec2:CreateVolume"]
        Resource  = local.ec2_snapshots
        Condition = { StringEquals = { "ec2:ResourceTag/fabrik.example.org/installation" = local.name } }
      },
      {
        # Karpenter tags its nodes eks:eks-cluster-name; managed node groups use eks:cluster-name above.
        Effect    = "Allow"
        Action    = ["ec2:AttachVolume", "ec2:DetachVolume"]
        Resource  = "${local.ec2_resource_prefix}:instance/*"
        Condition = { StringEquals = { "ec2:ResourceTag/eks:eks-cluster-name" = local.name } }
      },
    ]
  })
}

resource "aws_iam_role" "ebs" {
  name                 = "${local.name}-ebs-csi"
  assume_role_policy   = data.aws_iam_policy_document.ebs_assume.json
  permissions_boundary = aws_iam_policy.ebs_boundary.arn
}

resource "aws_iam_role_policy_attachment" "ebs" {
  role       = aws_iam_role.ebs.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonEBSCSIDriverPolicyV2"
}

resource "aws_iam_role_policy" "ebs_kms" {
  name = "cell-storage-key"
  role = aws_iam_role.ebs.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["kms:Encrypt", "kms:Decrypt", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:DescribeKey"]
        Resource = local.installation_ebs_key.arn
      },
      {
        Effect    = "Allow"
        Action    = ["kms:CreateGrant", "kms:ListGrants", "kms:RevokeGrant"]
        Resource  = local.installation_ebs_key.arn
        Condition = { Bool = { "kms:GrantIsForAWSResource" = "true" } }
      },
    ]
  })
}

# AWS's driver policy lets a volume come only from a snapshot tagged ebs.csi.aws.com/cluster, which DLM's snapshots do
# not carry; this grants the restore from the installation's own snapshots, which the boundary already allows.
resource "aws_iam_role_policy" "ebs_restore" {
  name = "cell-storage-restore"
  role = aws_iam_role.ebs.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "ec2:CreateVolume"
      Resource  = local.ec2_snapshots
      Condition = { StringEquals = { "ec2:ResourceTag/fabrik.example.org/installation" = local.name } }
    }]
  })
}

resource "aws_eks_addon" "pod_identity" {
  cluster_name                = aws_eks_cluster.cell.name
  addon_name                  = "eks-pod-identity-agent"
  addon_version               = local.addons.podIdentity
  resolve_conflicts_on_create = "OVERWRITE"
  configuration_values        = jsonencode({ podLabels = local.bootstrap_pod_labels })
  depends_on                  = [aws_eks_node_group.system]
}

resource "aws_eks_addon" "ebs" {
  cluster_name                = aws_eks_cluster.cell.name
  addon_name                  = "aws-ebs-csi-driver"
  addon_version               = local.addons.ebsCsi
  resolve_conflicts_on_create = "OVERWRITE"
  pod_identity_association {
    role_arn        = aws_iam_role.ebs.arn
    service_account = "ebs-csi-controller-sa"
  }
  configuration_values = jsonencode({
    controller = {
      replicaCount    = 1
      nodeSelector    = local.basis
      podLabels       = local.bootstrap_pod_labels
      extraVolumeTags = local.installation_volume_tags
      loggingFormat   = "json"
    }
    node     = { podLabels = local.bootstrap_pod_labels, enableWindows = false, loggingFormat = "json" }
    sidecars = { snapshotter = { forceEnable = true } }
  })
  depends_on = [aws_eks_addon.pod_identity, aws_iam_role_policy_attachment.ebs, aws_iam_role_policy.ebs_kms]
}

# CRDs and controller of snapshot.storage.k8s.io; it needs no IAM, and this root reaches only the AWS API.
resource "aws_eks_addon" "snapshot_controller" {
  cluster_name                = aws_eks_cluster.cell.name
  addon_name                  = "snapshot-controller"
  addon_version               = local.addons.snapshotController
  resolve_conflicts_on_create = "OVERWRITE"
  configuration_values        = jsonencode({ podLabels = local.bootstrap_pod_labels, nodeSelector = local.basis })
  depends_on                  = [aws_eks_node_group.system]
}

output "ebs_key_arn" {
  value = local.installation_ebs_key.arn
}
