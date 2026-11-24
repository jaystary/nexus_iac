# What every unit of a Cell shares (spec 11, "Ausrollen einer Cell (E23.321)"; decided by the owner 18.11.2026): each
# OpenTofu root has its unit infra/<root>/terragrunt.hcl, which includes this file. The Cell comes from CELL; its manifest
# infra/zellen/<cell>.yaml and the account file it names are the only source of names, account, region and state bucket.
locals {
  cell    = get_env("CELL")
  zelle   = yamldecode(file("${get_repo_root()}/infra/zellen/${local.cell}.yaml"))
  konto   = yamldecode(file("${get_repo_root()}/infra/konten/${local.zelle.spec.account}.yaml"))
  account = local.zelle.spec.account
  region  = local.zelle.spec.region

  # Cell 01's states and inputs predate E23.321: states without workspace, inputs <root>/eingabe.json (spec 11).
  ohne_workspace = try(local.zelle.spec.namen.stateOhneWorkspace, false) == true
  ohne_cell      = try(local.zelle.spec.namen.eingabeOhneCell, false) == true
  # The Cell's input of a root by the rule of infra/zellen/check.py (eingabe), relative to the root.
  eingabe = local.ohne_cell ? "eingabe.json" : "eingabe/${local.cell}.json"
  # Owner of the account-wide objects (konto.schema.json kontoweiteCell): only it runs the roots once per account.
  kontoweit = local.konto.spec.kontoweiteCell == local.cell
  # A throw-away Cell, the decision of infra/zellen/check.py (ende_grund): an end date, no wiederaufbauVon, not Cell 01,
  # not the account's kontoweiteCell. Roots whose own protection would stop the teardown read it as variable endet.
  endet = (can(regex("^[0-9]{4}-[0-9]{2}-[0-9]{2}$", local.zelle.spec.lebensdauer)) && !can(local.zelle.spec.wiederaufbauVon)
  && !local.ohne_workspace && !local.ohne_cell && !local.kontoweit)

  # This run tears down: destroy, or the plan of it (make abbauen-plan).
  zerstoeren = get_terraform_command() == "destroy" || contains(get_terraform_cli_args(), "-destroy")
  # Lifts prevent_destroy of a root's named resources (its generate block abbau_override.tf) only while a throw-away Cell
  # is torn down; every other run writes the literal true again.
  abbau = local.endet && local.zerstoeren

  # The state of a root: the Cell's workspace, the account's one state (konto), or for Cell 01 the state without workspace
  # it had before E23.321 (namen.stateOhneWorkspace). Keyed by the unit's path below infra/.
  workspace = lookup({
    "konto"            = "default"
    "cell"             = local.cell
    "cell-addons"      = local.cell
    "zentrale/wurzel"  = local.cell
    "spire/aws"        = local.cell
    "external-secrets" = local.cell
  }, path_relative_to_include(), local.ohne_workspace ? "default" : local.cell)
  daten = "${get_terragrunt_dir()}/.terraform/cells/${local.cell}"
}

# The bucket of the account file; key and workspace_key_prefix stay in each root's backend block, so every existing state
# is found unchanged. The account root konto owns the bucket: Terragrunt never creates or updates it (no
# --backend-bootstrap).
remote_state {
  backend = "s3"
  config = {
    bucket = local.konto.spec.stateBucket.name
    region = local.konto.spec.region
  }
  disable_dependency_optimization = true
}

# Terragrunt copies every unit; the copies live outside the repository, so no scan or check of the repository reads them.
# One directory per checkout (worktrees differ), per Cell and per unit.
download_dir = "${get_env("HOME")}/.cache/terragrunt-units/${substr(sha1(get_repo_root()), 0, 8)}/${local.cell}/${path_relative_to_include()}"

# A permanent Cell is never torn down (spec 11, "Abbau einer Cell"); the IAM deny of infra/konto holds the same.
prevent_destroy = !local.endet

terraform {
  # Terragrunt runs every unit in a copy under its .terragrunt-cache; the roots read inputs beside them (../zellen, tags.yaml,
  # blaupause/, streams/), so the copy is the repository at the unit's path, without the trees no root reads.
  source = "${get_repo_root()}//${get_path_from_repo_root()}"
  # No root reads these; presentation/ and ds-bundle/ are ignored local output of GBs that each copy would carry.
  exclude_from_copy = ["docs/**", "web/**", "cmd/**", "internal/**", "api/**", "extensions/**", "presentation/**", "ds-bundle/**",
  "**/node_modules/**"]
  # Terragrunt leaves hidden files out of its copy; without its .helmignore a local chart packs tests and tools past the
  # release Secret's 1 MiB.
  include_in_copy = ["**/.helmignore"]

  # init in the default workspace, as a new Cell's workspace does not exist yet; every other command in the root's state.
  extra_arguments "init" {
    commands  = ["init"]
    arguments = ["-input=false", "-lockfile=readonly"]
    env_vars = {
      TF_DATA_DIR      = local.daten
      TF_WORKSPACE     = "default"
      TF_IN_AUTOMATION = "1"
    }
  }
  extra_arguments "zustand" {
    commands = ["plan", "apply", "destroy", "refresh", "import", "output", "show", "state", "taint", "untaint", "console",
    "force-unlock", "providers", "validate", "graph"]
    env_vars = {
      TF_DATA_DIR      = local.daten
      TF_WORKSPACE     = local.workspace
      TF_IN_AUTOMATION = "1"
    }
  }
}
