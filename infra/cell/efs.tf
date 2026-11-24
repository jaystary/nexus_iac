# Shared RWX volume for the build runner and its Jobs; only the pilot runs them, so it is gated like the M1 capacity.
resource "aws_efs_file_system" "bau" {
  count      = local.m1_capacity ? 1 : 0
  encrypted  = true
  kms_key_id = local.installation_ebs_key.arn
  # shortcut: bursting has no transfer fee but only 50 KiB/s per stored GiB plus credits; switch to elastic when builds wait on I/O.
  throughput_mode = "bursting"
  # shortcut: files stay in IA after access (paid reads); add transition_to_primary_storage_class when cold caches slow builds.
  lifecycle_policy {
    transition_to_ia = "AFTER_30_DAYS"
  }
  tags = merge(local.installation_volume_tags, { Name = "${local.name}-bau" })
}

# Every node pool (system, m1-pilot, Karpenter ci) carries the cluster security group.
resource "aws_security_group" "efs" {
  count       = local.m1_capacity ? 1 : 0
  name        = "${local.name}-efs"
  description = "EFS mount targets: NFS from cluster nodes only"
  vpc_id      = aws_vpc.cell.id
  ingress {
    description     = "nfs"
    from_port       = 2049
    to_port         = 2049
    protocol        = "tcp"
    security_groups = [aws_eks_cluster.cell.vpc_config[0].cluster_security_group_id]
  }
}

# Same subnet list as the cluster, so a node in either AZ finds a mount target.
resource "aws_efs_mount_target" "bau" {
  count           = local.m1_capacity ? length(aws_subnet.private) : 0
  file_system_id  = aws_efs_file_system.bau[0].id
  subnet_id       = aws_subnet.private[count.index].id
  security_groups = [aws_security_group.efs[0].id]
}

resource "aws_iam_role" "efs" {
  count = local.m1_capacity ? 1 : 0
  name  = "${local.name}-efs-csi"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = ["sts:AssumeRole", "sts:TagSession"]
      Principal = { Service = "pods.eks.amazonaws.com" }
      Condition = {
        StringEquals = {
          "aws:RequestTag/eks-cluster-arn"            = aws_eks_cluster.cell.arn
          "aws:RequestTag/kubernetes-namespace"       = "kube-system"
          "aws:RequestTag/kubernetes-service-account" = "efs-csi-controller-sa"
        }
      }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "efs" {
  count      = local.m1_capacity ? 1 : 0
  role       = aws_iam_role.efs[0].name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonEFSCSIDriverPolicy"
}

# The managed policy allows any file system; CreateAccessPoint is the only action evaluated on the file system's tags.
# DeleteAccessPoint is denied outright: reclaimPolicy Retain never calls it, and access points carry no Cell tag to scope by.
resource "aws_iam_role_policy" "efs_cell" {
  count = local.m1_capacity ? 1 : 0
  name  = "cell-file-system"
  role  = aws_iam_role.efs[0].name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect    = "Deny"
        Action    = "elasticfilesystem:CreateAccessPoint"
        Resource  = "*"
        Condition = { StringNotEquals = { "aws:ResourceTag/fabrik.example.org/installation" = local.name } }
      },
      {
        Effect   = "Deny"
        Action   = "elasticfilesystem:DeleteAccessPoint"
        Resource = "*"
      },
    ]
  })
}

resource "aws_eks_addon" "efs" {
  count                       = local.m1_capacity ? 1 : 0
  cluster_name                = aws_eks_cluster.cell.name
  addon_name                  = "aws-efs-csi-driver"
  addon_version               = "v3.5.3-eksbuild.1"
  resolve_conflicts_on_create = "OVERWRITE"
  pod_identity_association {
    role_arn        = aws_iam_role.efs[0].arn
    service_account = "efs-csi-controller-sa"
  }
  configuration_values = jsonencode({
    controller = { replicaCount = 1, podLabels = local.bootstrap_pod_labels }
    node       = { podLabels = local.bootstrap_pod_labels }
  })
  depends_on = [aws_eks_addon.pod_identity, aws_iam_role_policy_attachment.efs, aws_iam_role_policy.efs_cell]
}

output "efs_file_system_id" {
  value = one(aws_efs_file_system.bau[*].id)
}
