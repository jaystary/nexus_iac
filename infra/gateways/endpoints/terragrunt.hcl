include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

dependencies {
  paths = ["../../cell"]
}

inputs = {
  installation = include.root.locals.installation
}
