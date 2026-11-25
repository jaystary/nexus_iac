# Snapshots of the EBS volume of Forgejo, which the Zentrale's first run makes.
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
  abbau        = include.root.locals.abbau
}

# The teardown never deletes a KMS key nor schedules its deletion: the key of the former bucket, which a state may still
# hold, stays with its state entry.
terraform {
  extra_arguments "kms" {
    commands  = ["plan", "apply", "destroy"]
    arguments = include.root.locals.zerstoeren ? ["-exclude=aws_kms_key.sicherung"] : []
  }
}
