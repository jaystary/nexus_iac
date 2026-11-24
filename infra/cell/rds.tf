# Opt-in shared Cell-RDS PostgreSQL 16 for ProjectSpaces (Spec 64 section 1.1 D2, 3.1, 6.2; AK-64-18/22).
# Strictly separate from the Zentrale RDS instance (Event Log & Temporal). Unset or aktiv = false plans zero
# resources; disposable rebuild Cells (!local.disposable_installation) never plan Cell-RDS even if requested.

# shortcut: tofu test cannot swap the manifest of its workspace, so this stands in for spec.cellRds in tests only;
# drop it once tofu test can swap a manifest per run.
variable "cell_rds_override" {
  description = "Tests only: replaces spec.cellRds of the Cell manifest; null reads the manifest."
  type = object({
    aktiv         = bool
    klasse        = optional(string, "db.t4g.micro")
    speicherGb    = optional(number, 20)
    sicherungTage = optional(number, 7)
  })
  default = null
  validation {
    condition = var.cell_rds_override == null ? true : (
      contains(["db.t4g.micro", "db.t4g.small", "db.t4g.medium"], var.cell_rds_override.klasse) &&
      var.cell_rds_override.speicherGb >= 20 && var.cell_rds_override.speicherGb <= 1000 &&
      floor(var.cell_rds_override.speicherGb) == var.cell_rds_override.speicherGb &&
      var.cell_rds_override.sicherungTage >= 7 && var.cell_rds_override.sicherungTage <= 35 &&
      floor(var.cell_rds_override.sicherungTage) == var.cell_rds_override.sicherungTage
    )
    error_message = "cell_rds_override must match spec.cellRds bounds in infra/installationen/installation.schema.json (Graviton class, 20..1000 GB gp3, 7..35 backup days)."
  }
}

locals {
  cell_rds_spec           = var.cell_rds_override != null ? var.cell_rds_override : try(local.spec.cellRds, null)
  cell_rds_aktiv          = !local.disposable_installation && try(local.cell_rds_spec.aktiv, false) == true
  cell_rds_klasse         = coalesce(try(local.cell_rds_spec.klasse, null), "db.t4g.micro")
  cell_rds_speicher_gb    = coalesce(try(local.cell_rds_spec.speicherGb, null), 20)
  cell_rds_sicherung_tage = coalesce(try(local.cell_rds_spec.sicherungTage, null), 7)
  cell_rds_subnet_ids     = aws_subnet.private[*].id
}

resource "aws_db_subnet_group" "cell_rds" {
  lifecycle {
    enabled = local.cell_rds_aktiv
  }

  name       = "${local.name}-cell-rds"
  subnet_ids = local.cell_rds_subnet_ids
  tags       = { "fabrik.example.org/task" = "sp-cell-rds" }
}

resource "aws_security_group" "cell_rds" {
  lifecycle {
    enabled = local.cell_rds_aktiv
  }

  name        = "${local.name}-cell-rds"
  description = "Shared Cell-RDS PostgreSQL from EKS cluster nodes only"
  vpc_id      = aws_vpc.cell.id
  tags        = { "fabrik.example.org/task" = "sp-cell-rds" }

  ingress {
    description     = "postgres"
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [aws_eks_cluster.cell.vpc_config[0].cluster_security_group_id]
  }
}

# Fixed at creation, so a rebuilt Cell gets a fresh final snapshot name instead of colliding with a kept one.
resource "terraform_data" "cell_rds_created" {
  input = formatdate("YYYYMMDDhhmm", plantimestamp())

  lifecycle {
    enabled        = local.cell_rds_aktiv
    ignore_changes = [input]
  }
}

resource "aws_db_instance" "cell_rds" {
  lifecycle {
    enabled = local.cell_rds_aktiv

    precondition {
      condition = try(
        contains(["db.t4g.micro", "db.t4g.small", "db.t4g.medium"], local.cell_rds_klasse) &&
        local.cell_rds_speicher_gb >= 20 && local.cell_rds_speicher_gb <= 1000 &&
        floor(local.cell_rds_speicher_gb) == local.cell_rds_speicher_gb &&
        local.cell_rds_sicherung_tage >= 7 && local.cell_rds_sicherung_tage <= 35 &&
        floor(local.cell_rds_sicherung_tage) == local.cell_rds_sicherung_tage,
        false
      )
      error_message = "spec.cellRds must match infra/installationen/installation.schema.json (Graviton class db.t4g.{micro,small,medium}, 20..1000 GiB gp3 integer, 7..35 backup days integer)."
    }
  }

  identifier        = "${local.name}-cell-rds"
  engine            = "postgres"
  engine_version    = "16"
  instance_class    = local.cell_rds_klasse
  allocated_storage = local.cell_rds_speicher_gb
  storage_type      = "gp3"
  multi_az          = false
  # AWS-managed key: the final snapshot outlives the Cell and its own KMS key.
  storage_encrypted                   = true
  publicly_accessible                 = false
  iam_database_authentication_enabled = true
  db_subnet_group_name                = aws_db_subnet_group.cell_rds.name
  vpc_security_group_ids              = [aws_security_group.cell_rds.id]
  username                            = "fabrik_cell_rds_admin"
  manage_master_user_password         = true
  backup_retention_period             = local.cell_rds_sicherung_tage
  copy_tags_to_snapshot               = true
  deletion_protection                 = !local.disposable_installation && !local.endet
  skip_final_snapshot                 = local.endet
  final_snapshot_identifier           = local.endet ? null : "${local.name}-cell-rds-final-${terraform_data.cell_rds_created.input}"
  tags                                = { "fabrik.example.org/task" = "sp-cell-rds" }
}
