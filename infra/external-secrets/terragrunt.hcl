include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

# Before infra/cell-addons; the grant of rdsMaster names the database's secret by its tag, so no later root is read here.
dependencies {
  paths = ["../cell"]
}

inputs = {
  eingabe = "eingabe/${include.root.locals.installation}.yaml"
  endet   = include.root.locals.endet
}
