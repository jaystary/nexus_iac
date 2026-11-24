terraform {
  required_version = ">= 1.11.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.69.1"
    }
  }
  # State in the cell state bucket; only the bucket comes from `tofu init -backend-config=bucket=…`, so no account number lives here.
  backend "s3" {
    key                  = "ledger-aws.tfstate"
    workspace_key_prefix = "installations"
    region               = "eu-central-1"
    encrypt              = true
    use_lockfile         = true
  }
}

variable "installation" {
  type = string
  validation {
    condition     = can(regex("^[a-z0-9-]+$", var.installation))
    error_message = "cell must be a repository Cell manifest name."
  }
}

locals {
  manifest = yamldecode(file("${path.module}/../../infra/installationen/${var.installation}.yaml"))
  spec     = local.manifest.spec
  konto    = yamldecode(file("${path.module}/../../infra/konten/${local.spec.account}.yaml"))
  bucket   = "${var.installation}-${local.spec.account}-kosten"
  results  = "s3://${local.bucket}/athena-results/"
  raw_tables = {
    cur_rows = {
      location = "s3://${local.bucket}/cur/${var.installation}-kosten/data/"
      format   = "parquet"
      input    = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetInputFormat"
      output   = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetOutputFormat"
      serde    = "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe"
      columns = {
        identity_line_item_id                        = "string"
        bill_billing_period_start_date               = "timestamp"
        bill_billing_period_end_date                 = "timestamp"
        line_item_usage_start_date                   = "timestamp"
        line_item_usage_end_date                     = "timestamp"
        line_item_line_item_type                     = "string"
        line_item_product_code                       = "string"
        line_item_usage_type                         = "string"
        line_item_operation                          = "string"
        line_item_resource_id                        = "string"
        line_item_usage_amount                       = "double"
        pricing_unit                                 = "string"
        line_item_currency_code                      = "string"
        line_item_unblended_cost                     = "double"
        line_item_net_unblended_cost                 = "double"
        reservation_effective_cost                   = "double"
        reservation_net_effective_cost               = "double"
        savings_plan_savings_plan_effective_cost     = "double"
        savings_plan_net_savings_plan_effective_cost = "double"
        split_line_item_parent_resource_id           = "string"
        split_line_item_reserved_usage               = "double"
        split_line_item_actual_usage                 = "double"
        split_line_item_split_usage                  = "double"
        split_line_item_split_usage_ratio            = "double"
        split_line_item_split_cost                   = "double"
        split_line_item_unused_cost                  = "double"
        split_line_item_net_split_cost               = "double"
        split_line_item_net_unused_cost              = "double"
        factory                                      = "string"
        cell                                         = "string"
        stream                                       = "string"
        task                                         = "string"
        agent                                        = "string"
        eks_cluster                                  = "string"
        eks_namespace                                = "string"
      }
    }
    model_usage = {
      location = "s3://${local.bucket}/model-usage/"
      format   = "json"
      input    = "org.apache.hadoop.mapred.TextInputFormat"
      output   = "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat"
      serde    = "org.apache.hive.hcatalog.data.JsonSerDe"
      columns = {
        provider               = "string"
        model                  = "string"
        response_model         = "string"
        task_uid               = "string"
        agent_uid              = "string"
        gateway_uid            = "string"
        session_id             = "string"
        namespace              = "string"
        sandbox_uid            = "string"
        input_tokens           = "bigint"
        input_inclusive_tokens = "bigint"
        output_tokens          = "bigint"
        cache_read_tokens      = "bigint"
        cache_write_tokens     = "bigint"
        price_version          = "string"
        estimated              = "boolean"
        source                 = "string"
        time_source            = "string"
        invocation_id          = "string"
        occurred_at            = "string"
        profile_arn            = "string"
        factory                = "string"
        cell                   = "string"
        stream                 = "string"
        task                   = "string"
        agent                  = "string"
        currency               = "string"
        priced_amount          = "decimal(38,12)"
        tokens                 = "bigint"
      }
    }
  }
}

provider "aws" {
  region              = local.spec.region
  allowed_account_ids = [local.spec.account]
  default_tags {
    tags = merge(yamldecode(templatefile("${path.module}/../../infra/tags.yaml", { eigner = "installation.${var.installation}" })), {
      "fabrik.example.org/installation" = var.installation
      "fabrik.example.org/factory"      = local.spec.factory
    })
  }
}

resource "aws_athena_workgroup" "ledger" {
  name          = "fabrik-ledger"
  description   = "Manifest-scoped Cost Ledger queries (spec 25)"
  state         = "ENABLED"
  force_destroy = false
  configuration {
    enforce_workgroup_configuration    = true
    bytes_scanned_cutoff_per_query     = 100000000
    publish_cloudwatch_metrics_enabled = true
    requester_pays_enabled             = false
    engine_version {
      selected_engine_version = "Athena engine version 3"
    }
    result_configuration {
      output_location       = local.results
      expected_bucket_owner = local.spec.account
      encryption_configuration {
        encryption_option = "SSE_S3"
      }
    }
  }
  lifecycle {
    precondition {
      # Review 17.11.: a hand run in another Cell's workspace would plan against that Cell's state (spec 11).
      condition     = terraform.workspace == var.installation
      error_message = "The workspace is the installation itself."
    }
    precondition {
      # The account-wide names fabrik-ledger, fabrik_cur and fabrik_ledger, also outside run --all, where the unit's exclude does not hold.
      condition     = try(local.konto.spec.kontoObjekte == "eigen" && local.konto.spec.kontoweiteInstallation == var.installation, false)
      error_message = "Only the kontoweiteInstallation of an account file with spec.kontoObjekte: eigen writes the account's Cost Ledger; with vorhanden (or without the key) another repository owns it."
    }
  }
}

resource "aws_glue_catalog_database" "ledger" {
  for_each   = toset(["fabrik_cur", "fabrik_ledger"])
  name       = each.value
  catalog_id = local.spec.account
}

resource "aws_glue_catalog_table" "raw" {
  for_each      = local.raw_tables
  name          = each.key
  database_name = aws_glue_catalog_database.ledger["fabrik_cur"].name
  catalog_id    = local.spec.account
  table_type    = "EXTERNAL_TABLE"
  parameters = {
    EXTERNAL                         = "TRUE"
    classification                   = each.value.format
    "projection.enabled"             = "true"
    "projection.billing_period.type" = "injected"
    "storage.location.template"      = "${each.value.location}BILLING_PERIOD=$${billing_period}/"
    "parquet.column.index.access"    = "false"
  }
  partition_keys {
    name = "billing_period"
    type = "string"
  }
  storage_descriptor {
    location      = each.value.location
    input_format  = each.value.input
    output_format = each.value.output
    ser_de_info {
      serialization_library = each.value.serde
      parameters            = { "serialization.format" = "1" }
    }
    dynamic "columns" {
      for_each = each.value.columns
      content {
        name = columns.key
        type = columns.value
      }
    }
  }
}

output "ledger" {
  value = {
    workgroup               = aws_athena_workgroup.ledger.name
    region                  = local.spec.region
    results                 = local.results
    expected_bucket_owner   = local.spec.account
    bytes_scanned_per_query = 100000000
    raw_schema              = aws_glue_catalog_database.ledger["fabrik_cur"].name
    view_schema             = aws_glue_catalog_database.ledger["fabrik_ledger"].name
  }
}
