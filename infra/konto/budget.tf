# Budget alarms and cost tags belong to the account, not to a Cell lifecycle (Spec 55 P3, E17.4b).
locals {
  budget              = local.konto.spec.budgetDeckel
  budget_installation = yamldecode(file("${dirname(var.konto_datei)}/${local.budget.installationDatei}"))
  budget_name         = "${local.budget_installation.metadata.name}-vor-steuern"
  monthly_euro        = local.budget_installation.spec.budgetDeckel.euroProMonat
  monthly_usd         = floor(local.monthly_euro * local.budget.usdProEuro * 100) / 100
  budget_imports      = try(local.budget.uebernehmen, false) ? toset(["${local.konto.metadata.name}:${local.budget_name}"]) : toset([])
  cost_tags           = { for tag in values(local.konto.spec.costAllocationTags) : tag.schluessel => tag }
  tag_imports         = { for key, tag in local.cost_tags : key => key if try(tag.uebernehmen, false) }
}

provider "aws" {
  alias               = "billing"
  region              = "us-east-1" # AWS Billing endpoint, not the account's data region.
  allowed_account_ids = [local.konto.metadata.name]
  default_tags {
    # Retain the existing budget's ownership tag during adoption.
    tags = yamldecode(templatefile("${path.module}/../tags.yaml", { eigner = "installation.${local.budget_installation.metadata.name}" }))
  }
}

data "aws_secretsmanager_secret_version" "budget_recipient" {
  secret_id = local.budget.empfaengerSecret
}

resource "aws_budgets_budget" "account" {
  provider = aws.billing

  account_id        = local.konto.metadata.name
  name              = local.budget_name
  budget_type       = "COST"
  limit_amount      = format("%.2f", local.monthly_usd)
  limit_unit        = "USD"
  time_unit         = "MONTHLY"
  time_period_start = "${local.budget.periodeAb}_00:00"
  metrics           = ["NetUnblendedCost"]

  filter_expression {
    and {
      or {
        tags {
          key    = "fabrik.example.org/installation"
          values = local.budget.installationen
        }
      }
      or {
        tags {
          key    = "aws:eks:cluster-name"
          values = local.budget.installationen
        }
      }
    }
    and {
      not {
        dimensions {
          key    = "RECORD_TYPE"
          values = ["Tax"]
        }
      }
    }
  }

  dynamic "notification" {
    for_each = toset(local.budget.schwellenProzent)
    content {
      comparison_operator        = "GREATER_THAN"
      threshold                  = notification.value
      threshold_type             = "PERCENTAGE"
      notification_type          = "ACTUAL"
      subscriber_email_addresses = [data.aws_secretsmanager_secret_version.budget_recipient.secret_string]
    }
  }

  tags = {
    "fabrik.example.org/installation"       = local.budget_installation.metadata.name
    "fabrik.example.org/factory"            = local.budget_installation.spec.factory
    "fabrik.example.org/exchange-rate-date" = local.budget.kursdatum
  }

  lifecycle {
    prevent_destroy = true
    precondition {
      condition = (
        local.budget_installation.spec.account == local.konto.metadata.name &&
        local.monthly_euro > 0 && local.budget.euroProUtcTag > 0 && local.budget.usdProEuro > 0 &&
        can(formatdate("YYYY-MM-DD", "${local.budget.kursdatum}T00:00:00Z")) &&
        can(formatdate("YYYY-MM-DD", "${local.budget.periodeAb}T00:00:00Z")) &&
        length(local.budget.schwellenProzent) > 0 && length(local.budget.schwellenProzent) <= 5 &&
        alltrue([for threshold in local.budget.schwellenProzent : threshold > 0 && threshold <= 100])
      )
      error_message = "Budget limits and exchange rate must be positive, the date valid and one to five thresholds between 0 and 100 percent."
    }
    precondition {
      condition     = can(regex("^[^[:space:]@]+@[^[:space:]@]+\\.[^[:space:]@]+$", data.aws_secretsmanager_secret_version.budget_recipient.secret_string))
      error_message = "The referenced secret must hold one valid notification email address as SecretString."
    }
  }
}

resource "aws_ce_cost_allocation_tag" "account" {
  for_each = local.cost_tags
  provider = aws.billing

  tag_key = each.key
  status  = "Active"
  lifecycle {
    prevent_destroy = true
  }
}

import {
  for_each = local.budget_imports
  to       = aws_budgets_budget.account
  id       = each.value
}

import {
  for_each = local.tag_imports
  to       = aws_ce_cost_allocation_tag.account[each.key]
  id       = each.value
}

output "budget_before_tax" {
  description = "Account budget limits and exchange-rate provenance; never includes the recipient."
  value = {
    cell               = local.budget_installation.metadata.name
    eur                = local.monthly_euro
    usd                = local.monthly_usd
    usd_per_euro       = local.budget.usdProEuro
    exchange_rate_date = local.budget.kursdatum
    thresholds_percent = local.budget.schwellenProzent
  }
}
