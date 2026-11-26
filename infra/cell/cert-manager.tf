# The private API endpoint is unreachable for a Helm provider at apply time; the EKS community add-on needs only the AWS API.
resource "aws_eks_addon" "cert_manager" {
  cluster_name                = aws_eks_cluster.cell.name
  addon_name                  = "cert-manager"
  addon_version               = local.addons.certManager
  resolve_conflicts_on_create = "OVERWRITE"
  # the add-on schema has no global.commonLabels; every component takes podLabels
  configuration_values = jsonencode({
    podLabels    = local.bootstrap_pod_labels
    nodeSelector = local.basis
    cainjector   = { podLabels = local.bootstrap_pod_labels, nodeSelector = local.basis }
    webhook      = { podLabels = local.bootstrap_pod_labels, nodeSelector = local.basis }
  })
  depends_on = [aws_eks_node_group.system]
}
