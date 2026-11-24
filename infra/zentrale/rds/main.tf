# PostgreSQL 16 of the Zentrale (spec 10 "Zentrale-Datenbank"): Event Log and Temporal on one small instance.
# Module of infra/zentrale/wurzel; the network is found by the cell's tags, provider and default tags come from the root.
terraform {
  required_version = ">= 1.11.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.69.1"
    }
  }
}

variable "installation" {
  type        = string
  description = "Cell name; the cluster, the network tags and every name below derive from it."
}

variable "wegwerf" {
  type        = bool
  description = "A rebuild probe (wiederaufbauVon) is torn down with its cell; every other cell keeps deletion protection."
}

variable "endet" {
  type        = bool
  description = "A throw-away Cell (a date in lebensdauer, spec 11 \"Abbau einer Cell\"): no deletion protection and no final snapshot."
}

variable "klasse" {
  type        = string
  description = "Instance class (input rds.klasse)."
  validation {
    condition     = contains(["db.t4g.micro", "db.t4g.small", "db.t4g.medium"], var.klasse)
    error_message = "Only the Graviton burst classes of the input schema."
  }
}

variable "speicher_gb" {
  type        = number
  description = "gp3 storage in GB (input rds.speicherGb)."
}

variable "sicherung_tage" {
  type        = number
  description = "Automated backup retention in days (input rds.sicherungTage), also the point-in-time window."
}

data "aws_vpc" "cell" {
  tags = { "fabrik.example.org/installation" = var.installation, Name = var.installation }
}

data "aws_subnets" "private" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.cell.id]
  }
  tags = { "fabrik.example.org/installation" = var.installation, Name = "${var.installation}-private-*" }
}

# EKS tags its own cluster security group; every node pool of the cell carries it.
data "aws_security_group" "cluster" {
  vpc_id = data.aws_vpc.cell.id
  tags   = { "aws:eks:cluster-name" = var.installation }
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
    security_groups = [data.aws_security_group.cluster.id]
  }
}

# Fixed at creation, so a rebuilt cell gets a new final snapshot name instead of colliding with the kept one.
resource "terraform_data" "created" {
  input = formatdate("YYYYMMDDhhmm", plantimestamp())
  lifecycle {
    ignore_changes = [input]
  }
}

resource "aws_db_instance" "zentrale" {
  identifier        = "${var.installation}-zentrale"
  engine            = "postgres"
  engine_version    = "16"
  instance_class    = var.klasse
  allocated_storage = var.speicher_gb
  storage_type      = "gp3"
  multi_az          = false
  # AWS-managed key: the final snapshot outlives the cell and its own KMS key.
  storage_encrypted           = true
  publicly_accessible         = false
  db_subnet_group_name        = aws_db_subnet_group.zentrale.name
  vpc_security_group_ids      = [aws_security_group.rds.id]
  username                    = "fabrik_admin"
  manage_master_user_password = true
  backup_retention_period     = var.sicherung_tage
  copy_tags_to_snapshot       = true
  deletion_protection         = !var.wegwerf && !var.endet
  skip_final_snapshot         = var.endet
  final_snapshot_identifier   = "${var.installation}-zentrale-final-${terraform_data.created.input}"
}

output "database" {
  value = {
    address        = aws_db_instance.zentrale.address
    port           = aws_db_instance.zentrale.port
    master_secret  = one(aws_db_instance.zentrale.master_user_secret[*].secret_arn)
    final_snapshot = aws_db_instance.zentrale.final_snapshot_identifier
  }
}
