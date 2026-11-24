# Unit of the add-on root (spec 11, "Ausrollen einer Cell"): env INSTALLATION names the Cell; infra/tunnel.sh INSTALLATION must be running.
# Backend, workspace, data directory and variables are those the former wrapper used, so the state is found unchanged.
include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

# The add-ons need the Cell's cluster; Terragrunt applies them after infra/cell and destroys them before it, while the
# cluster still answers (spec 11, E5.1i).
# They also read the memory state of context/memory and the Forgejo CA the Zentrale writes, so both come first. The roles of
# infra/external-secrets come first and go last: the PushSecrets of a Cell with an end delete their entries with them while
# the bootstrap's cascade runs (spec 11, "Abbau einer Cell"). The STS and Secrets Manager endpoints go after the cascade
# too, so ESO and Karpenter never see their private DNS names switch to the public ones while they still act.
dependencies {
  paths = ["../cell", "../context/memory", "../zentrale/wurzel", "../external-secrets", "../spire/aws", "../gateways/endpoints"]
}

locals {
  installation = include.root.locals.installation
  bucket       = include.root.locals.konto.spec.stateBucket.name
  region       = include.root.locals.konto.spec.region
  # A permanent Cell (no wiederaufbauVon) gets Argo CD Core and the External Secrets Operator (E-119 Punkt 1, E-124 Punkt 2).
  pilot = !contains(keys(include.root.locals.manifest.spec), "wiederaufbauVon")
  # Endpoint overrides and inherited CLI, Kubernetes and Helm settings are emptied, not trusted (see infra/cell/terragrunt.hcl).
  umgebung = {
    TF_DATA_DIR                         = "${get_terragrunt_dir()}/.terraform/installations/${local.installation}"
    TF_IN_AUTOMATION                    = "1"
    TF_CLI_ARGS                         = ""
    TF_CLI_CONFIG_FILE                  = ""
    AWS_IGNORE_CONFIGURED_ENDPOINT_URLS = "true"
    AWS_ENDPOINT_URL                    = ""
    AWS_ENDPOINT_URL_S3                 = ""
    AWS_ENDPOINT_URL_STS                = ""
    AWS_ENDPOINT_URL_EKS                = ""
    AWS_S3_ENDPOINT                     = ""
    AWS_STS_ENDPOINT                    = ""
    KUBE_CONFIG_PATH                    = ""
    KUBE_CONFIG_PATHS                   = ""
    KUBE_CTX                            = ""
    HELM_REGISTRY_CONFIG                = ""
  }
}

terraform {
  extra_arguments "init" {
    commands  = ["init"]
    arguments = ["-input=false", "-lockfile=readonly", "-backend-config=bucket=${local.bucket}", "-backend-config=region=${local.region}"]
    env_vars  = merge(local.umgebung, { TF_WORKSPACE = "default" })
  }

  # ESO stays until the cluster goes (spec 11 "Abbau einer Cell"). The Zentrale is torn down after this root, because the
  # cascade of bootstrap needs its CNPG operator, and only a running ESO clears the finalizers of the ExternalSecrets of its
  # release; uninstalled here, ESO waited on its CRDs for ever (Cell 04, 19.11.). Its release and namespace keep their state entry.
  extra_arguments "eso_bleibt" {
    commands  = ["plan", "destroy"]
    arguments = include.root.locals.abbau ? ["-exclude=helm_release.external_secrets"] : []
  }

  extra_arguments "installation" {
    commands = ["plan", "apply", "destroy", "refresh", "import", "output", "show", "state", "validate", "console", "force-unlock", "providers", "taint", "untaint"]
    env_vars = merge(local.umgebung, { TF_WORKSPACE = local.installation })
  }

  # The S3 backend of OpenTofu 1.11 has no expected_bucket_owner; this read binds the state bucket to the Cell's account first.
  before_hook "state_bucket_owner" {
    commands = ["init"]
    execute  = ["aws", "--region", local.region, "--no-cli-pager", "s3api", "head-bucket", "--bucket", local.bucket, "--expected-bucket-owner", include.root.locals.account]
  }
}

inputs = merge({
  installation = local.installation
  # The pilot's repo server trusts the Zentrale's CA for Forgejo (E14.14c): only the public ca.crt, read fresh for every run,
  # since cert-manager reissues it with every rebuild of the Zentrale. HCL evaluates both branches, so a Cell without the
  # Secret reads nothing (try) and main.tf's precondition refuses a pilot without its CA.
  forgejo_ca_pem = local.pilot ? try(base64decode(run_cmd("--terragrunt-quiet", "kubectl", "--context", local.installation, "-n", "zentrale", "get", "secret", "forgejo-tls", "-o", "jsonpath={.data.ca\\.crt}")), "") : ""
  # The same read for the PostgreSQL CA of a cellHost-chart Cell (cell_host.tf): only the public ca.crt, never through the
  # kubernetes provider, whose data source would keep the Secret's ca.key in the state.
  postgres_ca_pem = local.pilot && try(include.root.locals.manifest.spec.cellHost, "chart") == "chart" ? try(base64decode(run_cmd("--terragrunt-quiet", "kubectl", "--context", local.installation, "-n", "zentrale", "get", "secret", "postgres-ca", "-o", "jsonpath={.data.ca\\.crt}")), "") : ""
  },
  try(include.root.locals.manifest.spec.argocd.reconciliationTimeout, null) != null ? { argocd_reconciliation_timeout = include.root.locals.manifest.spec.argocd.reconciliationTimeout } : {},
  try(include.root.locals.manifest.spec.argocd.reconciliationJitter, null) != null ? { argocd_reconciliation_jitter = include.root.locals.manifest.spec.argocd.reconciliationJitter } : {},
)

# The Helm provider pulls the charts from the Cell's ECR mirror (main.tf registry_config_path): the amazon-ecr-credential-helper
# (docker-credential-ecr-login) answers for the Cell's ECR host with the run's AWS credentials; no login, no token on disk.
generate "registry" {
  path              = ".terraform/installations/${local.installation}/registry.json"
  if_exists         = "overwrite"
  disable_signature = true
  contents          = jsonencode({ credHelpers = { "${include.root.locals.manifest.spec.account}.dkr.ecr.${include.root.locals.manifest.spec.region}.amazonaws.com" = "ecr-login" } })
}

# The add-ons of a Cell with an end or of a rebuild probe go with its teardown (spec 11, "Abbau einer Cell"); a permanent
# Cell runs without the file and keeps them (prevent_destroy in main.tf).
generate "abbau" {
  path        = "abbau_override.tf"
  if_exists   = "overwrite_terragrunt"
  if_disabled = "remove_terragrunt"
  disable     = local.pilot && !include.root.locals.endet
  contents    = <<-EOF
    resource "kubernetes_namespace_v1" "argocd" {
      lifecycle {
        prevent_destroy = false
      }
    }
    resource "helm_release" "argocd" {
      lifecycle {
        prevent_destroy = false
      }
    }
    resource "kubernetes_namespace_v1" "external_secrets" {
      lifecycle {
        prevent_destroy = false
      }
    }
    resource "helm_release" "external_secrets" {
      lifecycle {
        prevent_destroy = false
      }
    }
  EOF
}
