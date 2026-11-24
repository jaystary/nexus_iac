# Bootstrap artifacts are reproducible from Git; signing keys retain their verification identity.
resource "aws_ecr_repository" "zentrale_bootstrap" {
  name                 = "${local.ecr_praefix}eigenbau/zentrale-bootstrap"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = true

  image_scanning_configuration {
    scan_on_push = true
  }
  lifecycle {
    enabled = local.registry_eigen
  }
}

# Artifact preparation must not require creating the protected SPIRE root infrastructure.
resource "aws_ecr_repository" "spire_bootstrap" {
  name                 = "${local.ecr_praefix}eigenbau/spire-bootstrap"
  image_tag_mutability = "IMMUTABLE"

  image_scanning_configuration {
    scan_on_push = true
  }
  lifecycle {
    enabled = local.registry_eigen
  }
}

resource "aws_ecr_repository" "factory_operator" {
  name                 = "${local.ecr_praefix}eigenbau/factory-operator"
  image_tag_mutability = "IMMUTABLE"

  image_scanning_configuration {
    scan_on_push = true
  }
  lifecycle {
    enabled = local.registry_eigen
  }
}

resource "aws_ecr_repository" "scad_observer" {
  name                 = "${local.ecr_praefix}eigenbau/scad-observer"
  image_tag_mutability = "IMMUTABLE"

  image_scanning_configuration {
    scan_on_push = true
  }
  lifecycle {
    enabled = local.registry_eigen
  }
}

resource "aws_ecr_repository" "agent_api" {
  name                 = "${local.ecr_praefix}eigenbau/agent-api"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = false

  image_scanning_configuration {
    scan_on_push = true
  }
  lifecycle {
    enabled = local.registry_eigen
  }
}

resource "aws_ecr_repository" "pi_harness" {
  name                 = "${local.ecr_praefix}eigenbau/pi"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = false

  image_scanning_configuration {
    scan_on_push = true
  }
  lifecycle {
    enabled = local.registry_eigen
  }
}

resource "aws_ecr_repository" "agent_controller" {
  name                 = "${local.ecr_praefix}eigenbau/agent-controller"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = false

  image_scanning_configuration {
    scan_on_push = true
  }
  lifecycle {
    enabled = local.registry_eigen
  }
}

resource "aws_ecr_repository" "token_broker" {
  name                 = "${local.ecr_praefix}eigenbau/token-broker"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = false

  image_scanning_configuration {
    scan_on_push = true
  }
  lifecycle {
    enabled = local.registry_eigen
  }
}

resource "aws_ecr_repository" "hookd" {
  name                 = "${local.ecr_praefix}eigenbau/hookd"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = false

  image_scanning_configuration {
    scan_on_push = true
  }
  lifecycle {
    enabled = local.registry_eigen
  }
}

resource "aws_ecr_repository" "risk_classifier" {
  name                 = "${local.ecr_praefix}eigenbau/risk-classifier"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = false

  image_scanning_configuration {
    scan_on_push = true
  }
  lifecycle {
    enabled = local.registry_eigen
  }
}

resource "aws_ecr_repository" "gate_service" {
  name                 = "${local.ecr_praefix}eigenbau/gate-service"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = false

  image_scanning_configuration {
    scan_on_push = true
  }
  lifecycle {
    enabled = local.registry_eigen
  }
}

resource "aws_ecr_repository" "referenz_api" {
  name                 = "${local.ecr_praefix}eigenbau/referenz-api"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = false

  image_scanning_configuration {
    scan_on_push = true
  }
  lifecycle {
    enabled = local.registry_eigen
  }
}

# Only the permanent shared owner manages fixed M2 delivery repositories.
resource "aws_ecr_repository" "m2_service" {
  for_each             = local.registry_eigen ? toset(["lease-service", "hold-queue", "judge-service", "digest-generator", "mock-factory", "fuseki", "context-store", "forge-bridge", "management-plane", "dokument-leser"]) : toset([])
  name                 = "${local.ecr_praefix}eigenbau/${each.key}"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = false

  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_ecr_repository" "bau" {
  for_each             = local.registry_eigen ? toset(local.spec.registry.bauRepositories) : toset([])
  name                 = "${local.ecr_praefix}eigenbau/${each.key}"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = false

  image_scanning_configuration {
    scan_on_push = true
  }
}

# shortcut: tofu test cannot swap the manifest of its workspace, so this stands in for spec.registry.extraServiceRepositories
# in tests only; null reads the manifest (Spec 63).
variable "extra_service_repositories_override" {
  description = "Tests only: replaces spec.registry.extraServiceRepositories of the Cell manifest; null reads the manifest. Effect: plans immutable scanned eigenbau/<name> ECR repositories with history policies for registry.art eigen only. Changeable: any time."
  type        = list(string)
  default     = null
  validation {
    condition     = var.extra_service_repositories_override == null || can([for r in var.extra_service_repositories_override : regex("^[a-z0-9]+([._-][a-z0-9]+)*$", r)])
    error_message = "Every extra service repository name must match spec.registry.extraServiceRepositories in infra/installationen/installation.schema.json."
  }
}

