# Unit of the database root. The instance lies in the installation's network: applied after infra/cell, destroyed before it,
# because the subnet group holds the VPC.
include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

dependencies {
  paths = ["../cell"]
}

inputs = {
  installation = include.root.locals.installation
  endet        = include.root.locals.endet
}
