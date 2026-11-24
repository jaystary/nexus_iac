# Unit of the Zentrale root (spec 51 "Wurzel der Zentrale", E23.321). The Cell comes from INSTALLATION through root.hcl; backend, workspace,
# data directory and variables are those the root always had, so the state of a running Cell is found unchanged.
include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

locals {
  installation = include.root.locals.installation
  endet        = include.root.locals.endet
  # Keycloak data of a Cell without an end is never deleted (AGENTS.md, operating rules): every resource of the module keycloak,
  # every keycloak_* resource of the root, both read from the .tf files so a new one is covered, and what the root writes only with
  # keycloakBereit (the passwords of the acceptance accounts and the client secrets).
  objekte = { for ort, muster in { keycloak = "[a-z0-9_]+", wurzel = "keycloak_[a-z0-9_]+" } : ort => concat([], [
    for f in fileset("${get_terragrunt_dir()}/../${ort}", "*.tf") : regexall("(?m)^resource \"(${muster})\" \"([a-z0-9_]+)\"", file("${get_terragrunt_dir()}/../${ort}/${f}"))
    if length(regexall("override\\.tf$", f)) == 0
  ]...) }
  geschrieben_mit_keycloak = concat(
    [for n in ["argo_workflows", "management_plane", "factory_operator", "members_reader", "gate_client", "abnahme"] : ["aws_secretsmanager_secret_version", n]],
    [["aws_secretsmanager_secret", "abnahme"]],
  )
  # A Cell with an end gets a file without blocks, so a file a Cell without an end left behind never holds its teardown.
  bleibt = { for ort, objekte in { keycloak = local.objekte.keycloak, wurzel = concat(local.objekte.wurzel, local.geschrieben_mit_keycloak) } :
    ort => local.endet ? "# A Cell with an end: its Keycloak objects go with it (spec 11 \"Abbau einer Cell\").\n" :
    join("\n", [for o in objekte : "resource \"${o[0]}\" \"${o[1]}\" {\n  lifecycle {\n    prevent_destroy = true\n  }\n}\n"])
  }
}

# The Zentrale runs in the Cell's cluster: applied after infra/cell, destroyed before it, while the cluster and its CSI driver
# still delete the volumes its release leaves (spec 11 "Abbau einer Cell"). After infra/cell-addons: its pods start under
# Cilium, and the host chart writes its namespace.
dependencies {
  paths = ["../../cell", "../../cell-addons"]
}

# Only a Cell with an end is ever destroyed (spec 11 "Abbau einer Cell").
prevent_destroy = !local.endet

# Override files (not checked in): a plan that would remove a Keycloak object of a Cell without an end, also one whose module
# keycloak is switched off, stops with "Instance cannot be destroyed" and cannot be applied.
generate "keycloak_bleibt" {
  path      = "keycloak_bleibt_override.tf"
  if_exists = "overwrite_terragrunt"
  contents  = local.bleibt.wurzel
}

generate "keycloak_modul_bleibt" {
  path      = "../keycloak/keycloak_bleibt_override.tf"
  if_exists = "overwrite_terragrunt"
  contents  = local.bleibt.keycloak
}

terraform {
  # Every command runs in the Cell's workspace (state installations/<installation>/zentrale.tfstate) and its own data directory. init keeps the
  # default workspace of root.hcl: it refuses a workspace that does not exist yet as soon as another Cell's exists (first run of
  # Cell 04, 19.11.2026); the first apply creates the Cell's.
  extra_arguments "zelle_init" {
    commands = ["init"]
    env_vars = {
      TF_DATA_DIR                         = "${get_terragrunt_dir()}/.terraform/zentralen/${local.installation}"
      AWS_IGNORE_CONFIGURED_ENDPOINT_URLS = "true"
    }
  }
  extra_arguments "installation" {
    commands = ["plan", "apply", "destroy", "refresh", "import", "output", "show", "state", "validate", "console",
    "force-unlock", "providers", "workspace", "taint", "untaint"]
    env_vars = {
      TF_WORKSPACE                        = local.installation
      TF_DATA_DIR                         = "${get_terragrunt_dir()}/.terraform/zentralen/${local.installation}"
      TF_IN_AUTOMATION                    = "1"
      AWS_IGNORE_CONFIGURED_ENDPOINT_URLS = "true"
    }
  }
  # The state lives in the bucket of the Cell's account; its account file names bucket and region (infra/konten).
  extra_arguments "backend" {
    commands = ["init"]
    arguments = [
      "-lockfile=readonly",
      "-backend-config=bucket=${include.root.locals.konto.spec.stateBucket.name}",
      "-backend-config=region=${include.root.locals.konto.spec.region}",
    ]
  }
  # The Charter key and its state entry stay when a Cell with an end is torn down (decision of the owner, spec 11 "Abbau einer
  # Cell"); prevent_destroy in charter.tf stops every destroy that would take it.
  # Also in the plan of a destroy (make abbauen-plan), which prevent_destroy refused without it (Cell 04, 19.11.2026).
  extra_arguments "charter_bleibt" {
    commands  = ["plan", "destroy"]
    arguments = include.root.locals.zerstoeren ? ["-exclude=aws_kms_key.charter"] : []
  }
}

inputs = {
  eingabe = "${get_terragrunt_dir()}/../eingabe/${local.installation}.yaml"
  endet   = local.endet
}
