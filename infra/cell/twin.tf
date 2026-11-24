# Twin identity (Spec 11 "Twin-Identität", E23.324, design in Spec 46 3.8.2): one role per Twin the manifest declares
# (spec.twins), assumable only by the Twin's Gate stellwerk/gate-service-<t> and the Job fab-<t>/twin-erzeugen that creates it
# and signs its Charter, allowed exactly the table of Spec 46 3.8.2: sign with the test root (pruefwurzel.tf), the Gate's own
# prefixes in the evidence bucket, and read the Factory's evidence and the CI evidence. Only this file sets the tag
# fabrik.example.org/twin. Every resource is for_each over the declared list, so a Cell without one (Cell 01) plans nothing
# here; a disposable Cell has no test root and so none. Trust and policy are inline jsonencode, so twin.tftest.hcl sees the
# real form and twin.tftest.hcl the planned one. Both name ARNs known only after the Cell's first
# apply: declare a Twin after it.

# shortcut: tofu test cannot swap the manifest of its workspace, so this stands in for spec.twins in tests only and the plan
# guard reads the manifest, never this; drop it once tofu test can swap a manifest per run.
variable "twins_override" {
  description = "Tests only: replaces spec.twins of the Cell manifest; null reads the manifest."
  type        = list(string)
  default     = null
  validation {
    condition     = var.twins_override == null || can([for t in var.twins_override : regex("^[a-z][a-z0-9]{0,17}$", t)])
    error_message = "Every Twin is a name without hyphen of at most 18 characters, as spec.twins in infra/installationen/installation.schema.json."
  }
}

locals {
  twins = toset(local.disposable_installation ? [] : var.twins_override != null ? var.twins_override : try(local.spec.twins, []))
  # Who assumes the role of <t>: the Gate runs in stellwerk like that of every further Factory, the Job in fab-<t>.
  twin_bindings = merge([for t in local.twins : {
    "${t}/gate-service"  = { twin = t, namespace = "stellwerk", service_account = "gate-service-${t}" }
    "${t}/twin-erzeugen" = { twin = t, namespace = "fab-${t}", service_account = "twin-erzeugen" }
  }]...)
}

# The name is account-wide, so it carries the Cell.
resource "aws_iam_role" "twin" {
  for_each = local.twins
  name     = "${local.name}-twin-${each.key}"
  tags     = { "fabrik.example.org/twin" = each.key }
  # One statement per pair: one statement with two lists would let the pairs cross.
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [for k in ["gate-service", "twin-erzeugen"] : {
      Effect    = "Allow"
      Principal = { Service = "pods.eks.amazonaws.com" }
      Action    = ["sts:AssumeRole", "sts:TagSession"]
      Condition = {
        StringEquals = {
          "aws:RequestTag/eks-cluster-arn"            = aws_eks_cluster.cell.arn
          "aws:RequestTag/kubernetes-namespace"       = local.twin_bindings["${each.key}/${k}"].namespace
          "aws:RequestTag/kubernetes-service-account" = local.twin_bindings["${each.key}/${k}"].service_account
        }
      }
    }]
  })
}

# The S3 statements are those of evidence_writer_permissions (evidence.tf) with the prefix <t>, plus evidenz/<f>/ read only.
resource "aws_iam_role_policy" "twin" {
  for_each = local.twins
  name     = "pruefwurzel"
  role     = aws_iam_role.twin[each.key].name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = ["kms:Sign", "kms:GetPublicKey"], Resource = aws_kms_key.pruefwurzel.arn },
      { Effect = "Allow", Action = ["s3:ListBucket"], Resource = local.installation_evidence_bucket.arn,
      Condition = { StringEquals = { "s3:prefix" = "evidenz/${each.key}/" } } },
      { Effect = "Allow", Action = ["s3:GetObject"], Resource = "${local.installation_evidence_bucket.arn}/evidenz/${each.key}/*" },
      { Effect = "Allow", Action = ["s3:PutObject"], Resource = "${local.installation_evidence_bucket.arn}/evidenz/${each.key}/*",
      Condition = { StringEquals = { "s3:if-none-match" = "*" } } },
      { Effect = "Allow", Action = ["s3:ListBucket"], Resource = local.installation_evidence_bucket.arn,
      Condition = { StringLike = { "s3:prefix" = "antraege/${each.key}/*" } } },
      { Effect = "Allow", Action = ["s3:GetObject"], Resource = "${local.installation_evidence_bucket.arn}/antraege/${each.key}/*" },
      { Effect = "Allow", Action = ["s3:ListBucket"], Resource = local.installation_evidence_bucket.arn,
      Condition = { StringEquals = { "s3:prefix" = "evidenz/${local.spec.factory}/" } } },
      { Effect = "Allow", Action = ["s3:GetObject"], Resource = "${local.installation_evidence_bucket.arn}/evidenz/${local.spec.factory}/*" },
      { Effect = "Allow", Action = ["s3:ListBucket"], Resource = local.ci_evidence_bucket_arn,
      Condition = { StringLike = { "s3:prefix" = "nachweise/*" } } },
      { Effect = "Allow", Action = ["s3:GetObject"], Resource = "${local.ci_evidence_bucket_arn}/nachweise/*" },
    ]
  })
}

resource "aws_eks_pod_identity_association" "twin" {
  for_each        = local.twin_bindings
  cluster_name    = aws_eks_cluster.cell.name
  namespace       = each.value.namespace
  service_account = each.value.service_account
  role_arn        = aws_iam_role.twin[each.value.twin].arn

  depends_on = [aws_iam_role_policy.twin]
}
