# Unit of the database root. The instance lies in the installation's network: applied after infra/cell and
# infra/cell-addons (the order cell, cell-addons, datenbank, zentrale/wurzel, zentrale/keycloak), destroyed before them,
# because the subnet group holds the VPC.
include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

locals {
  # Every KMS key and key policy of the root stays with its state entry when a throw-away installation ends.
  schluessel = [
    "aws_kms_key.kern_signer",
    "aws_kms_key_policy.kern_signer",
    "aws_kms_key.kern_identity_link_dek",
    "aws_kms_key_policy.kern_identity_link_dek",
  ]
}

dependencies {
  paths = ["../cell", "../cell-addons"]
}

# Lifts prevent_destroy of the instance and kernel S3 buckets only while a throw-away installation is torn down
# (root.hcl, abbau); any other plan that would replace or remove them stops.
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
    resource "aws_s3_bucket" "kern_subject_deks" {
      lifecycle {
        prevent_destroy = ${!include.root.locals.abbau}
      }
    }
  EOF
}

# The teardown never deletes a KMS key or resets its key policy (decision of the owner): both stay with their state entries.
terraform {
  extra_arguments "kms" {
    commands  = ["plan", "apply", "destroy"]
    arguments = include.root.locals.zerstoeren ? [for k in local.schluessel : "-exclude=${k}"] : []
  }
}

inputs = {
  installation = include.root.locals.installation
  endet        = include.root.locals.endet
}