# Opt-in extra service repositories declared in spec.registry.extraServiceRepositories (Spec 63, e.g. cap-runner);
# empty on Cell 01 so zero resources or root outputs change there.
resource "aws_ecr_repository" "extra_service" {
  for_each             = local.extra_service_repositories
  name                 = "${local.ecr_praefix}eigenbau/${each.key}"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = false

  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_ecr_repository" "synthetic_legacy" {
  for_each             = local.registry_eigen ? toset(["synthetic-legacy"]) : toset([])
  name                 = "${local.ecr_praefix}mocks/${each.key}"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = false

  image_scanning_configuration {
    scan_on_push = true
  }
}

locals {
  extra_service_repositories = local.registry_eigen ? toset(
    var.extra_service_repositories_override != null ? var.extra_service_repositories_override : try(local.spec.registry.extraServiceRepositories, [])
  ) : toset([])
  # Every eigenbau/*, spiegel/* and mocks/* repository; names come from the resources so each policy waits for its repository.
  ecr_lifecycle_repositories = local.registry_eigen ? toset(concat(
    [
      aws_ecr_repository.zentrale_bootstrap.name, aws_ecr_repository.spire_bootstrap.name,
      aws_ecr_repository.factory_operator.name, aws_ecr_repository.scad_observer.name,
      aws_ecr_repository.agent_api.name, aws_ecr_repository.pi_harness.name,
      aws_ecr_repository.agent_controller.name, aws_ecr_repository.token_broker.name,
      aws_ecr_repository.hookd.name, aws_ecr_repository.risk_classifier.name,
      aws_ecr_repository.gate_service.name, aws_ecr_repository.referenz_api.name,
    ],
    [for r in aws_ecr_repository.m2_service : r.name],
    [for r in aws_ecr_repository.bau : r.name],
    [for r in aws_ecr_repository.extra_service : r.name],
    [for r in aws_ecr_repository.spiegel : r.name],
    [for r in aws_ecr_repository.synthetic_legacy : r.name],
  )) : toset([])
}

# Owner decisions 06.11. and 11.11.2026 (Spec 11, ECR-Historie): the rules live in infra/ecr-historie.tftpl, shared with every root
# that declares such a repository; the history limit is spec.ecrHistorie of the Cell manifest.
# shortcut: keep-running-* is set by hand before an apply (Spec 11, ECR-Historie); deploys should tag what they roll out once they pin long-lived digests.
resource "aws_ecr_lifecycle_policy" "history" {
  for_each   = local.ecr_lifecycle_repositories
  repository = each.key
  policy     = templatefile("${path.module}/../ecr-historie.tftpl", { spec = local.spec })
}

data "aws_iam_policy_document" "artifact_key" {
  statement {
    sid       = "EnableAccountIAMPermissions"
    actions   = ["kms:*"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${local.spec.account}:root"]
    }
  }
  # KeinTwin (Spec 11 "Prüfwurzel der Cell"): an identity that carries the Twin tag never signs with a production key; it
  # signs with the test root of the Cell alone (pruefwurzel.tf).
  statement {
    sid       = "KeinTwin"
    effect    = "Deny"
    actions   = ["kms:Sign"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["*"]
    }
    condition {
      test     = "Null"
      variable = "aws:PrincipalTag/fabrik.example.org/twin"
      values   = ["false"]
    }
  }
}

resource "aws_kms_key" "artifacts" {
  description              = "Artifact signing for ${local.name}"
  key_usage                = "SIGN_VERIFY"
  customer_master_key_spec = "ECC_NIST_P256"
  policy                   = data.aws_iam_policy_document.artifact_key.json

  lifecycle {
    enabled         = local.owns_shared_resources
    prevent_destroy = true
  }
}

output "artifact_key_arn" {
  value = local.owns_shared_resources ? aws_kms_key.artifacts.arn : null
}

output "spire_bootstrap_repository" {
  value = local.registry_eigen ? aws_ecr_repository.spire_bootstrap.repository_url : null
}

output "factory_operator_repository" {
  value = local.registry_eigen ? aws_ecr_repository.factory_operator.repository_url : null
}

output "reference_api_repository" {
  value = local.registry_eigen ? aws_ecr_repository.referenz_api.repository_url : null
}

output "m1_service_repositories" {
  value = local.registry_eigen ? {
    "agent-controller" = aws_ecr_repository.agent_controller.repository_url
    "token-broker"     = aws_ecr_repository.token_broker.repository_url
    "hookd"            = aws_ecr_repository.hookd.repository_url
    "risk-classifier"  = aws_ecr_repository.risk_classifier.repository_url
    "gate-service"     = aws_ecr_repository.gate_service.repository_url
  } : {}
}

output "m2_service_repositories" {
  value = { for name, repository in aws_ecr_repository.m2_service : name => repository.repository_url }
}
