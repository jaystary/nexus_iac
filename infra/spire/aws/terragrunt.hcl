include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

dependencies {
  paths = ["../../cell"]
}

inputs = {
  endet = include.root.locals.endet
}

# The teardown never deletes a KMS key nor schedules its deletion (decision of the owner): it stays with its state entry.
terraform {
  extra_arguments "kms" {
    commands  = ["plan", "apply", "destroy"]
    arguments = include.root.locals.zerstoeren ? ["-exclude=aws_kms_key.secrets"] : []
  }
}
