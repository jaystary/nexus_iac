# Unit of the output-only installation.yaml generator (SPEC.md section 5).
# Reads only the single installation manifest and upstream root outputs via dependency blocks.
include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

locals {
  installation = include.root.locals.installation
  spec         = include.root.locals.manifest.spec
  # Match infra/cell/spiegel.tf: ECR host with optional spec.registry.pfad, without trailing slash.
  mock_registry = trimsuffix("${local.spec.account}.dkr.ecr.${local.spec.region}.amazonaws.com/${try(local.spec.registry.pfad, "")}", "/")
  # Offline config-only commands (`terragrunt render`, `hcl validate`) have no Terraform command and must not touch S3.
  offline_render = contains(["", "render"], get_terraform_command())
  # Skip upstream output lookups for offline renders, `output`/`show` (read this unit's own state/plan), and teardown (so a partial
  # rollout before infra/zentrale/keycloak was ever applied can always tear down cleanly).
  skip_upstream = local.offline_render || contains(["output", "show"], get_terraform_command()) || include.root.locals.zerstoeren
}

# Excluded for rebuild probes (wiederaufbauVon has no workspace layer) and during the first rollout step while
# KEYCLOAK_PROXY is unset (before infra/zentrale/keycloak has been applied). `output`, `show`, teardown, and
# `make installation-diff` (INSTALLATION_DIFF=1) always run.
exclude {
  if                   = contains(keys(local.spec), "wiederaufbauVon") || (get_env("KEYCLOAK_PROXY", "") == "" && get_env("INSTALLATION_DIFF", "") == "" && !include.root.locals.zerstoeren && !local.offline_render && !contains(["output", "show"], get_terraform_command()))
  actions              = ["all"]
  exclude_dependencies = false
}

# Output-only root: safe to destroy on any teardown (0 managed resources).
prevent_destroy = !include.root.locals.abbaubar

dependency "cell" {
  config_path  = "../cell"
  skip_outputs = local.skip_upstream
  mock_outputs = {
    registry           = local.mock_registry
    steuerung_selector = { "${try(local.spec.workspaces.labelPrefix, "ws.example.invalid")}/pool" = "steuerung" }
  }
  mock_outputs_allowed_terraform_commands = ["init", "validate", "plan", "output", "show", "destroy"]
}

dependency "zentrale" {
  config_path  = "../zentrale/wurzel"
  skip_outputs = local.skip_upstream
  mock_outputs = {
    api_url              = "https://forgejo.zentrale.svc.cluster.local:8444/api/v1"
    declaration_repo_url = "https://forgejo.zentrale.svc.cluster.local:8444/${try(local.spec.git.declarationRepo, "example/declarations")}.git"
  }
  mock_outputs_allowed_terraform_commands = ["init", "validate", "plan", "output", "show", "destroy"]
}

dependency "keycloak" {
  config_path  = "../zentrale/keycloak"
  skip_outputs = local.skip_upstream
  mock_outputs = {
    issuer        = "https://${try(local.spec.eintritt.identityHost, "keycloak.zentrale.svc.cluster.local")}:8443/realms/${try(local.spec.identity.realm, "default")}"
    admin_url     = "https://${try(local.spec.eintritt.identityHost, "keycloak.zentrale.svc.cluster.local")}:8443/admin/realms/${try(local.spec.identity.realm, "default")}"
    issuer_ca_pem = "-----BEGIN CERTIFICATE-----\nZXhhbXBsZQ==\n-----END CERTIFICATE-----\n"
  }
  mock_outputs_allowed_terraform_commands = ["init", "validate", "plan", "output", "show", "destroy"]
}

dependency "spire" {
  config_path  = "../spire/aws"
  skip_outputs = local.skip_upstream
  mock_outputs = {
    trust_domain     = try(local.spec.trustDomain, "example.invalid")
    bundle_configmap = "spire/spire-bundle"
  }
  mock_outputs_allowed_terraform_commands = ["init", "validate", "plan", "output", "show", "destroy"]
}

