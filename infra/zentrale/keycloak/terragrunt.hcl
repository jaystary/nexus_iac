# Unit of the realm root. It writes into the Keycloak of the release zentrale: applied after infra/zentrale/wurzel,
# destroyed before it.
include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

locals {
  endet = include.root.locals.endet
  # Keycloak data of an installation without an end is never deleted (AGENTS.md): every resource of this root, read from its
  # .tf files so a new one is covered.
  objekte = concat([], [
    for f in fileset(get_terragrunt_dir(), "*.tf") : regexall("(?m)^resource \"([a-z0-9_]+)\" \"([a-z0-9_]+)\"", file("${get_terragrunt_dir()}/${f}"))
    if length(regexall("override\\.tf$", f)) == 0
  ]...)
}

dependencies {
  paths = ["../wurzel"]
}

# Only an installation with an end is ever destroyed.
prevent_destroy = !local.endet

# Override file (not checked in): a plan that would remove an object of this root from an installation without an end stops
# with "Instance cannot be destroyed" and cannot be applied. An installation with an end gets a file without blocks, so a file
# another installation left behind never holds its teardown.
generate "keycloak_bleibt" {
  path      = "keycloak_bleibt_override.tf"
  if_exists = "overwrite_terragrunt"
  contents = local.endet ? "# An installation with an end: its Keycloak objects go with it.\n" : join("\n", [
    for o in local.objekte : "resource \"${o[0]}\" \"${o[1]}\" {\n  lifecycle {\n    prevent_destroy = true\n  }\n}\n"
  ])
}

inputs = {
  installation = include.root.locals.installation
  endet        = include.root.locals.endet
}
