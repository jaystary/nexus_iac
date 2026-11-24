terraform {
  required_version = ">= 1.11.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.69.1"
    }
  }
  # State in the cell state bucket; only the bucket comes from `tofu init -backend-config=bucket=…`, so no account number lives here.
  backend "s3" {
    key                  = "spire-aws.tfstate"
    workspace_key_prefix = "installations"
    region               = "eu-central-1"
    encrypt              = true
    use_lockfile         = true
  }
}

# The workspace is the Cell; account, region, factory and trust domain come from its manifest (Spec 46 Paket A), no literals.
variable "endet" {
  type        = bool
  nullable    = false
  description = "true for a throw-away Cell (spec 11, \"Abbau einer Cell\"): the roll-out runner passes the one decision of infra/installationen/check.py (ende_grund). Its secrets then go without recovery window, so the teardown leaves no name pending (review 18.11., L7); Cell 01 passes false and keeps it."
}

locals {
  manifest  = yamldecode(file("${path.module}/../../installationen/${terraform.workspace}.yaml"))
  spec      = local.manifest.spec
  account   = local.spec.account
  region    = local.spec.region
  cluster   = local.manifest.metadata.name
  permanent = !contains(keys(local.spec), "wiederaufbauVon")
  # A disposable Cell rebuilds its owner and keeps the owner's trust domain (spec 10, Root-Bindung je Cell).
  trust = local.permanent ? local.spec.trustDomain : yamldecode(file("${path.module}/../../installationen/${local.spec.wiederaufbauVon}.yaml")).spec.trustDomain
  # A permanent Cell names its secrets by its prefix (infra/installationen/namen.json, spec 11): Cell 01 (praefix pilot) keeps
  # the names and generation its root already wrote, a further Cell of the same Factory and type gets its own.
  # A disposable Cell has no prefix and shares the account, so its own Cell name keeps the two roots off one object.
  namen      = { for k, v in jsondecode(file("${path.module}/../../installationen/namen.json")) : k => replace(v, "<praefix>", try(local.spec.namen.praefix, "")) }
  scope      = local.permanent ? "${local.namen.spireWurzel}/${local.trust}" : "fabrik/${local.spec.factory}/${local.cluster}/${local.trust}"
  generation = uuidv5("dns", local.permanent ? "${local.trust}:${local.spec.namen.praefix}/t-1101-spire:root-v1" : "${local.trust}:${local.spec.factory}/${local.cluster}/t-1101-spire:root-v1")
  tags = merge(yamldecode(templatefile("${path.module}/../../tags.yaml", { eigner = "installation.${local.cluster}" })), {
    "fabrik.example.org/installation"    = local.cluster
    "fabrik.example.org/factory"         = local.spec.factory
    "fabrik.example.org/stream"          = "plattform"
    "fabrik.example.org/task"            = "t-1101-spire"
    "fabrik.example.org/agent"           = "bootstrap"
    "fabrik.example.org/trust-domain"    = local.trust
    "fabrik.example.org/root-generation" = local.generation
  })
  # spec.spireSchluessel (installation.schema.json, default disk; a rebuild probe takes its owner's): "disk" keeps every CA and JWT
  # key in a file on the server's encrypted volume, so this root creates nothing for it; "seeder" is Cell 01's root, seeded
  # once into Secrets Manager (Spec 51 Grundsatz 6).
  seeder = "seeder" == try(local.spec.spireSchluessel, local.permanent ? "disk" : try(yamldecode(file("${path.module}/../../installationen/${local.spec.wiederaufbauVon}.yaml")).spec.spireSchluessel, "disk"))
  secret_services = {
    server = {
      account = "spire-server"
      secrets = ["secretsmanager:DescribeSecret", "secretsmanager:ListSecretVersionIds", "secretsmanager:GetSecretValue"]
      kms     = ["kms:Decrypt"]
    }
    bootstrap = {
      account = "spire-root-bootstrap"
      secrets = ["secretsmanager:DescribeSecret", "secretsmanager:ListSecretVersionIds", "secretsmanager:GetSecretValue", "secretsmanager:PutSecretValue"]
      kms     = ["kms:Decrypt", "kms:GenerateDataKey"]
    }
  }
  services = local.seeder ? local.secret_services : {}
}

