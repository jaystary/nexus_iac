include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

dependencies {
  paths = ["../cell"]
}

inputs = {
  eingabe = "eingabe/${include.root.locals.installation}.yaml"
  endet   = include.root.locals.endet
}
