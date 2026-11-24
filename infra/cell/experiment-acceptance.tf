# Only the dedicated temporary acceptance root may supply this public binding.
variable "experiment_ebs_key_arn" {
  type     = string
  default  = null
  nullable = true
  validation {
    condition     = var.experiment_ebs_key_arn == null || can(regex("^arn:aws:kms:eu-central-1:[0-9]{12}:key/[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$", var.experiment_ebs_key_arn))
    error_message = "The fixed Experiment storage binding must be null or an exact own Frankfurt KMS key ARN."
  }
}

data "aws_kms_key" "experiment_acceptance" {
  count  = var.experiment_ebs_key_arn == null ? 0 : 1
  key_id = var.experiment_ebs_key_arn
}

locals {
  # Preserve the original scalar JSON exactly when the temporary binding is absent.
  ebs_key_policy_resource = jsondecode(var.experiment_ebs_key_arn == null ? jsonencode(local.installation_ebs_key.arn) : jsonencode([local.installation_ebs_key.arn, var.experiment_ebs_key_arn]))
}

output "experiment_storage_binding" {
  value = var.experiment_ebs_key_arn
  precondition {
    condition = var.experiment_ebs_key_arn == null || try(
      !local.disposable_installation && split(":", var.experiment_ebs_key_arn)[4] == local.spec.account &&
      data.aws_kms_key.experiment_acceptance[0].description == "Temporary Experiment acceptance for ${local.name}" &&
      data.aws_kms_key.experiment_acceptance[0].key_manager == "CUSTOMER" &&
      data.aws_kms_key.experiment_acceptance[0].key_usage == "ENCRYPT_DECRYPT" &&
      data.aws_kms_key.experiment_acceptance[0].key_state == "Enabled" &&
    !data.aws_kms_key.experiment_acceptance[0].multi_region, false)
    error_message = "Only the native verified temporary Experiment key may extend the permanent storage role."
  }
}
