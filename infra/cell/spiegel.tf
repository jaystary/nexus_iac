# ECR mirror (spec 05 Schritt 3): one repository per listed image; make spiegel copies the pinned digests.

locals {
  spiegel = [
    for l in split("\n", file("${path.module}/../spiegel/images.txt")) : trimspace(l)
    if trimspace(l) != "" && !startswith(trimspace(l), "#")
  ]
  # regex fails the plan on a line without tag and digest, so nothing unpinned gets a repository.
  spiegel_repos = toset([for i in local.spiegel : "spiegel/${regex("^([^@]+):[^:/@]+@sha256:[0-9a-f]{64}$", i)[0]}"])
  registry      = "${local.spec.account}.dkr.ecr.${local.spec.region}.amazonaws.com"
}

resource "aws_ecr_repository" "spiegel" {
  for_each             = local.registry_eigen ? local.spiegel_repos : toset([])
  name                 = "${local.ecr_praefix}${each.key}"
  image_tag_mutability = "IMMUTABLE"
  # Shared mirrors remain in the state of the Cell that owns the registry; other Cells never manage them.
  force_delete = true
  image_scanning_configuration {
    scan_on_push = true
  }
}

output "registry" {
  value = local.registry
}
