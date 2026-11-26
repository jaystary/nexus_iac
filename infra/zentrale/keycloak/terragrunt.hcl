# Unit of the realm root. It writes into the Keycloak of the release zentrale: applied after infra/zentrale/wurzel,
# destroyed before it.
include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

locals {
  endet = include.root.locals.endet
  # Keycloak data and secret containers of an installation without an end are never deleted (AGENTS.md): every resource of
  # this root, read from its .tf files so a new one is covered — excluding aws_secretsmanager_secret_version, whose
  # secret_string_wo_version rotation is ForceNew in hashicorp/aws 6.69.1 while aws_secretsmanager_secret stays protected.
  objekte = [
    for o in concat([], [
      for f in fileset(get_terragrunt_dir(), "*.tf") : regexall("(?m)^resource \"([a-z0-9_]+)\" \"([a-z0-9_]+)\"", file("${get_terragrunt_dir()}/${f}"))
      if length(regexall("override\\.tf$", f)) == 0
    ]...) : o
    if o[0] != "aws_secretsmanager_secret_version"
  ]
}

dependencies {
  paths = ["../wurzel"]
}

# The second step of a rollout (tools/ausrollen/ausserhalb-iac.md, A5.1): the provider reaches Keycloak only through the
# port-forward on the Service keycloak and ../wurzel/keycloak_proxy.py, which exist after infra/zentrale/wurzel. A run
# without KEYCLOAK_PROXY (the proxy's address, http://127.0.0.1:<port>) leaves this unit out, so the first make ausrollen
# goes through the release; a teardown never leaves it out, and stops here without the proxy, before the release goes.
exclude {
  if                   = get_env("KEYCLOAK_PROXY", "") == "" && !include.root.locals.zerstoeren
  actions              = ["all"]
  exclude_dependencies = false
}

terraform {
  # Wait for Deployment/keycloak rollout completion and a verified OIDC discovery 200 through KEYCLOAK_PROXY before
  # provider "keycloak" sends its first token request; Helm's wait returns at 1/2 pods under maxUnavailable=1 (issue #8).
  # Teardown (zerstoeren) skips the strict 2/2 rollout wait so a degraded 1/2 installation can still be destroyed.
  before_hook "keycloak_ready" {
    commands = ["plan", "apply", "destroy", "refresh"]
    execute = concat([
      "python3",
      "${get_terragrunt_dir()}/wait_ready.py",
      "--installation", include.root.locals.installation,
      "--host", include.root.locals.manifest.spec.eintritt.identityHost,
      "--proxy", get_env("KEYCLOAK_PROXY", ""),
    ], include.root.locals.zerstoeren ? ["--skip-rollout-wait"] : [])
  }

  # Only this unit goes through the proxy, and only towards Keycloak: AWS and the tunnel to the API server go direct.
  # Terragrunt initialises inside plan and apply with the same environment, so the provider registry and its
  # downloads go direct too; the proxy refuses every name but Keycloak's.
  extra_arguments "proxy" {
    commands = ["plan", "apply", "destroy", "refresh", "import", "output", "show", "state", "console"]
    env_vars = {
      HTTPS_PROXY = get_env("KEYCLOAK_PROXY", "")
      NO_PROXY    = "amazonaws.com,opentofu.org,github.com,githubusercontent.com,127.0.0.1,localhost"
    }
  }
}

# Only an installation with an end is ever destroyed, and only awake.
prevent_destroy = !include.root.locals.abbaubar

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
  abbau        = include.root.locals.abbau
}
