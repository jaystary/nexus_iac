# ECR: one mirror repository per listed image, which make spiegel fills by digest, and paket/ for what this repository
# delivers itself, the host chart and the observability chart. Tags are immutable in both.

locals {
  spiegel = [
    for l in split("\n", file("${path.module}/../spiegel/images.txt")) : trimspace(l)
    if trimspace(l) != "" && !startswith(trimspace(l), "#")
  ]
  # regex fails the plan on a line without tag and digest, so nothing unpinned gets a repository.
  spiegel_repos = toset([for i in local.spiegel : "spiegel/${regex("^([^@]+):[^:/@]+@sha256:[0-9a-f]{64}$", i)[0]}"])
  # The cost ledger's publisher, built from ledger/Dockerfile by hand (tools/ausrollen/ausserhalb-iac.md, Issue #86).
  kosten_abbild = local.kosten ? ["spiegel/nexus-iac/kosten-publisher"] : []
  ecr_repos = setunion(local.spiegel_repos, concat([
    "paket/host-chart",
    "paket/observability",
    # Workspace-layer OCI artifacts built from nexus-workspaces until published to an upstream registry (SPEC 4.9).
    "spiegel/nexus-workspaces/charts/installation",
    "spiegel/nexus-workspaces/charts/boundary",
    "spiegel/nexus-workspaces/workspace-controller",
    # Kernel OCI artifacts built from nexus_v2 until published to an upstream registry (SPEC 4.11, Issue #13).
    "spiegel/nexus-v2/charts/nexus-kernel",
    "spiegel/nexus-v2/kernel-node",
  ], try(local.spec.core, null) != null ? ["spiegel/nexus-workspaces/charts/adapter"] : [], local.kosten_abbild))
  # The base every image and chart reference starts with: the ECR host and the installation's pfad, without a trailing slash.
  registry = trimsuffix("${local.spec.account}.dkr.ecr.${local.spec.region}.amazonaws.com/${local.ecr_praefix}", "/")
}

resource "aws_ecr_repository" "spiegel" {
  for_each             = local.registry_eigen ? local.ecr_repos : toset([])
  name                 = "${local.ecr_praefix}${each.key}"
  image_tag_mutability = "IMMUTABLE"
  # The repositories are the installation's own (pfad), and a line retired from images.txt is an ordinary plan, so no
  # prevent_destroy: a throw-away installation deletes them with their images; for a permanent one AWS refuses to delete a
  # repository that still holds images, until a person deletes them (tools/ausrollen/ausserhalb-iac.md, A1 step 8).
  force_delete = local.endet
  image_scanning_configuration {
    scan_on_push = true
  }
}

# The history limit is spec.ecrHistorie; the rules live in infra/ecr-historie.tftpl.
resource "aws_ecr_lifecycle_policy" "history" {
  for_each   = aws_ecr_repository.spiegel
  repository = each.value.name
  policy     = templatefile("${path.module}/../ecr-historie.tftpl", { spec = local.spec })
}

output "registry" {
  value = local.registry
}
