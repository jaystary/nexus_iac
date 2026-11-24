# Account level (Spec 55 P3, E17.4/E17.4b): state bucket, budget and cost tags. The account file owns the inputs
# and references the Cell manifest, which remains the single owner of its monthly EUR budget.
terraform {
  required_version = ">= 1.11.0"
  required_providers {
    aws = { source = "hashicorp/aws", version = "6.69.1" }
  }
  # State in its own bucket; bucket and region come from the account file through -backend-config (README).
  backend "s3" {
    key          = "installations/konto.tfstate"
    encrypt      = true
    use_lockfile = true
  }
}

variable "konto_datei" {
  type        = string
  description = "Pfad der Account-Datei infra/konten/<account>.yaml (relativ zu infra/konto oder absolut). Wirkung: wählt Account, Region, State-Bucket, Budget und Kostentags; Tofu verweigert jeden anderen Account. Änderbar: nie für einen bestehenden State."
  validation {
    condition     = can(regex("(^|/)[0-9]{12}\\.yaml$", var.konto_datei)) && try(yamldecode(file(var.konto_datei)).metadata.name == trimsuffix(basename(var.konto_datei), ".yaml"), false)
    error_message = "konto_datei must be an account file <account>.yaml whose metadata.name equals the file name."
  }
  # Also outside run --all, where the exclude of the unit does not hold: only an account of ours is written here.
  validation {
    condition     = try(yamldecode(file(var.konto_datei)).spec.kontoObjekte == "eigen", false)
    error_message = "The account file must say spec.kontoObjekte: eigen; with vorhanden (or without the key) another repository owns the state bucket, the budget and the cost tags, and infra/konto writes nothing."
  }
}

locals {
  konto  = yamldecode(file(var.konto_datei))
  bucket = local.konto.spec.stateBucket.name
  # Adopt the bucket created by the Cell 01 root instead of creating it (konto.schema.json, uebernehmen).
  uebernehmen = try(local.konto.spec.stateBucket.uebernehmen, false) ? toset([local.bucket]) : toset([])
}

provider "aws" {
  region              = local.konto.spec.region
  allowed_account_ids = [local.konto.metadata.name]
  default_tags {
    tags = merge(yamldecode(templatefile("${path.module}/../tags.yaml", { eigner = "konto.${local.konto.metadata.name}" })), {
      "fabrik.example.org/stream" = "plattform"
      "fabrik.example.org/task"   = "t-1108-konto"
      "fabrik.example.org/agent"  = "konto"
    })
  }
}

resource "aws_s3_bucket" "state" {
  bucket        = local.bucket
  force_destroy = false
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_versioning" "state" {
  bucket = aws_s3_bucket.state.id
  versioning_configuration {
    status = "Enabled"
  }
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_public_access_block" "state" {
  bucket                  = aws_s3_bucket.state.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_ownership_controls" "state" {
  bucket = aws_s3_bucket.state.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "state" {
  bucket = aws_s3_bucket.state.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_policy" "state" {
  bucket = aws_s3_bucket.state.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "DenyInsecureTransport"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = [aws_s3_bucket.state.arn, "${aws_s3_bucket.state.arn}/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })
  lifecycle {
    prevent_destroy = true
  }
}

# Import IDs of all six resources are the bucket name. Moves across roots cannot use `moved`; the Cell root forgot
# them with `removed` (E17.4, since deleted). OpenTofu tests cannot import, so the mock tests set uebernehmen false.
import {
  for_each = local.uebernehmen
  to       = aws_s3_bucket.state
  id       = each.value
}
import {
  for_each = local.uebernehmen
  to       = aws_s3_bucket_versioning.state
  id       = each.value
}
import {
  for_each = local.uebernehmen
  to       = aws_s3_bucket_public_access_block.state
  id       = each.value
}
import {
  for_each = local.uebernehmen
  to       = aws_s3_bucket_ownership_controls.state
  id       = each.value
}
import {
  for_each = local.uebernehmen
  to       = aws_s3_bucket_server_side_encryption_configuration.state
  id       = each.value
}
import {
  for_each = local.uebernehmen
  to       = aws_s3_bucket_policy.state
  id       = each.value
}

output "state_backend" {
  description = "Backend settings for every root of the account (-backend-config); grants nothing."
  value = {
    bucket                = aws_s3_bucket.state.bucket
    region                = local.konto.spec.region
    expected_bucket_owner = local.konto.metadata.name
    encrypt               = true
    use_lockfile          = true
  }
}
