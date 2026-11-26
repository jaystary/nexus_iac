# The pool of the Streams' control planes (docs/SPEC.md 4.1): labelled and tainted, so no workload shares a node with them.
locals {
  steuerung     = try(local.spec.knoten.steuerung, {})
  steuerung_min = try(local.steuerung.min, 1)
  pool_label    = "${local.spec.workspaces.labelPrefix}/pool"
  # AL2023 reads its kubelet settings from a NodeConfig; EKS merges this part with the one it writes for the cluster.
  # The YAML comment in it also rolls both groups once on a running installation, because EKS recomputes the maxPods it
  # writes only on a launch template or AMI update (docs/verified.md point 9).
  node_user_data = base64encode(<<-EOT
    MIME-Version: 1.0
    Content-Type: multipart/mixed; boundary="BOUNDARY"

    --BOUNDARY
    Content-Type: application/node.eks.aws

    # No maxPods here: EKS writes it for a managed node group and follows the VPC CNI's prefix delegation (infra/cell/eks.tf).
    apiVersion: node.eks.aws/v1alpha1
    kind: NodeConfig
    spec:
      kubelet:
        config:
          podPidsLimit: ${try(local.spec.knoten.podPidsLimit, 4096)}

    --BOUNDARY--
  EOT
  )
  # steuerung-ondemand runs no EKS add-ons of infra/cell, so registering it with node.cilium.io/agent-not-ready
  # alongside the pool taint never deadlocks initial bring-up and prevents vCluster wake races before Cilium chains aws-cni (issue #89).
  # EKS MNG's taint {} emits --register-with-taints=<pool>=steuerung:NoSchedule as a kubelet CLI flag, which overrides
  # KubeletConfiguration.registerWithTaints; setting both taints in spec.kubelet.flags appends after EKS's flag in nodeadm
  # (mergeKubeletFlags) so kubelet's last-flag-wins RegisterWithTaintsVar registers both without recreating the node group.
  steuerung_user_data = base64encode(<<-EOT
    MIME-Version: 1.0
    Content-Type: multipart/mixed; boundary="BOUNDARY"

    --BOUNDARY
    Content-Type: application/node.eks.aws

    # No maxPods here: EKS writes it for a managed node group and follows the VPC CNI's prefix delegation (infra/cell/eks.tf).
    apiVersion: node.eks.aws/v1alpha1
    kind: NodeConfig
    spec:
      kubelet:
        config:
          podPidsLimit: ${try(local.spec.knoten.podPidsLimit, 4096)}
        flags:
          - "--register-with-taints=${local.pool_label}=steuerung:NoSchedule,node.cilium.io/agent-not-ready=true:NoSchedule"

    --BOUNDARY--
  EOT
  )
}

resource "aws_launch_template" "steuerung" {
  name_prefix = "${local.name}-steuerung-"
  user_data   = local.steuerung_user_data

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

resource "aws_eks_node_group" "steuerung" {
  cluster_name    = aws_eks_cluster.cell.name
  node_group_name = "steuerung-ondemand"
  node_role_arn   = aws_iam_role.node.arn
  subnet_ids      = [aws_subnet.private[0].id]
  ami_type        = "AL2023_ARM_64_STANDARD"
  version         = local.kubernetes
  release_version = local.node_release
  capacity_type   = "ON_DEMAND"
  instance_types  = [try(local.steuerung.typ, "t4g.medium")]

  launch_template {
    id      = aws_launch_template.steuerung.id
    version = aws_launch_template.steuerung.latest_version
  }

  labels = { (local.pool_label) = "steuerung" }
  taint {
    key    = local.pool_label
    value  = "steuerung"
    effect = "NO_SCHEDULE"
  }

  scaling_config {
    desired_size = local.schlaf ? 0 : local.steuerung_min
    min_size     = local.schlaf ? 0 : local.steuerung_min
    max_size     = try(local.steuerung.max, local.steuerung_min)
  }

  depends_on = [
    aws_iam_role_policy_attachment.node,
    aws_eks_addon.vpc_cni,
    aws_eks_addon.kube_proxy,
    aws_route_table_association.private,
    aws_ec2_instance_state.nat,
  ]
}
