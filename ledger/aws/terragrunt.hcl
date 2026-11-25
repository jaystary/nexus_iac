# The installation's cost ledger (Athena workgroup <installation>-kosten, Glue <installation>_kosten_roh and
# <installation>_kosten, the publisher's identity), which the dbt project ledger/ reads by these names. Every resource exists
# exactly when the manifest sets spec.kosten; a throw-away installation's teardown removes them, a permanent one is never torn
# down (root.hcl prevent_destroy). Outside infra/, so the shared settings are named by path.
include "root" {
  path   = "${get_repo_root()}/infra/root.hcl"
  expose = true
}

dependencies {
  paths = ["../../infra/cell"]
}

inputs = {
  installation = include.root.locals.installation
  endet        = include.root.locals.endet
}
