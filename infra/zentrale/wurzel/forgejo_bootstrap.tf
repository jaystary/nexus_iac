# Stage 1 of the Forgejo bootstrap as a Job (spec 51, E23.321): the AWS identity of the Job forgejo-bootstrap. It may describe and
# fill exactly the containers its cell's input names (infra/forgejo-bau/eingabe/<installation>.json), nothing else and never read a value.
# The containers themselves belong to infra/external-secrets; without forgejoBootstrap in the input nothing here exists.
locals {
  forgejo_bootstrap_datei   = "${path.module}/../../forgejo-bau/eingabe/${local.name}.json"
  forgejo_bootstrap_eingabe = contains(keys(local.eingabe), "forgejoBootstrap") ? file(local.forgejo_bootstrap_datei) : ""
  forgejo_bootstrap_container = local.forgejo_bootstrap_eingabe == "" ? [] : sort(distinct([
    for konto in values(jsondecode(local.forgejo_bootstrap_eingabe).konten) : konto.ablage.name
  ]))
  # The Job's values document; the chart and the Job refuse every field the design does not know.
  forgejo_bootstrap_values = local.forgejo_bootstrap_eingabe == "" ? [] : [yamlencode({ forgejoBootstrap = {
    modus        = local.eingabe.forgejoBootstrap
    installation = local.name
    eingabe      = local.forgejo_bootstrap_eingabe
  } })]
}

resource "aws_iam_role" "forgejo_bootstrap" {
  count                = local.forgejo_bootstrap_eingabe == "" ? 0 : 1
  name                 = "${local.name}-forgejo-bootstrap"
  permissions_boundary = aws_iam_policy.forgejo_bootstrap[0].arn
  assume_role_policy = jsonencode({ Version = "2012-10-17", Statement = [{
    Effect = "Allow", Action = ["sts:AssumeRole", "sts:TagSession"], Principal = { Service = "pods.eks.amazonaws.com" },
    Condition = { StringEquals = {
      "aws:RequestTag/eks-cluster-arn"            = data.aws_eks_cluster.cell.arn
      "aws:RequestTag/kubernetes-namespace"       = "zentrale"
      "aws:RequestTag/kubernetes-service-account" = "forgejo-bootstrap"
    } }
  }] })
  lifecycle {
    precondition {
      condition = jsondecode(local.forgejo_bootstrap_eingabe).installation == local.name && length(local.forgejo_bootstrap_container) > 0 && alltrue([
        for name in local.forgejo_bootstrap_container : can(regex("^fabrik/${local.spec.factory}/${local.name}/[a-z0-9-]+/[a-z0-9-]+$", name))
      ])
      error_message = "infra/forgejo-bau/eingabe/<installation>.json belongs to this cell and names only containers fabrik/<factory>/<installation>/<namespace>/<name>."
    }
  }
}

# Permissions and boundary in one document, as for the other Pod Identity roles. The six characters after the name are the
# random suffix Secrets Manager gives every ARN; no wildcard reaches beyond one name.
resource "aws_iam_policy" "forgejo_bootstrap" {
  count = local.forgejo_bootstrap_eingabe == "" ? 0 : 1
  name  = "${local.name}-forgejo-bootstrap"
  policy = jsonencode({ Version = "2012-10-17", Statement = [{
    Sid      = "PutOwnTokens", Effect = "Allow", Action = ["secretsmanager:DescribeSecret", "secretsmanager:PutSecretValue"],
    Resource = [for name in local.forgejo_bootstrap_container : "arn:aws:secretsmanager:${local.spec.region}:${local.spec.account}:secret:${name}-??????"]
  }] })
}

resource "aws_iam_role_policy_attachment" "forgejo_bootstrap" {
  count      = local.forgejo_bootstrap_eingabe == "" ? 0 : 1
  role       = aws_iam_role.forgejo_bootstrap[0].name
  policy_arn = aws_iam_policy.forgejo_bootstrap[0].arn
}

# Before the release: the Pod Identity webhook gives the Job its credentials only if the association exists when the pod starts.
resource "aws_eks_pod_identity_association" "forgejo_bootstrap" {
  count           = local.forgejo_bootstrap_eingabe == "" ? 0 : 1
  cluster_name    = data.aws_eks_cluster.cell.name
  namespace       = "zentrale"
  service_account = "forgejo-bootstrap"
  role_arn        = aws_iam_role.forgejo_bootstrap[0].arn
  depends_on      = [aws_iam_role_policy_attachment.forgejo_bootstrap]
}
