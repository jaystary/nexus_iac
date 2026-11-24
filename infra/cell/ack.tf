# E-76 Punkt 3: ACK as EKS Capability; AWS runs the controllers, so the private endpoint and node capacity do not matter.
# The role carries no policy: ACK cannot create AWS resources yet, so RETAIN on delete leaves nothing behind.
resource "aws_iam_role" "ack" {
  name = "${local.name}-ack-capability"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = ["sts:AssumeRole", "sts:TagSession"]
      Principal = { Service = "capabilities.eks.amazonaws.com" }
    }]
  })
  lifecycle {
    enabled = local.disposable_installation
  }
}

# shortcut: AWS manages the controller versions of a capability, nothing to pin by digest; revisit if E-76 Punkt 10 must cover capabilities.
resource "aws_eks_capability" "ack" {
  cluster_name              = aws_eks_cluster.cell.name
  capability_name           = "ack"
  type                      = "ACK"
  role_arn                  = aws_iam_role.ack.arn
  delete_propagation_policy = "RETAIN"
  lifecycle {
    # shortcut: Spec 46 Paket A runs only on the rebuild Cell; the pilot gets ACK with its rebuild from the repository.
    enabled = local.disposable_installation
  }
}
