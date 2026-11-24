# The account's one state: state bucket, budget and cost tags (spec 11). In an empty account its first apply needs local
# state, then the move (README.md); every Cell of the account keeps its state in the bucket, so it is never torn down.
include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

# Never in an account whose account-wide objects another repository owns (kontoObjekte: vorhanden).
exclude {
  if      = include.root.locals.zerstoeren || !include.root.locals.konto_eigen
  actions = ["all"]
  no_run  = true
}

inputs = {
  konto_datei = "../konten/${include.root.locals.account}.yaml"
}
