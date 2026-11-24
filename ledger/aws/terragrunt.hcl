# Cost Ledger of the account (Athena fabrik-ledger, Glue fabrik_cur and fabrik_ledger), which the dbt project ledger/ reads
# by these names: only the kontoweiteInstallation of the account file runs it, and it is never torn down.
# Outside infra/, so the shared settings are named by path.
include "root" {
  path   = "${get_repo_root()}/infra/root.hcl"
  expose = true
}

dependencies {
  paths = ["../../infra/cell"]
}

exclude {
  if      = !include.root.locals.kontoweit || include.root.locals.zerstoeren
  actions = ["all"]
  no_run  = true
}

inputs = {
  installation = include.root.locals.installation
}
