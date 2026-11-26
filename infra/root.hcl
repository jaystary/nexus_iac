# What every unit of a Cell shares (decided by the owner 18.11.2026): each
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
  # Who owns the account-wide objects (konto.schema.json kontoObjekte): with vorhanden another repository does, and the unit
  # konto runs only for costAllocationTagsInstallation, to write the cost tags the account file names.
  # The key is required: an account file without it stops every run here, it is never taken for eigen.
  konto_eigen          = local.konto.spec.kontoObjekte == "eigen"
  konto_tags           = local.konto.spec.kontoObjekte == "vorhanden" && try(local.konto.spec.costAllocationTagsInstallation, null) == local.installation
  konto_eigner         = local.konto_eigen ? local.konto.spec.kontoweiteInstallation : null
  konto_eigner_gueltig = local.konto_eigen && can(regex("^[a-z][a-z0-9-]{0,19}[a-z0-9]$", local.konto_eigner)) && try(local.konto_eigner == tostring(local.konto_eigner), false)
  # Owner of the account-wide objects (konto.schema.json kontoweiteInstallation): only it runs the roots once per account. In an
  # account of ours a file without the owner stops the run, so a missing name never makes the owner a throw-away installation.
  kontoweit = local.konto_eigner_gueltig ? local.konto_eigner == local.installation : false
  # A throw-away installation, the decision of infra/installationen/check.py (ende_grund): an end date, no wiederaufbauVon,
  # not the account's kontoweiteInstallation; unknown kontoObjekte, malformed owner, or impossible calendar date fail closed.
  endet = (
    (local.konto.spec.kontoObjekte == "vorhanden" || (local.konto_eigner_gueltig && !local.kontoweit))
    && can(regex("^[0-9]{4}-[0-9]{2}-[0-9]{2}$", try(local.manifest.spec.lebensdauer, "")))
    && can(formatdate("YYYY-MM-DD", "${try(local.manifest.spec.lebensdauer, "")}T00:00:00Z"))
    && !contains(keys(local.manifest.spec), "wiederaufbauVon")
  )

  # This run tears down: destroy, or the plan of it (make abbauen-plan).
  zerstoeren = get_terraform_command() == "destroy" || contains(get_terraform_cli_args(), "-destroy")
  # Asleep no node runs and the teardown's Karpenter drain cannot reach the cluster: such an installation is woken first
  # (docs/SPEC.md 7.1), so every unit keeps prevent_destroy while spec.betrieb is schlaf.
  abbaubar = local.endet && try(local.manifest.spec.betrieb, "wach") != "schlaf"
  # Lifts prevent_destroy of a root's named resources (its generate block abbau_override.tf) only while a throw-away
  # installation is torn down; every other run writes the literal true again.
  abbau = local.abbaubar && local.zerstoeren

  # The state of a root: the installation's workspace, or the account's one state (konto). In an account of another owner
  # konto keeps its tag objects in the applying installation's workspace, beside nothing of that owner's states.
  workspace = path_relative_to_include() == "konto" && local.konto_eigen ? "default" : local.installation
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

# A permanent Cell is never torn down, nor one asleep; the IAM deny of infra/konto holds the first.
prevent_destroy = !local.abbaubar

terraform {
  # Terragrunt runs every unit in a copy under its .terragrunt-cache; the roots read inputs beside them (../installationen,
  # tags.yaml), so the copy is the repository at the unit's path, without the trees no root reads.
  source = "${get_repo_root()}//${get_path_from_repo_root()}"
  # No root reads these trees. tools/toolchain stays in: infra/cell reads the copy tool's pin from its versions.json.
  exclude_from_copy = ["docs/**", "tools/ausrollen/**", "tools/guard/**"]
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
