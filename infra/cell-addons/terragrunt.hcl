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
  # A teardown of an installation whose add-ons may go: one with an end, or a rebuild probe. Never a plan or an apply.
  abbau = include.root.locals.zerstoeren && !(local.standalone && !include.root.locals.endet)
  # Endpoint overrides and inherited CLI, Kubernetes and Helm settings are emptied, not trusted (see infra/cell/terragrunt.hcl).
  umgebung = {
    TF_DATA_DIR                         = "${get_terragrunt_dir()}/.terraform/installations/${local.installation}"
    TF_IN_AUTOMATION                    = "1"
    TF_CLI_ARGS                         = ""
    TF_CLI_ARGS_plan                    = ""
    TF_CLI_ARGS_apply                   = ""
    TF_CLI_ARGS_destroy                 = ""
    TF_CLI_CONFIG_FILE                  = ""
    AWS_IGNORE_CONFIGURED_ENDPOINT_URLS = "true"
    AWS_ENDPOINT_URL                    = ""
    AWS_ENDPOINT_URL_S3                 = ""
    AWS_ENDPOINT_URL_STS                = ""
    AWS_ENDPOINT_URL_EKS                = ""
    AWS_S3_ENDPOINT                     = ""
    AWS_STS_ENDPOINT                    = ""
    KUBECONFIG                          = ""
    KUBE_CONFIG_PATH                    = ""
    KUBE_CONFIG_PATHS                   = ""
    KUBE_CTX                            = ""
    HELM_REGISTRY_CONFIG                = ""
    # Where the Helm provider's registry login (main.tf registries) is saved: here, not in the person's home or keychain.
    HELM_CONFIG_HOME = "${include.root.locals.daten}/helm"
  }
}

terraform {
  extra_arguments "init" {
    commands  = ["init"]
    arguments = ["-input=false", "-lockfile=readonly", "-backend-config=bucket=${local.bucket}", "-backend-config=region=${local.region}"]
    env_vars  = merge(local.umgebung, { TF_WORKSPACE = "default" })
  }

  # ESO and Cilium stay running until the cluster goes: only a running ESO clears the finalizers of ExternalSecrets other
  # releases hold, and without Cilium's agent pod network teardown fails while later units still delete pods.
  # abbau_override.tf sets lifecycle { destroy = false } on Cilium, ESO and the external-secrets namespace so OpenTofu 1.12
  # forgets them from state without deleting them; -suppress-forget-errors applies only on apply/destroy during throw-away
  # teardown (never on plan, which rejects the flag, and never on a permanent installation).
  extra_arguments "abbau_forget" {
    commands  = ["apply", "destroy"]
    arguments = local.abbau ? ["-suppress-forget-errors"] : []
  }

  extra_arguments "installation" {
    commands = ["plan", "apply", "destroy", "refresh", "import", "output", "show", "state", "validate", "console", "force-unlock", "providers", "taint", "untaint"]
    env_vars = merge(local.umgebung, { TF_WORKSPACE = local.installation })
  }

  # Binds the state bucket to the installation's account before init.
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

# Helm's registry login writes the token into HELM_CONFIG_HOME/registry/config.json, or into the machine's keychain when that
# file names no registry (oras-go DetectDefaultNativeStore). The empty entry keeps it in this file; each run empties it again.
generate "registry" {
  path              = "${include.root.locals.daten}/helm/registry/config.json"
  if_exists         = "overwrite"
  disable_signature = true
  contents          = jsonencode({ auths = { "${include.root.locals.manifest.spec.account}.dkr.ecr.${include.root.locals.manifest.spec.region}.amazonaws.com" = {} } })
}

# The add-ons of an installation with an end or of a rebuild probe go with its teardown; every other run, and every run of a
# permanent installation, goes without the file and keeps them (prevent_destroy in main.tf and cilium.tf). Cilium, ESO and
# the external-secrets namespace additionally set destroy = false so OpenTofu 1.12 forgets them from state while leaving them
# running in the cluster until infra/cell deletes EKS.
generate "abbau" {
  path        = "abbau_override.tf"
  if_exists   = "overwrite_terragrunt"
  if_disabled = "remove_terragrunt"
  disable     = !local.abbau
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
        destroy         = false
      }
    }
    resource "helm_release" "external_secrets" {
      lifecycle {
        prevent_destroy = false
        destroy         = false
      }
    }
    resource "helm_release" "cilium" {
      lifecycle {
        prevent_destroy = false
        destroy         = false
      }
    }
    resource "helm_release" "host" {
      lifecycle {
        prevent_destroy = false
      }
    }
    resource "terraform_data" "karpenter_drain" {
      lifecycle {
        prevent_destroy = false
      }
    }
    resource "helm_release" "installation" {
      lifecycle {
        prevent_destroy = false
      }
    }
  EOF
}
