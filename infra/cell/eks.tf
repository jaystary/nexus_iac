# Host EKS, size XS: private endpoint only, the managed node groups system and steuerung (steuerung.tf).

# shortcut: tofu test cannot swap the manifest of its workspace, so this stands in for spec.eksSecretsEncryption in tests only;
# drop it once tofu test can swap a manifest per run.
variable "eks_secrets_encryption_override" {
  description = "Tests only: replaces spec.eksSecretsEncryption of the Cell manifest; null reads the manifest."
  type = object({
    aktiv = bool
  })
  default = null
  validation {
    condition     = var.eks_secrets_encryption_override == null ? true : var.eks_secrets_encryption_override.aktiv != null
    error_message = "eks_secrets_encryption_override.aktiv must be a non-null boolean matching infra/installationen/installation.schema.json."
  }
}

locals {
  eks_secrets_encryption_spec  = var.eks_secrets_encryption_override != null ? var.eks_secrets_encryption_override : try(local.spec.eksSecretsEncryption, null)
  eks_secrets_encryption_aktiv = !local.disposable_installation && try(local.eks_secrets_encryption_spec.aktiv, false) == true
  eks_policy_snapshot          = jsondecode(file("${path.module}/eks-policy-snapshot.json"))
  eks_node_policies            = toset(["AmazonEKSWorkerNodePolicy", "AmazonEKS_CNI_Policy", "AmazonEC2ContainerRegistryPullOnly", "AmazonSSMManagedInstanceCore"])
  eks_regional_deny = {
    Sid       = "DenyOutsideCellRegion"
    Effect    = "Deny"
    Resource  = "*"
    Condition = { StringNotEquals = { "aws:RequestedRegion" = local.spec.region } }
  }

  # Every base pod that is not a DaemonSet runs on this root's node group system-ondemand, by the label EKS writes on its
  # nodes, and so never on a node of a Stream (docs/SPEC.md 4.1, "Placement of the base").
  basis = { "eks.amazonaws.com/nodegroup" = "system-ondemand" }

  # shortcut: concrete bootstrap task in ZIEL.md; hand over to the standing platform task after identity setup.
  bootstrap_pod_labels = {
    "fabrik.example.org/factory" = local.spec.factory
    "fabrik.example.org/stream"  = "plattform"
    "fabrik.example.org/task"    = "t-1031-cell-bootstrap"
    "fabrik.example.org/agent"   = "bootstrap"
  }
}

# shortcut: the pinned AWS resource scopes remain broad within the region; narrow them after CNI/EKS request-context and live tests.
resource "aws_iam_policy" "cluster_boundary" {
  name = "${local.name}-eks-cluster-boundary"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat(local.eks_policy_snapshot.AmazonEKSClusterPolicy.document.Statement, [
      merge(local.eks_regional_deny, { NotAction = ["iam:CreateServiceLinkedRole"] }),
    ])
  })
}

resource "aws_iam_policy" "node_boundary" {
  name = "${local.name}-eks-node-boundary"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat(flatten([
      for name in sort(tolist(local.eks_node_policies)) : local.eks_policy_snapshot[name].document.Statement
      ]), [
      merge(local.eks_regional_deny, { Action = ["*"] }),
    ])
  })
}

