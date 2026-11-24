include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

dependencies {
  paths = ["../../cell"]
}

# local.seeder of main.tf: spec.spireSchluessel, default disk, a rebuild probe takes its owner's.
locals {
  spec = include.root.locals.manifest.spec
  seeder = "seeder" == try(local.spec.spireSchluessel, can(local.spec.wiederaufbauVon) ? try(
    yamldecode(file("${get_repo_root()}/infra/installationen/${local.spec.wiederaufbauVon}.yaml")).spec.spireSchluessel, "disk"
  ) : "disk")
}

inputs = {
  endet = include.root.locals.endet
}

# The teardown never deletes a KMS key nor schedules its deletion (decision of the owner): it stays with its state entry.
terraform {
  extra_arguments "kms" {
    commands  = ["plan", "destroy"]
    arguments = include.root.locals.zerstoeren ? ["-exclude=aws_kms_key.secrets"] : []
  }
}

# Lifts prevent_destroy of these resources only while a throw-away Cell is torn down (root.hcl, abbau), and in a Cell whose
# SPIRE keys are not seeded (spec.spireSchluessel disk): it has no root secrets, and the empty ones of an earlier seeder plan go.
generate "abbau" {
  path      = "abbau_override.tf"
  if_exists = "overwrite_terragrunt"
  contents  = <<-EOF
    resource "aws_secretsmanager_secret" "root" {
      lifecycle {
        prevent_destroy = ${!include.root.locals.abbau && local.seeder}
      }
    }
  EOF
}
