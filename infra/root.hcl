# What every unit of a Cell shares (spec 11, "Ausrollen einer Cell (E23.321)"; decided by the owner 18.11.2026): each
# OpenTofu root has its unit infra/<root>/terragrunt.hcl, which includes this file. The Cell comes from INSTALLATION; its manifest
# infra/installationen/<installation>.yaml and the account file it names are the only source of names, account, region and state bucket.
locals {
  installation = get_env("INSTALLATION")
  manifest     = yamldecode(file("${get_repo_root()}/infra/installationen/${local.installation}.yaml"))
  konto        = yamldecode(file("${get_repo_root()}/infra/konten/${local.manifest.spec.account}.yaml"))
  account      = local.manifest.spec.account
  region       = local.manifest.spec.region

  # The installation's input of a root by the rule of infra/installationen/check.py (eingabe), relative to the root.
  eingabe = "eingabe/${local.installation}.json"
  # Who owns the account-wide objects (konto.schema.json kontoObjekte): with vorhanden another repository does, and the units
  # konto and ledger/aws run for no installation of the account.
  # The key is required: an account file without it stops every run here, it is never taken for eigen.
  konto_eigen = local.konto.spec.kontoObjekte == "eigen"
  # Owner of the account-wide objects (konto.schema.json kontoweiteInstallation): only it runs the roots once per account. In an
  # account of ours a file without the owner stops the run, so a missing name never makes the owner a throw-away installation.
  kontoweit = local.konto_eigen ? local.konto.spec.kontoweiteInstallation == local.installation : false
  # A throw-away installation, the decision of infra/installationen/check.py (ende_grund): an end date, no wiederaufbauVon,
  # not the account's kontoweiteInstallation. Roots whose own protection would stop the teardown read it as variable endet.
  endet = (can(regex("^[0-9]{4}-[0-9]{2}-[0-9]{2}$", local.manifest.spec.lebensdauer)) && !can(local.manifest.spec.wiederaufbauVon)
  && !local.kontoweit)

  # This run tears down: destroy, or the plan of it (make abbauen-plan).
  zerstoeren = get_terraform_command() == "destroy" || contains(get_terraform_cli_args(), "-destroy")
  # Lifts prevent_destroy of a root's named resources (its generate block abbau_override.tf) only while a throw-away
  # installation is torn down; every other run writes the literal true again.
  abbau = local.endet && local.zerstoeren

  # The state of a root: the installation's workspace, or the account's one state (konto).
  workspace = path_relative_to_include() == "konto" ? "default" : local.installation
  daten     = "${get_terragrunt_dir()}/.terraform/installations/${local.installation}"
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
download_dir = "${get_env("HOME")}/.cache/terragrunt-units/${substr(sha1(get_repo_root()), 0, 8)}/${local.installation}/${path_relative_to_include()}"

# A permanent Cell is never torn down (spec 11, "Abbau einer Cell"); the IAM deny of infra/konto holds the same.
prevent_destroy = !local.endet

terraform {
  # Terragrunt runs every unit in a copy under its .terragrunt-cache; the roots read inputs beside them (../installationen, tags.yaml,
  # blaupause/, streams/), so the copy is the repository at the unit's path, without the trees no root reads.
  source = "${get_repo_root()}//${get_path_from_repo_root()}"
  # No root reads these trees.
  exclude_from_copy = ["docs/**", "tools/**"]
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
