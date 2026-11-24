# E35 adds isolated x86 nodes to a permanent Cell whose manifest names spec.factoryKnoten; Cell 01 has two since 08.11.2026
# (owner, E-107). The pool also gates Karpenter, EFS and the context table key grant (spec 11, "Cell als Eingabe").
locals {
  m1_capacity = local.factory_knoten > 0 && !local.disposable_installation
}

resource "aws_launch_template" "m1_pilot" {
  count       = local.m1_capacity ? 1 : 0
  name_prefix = "${local.name}-m1-pilot-"

  cpu_options {
    core_count            = 2
    threads_per_core      = 2
    nested_virtualization = "enabled"
  }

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

resource "aws_eks_node_group" "m1_pilot" {
  count           = local.m1_capacity ? 1 : 0
  cluster_name    = aws_eks_cluster.cell.name
  node_group_name = "m1-pilot-ondemand"
  node_role_arn   = aws_iam_role.node.arn
  subnet_ids      = [aws_subnet.private[0].id]
  ami_type        = "AL2023_x86_64_STANDARD"
  version         = local.kubernetes
  release_version = "1.37.0-20261012"
  capacity_type   = "ON_DEMAND"
  instance_types  = ["m7i.xlarge"]

  # EKS supplies the managed AL2023 bootstrap; the template sets no image or user data.
  launch_template {
    id      = aws_launch_template.m1_pilot[0].id
    version = aws_launch_template.m1_pilot[0].latest_version
  }

  labels = { "fabrik.example.org/node-pool" = "m1-pilot" }
  taint {
    key    = "fabrik.example.org/node-pool"
    value  = "m1-pilot"
    effect = "NO_SCHEDULE"
  }

  scaling_config {
    desired_size = local.schlaf ? 0 : local.factory_knoten
    min_size     = local.schlaf ? 0 : local.factory_knoten
    max_size     = max(local.factory_knoten, 1) # the provider checks the value also with count 0
  }

  depends_on = [
    aws_iam_role_policy_attachment.node,
    aws_eks_addon.vpc_cni,
    aws_eks_addon.kube_proxy,
    aws_route_table_association.private,
    aws_ec2_instance_state.nat,
  ]
}
