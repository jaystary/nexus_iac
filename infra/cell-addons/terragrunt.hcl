# Unit of the add-on root: env INSTALLATION names the installation; infra/tunnel.sh INSTALLATION must be running.
include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

# The add-ons need the cluster; Terragrunt applies them after infra/cell and destroys them before it, while the cluster
# still answers. The roles of infra/external-secrets come first and go last: the PushSecrets of an installation with an end
# delete their entries with them while the cascade of the Application host runs. The identity and Git services
# (infra/zentrale/wurzel) are no dependency: the host chart comes from the registry.
dependencies {
  paths = ["../cell", "../external-secrets", "../spire/aws"]
}

locals {
  installation = include.root.locals.installation
  bucket       = include.root.locals.konto.spec.stateBucket.name
  region       = include.root.locals.konto.spec.region
  # An installation of its own (no wiederaufbauVon) gets Argo CD Core, the External Secrets Operator and the host chart.
  standalone = !contains(keys(include.root.locals.manifest.spec), "wiederaufbauVon")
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

  # ESO stays until the cluster goes: only a running ESO clears the finalizers of the ExternalSecrets other releases hold;
  # uninstalled here, ESO waited on its CRDs for ever. Its release and namespace keep their state entry.
  extra_arguments "eso_bleibt" {
    commands  = ["plan", "destroy"]
    arguments = include.root.locals.abbau ? ["-exclude=helm_release.external_secrets"] : []
  }

  extra_arguments "installation" {
    commands = ["plan", "apply", "destroy", "refresh", "import", "output", "show", "state", "validate", "console", "force-unlock", "providers", "taint", "untaint"]
    env_vars = merge(local.umgebung, { TF_WORKSPACE = local.installation })
  }

  # The S3 backend of OpenTofu 1.11 has no expected_bucket_owner; this read binds the state bucket to the installation's account first.
  before_hook "state_bucket_owner" {
    commands = ["init"]
    execute  = ["aws", "--region", local.region, "--no-cli-pager", "s3api", "head-bucket", "--bucket", local.bucket, "--expected-bucket-owner", include.root.locals.account]
  }
}

inputs = merge({
  installation = local.installation
  },
  try(include.root.locals.manifest.spec.argocd.reconciliationTimeout, null) != null ? { argocd_reconciliation_timeout = include.root.locals.manifest.spec.argocd.reconciliationTimeout } : {},
  try(include.root.locals.manifest.spec.argocd.reconciliationJitter, null) != null ? { argocd_reconciliation_jitter = include.root.locals.manifest.spec.argocd.reconciliationJitter } : {},
)

# The Helm provider pulls the charts from the installation's mirror (main.tf registry_config_path): the amazon-ecr-credential-helper
# (docker-credential-ecr-login) answers for the registry's host with the run's AWS credentials; no login, no token on disk.
generate "registry" {
  path              = ".terraform/installations/${local.installation}/registry.json"
  if_exists         = "overwrite"
  disable_signature = true
  contents          = jsonencode({ credHelpers = { "${include.root.locals.manifest.spec.account}.dkr.ecr.${include.root.locals.manifest.spec.region}.amazonaws.com" = "ecr-login" } })
}

# The add-ons of an installation with an end or of a rebuild probe go with its teardown; a permanent one runs without the
# file and keeps them (prevent_destroy in main.tf).
generate "abbau" {
  path        = "abbau_override.tf"
  if_exists   = "overwrite_terragrunt"
  if_disabled = "remove_terragrunt"
  disable     = local.standalone && !include.root.locals.endet
  contents    = <<-EOF
    resource "helm_release" "cilium" {
      lifecycle {
        prevent_destroy = false
      }
    }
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
    resource "helm_release" "host" {
      lifecycle {
        prevent_destroy = false
      }
    }
  EOF
}
