# Unit of the Zentrale root. The installation comes from INSTALLATION through root.hcl.
include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

locals {
  installation = include.root.locals.installation
  endet        = include.root.locals.endet
}

# The Zentrale runs in the installation's cluster on its database: applied after infra/cell, infra/cell-addons (its pods
# start under Cilium; the host chart writes its namespace and the SecretStore its Job datenbank-rollen reads) and
# infra/datenbank, destroyed before them, while the cluster and its CSI driver still delete the volumes its release leaves.
dependencies {
  paths = ["../../cell", "../../cell-addons"]
}

# Only the order: the root reads the instance back by its name, not through outputs.
dependency "datenbank" {
  config_path  = "../../datenbank"
  skip_outputs = true
}

# Only an installation with an end is ever destroyed, and only awake.
prevent_destroy = !include.root.locals.abbaubar

terraform {
  # Every command runs in the installation's workspace (state installations/<installation>/zentrale.tfstate) and its own data
  # directory. init keeps the default workspace of root.hcl: it refuses a workspace that does not exist yet as soon as another
  # installation's exists; the first apply creates the installation's.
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
  # The state lives in the bucket of the installation's account; its account file names bucket and region (infra/konten).
  extra_arguments "backend" {
    commands = ["init"]
    arguments = [
      "-lockfile=readonly",
      "-backend-config=bucket=${include.root.locals.konto.spec.stateBucket.name}",
      "-backend-config=region=${include.root.locals.konto.spec.region}",
    ]
  }
}

inputs = {
  eingabe = "${get_terragrunt_dir()}/../eingabe/${local.installation}.yaml"
  endet   = local.endet
  abbau   = include.root.locals.abbau
}
