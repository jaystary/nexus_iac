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
}
