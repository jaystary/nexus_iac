# Snapshots of the EBS volumes of Forgejo and PostgreSQL, which the Zentrale's first run makes.
include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

dependencies {
  paths = ["../cell", "../zentrale/wurzel"]
}

inputs = {
  installation = include.root.locals.installation
  endet        = include.root.locals.endet
}

# The teardown never deletes a KMS key nor schedules its deletion (decision of the owner): it stays with its state entry.
terraform {
  extra_arguments "kms" {
    commands  = ["plan", "destroy"]
    arguments = include.root.locals.zerstoeren ? ["-exclude=aws_kms_key.sicherung"] : []
  }
}

# Lifts prevent_destroy of these resources only while a throw-away Cell is torn down (root.hcl, abbau).
generate "abbau" {
  path      = "abbau_override.tf"
  if_exists = "overwrite_terragrunt"
  contents  = <<-EOF
    resource "aws_s3_bucket" "sicherung" {
      lifecycle {
        prevent_destroy = ${!include.root.locals.abbau}
      }
    }
  EOF
}
