# Standalone Terragrunt unit for the off-host kernel-core replaying verifier and ML-DSA-44-ready C2SP witness (D17, OD-NS-05).
# Intentionally does NOT include the cell root config and never reads the witnessed installation's manifest or state bucket.
# Reads its schema-validated input manifest from infra/witness/eingabe/<WITNESS_NAME>.yaml, binds TF_WORKSPACE = <WITNESS_NAME>,
# lifts prevent_destroy on witness_archive ONLY during a throw-away non-prod teardown (never on KMS keys or key policies),
# and stays excluded from installation-wide `terragrunt run --all` (`make ausrollen` / `make abbauen`) unless WITNESS_DEPLOY=1.

locals {
  witness_name = get_env("WITNESS_NAME", "witness-north")
  manifest     = yamldecode(file("${get_repo_root()}/infra/witness/eingabe/${local.witness_name}.yaml"))
  spec         = local.manifest.spec
  endet        = try(local.spec.typ, "prod") != "prod" && try(local.spec.endet, false) == true
  zerstoeren   = get_terraform_command() == "destroy" || contains(get_terraform_cli_args(), "-destroy")
  abbau        = local.endet && local.zerstoeren
  daten        = "${get_terragrunt_dir()}/.terraform/witnesses/${local.witness_name}"
  # Every KMS key and key policy of this witness unit stays with its state entry on any teardown (AGENTS.md / schluessel_test.py).
  schluessel = [
    "aws_kms_key.witness_archive",
    "aws_kms_key.witness_mldsa44",
    "aws_kms_key.witness_ed25519",
    "aws_kms_key_policy.witness_mldsa44",
    "aws_kms_key_policy.witness_ed25519",
  ]
}

# Excluded from installation-wide `terragrunt run --all` (`make ausrollen` / `make abbauen`) on a witnessed cell (D17).
# Note: Terragrunt `exclude` governs `run --all` queues; direct `terragrunt run` inside infra/witness still requires a
# valid WITNESS_STATE_BUCKET (the default placeholder below is intentionally an invalid S3 bucket name that AWS refuses).
exclude {
  if                   = get_env("WITNESS_DEPLOY", "") != "1" && !contains(["", "render"], get_terraform_command())
  actions              = ["all"]
  exclude_dependencies = false
}

# Permanent or prod witnesses are never torn down.
prevent_destroy = !local.endet

# Lifts prevent_destroy on aws_s3_bucket.witness_archive ONLY while a throw-away non-prod witness is torn down;
# NEVER touches any aws_kms_key or aws_kms_key_policy.
generate "abbau" {
  path      = "abbau_override.tf"
  if_exists = "overwrite_terragrunt"
  contents  = <<-EOF
    resource "aws_s3_bucket" "witness_archive" {
      lifecycle {
        prevent_destroy = ${!local.abbau}
      }
    }
  EOF
}

remote_state {
  backend = "s3"
  config = {
    bucket = get_env("WITNESS_STATE_BUCKET", "INVALID_UNSET_WITNESS_STATE_BUCKET")
    region = get_env("WITNESS_STATE_REGION", try(local.spec.region, "eu-central-1"))
  }
  disable_dependency_optimization = true
}

download_dir = "${get_env("HOME")}/.cache/terragrunt-units/${substr(sha1(get_repo_root()), 0, 8)}/witness/${local.witness_name}"

terraform {
  source            = "${get_repo_root()}//infra/witness"
  exclude_from_copy = ["docs/**", "tools/ausrollen/**", "tools/guard/**"]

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
      TF_WORKSPACE     = local.witness_name
      TF_IN_AUTOMATION = "1"
    }
  }

  extra_arguments "kms" {
    commands  = ["plan", "apply", "destroy"]
    arguments = local.zerstoeren ? [for k in local.schluessel : "-exclude=${k}"] : []
  }
}

inputs = {
  witness_name                     = local.manifest.metadata.name
  witnessed_installation           = local.spec.witnessedInstallation
  factory                          = local.spec.factory
  typ                              = local.spec.typ
  endet                            = local.endet
  runtime                          = try(local.spec.runtime, "ecs")
  region                           = local.spec.region
  witnessed_region                 = local.spec.witnessedRegion
  witness_account_id               = local.spec.witnessAccountId
  witnessed_account_id             = local.spec.witnessedAccountId
  allow_same_account_nonprod       = try(local.spec.allowSameAccountNonProd, false)
  vpc_id                           = try(local.spec.vpcId, null)
  subnet_ids                       = try(local.spec.subnetIds, [])
  eks_cluster_arn                  = try(local.spec.eksClusterArn, null)
  eks_oidc_provider_arn            = try(local.spec.eksOidcProviderArn, null)
  eks_namespace                    = try(local.spec.eksNamespace, null)
  eks_service_account              = try(local.spec.eksServiceAccount, null)
  witness_vpc_cidr                 = local.spec.witnessVpcCidr
  witnessed_vpc_cidr               = local.spec.witnessedVpcCidr
  witnessed_blobs_bucket_arn       = local.spec.witnessedBlobsBucketArn
  witnessed_blobs_kms_key_arn      = local.spec.witnessedBlobsKmsKeyArn
  witnessed_signer_public_keys_hex = local.spec.witnessedSignerPublicKeysHex
  origin                           = local.spec.origin
  schedules_ready                  = try(local.spec.schedulesReady, false)
  replay_verifier_image            = try(local.spec.replayVerifierImage, null)
  key_algorithm                    = try(local.spec.keyAlgorithm, "dual")
  checkpoint_format                = try(local.spec.checkpointFormat, "c2sp-3line-no-extensions")
  cadence_minutes                  = try(local.spec.cadenceMinutes, 5)
  daily_anchor_cron                = try(local.spec.dailyAnchorCron, "cron(5 0 * * ? *)")
  daily_anchor_target_url          = try(local.spec.dailyAnchorTargetUrl, null)
}
