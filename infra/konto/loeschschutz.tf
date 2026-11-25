# Only in an account of ours (local.eigen). Deletion protection by AWS itself for every permanent Cell of the account (owner order 18.11.2026): an explicit
# deny on destructive actions against the objects of such a Cell, attached to the admin identities of the Cell manifests.
# prevent_destroy guards one root's plan only; this deny holds against every root, wrapper, script and console call of those
# identities. Lifting it for one Cell is spec.loeschschutzAufgehoben in the account file and a deliberate apply (README).
locals {
  # The Cell manifests beside infra/konten, the same place infra/konten/check.py reads the kontoweiteInstallation from.
  zellen_pfad    = "${dirname(var.konto_datei)}/../installationen"
  installationen = [for datei in sort(fileset(local.zellen_pfad, "*.yaml")) : yamldecode(file("${local.zellen_pfad}/${datei}"))]
  konto_zellen   = [for installation in local.installationen : installation if try(installation.spec.account, null) == local.konto.metadata.name]
  dauerhaft      = [for installation in local.konto_zellen : installation.metadata.name if try(installation.spec.lebensdauer, null) == "dauerhaft"]
  aufgehoben     = try(local.konto.spec.loeschschutzAufgehoben, [])
  geschuetzt     = sort(setsubtract(local.dauerhaft, local.aufgehoben))

  # Every identity that rolls out or tears down a Cell of this account; tofu, the wrappers and the runner run as one of them.
  admins      = distinct(flatten([for installation in local.konto_zellen : try(installation.spec.zugang.admins, [])]))
  admin_user  = toset([for arn in local.admins : reverse(split("/", arn))[0] if startswith(arn, "arn:aws:iam::${local.konto.metadata.name}:user/")])
  admin_rolle = toset([for arn in local.admins : reverse(split("/", arn))[0] if startswith(arn, "arn:aws:iam::${local.konto.metadata.name}:role/")])

  # Every destructive action of the listed services on a resource type that carries aws:ResourceTag (Service Authorization
  # Reference). kms:DeleteAlias is checked on the alias and on its key; the key's tag decides.
  loeschaktionen = [
    "ec2:TerminateInstances", "ec2:DeleteVolume", "ec2:DeleteSnapshot", "ec2:DeleteVpc", "ec2:DeleteSubnet", "ec2:DeleteSecurityGroup",
    "ec2:DeleteNatGateway", "ec2:DeleteInternetGateway", "ec2:DeleteRouteTable", "ec2:DeleteLaunchTemplate", "ec2:DeleteVpcEndpoints",
    "eks:DeleteCluster", "eks:DeleteNodegroup", "eks:DeleteAddon", "eks:DeleteAccessEntry", "eks:DisassociateAccessPolicy",
    "eks:DeletePodIdentityAssociation",
    "rds:DeleteDBInstance", "rds:DeleteDBCluster", "rds:DeleteDBSnapshot",
    "elasticfilesystem:DeleteFileSystem", "elasticfilesystem:DeleteMountTarget",
    "secretsmanager:DeleteSecret",
    "kms:ScheduleKeyDeletion", "kms:DisableKey", "kms:DeleteAlias",
    "iam:DeleteRole", "iam:DeletePolicy", "iam:DeleteRolePolicy", "iam:DetachRolePolicy", "iam:DeleteInstanceProfile",
    "iam:DeleteOpenIDConnectProvider",
    "dynamodb:DeleteTable",
    "ecr:DeleteRepository",
    "logs:DeleteLogGroup",
  ]
}

resource "aws_iam_policy" "loeschschutz" {
  name        = "loeschschutz-dauerhafte-cells"
  description = "Denies deleting objects of the permanent Cells of this account and the state bucket (infra/konto, E23.321)."
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat(length(local.geschuetzt) > 0 ? [{
      Sid      = "ObjekteDauerhafterCells"
      Effect   = "Deny"
      Action   = local.loeschaktionen
      Resource = "*"
      Condition = {
        StringEquals = { "aws:ResourceTag/fabrik.example.org/installation" = local.geschuetzt }
        # Objects their own root removes as routine stay removable: the build workers of every round (infra/build tags
        # them build-run), probe roots torn down after their drill (agent *-probe) and the session roles of one model
        # window (infra/gateways/aws).
        Null          = { "aws:ResourceTag/fabrik.example.org/build-run" = "true" }
        StringNotLike = { "aws:ResourceTag/fabrik.example.org/agent" = ["*-probe", "model-agentgateway"] }
      }
      }] : [], [{
      # A general purpose bucket evaluates tag conditions only with ABAC switched on per bucket, which its own root would
      # have to write; the bucket names of a Cell start with its name instead (infra/cell, saat, hold, fragen, build, ...).
      Sid      = "BucketsDauerhafterCells"
      Effect   = "Deny"
      Action   = ["s3:DeleteBucket", "s3:DeleteBucketPolicy"]
      Resource = concat([aws_s3_bucket.state.arn], [for name in local.geschuetzt : "arn:aws:s3:::${name}-*"])
    }])
  })
  lifecycle {
    enabled         = local.eigen
    prevent_destroy = true
    precondition {
      condition     = alltrue([for name in local.aufgehoben : contains(local.dauerhaft, name)])
      error_message = "spec.loeschschutzAufgehoben may name only permanent Cells (lebensdauer dauerhaft) of this account in infra/installationen."
    }
  }
}

# Never the root user: it is no admin of a manifest (installation.schema.json) and an identity policy does not bind it.
resource "aws_iam_user_policy_attachment" "loeschschutz" {
  for_each   = local.eigen ? local.admin_user : toset([])
  user       = each.key
  policy_arn = aws_iam_policy.loeschschutz.arn
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_iam_role_policy_attachment" "loeschschutz" {
  for_each   = local.eigen ? local.admin_rolle : toset([])
  role       = each.key
  policy_arn = aws_iam_policy.loeschschutz.arn
  lifecycle {
    prevent_destroy = true
  }
}
