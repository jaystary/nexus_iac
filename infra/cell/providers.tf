# Shared by the two roots; the reusable Cell graph must not configure providers.
provider "aws" {
  region              = local.spec.region
  allowed_account_ids = [local.spec.account]
  default_tags {
    tags = merge(yamldecode(templatefile("${path.module}/../tags.yaml", { eigner = "installation.${local.name}" })), {
      "fabrik.example.org/installation" = local.name
      "fabrik.example.org/typ"          = local.spec.typ
      "fabrik.example.org/factory"      = local.spec.factory
    })
  }
}

provider "aws" {
  alias               = "billing"
  region              = "us-east-1"
  allowed_account_ids = [local.spec.account]
  default_tags {
    tags = merge(yamldecode(templatefile("${path.module}/../tags.yaml", { eigner = "installation.${local.name}" })), {
      "fabrik.example.org/installation" = local.name
      "fabrik.example.org/typ"          = local.spec.typ
      "fabrik.example.org/factory"      = local.spec.factory
    })
  }
}
