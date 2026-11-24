# The private API endpoint is unreachable for a Helm provider at apply time; the EKS community add-on needs only the AWS API.
resource "aws_eks_addon" "cert_manager" {
  cluster_name = aws_eks_cluster.cell.name
  addon_name   = "cert-manager"
  # default build for Kubernetes 1.37 (describe-addon-versions, 07.11.2026); upstream v1.21.3 released 23.10.2026
  addon_version               = "v1.21.3-eksbuild.1"
  resolve_conflicts_on_create = "OVERWRITE"
  # the add-on schema has no global.commonLabels; every component takes podLabels
  configuration_values = jsonencode({
    podLabels  = local.bootstrap_pod_labels
    cainjector = { podLabels = local.bootstrap_pod_labels }
    webhook    = { podLabels = local.bootstrap_pod_labels }
  })
  depends_on = [aws_eks_node_group.system]
  lifecycle {
    # A Cell whose Zentrale comes before Forgejo (spec.grundlageVorForgejo, E23.342) and the rebuild probe own the add-on;
    # shortcut: Cell01 keeps its Application from blaupause/cells/; move it here when the pilot is rebuilt from the repository.
    enabled = local.disposable_installation || local.grundlage_vor_forgejo
  }
}