dependency "cell_addons" {
  config_path  = "../cell-addons"
  skip_outputs = local.skip_upstream
  mock_outputs = {
    metrics_query_url = "https://mimir.observability.svc.cluster.local:9009/prometheus"
  }
  mock_outputs_allowed_terraform_commands = ["init", "validate", "plan", "output", "show", "destroy"]
}

# Pass spec.identity, spec.workspaces, spec.kubernetes.minor, optional spec.knoten.sandboxed, and optional spec.core through; infra/installationen/check.py validates required keys.
inputs = {
  installation       = local.installation
  factory            = local.spec.factory
  entry_domain       = try(local.spec.eintritt.domain, null)
  entry_app_domain   = try(local.spec.eintritt.appDomain, null)
  identity           = try(local.spec.identity, null)
  git_status_context = try(local.spec.git.statusContext, null)
  kubernetes_minor   = local.spec.kubernetes.minor
  workspaces         = try(local.spec.workspaces, null)
  sandboxed          = try(local.spec.knoten.sandboxed, null)
  kosten_enabled     = try(local.spec.kosten, null) != null
  kosten_api = try(local.spec.kosten.api, null) != null ? {
    enabled           = try(local.spec.kosten.api.enabled, false)
    stream            = try(local.spec.kosten.api.stream, null)
    werkbankNamespace = try(local.spec.kosten.api.werkbankNamespace, "default")
    replicas          = try(local.spec.kosten.api.replicas, 1)
  } : null
  components = try(local.spec.components, null) != null ? {
    normen = try(local.spec.components.normen, null) != null ? {
      ready             = try(local.spec.components.normen.ready, false)
      stream            = local.spec.components.normen.stream
      werkbankNamespace = local.spec.components.normen.werkbankNamespace
      audience          = try(local.spec.components.normen.audience, null)
      connectComponent  = try(local.spec.components.normen.connectComponent, null)
    } : null
  } : null
  core = try(local.spec.core, null) != null ? {
    kernelAudience  = local.spec.core.kernelAudience
    kernelPath      = local.spec.core.kernelPath
    controllerPath  = local.spec.core.controllerPath
    tokenProxyPath  = local.spec.core.tokenProxyPath
    maxRequestBytes = try(local.spec.core.models.maxRequestBytes, null)
    usageKinds      = local.spec.core.usageKinds
    adapterChart   = try(local.spec.core.adapterChart, null)
    adapters       = [for a in try([for x in local.spec.core.adapters : x], []) : { name = a.name, port = a.port, kind = try(a.kind, null) }]
    schedulerChart = try(local.spec.core.schedulerChart, null)
    schedulers = [
      for s in try([for x in local.spec.core.schedulers : x], []) : {
        name                = s.name
        lifecycle           = try(s.lifecycle, null)
        bindings            = s.bindings
        readBindings        = try(s.readBindings, null)
        startCapabilities   = s.startCapabilities
        projectCapabilities = try(s.projectCapabilities, null)
        adapters            = [for sa in s.adapters : { name = sa.name, port = sa.port }]
      }
    ]
  } : null
  registry                 = dependency.cell.outputs.registry
  steuerung_selector       = dependency.cell.outputs.steuerung_selector
  identity_issuer          = dependency.keycloak.outputs.issuer
  identity_admin_url       = dependency.keycloak.outputs.admin_url
  issuer_ca_pem            = dependency.keycloak.outputs.issuer_ca_pem
  git_api_url              = dependency.zentrale.outputs.api_url
  git_declaration_repo_url = dependency.zentrale.outputs.declaration_repo_url
  trust_domain             = dependency.spire.outputs.trust_domain
  spiffe_bundle_configmap  = dependency.spire.outputs.bundle_configmap
  metrics_query_url        = dependency.cell_addons.outputs.metrics_query_url
}
