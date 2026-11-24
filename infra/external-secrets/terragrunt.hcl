include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

# With rdsMaster the root reads the instance of infra/datenbank.
dependencies {
  paths = ["../cell", "../datenbank"]
}

inputs = {
  eingabe = "eingabe/${include.root.locals.installation}.yaml"
  endet   = include.root.locals.endet
}
