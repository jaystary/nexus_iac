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
    error_message = "installation must be the name of a manifest in infra/installationen."
  }
}

variable "endet" {
  type        = bool
  nullable    = false
  description = "A throw-away installation (root.hcl, endet): its workgroup goes with the teardown, query history included."
}

locals {
  manifest = yamldecode(file("${path.module}/../../infra/installationen/${var.installation}.yaml"))
  spec     = local.manifest.spec
  # The ledger of this installation exists exactly when its manifest sets spec.kosten (docs/SPEC.md 6.12), in any account.
  an            = try(local.spec.kosten, null) != null
  kosten_api_an = local.an && try(local.spec.kosten.api.enabled == true, false)
  has_core      = try(local.spec.core, null) != null
  # Names of this installation only: the same rule as ledger/cloud_run.py configure().
  workgroup   = "${var.installation}-kosten"
  raw_schema  = "${replace(var.installation, "-", "_")}_kosten_roh"
  view_schema = "${replace(var.installation, "-", "_")}_kosten"
  bucket      = "${var.installation}-${local.spec.account}-kosten"
  results     = "s3://${local.bucket}/athena-results/"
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
        karpenter_nodepool                           = "string"
        installation_pvc                             = "string"
      }
    }
    model_usage = {
      location = "s3://${local.bucket}/model-usage/"
      format   = "json"
      input    = "org.apache.hadoop.mapred.TextInputFormat"
      output   = "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat"
      serde    = "org.apache.hive.hcatalog.data.JsonSerDe"
      columns = {
        invocation_id          = "string"
        occurred_at            = "string"
        factory                = "string"
        cell                   = "string"
        stream                 = "string"
        task                   = "string"
        provider               = "string"
        backend                = "string"
        model                  = "string"
        response_model         = "string"
        input_tokens           = "bigint"
        input_inclusive_tokens = "bigint"
        cached_input_tokens    = "bigint"
        output_tokens          = "bigint"
        tokens                 = "bigint"
        streaming              = "boolean"
        http_status            = "bigint"
        profile_arn            = "string"
        currency               = "string"
        priced_amount          = "decimal(38,12)"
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
  name          = local.workgroup
  description   = "Manifest-scoped cost ledger queries of ${var.installation}"
  state         = "ENABLED"
  force_destroy = var.endet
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
    enabled = local.an
    precondition {
      # A hand run in another installation's workspace would plan against that installation's state.
      condition     = terraform.workspace == var.installation
      error_message = "The workspace is the installation itself."
    }
  }
}

resource "aws_glue_catalog_database" "ledger" {
  for_each   = local.an ? toset([local.raw_schema, local.view_schema]) : toset([])
  name       = each.value
  catalog_id = local.spec.account
}