data "aws_iam_policy_document" "eks_assume" {
  statement {
    actions = ["sts:AssumeRole", "sts:TagSession"]
    principals {
      type        = "Service"
      identifiers = ["eks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "cluster" {
  name                 = "${local.name}-eks-cluster"
  assume_role_policy   = data.aws_iam_policy_document.eks_assume.json
  permissions_boundary = aws_iam_policy.cluster_boundary.arn
}

resource "aws_iam_role_policy_attachment" "cluster" {
  role       = aws_iam_role.cluster.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonEKSClusterPolicy"
}

resource "aws_eks_cluster" "cell" {
  name     = local.name
  version  = local.kubernetes
  role_arn = aws_iam_role.cluster.arn

  vpc_config {
    subnet_ids              = aws_subnet.private[*].id
    endpoint_private_access = true
    endpoint_public_access  = false
  }

  access_config {
    authentication_mode                         = "API"
    bootstrap_cluster_creator_admin_permissions = false
  }

  # Extended support costs six times as much; upgrade instead.
  upgrade_policy {
    support_type = "STANDARD"
  }

  bootstrap_self_managed_addons = false

  dynamic "encryption_config" {
    for_each = local.eks_secrets_encryption_aktiv ? [1] : []
    content {
      resources = ["secrets"]
      provider {
        key_arn = local.installation_ebs_key.arn
      }
    }
  }

  depends_on = [aws_iam_role_policy_attachment.cluster]
}

# The deploy identities the Helm and Kubernetes providers apply through, and the break-glass role nobody holds standing.
resource "aws_eks_access_entry" "admin" {
  for_each      = toset(concat(local.spec.zugang.admins, local.break_glass))
  cluster_name  = aws_eks_cluster.cell.name
  principal_arn = each.key
}

resource "aws_eks_access_policy_association" "admin" {
  for_each      = aws_eks_access_entry.admin
  cluster_name  = aws_eks_cluster.cell.name
  principal_arn = each.value.principal_arn
  policy_arn    = "arn:aws:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy"
  access_scope {
    type = "cluster"
  }
}

# The VPC CNI stays the IP manager and Cilium, chained to it by infra/cell-addons, is the only policy enforcer: the add-on's
# own network policy agent is off from birth (docs/SPEC.md 4.2). Mode eni of spec.netz.cni is not built (identity.tf).
resource "aws_eks_addon" "vpc_cni" {
  cluster_name                = aws_eks_cluster.cell.name
  addon_name                  = "vpc-cni"
  addon_version               = local.addons.vpcCni
  resolve_conflicts_on_create = "OVERWRITE"
  configuration_values = jsonencode({
    enableNetworkPolicy = "false"
    podLabels           = local.bootstrap_pod_labels
    env = {
      # aws-node tags the ENIs it creates; ENIs that exist keep their tags until their node goes.
      ADDITIONAL_ENI_TAGS = jsonencode(local.installation_volume_tags)
      # /28 prefixes instead of single addresses, so a node's pod count is EKS's 110 and not its ENI arithmetic (17 on
      # t4g.medium); one warm prefix is AWS's recommended value (docs/verified.md point 9).
      ENABLE_PREFIX_DELEGATION = "true"
      WARM_PREFIX_TARGET       = "1"
    }
  })
}

resource "aws_eks_addon" "kube_proxy" {
  cluster_name                = aws_eks_cluster.cell.name
  addon_name                  = "kube-proxy"
  addon_version               = local.addons.kubeProxy
  resolve_conflicts_on_create = "OVERWRITE"
  configuration_values        = jsonencode({ podLabels = local.bootstrap_pod_labels })
}

data "aws_iam_policy_document" "ec2_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "node" {
  name                 = "${local.name}-eks-node"
  assume_role_policy   = data.aws_iam_policy_document.ec2_assume.json
  permissions_boundary = aws_iam_policy.node_boundary.arn
}

# SSM gives shell and kubectl port forwarding without an open port.
resource "aws_iam_role_policy_attachment" "node" {
  for_each   = local.eks_node_policies
  role       = aws_iam_role.node.name
  policy_arn = "arn:aws:iam::aws:policy/${each.key}"
}

resource "aws_launch_template" "system" {
  name_prefix = "${local.name}-system-"
  user_data   = local.node_user_data
  block_device_mappings {
    device_name = "/dev/xvda"
    ebs {
      volume_size           = 20
      volume_type           = "gp3"
      encrypted             = true
      kms_key_id            = local.installation_ebs_key.arn
      delete_on_termination = true
    }
  }
  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }
  dynamic "tag_specifications" {
    for_each = toset(["instance", "volume", "network-interface"])
    content {
      resource_type = tag_specifications.value
      tags          = local.installation_volume_tags
    }
  }
}

resource "aws_eks_node_group" "system" {
  cluster_name    = aws_eks_cluster.cell.name
  node_group_name = "system-ondemand"
  node_role_arn   = aws_iam_role.node.arn
  subnet_ids      = [aws_subnet.private[0].id]
  ami_type        = "AL2023_ARM_64_STANDARD"
  version         = local.kubernetes
  release_version = local.node_release
  capacity_type   = local.groesse.capacity
  instance_types  = [local.groesse.instance_type]
  launch_template {
    id      = aws_launch_template.system.id
    version = aws_launch_template.system.latest_version
  }

  lifecycle {
    create_before_destroy = true
  }

  # Asleep no node runs; EKS needs max_size of at least 1.
  scaling_config {
    desired_size = local.schlaf ? 0 : local.system_knoten
    min_size     = local.schlaf ? 0 : local.system_knoten
    max_size     = local.system_knoten
  }

  # Waking up, the NAT instance runs before a node pulls from ECR or registers with SSM.
  depends_on = [
    aws_iam_role_policy_attachment.node,
    aws_eks_addon.vpc_cni,
    aws_eks_addon.kube_proxy,
    aws_route_table_association.private,
    aws_ec2_instance_state.nat,
  ]
}

# CoreDNS only turns healthy once a node exists.
resource "aws_eks_addon" "coredns" {
  cluster_name                = aws_eks_cluster.cell.name
  addon_name                  = "coredns"
  addon_version               = local.addons.coredns
  resolve_conflicts_on_create = "OVERWRITE"
  configuration_values        = jsonencode({ replicaCount = 1, podLabels = local.bootstrap_pod_labels, nodeSelector = local.basis })
  depends_on                  = [aws_eks_node_group.system]
}
