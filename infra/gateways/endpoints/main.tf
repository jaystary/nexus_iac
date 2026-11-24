# Private STS and Secrets Manager for the model route (E-71). A NetworkPolicy cannot name a host, and the
# public addresses of these names change every minute; with private DNS they resolve into one fixed subnet.
terraform {
  required_version = ">= 1.11.0"
  # State in the cell state bucket; only the bucket comes from `tofu init -backend-config=bucket=…`, so no account number lives here.
  backend "s3" {
    key                  = "gateways-endpoints.tfstate"
    workspace_key_prefix = "installations"
    region               = "eu-central-1"
    encrypt              = true
    use_lockfile         = true
  }
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.69.1"
    }
  }
}

variable "installation" {
  type        = string
  description = "Cell whose manifest infra/installationen/<installation>.yaml names account, region, Factory and the prefix of the account-wide names (spec 11, Kontoweite Namen)."
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{0,19}[a-z0-9]$", var.installation))
    error_message = "installation must be an installation name: 2 to 21 characters, lowercase letters, digits and hyphens, starting with a letter."
  }
}

locals {
  spec         = yamldecode(file("${path.module}/../../installationen/${var.installation}.yaml")).spec
  account      = local.spec.account
  region       = local.spec.region
  installation = var.installation
  workspace    = var.installation
  tags = merge(yamldecode(templatefile("${path.module}/../../tags.yaml", { eigner = "installation.${local.installation}" })), {
    "fabrik.example.org/installation" = local.installation
    "fabrik.example.org/factory"      = local.spec.factory
    "fabrik.example.org/stream"       = "plattform"
    "fabrik.example.org/task"         = "t-1104-a-bis-z"
    "fabrik.example.org/agent"        = "model-route"
    "fabrik.example.org/typ"          = local.spec.typ
    "fabrik:factory"                  = local.spec.factory
    "fabrik:stream"                   = "plattform"
    "fabrik:task"                     = "t-1104-a-bis-z"
    "fabrik:agent"                    = "model-route"
  })
}

provider "aws" {
  region              = local.region
  allowed_account_ids = [local.account]
  default_tags { tags = local.tags }
}

data "aws_vpc" "cell" {
  tags = { Name = local.installation }
  lifecycle {
    # The state lives in the installation's own workspace.
    precondition {
      condition     = terraform.workspace == local.workspace
      error_message = "The workspace must be the installation itself."
    }
  }
}

# The node pool's AZ; one AZ is the smallest variant, other AZs reach it across the VPC.
resource "aws_subnet" "endpoints" {
  vpc_id            = data.aws_vpc.cell.id
  availability_zone = "${local.region}a"
  cidr_block        = cidrsubnet(data.aws_vpc.cell.cidr_block, 12, 4064)
  tags              = { Name = "${local.installation}-endpoints" }
}

resource "aws_security_group" "endpoints" {
  name        = "${local.installation}-model-route-endpoints"
  description = "STS and Secrets Manager endpoints: HTTPS from the cell only"
  vpc_id      = data.aws_vpc.cell.id
  ingress {
    description = "cell"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = [data.aws_vpc.cell.cidr_block]
  }
}

resource "aws_vpc_endpoint" "service" {
  for_each            = toset(["sts", "secretsmanager"])
  vpc_id              = data.aws_vpc.cell.id
  service_name        = "com.amazonaws.${local.region}.${each.key}"
  vpc_endpoint_type   = "Interface"
  private_dns_enabled = true
  subnet_ids          = [aws_subnet.endpoints.id]
  security_group_ids  = [aws_security_group.endpoints.id]
  tags                = { Name = "${local.installation}-${each.key}" }
}

output "endpoint_subnet" {
  value = aws_subnet.endpoints.cidr_block
}