resource "aws_glue_catalog_table" "raw" {
  for_each      = local.an ? local.raw_tables : {}
  name          = each.key
  database_name = aws_glue_catalog_database.ledger[local.raw_schema].name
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

# The publisher's identity (ledger/publish.py, CronJob kosten/kosten-publisher of the host chart's vorlagen/kosten): it reads the
# export and the model usage, runs the views in the workgroup, writes the daily files and statements under kosten/<factory>/,
# and reads the declaration repository's read token. Nothing else; the boundary is the same policy.
locals {
  arn_bucket = "arn:aws:s3:::${local.bucket}"
  export     = "cur/${var.installation}-kosten"
  glue       = "arn:aws:glue:${local.spec.region}:${local.spec.account}"
  views      = ["cur_zeilen", "scad_parent", "model_aufrufe", "model_zuordnung", "kosten_ereignis", "kosten_task_tag", "kosten_stream_tag", "abgleich_tag", "stream_bezug", "kosten_bezug_tag", "model_refused_bezug_tag"]
  view_glue  = concat(["${local.glue}:catalog", "${local.glue}:database/${local.view_schema}"], [for v in local.views : "${local.glue}:table/${local.view_schema}/${v}"])
  raw_glue   = ["${local.glue}:catalog", "${local.glue}:database/${local.raw_schema}", "${local.glue}:table/${local.raw_schema}/cur_rows", "${local.glue}:table/${local.raw_schema}/model_usage"]
  publisher = {
    Version = "2012-10-17"
    Statement = [
      { Sid = "Quellen", Effect = "Allow", Action = ["s3:GetObject"], Resource = ["${local.arn_bucket}/${local.export}/metadata/*", "${local.arn_bucket}/${local.export}/data/*", "${local.arn_bucket}/model-usage/*"] },
      { Sid = "Auflisten", Effect = "Allow", Action = ["s3:ListBucket"], Resource = [local.arn_bucket], Condition = { StringLike = { "s3:prefix" = ["${local.export}/metadata/*", "${local.export}/data/*", "model-usage/*", "kosten/${local.spec.factory}/*"] } } },
      { Sid = "Abfrageergebnisse", Effect = "Allow", Action = ["s3:GetObject", "s3:PutObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"], Resource = ["${local.arn_bucket}/athena-results/*"] },
      { Sid = "Region", Effect = "Allow", Action = ["s3:GetBucketLocation"], Resource = [local.arn_bucket] },
      { Sid = "Tagesdateien", Effect = "Allow", Action = ["s3:GetObject", "s3:PutObject"], Resource = ["${local.arn_bucket}/kosten/${local.spec.factory}/*"] },
      { Sid = "Athena", Effect = "Allow", Action = ["athena:StartQueryExecution", "athena:GetQueryExecution", "athena:GetQueryResults", "athena:StopQueryExecution", "athena:GetWorkGroup"], Resource = ["arn:aws:athena:${local.spec.region}:${local.spec.account}:workgroup/${local.workgroup}"] },
      { Sid = "GlueLesen", Effect = "Allow", Action = ["glue:GetDatabase", "glue:GetDatabases", "glue:GetTable", "glue:GetTables"], Resource = distinct(concat(local.raw_glue, local.view_glue)) },
      # GetTableVersions: dbt-athena 1.11.1 lists a view's versions after each replacement and fails the model without it.
      { Sid = "Views", Effect = "Allow", Action = ["glue:CreateTable", "glue:UpdateTable", "glue:GetTableVersions"], Resource = local.view_glue },
      # Argo CD's read-only token of the declaration repository (infra/forgejo-bau), under the AWS managed key of Secrets Manager.
      { Sid = "Deklaration", Effect = "Allow", Action = ["secretsmanager:GetSecretValue"], Resource = ["arn:aws:secretsmanager:${local.spec.region}:${local.spec.account}:secret:fabrik/${local.spec.factory}/${var.installation}/argocd/argocd-deklaration-??????"] },
    ]
  }
}

resource "aws_iam_policy" "publisher" {
  lifecycle {
    enabled = local.an
  }
  name   = "${var.installation}-kosten-publisher"
  policy = jsonencode(local.publisher)
}

resource "aws_iam_role" "publisher" {
  lifecycle {
    enabled = local.an
  }
  name = "${var.installation}-kosten-publisher"
  assume_role_policy = jsonencode({ Version = "2012-10-17", Statement = [{
    Effect = "Allow", Principal = { Service = "pods.eks.amazonaws.com" }, Action = ["sts:AssumeRole", "sts:TagSession"],
    Condition = { StringEquals = {
      "aws:RequestTag/eks-cluster-arn"            = "arn:aws:eks:${local.spec.region}:${local.spec.account}:cluster/${var.installation}"
      "aws:RequestTag/kubernetes-namespace"       = "kosten"
      "aws:RequestTag/kubernetes-service-account" = "kosten-publisher"
    } }
  }] })
  permissions_boundary = aws_iam_policy.publisher.arn
}

resource "aws_iam_role_policy_attachment" "publisher" {
  lifecycle {
    enabled = local.an
  }
  role       = aws_iam_role.publisher.name
  policy_arn = aws_iam_policy.publisher.arn
}

resource "aws_eks_pod_identity_association" "publisher" {
  lifecycle {
    enabled = local.an
  }
  cluster_name    = var.installation
  namespace       = "kosten"
  service_account = "kosten-publisher"
  role_arn        = aws_iam_role.publisher.arn
}

# Write-only Pod Identity for observability/otel-collector (Issue #106): writes gateway model-usage JSON lines
# strictly under model-usage/* in the installation's cost bucket, with zero read/list/delete/Athena/Secrets permissions.
locals {
  model_usage_writer = {
    Version = "2012-10-17"
    Statement = [{
      Sid      = "WriteModelUsage"
      Effect   = "Allow"
      Action   = ["s3:PutObject"]
      Resource = ["${local.arn_bucket}/model-usage/*"]
    }]
  }
}

resource "aws_iam_policy" "model_usage_writer" {
  lifecycle {
    enabled = local.an && local.has_core
  }
  name   = "${var.installation}-model-usage-writer"
  policy = jsonencode(local.model_usage_writer)
}

resource "aws_iam_role" "model_usage_writer" {
  lifecycle {
    enabled = local.an && local.has_core
  }
  name = "${var.installation}-model-usage-writer"
  assume_role_policy = jsonencode({ Version = "2012-10-17", Statement = [{
    Effect = "Allow", Principal = { Service = "pods.eks.amazonaws.com" }, Action = ["sts:AssumeRole", "sts:TagSession"],
    Condition = { StringEquals = {
      "aws:RequestTag/eks-cluster-arn"            = "arn:aws:eks:${local.spec.region}:${local.spec.account}:cluster/${var.installation}"
      "aws:RequestTag/kubernetes-namespace"       = "observability"
      "aws:RequestTag/kubernetes-service-account" = "otel-collector"
    } }
  }] })
  permissions_boundary = aws_iam_policy.model_usage_writer.arn
}

resource "aws_iam_role_policy_attachment" "model_usage_writer" {
  lifecycle {
    enabled = local.an && local.has_core
  }
  role       = aws_iam_role.model_usage_writer.name
  policy_arn = aws_iam_policy.model_usage_writer.arn
}

resource "aws_eks_pod_identity_association" "model_usage_writer" {
  lifecycle {
    enabled = local.an && local.has_core
  }
  cluster_name    = var.installation
  namespace       = "observability"
  service_account = "otel-collector"
  role_arn        = aws_iam_role.model_usage_writer.arn
}

# Read-only Pod Identity for kosten/kosten-api: reads published daily CUR snapshots and MTD metadata strictly under
# kosten/<factory>/* in the installation's cost bucket, with zero write, Athena, Glue, Secrets Manager, or RDS permissions.
locals {
  kosten_api = {
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "ReadCostSnapshots"
        Effect   = "Allow"
        Action   = ["s3:GetObject"]
        Resource = ["${local.arn_bucket}/kosten/${local.spec.factory}/*"]
      },
      {
        Sid      = "ListCostSnapshots"
        Effect   = "Allow"
        Action   = ["s3:ListBucket"]
        Resource = [local.arn_bucket]
        Condition = {
          StringLike = {
            "s3:prefix" = ["kosten/${local.spec.factory}/*"]
          }
        }
      },
      {
        Sid      = "BucketLocation"
        Effect   = "Allow"
        Action   = ["s3:GetBucketLocation"]
        Resource = [local.arn_bucket]
      },
    ]
  }
}

