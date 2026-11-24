# Unit of the Cell root (spec 11, "Ausrollen einer Cell"): env INSTALLATION names the Cell; root.hcl reads its manifest and account file.
# Backend, workspace and data directory are those the former wrapper used, so the state of every Cell is found where it lies.
include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

locals {
  installation = include.root.locals.installation
  bucket       = include.root.locals.konto.spec.stateBucket.name
  region       = include.root.locals.konto.spec.region
  # Every KMS key of the root stays with its state entry when a Cell ends (decision of the owner, spec 11 "Abbau einer Cell");
  # prevent_destroy holds them in every other plan.
  schluessel = ["aws_kms_key.evidence", "aws_kms_key.evidence_disposable", "aws_kms_key.ebs", "aws_kms_key.ebs_disposable",
  "aws_kms_key.artifacts", "aws_kms_key.pruefwurzel"]
  # Endpoint overrides and inherited CLI arguments are emptied, not trusted: the S3 backend reads its own aliases past the
  # SDK's ignore flag, and TF_CLI_CONFIG_FILE could load provider dev_overrides instead of the locked providers.
  umgebung = {
    TF_DATA_DIR                         = "${get_terragrunt_dir()}/.terraform/installations/${local.installation}"
    TF_IN_AUTOMATION                    = "1"
    TF_CLI_ARGS                         = ""
    TF_CLI_CONFIG_FILE                  = ""
    AWS_IGNORE_CONFIGURED_ENDPOINT_URLS = "true"
    AWS_ENDPOINT_URL                    = ""
    AWS_ENDPOINT_URL_S3                 = ""
    AWS_ENDPOINT_URL_STS                = ""
    AWS_ENDPOINT_URL_IAM                = ""
    AWS_ENDPOINT_URL_DYNAMODB           = ""
    AWS_S3_ENDPOINT                     = ""
    AWS_STS_ENDPOINT                    = ""
    AWS_IAM_ENDPOINT                    = ""
    AWS_DYNAMODB_ENDPOINT               = ""
  }
}

terraform {
  # The first init of a new Cell runs in workspace default: OpenTofu refuses to select a workspace the backend does not list
  # yet; the first plan in workspace <installation> creates its state.
  extra_arguments "init" {
    commands = ["init"]
    # The committed .terraform.lock.hcl decides the provider builds; init never rewrites it.
    arguments = ["-input=false", "-lockfile=readonly", "-backend-config=bucket=${local.bucket}", "-backend-config=region=${local.region}"]
    env_vars  = merge(local.umgebung, { TF_WORKSPACE = "default" })
  }

  extra_arguments "installation" {
    commands = ["plan", "apply", "destroy", "refresh", "import", "output", "show", "state", "validate", "console", "force-unlock", "providers", "taint", "untaint"]
    env_vars = merge(local.umgebung, { TF_WORKSPACE = local.installation })
  }

  # A destroy leaves the KMS keys out (-exclude); a plan or apply of the root never touches them otherwise.
  extra_arguments "schluessel_bleiben" {
    commands  = ["plan", "destroy"]
    arguments = get_terraform_command() == "destroy" || contains(get_terraform_cli_args(), "-destroy") ? [for k in local.schluessel : "-exclude=${k}"] : []
  }

  # The S3 backend of OpenTofu 1.11 has no expected_bucket_owner; this read binds the state bucket to the Cell's account first.
  before_hook "state_bucket_owner" {
    commands = ["init"]
    execute  = ["aws", "--region", local.region, "--no-cli-pager", "s3api", "head-bucket", "--bucket", local.bucket, "--expected-bucket-owner", include.root.locals.account]
  }
}

# A Cell with an end (spec 11, "Abbau einer Cell") loses its evidence bucket with its teardown: the override lifts
# prevent_destroy for that bucket only, and OpenTofu empties it (force_destroy = local.endet, evidence.tf). Every other Cell
# runs without the file; Terragrunt removes the one it wrote.
generate "abbau" {
  path        = "abbau_override.tf"
  if_exists   = "overwrite_terragrunt"
  if_disabled = "remove_terragrunt"
  disable     = !include.root.locals.endet
  contents    = <<-EOF
    resource "aws_s3_bucket" "evidence" {
      lifecycle {
        prevent_destroy = false
      }
    }
  EOF
}