provider "aws" {
  region              = local.region
  allowed_account_ids = [local.account]
  default_tags { tags = local.tags }
}

# Only for the seeder. A KMS key is never deleted and keeps its state entry (decision of the owner), so a Cell that once had
# it keeps it, and its plan in mode disk stops at prevent_destroy.
resource "aws_kms_key" "secrets" {
  description             = "SPIRE root secrets for ${local.cluster}; separate from EBS and artifacts"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "EnableAccountIAMPermissions"
      Effect    = "Allow"
      Principal = { AWS = "arn:aws:iam::${local.account}:root" }
      Action    = "kms:*"
      Resource  = "*"
    }]
  })
  lifecycle {
    enabled         = local.seeder
    prevent_destroy = true
  }
}

resource "aws_secretsmanager_secret" "root" {
  for_each                = toset(local.seeder ? ["cert", "key"] : [])
  name                    = "${local.scope}/root-${each.key}"
  description             = "SPIRE root ${each.key}; generated only inside the trusted bootstrap Pod"
  kms_key_id              = aws_kms_key.secrets.arn
  recovery_window_in_days = var.endet ? 0 : 30
  lifecycle { prevent_destroy = true }
}

resource "aws_iam_policy" "authority" {
  for_each = local.services
  name     = "${local.cluster}-spire-${each.key}-boundary"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = each.value.secrets
        Resource = [for secret in aws_secretsmanager_secret.root : secret.arn]
        Condition = { StringEquals = {
          "aws:RequestedRegion" = local.region
        } }
      },
      {
        Effect   = "Allow"
        Action   = each.value.kms
        Resource = aws_kms_key.secrets.arn
        Condition = { StringEquals = {
          "aws:RequestedRegion"             = local.region
          "kms:ViaService"                  = "secretsmanager.${local.region}.amazonaws.com"
          "kms:EncryptionContext:SecretARN" = [for secret in aws_secretsmanager_secret.root : secret.arn]
        } }
      }
    ]
  })
}

resource "aws_iam_role" "authority" {
  for_each             = local.services
  name                 = "${local.cluster}-spire-${each.key}"
  permissions_boundary = aws_iam_policy.authority[each.key].arn
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "pods.eks.amazonaws.com" }
      Action    = ["sts:AssumeRole", "sts:TagSession"]
      Condition = { StringEquals = {
        "aws:RequestTag/eks-cluster-arn"            = "arn:aws:eks:${local.region}:${local.account}:cluster/${local.cluster}"
        "aws:RequestTag/kubernetes-namespace"       = "spire"
        "aws:RequestTag/kubernetes-service-account" = each.value.account
      } }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "authority" {
  for_each   = local.services
  role       = aws_iam_role.authority[each.key].name
  policy_arn = aws_iam_policy.authority[each.key].arn
}

resource "aws_eks_pod_identity_association" "authority" {
  for_each        = local.services
  cluster_name    = local.cluster
  namespace       = "spire"
  service_account = each.value.account
  role_arn        = aws_iam_role.authority[each.key].arn
}

# What the Cell's chart values take (blaupause/cell-host, cell.spireSchluessel): the resolved mode.
output "spire_server" {
  value = {
    schluessel = local.seeder ? "seeder" : "disk"
  }
  # On the output, as mode disk has no resource to carry them.
  precondition {
    condition     = local.cluster == terraform.workspace
    error_message = "The workspace must be the Cell its manifest names."
  }
  # A hand-typed -var endet=true never lowers a permanent Cell or a rebuild probe (review 18.11., L1, N2 a, L7); the runner passes ende_grund.
  precondition {
    condition     = !var.endet || (local.spec.lebensdauer != "dauerhaft" && !contains(keys(local.spec), "wiederaufbauVon"))
    error_message = "endet is true only for a throw-away Cell; this Cell's manifest says lebensdauer: dauerhaft or wiederaufbauVon (a rebuild probe ends by infra/cell.sh)."
  }
}

# Only the seeder has root secrets to hand on.
output "runtime_config" {
  value = !local.seeder ? {} : {
    ROOT_CERT_ARN   = aws_secretsmanager_secret.root["cert"].arn
    ROOT_KEY_ARN    = aws_secretsmanager_secret.root["key"].arn
    ROOT_KMS_ARN    = aws_kms_key.secrets.arn
    ROOT_GENERATION = local.generation
  }
}
