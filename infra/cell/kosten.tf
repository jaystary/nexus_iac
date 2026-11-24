# CUR 2.0 collection (spec 25). SCAD and cost-tag activation are payer prerequisites.

locals {
  cost_prefix = "cur"
  # A Cell with an end, the date identity.tf stores (spec 11, "Abbau einer Cell"): its costs bucket empties with its
  # destroy, set at birth like every bucket of such a Cell; Cell 01 and every permanent Cell keep false.
  endet = !local.disposable_installation && try(local.spec.lebensdauer, "dauerhaft") != "dauerhaft"
  # The cost report is account-wide: only an installation of an account whose objects this repository owns makes one.
  kosten = local.owns_shared_resources && local.konto_eigen
  # This Cell and every disposable Cell whose manifest names it in wiederaufbauVon (they share its account and budget).
  cost_cells = concat([local.name], sort([
    for f in fileset("${path.module}/../installationen", "*.yaml") : trimsuffix(f, ".yaml")
    if try(yamldecode(file("${path.module}/../installationen/${f}")).spec.wiederaufbauVon, "") == local.name
  ]))
  cost_query = <<-SQL
    SELECT
      identity_line_item_id,
      bill_billing_period_start_date,
      bill_billing_period_end_date,
      line_item_usage_start_date,
      line_item_usage_end_date,
      line_item_line_item_type,
      line_item_product_code,
      line_item_usage_type,
      line_item_operation,
      line_item_resource_id,
      line_item_usage_amount,
      pricing_unit,
      line_item_currency_code,
      line_item_unblended_cost,
      line_item_net_unblended_cost,
      reservation_effective_cost,
      reservation_net_effective_cost,
      savings_plan_savings_plan_effective_cost,
      savings_plan_net_savings_plan_effective_cost,
      split_line_item_parent_resource_id,
      split_line_item_reserved_usage,
      split_line_item_actual_usage,
      split_line_item_split_usage,
      split_line_item_split_usage_ratio,
      split_line_item_split_cost,
      split_line_item_unused_cost,
      split_line_item_net_split_cost,
      split_line_item_net_unused_cost,
      resource_tags.user_fabrik_example_org_factory AS factory,
      resource_tags.user_fabrik_example_org_installation AS cell,
      resource_tags.user_fabrik_example_org_stream AS stream,
      resource_tags.user_fabrik_example_org_task AS task,
      resource_tags.user_fabrik_example_org_agent AS agent,
      resource_tags.aws_eks_cluster_name AS eks_cluster,
      resource_tags.aws_eks_namespace AS eks_namespace
    FROM COST_AND_USAGE_REPORT
    WHERE resource_tags.user_fabrik_example_org_installation IN (${join(", ", formatlist("'%s'", local.cost_cells))})
       OR resource_tags.aws_eks_cluster_name IN (${join(", ", formatlist("'%s'", local.cost_cells))})
  SQL
}

resource "aws_s3_bucket" "kosten" {
  lifecycle {
    enabled = local.kosten
  }

  bucket        = "${local.name}-${local.spec.account}-kosten"
  force_destroy = local.endet
}

resource "aws_s3_bucket_versioning" "kosten" {
  lifecycle {
    enabled = local.kosten
  }

  bucket = aws_s3_bucket.kosten.bucket
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_public_access_block" "kosten" {
  lifecycle {
    enabled = local.kosten
  }

  bucket                  = aws_s3_bucket.kosten.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "kosten" {
  lifecycle {
    enabled = local.kosten
  }

  bucket = aws_s3_bucket.kosten.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "kosten" {
  lifecycle {
    enabled = local.kosten
  }

  bucket = aws_s3_bucket.kosten.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_policy" "kosten" {
  lifecycle {
    enabled = local.kosten
  }

  bucket = aws_s3_bucket.kosten.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "AllowOwnBillingExport"
        Effect    = "Allow"
        Principal = { Service = "bcm-data-exports.amazonaws.com" }
        Action    = "s3:PutObject"
        Resource  = "${aws_s3_bucket.kosten.arn}/*"
        Condition = {
          StringEquals = { "aws:SourceAccount" = local.spec.account }
          ArnLike      = { "aws:SourceArn" = "arn:aws:bcm-data-exports:us-east-1:${local.spec.account}:export/*" }
        }
      },
      {
        Sid       = "DenyInsecureTransport"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource  = [aws_s3_bucket.kosten.arn, "${aws_s3_bucket.kosten.arn}/*"]
        Condition = { Bool = { "aws:SecureTransport" = "false", "aws:PrincipalIsAWSService" = "false" } }
      }
    ]
  })
}

resource "aws_bcmdataexports_export" "kosten" {
  lifecycle {
    enabled = local.kosten
  }

  provider = aws.billing

  export {
    name = "${local.name}-kosten"
    # The provider replaces the export on description changes; scope lives in the query.
    description = "Hourly CUR 2.0 and EKS split costs for ${local.name} only"
    data_query {
      query_statement = local.cost_query
      table_configurations = {
        COST_AND_USAGE_REPORT = {
          BILLING_VIEW_ARN                      = "arn:aws:billing::${local.spec.account}:billingview/primary"
          TIME_GRANULARITY                      = "HOURLY"
          INCLUDE_RESOURCES                     = "TRUE"
          INCLUDE_SPLIT_COST_ALLOCATION_DATA    = "TRUE"
          INCLUDE_CAPACITY_RESERVATION_DATA     = "FALSE"
          INCLUDE_IAM_PRINCIPAL_DATA            = "FALSE"
          INCLUDE_MANUAL_DISCOUNT_COMPATIBILITY = "FALSE"
        }
      }
    }
    destination_configurations {
      s3_destination {
        s3_bucket = aws_s3_bucket.kosten.bucket
        s3_prefix = local.cost_prefix
        s3_region = local.spec.region
        s3_output_configurations {
          compression = "PARQUET"
          format      = "PARQUET"
          output_type = "CUSTOM"
          overwrite   = "OVERWRITE_REPORT"
        }
      }
    }
    refresh_cadence {
      frequency = "SYNCHRONOUS"
    }
  }

  depends_on = [
    aws_s3_bucket_policy.kosten,
    aws_s3_bucket_public_access_block.kosten,
    aws_s3_bucket_ownership_controls.kosten,
    aws_s3_bucket_server_side_encryption_configuration.kosten,
  ]
}

output "kosten" {
  value = local.kosten ? {
    export_arn = aws_bcmdataexports_export.kosten.arn
    bucket     = aws_s3_bucket.kosten.bucket
    prefix     = local.cost_prefix
    region     = local.spec.region
  } : null
}
