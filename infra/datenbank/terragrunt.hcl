# Unit of the database root. The instance lies in the installation's network: applied after infra/cell and
# infra/cell-addons (the order cell, cell-addons, datenbank, zentrale/wurzel, zentrale/keycloak), destroyed before them,
# because the subnet group holds the VPC.
include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

dependencies {
  paths = ["../cell", "../cell-addons"]
}

# Lifts prevent_destroy of the instance and kernel blob bucket only while a throw-away installation is torn down
# (root.hcl, abbau); any other plan that would replace or remove either stops.
generate "abbau" {
  path      = "abbau_override.tf"
  if_exists = "overwrite_terragrunt"
  contents  = <<-EOF
    resource "aws_db_instance" "zentrale" {
      lifecycle {
        prevent_destroy = ${!include.root.locals.abbau}
      }
    }
    resource "aws_s3_bucket" "kern_blobs" {
      lifecycle {
        prevent_destroy = ${!include.root.locals.abbau}
      }
    }
  EOF
}

# The teardown never deletes a KMS key nor schedules its deletion (decision of the owner): it stays with its state entry.
terraform {
  extra_arguments "kms" {
    commands  = ["plan", "apply", "destroy"]
    arguments = include.root.locals.zerstoeren ? ["-exclude=aws_kms_key.kern_signer"] : []
  }
}

inputs = {
  installation = include.root.locals.installation
  endet        = include.root.locals.endet
}