resource "aws_iam_policy" "kosten_api" {
  lifecycle {
    enabled = local.kosten_api_an
  }
  name   = "${var.installation}-kosten-api"
  policy = jsonencode(local.kosten_api)
}

resource "aws_iam_role" "kosten_api" {
  lifecycle {
    enabled = local.kosten_api_an
  }
  name = "${var.installation}-kosten-api"
  assume_role_policy = jsonencode({ Version = "2012-10-17", Statement = [{
    Effect = "Allow", Principal = { Service = "pods.eks.amazonaws.com" }, Action = ["sts:AssumeRole", "sts:TagSession"],
    Condition = { StringEquals = {
      "aws:RequestTag/eks-cluster-arn"            = "arn:aws:eks:${local.spec.region}:${local.spec.account}:cluster/${var.installation}"
      "aws:RequestTag/kubernetes-namespace"       = "kosten"
      "aws:RequestTag/kubernetes-service-account" = "kosten-api"
    } }
  }] })
  permissions_boundary = aws_iam_policy.kosten_api.arn
}

resource "aws_iam_role_policy_attachment" "kosten_api" {
  lifecycle {
    enabled = local.kosten_api_an
  }
  role       = aws_iam_role.kosten_api.name
  policy_arn = aws_iam_policy.kosten_api.arn
}

resource "aws_eks_pod_identity_association" "kosten_api" {
  lifecycle {
    enabled = local.kosten_api_an
  }
  cluster_name    = var.installation
  namespace       = "kosten"
  service_account = "kosten-api"
  role_arn        = aws_iam_role.kosten_api.arn
}

output "ledger" {
  value = local.an ? {
    workgroup               = aws_athena_workgroup.ledger.name
    region                  = local.spec.region
    results                 = local.results
    expected_bucket_owner   = local.spec.account
    bytes_scanned_per_query = 100000000
    raw_schema              = aws_glue_catalog_database.ledger[local.raw_schema].name
    view_schema             = aws_glue_catalog_database.ledger[local.view_schema].name
  } : null
}
