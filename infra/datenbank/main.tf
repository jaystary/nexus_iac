# The installation's database (SPEC 6.7): one RDS for PostgreSQL instance, single-AZ, in the private subnets.
# Class, engine version, size and backup days come from spec.datenbank of the manifest. The databases and owner roles
# (bootstrap.sql) are written by the Job datenbank-rollen of the release zentrale, the only one that reaches the instance.
terraform {
  required_version = ">= 1.11.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.69.1"
    }
  }
  # Bucket and region come from the unit (root.hcl); the workspace is the installation, so the state lands at
  # installations/<installation>/datenbank.tfstate.
  backend "s3" {
    key                  = "datenbank.tfstate"
    workspace_key_prefix = "installations"
    encrypt              = true
    use_lockfile         = true
  }
}

variable "installation" {
  type        = string
  description = "Installation name; the cluster, the network tags and every name below derive from it."
}

variable "endet" {
  type        = bool
  nullable    = false
  description = "A throw-away installation (root.hcl, endet): no deletion protection and no final snapshot."
}

locals {
  spec  = yamldecode(file("${path.module}/../installationen/${var.installation}.yaml")).spec
  konto = yamldecode(file("${path.module}/../konten/${local.spec.account}.yaml")).spec
  db    = local.spec.datenbank
  major = split(".", local.db.version)[0]
  # Days of automated backups, the window of a point-in-time restore (SPEC 6.7).
  tage = try(local.db.sicherungTage, 7)
}

provider "aws" {
  region              = local.spec.region
  allowed_account_ids = [local.spec.account]
  default_tags {
    tags = merge(yamldecode(templatefile("${path.module}/../tags.yaml", { eigner = "datenbank.${var.installation}" })), {
      "fabrik.example.org/installation" = var.installation
      "fabrik.example.org/typ"          = local.spec.typ
      "fabrik.example.org/factory"      = local.spec.factory
      "fabrik.example.org/stream"       = "plattform"
      "fabrik.example.org/task"         = "t-1031-zentrale"
      "fabrik.example.org/agent"        = "datenbank"
    })
  }
}

data "aws_vpc" "cell" {
  tags = { "fabrik.example.org/installation" = var.installation, Name = var.installation }
  lifecycle {
    precondition {
      condition     = terraform.workspace == var.installation
      error_message = "The workspace must be the installation; the state key binds the database to it."
    }
    # The schema's rules again, because tofu does not read the schema.
    precondition {
      condition     = can(regex("^db\\.t4g\\.(micro|small|medium)$", local.db.klasse)) && can(regex("^[0-9]+\\.[0-9]+$", local.db.version))
      error_message = "spec.datenbank.klasse is db.t4g.micro, small or medium; spec.datenbank.version is <major>.<minor>."
    }
    # 0 would turn automated backups and point-in-time restore off.
    precondition {
      condition     = local.tage >= 1 && local.tage <= 35
      error_message = "spec.datenbank.sicherungTage is 1 to 35 days."
    }
  }
}

data "aws_subnets" "private" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.cell.id]
  }
  tags = { "fabrik.example.org/installation" = var.installation, Name = "${var.installation}-private-*" }
}

# The installation's key (output ebs_key_arn of infra/cell; the teardown keeps KMS keys, so a kept snapshot stays readable)
# and the cluster security group EKS made (output cluster.security_group_id), which every node of the installation carries.
data "terraform_remote_state" "cell" {
  backend   = "s3"
  workspace = var.installation
  config = {
    bucket               = local.konto.stateBucket.name
    key                  = "cell.tfstate"
    workspace_key_prefix = "installations"
    region               = local.konto.region
  }
}

resource "aws_db_subnet_group" "zentrale" {
  name       = "${var.installation}-zentrale"
  subnet_ids = data.aws_subnets.private.ids
}

resource "aws_security_group" "rds" {
  name        = "${var.installation}-zentrale-rds"
  description = "PostgreSQL from cluster nodes only"
  vpc_id      = data.aws_vpc.cell.id
  ingress {
    description     = "postgres"
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [data.terraform_remote_state.cell.outputs.cluster.security_group_id]
  }
}

# Every connection is TLS; the clients verify the server with rds-ca/<region>-bundle.pem. rds.force_ssl is static: RDS takes
# it only with pending-reboot, and a new instance starts with it.
resource "aws_db_parameter_group" "zentrale" {
  name   = "${var.installation}-zentrale-pg${local.major}"
  family = "postgres${local.major}"
  parameter {
    name         = "rds.force_ssl"
    value        = "1"
    apply_method = "pending-reboot"
  }
  lifecycle {
    # A new major's group exists before the instance moves to it.
    create_before_destroy = true
  }
}

# Fixed at creation, so a rebuilt installation gets a new final snapshot name instead of colliding with the kept one.
resource "terraform_data" "created" {
  input = formatdate("YYYYMMDDHHmm", plantimestamp())
  lifecycle {
    ignore_changes = [input]
  }
}

resource "aws_db_instance" "zentrale" {
  identifier                  = "${var.installation}-zentrale"
  engine                      = "postgres"
  engine_version              = local.db.version
  auto_minor_version_upgrade  = true
  instance_class              = local.db.klasse
  allocated_storage           = local.db.speicherGb
  storage_type                = "gp3"
  multi_az                    = false
  storage_encrypted           = true
  kms_key_id                  = data.terraform_remote_state.cell.outputs.ebs_key_arn
  publicly_accessible         = false
  db_subnet_group_name        = aws_db_subnet_group.zentrale.name
  vpc_security_group_ids      = [aws_security_group.rds.id]
  parameter_group_name        = aws_db_parameter_group.zentrale.name
  username                    = "fabrik_admin"
  manage_master_user_password = true
  backup_retention_period     = local.tage
  copy_tags_to_snapshot       = true
  deletion_protection         = !var.endet
  skip_final_snapshot         = var.endet
  final_snapshot_identifier   = var.endet ? null : "${var.installation}-zentrale-final-${terraform_data.created.input}"
  # A durable installation keeps its automated backups beside the final snapshot.
  delete_automated_backups = var.endet
  lifecycle {
    # The input names the version at creation. RDS upgrades minors in its window; a major upgrade is its own change (SPEC 6.7).
    ignore_changes = [engine_version]
    # Lifted only by the generated abbau_override.tf of a throw-away installation's teardown (terragrunt.hcl).
    prevent_destroy = true
    # The parameter group follows spec.datenbank.version, which only names the version at creation (ignore_changes above):
    # a new major there would move the running instance to a group of the other family. The plan stops instead.
    postcondition {
      condition     = split(".", self.engine_version)[0] == local.major
      error_message = "spec.datenbank.version names another major than the instance runs; a major upgrade is its own change (SPEC 6.7)."
    }
  }
}

output "database" {
  description = "Address, port, master secret ARN and final snapshot name of the instance; never a value of a secret."
  value = {
    address        = aws_db_instance.zentrale.address
    port           = aws_db_instance.zentrale.port
    master_secret  = one(aws_db_instance.zentrale.master_user_secret[*].secret_arn)
    final_snapshot = aws_db_instance.zentrale.final_snapshot_identifier
  }
}
