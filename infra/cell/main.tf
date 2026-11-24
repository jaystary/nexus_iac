# Cell Template (docs/specs/11-cell-template.md). The workspace name selects the cell manifest.

terraform {
  required_version = ">= 1.11.0"
  required_providers {
    aws = {
      source                = "hashicorp/aws"
      version               = "6.69.1"
      configuration_aliases = [aws.billing]
    }
  }
  # State in the cell state bucket; the unit terragrunt.hcl passes only bucket and region from the account file, so no account
  # number lives here.
  backend "s3" {
    key                  = "cell.tfstate"
    workspace_key_prefix = "installations"
    region               = "eu-central-1"
    encrypt              = true
    use_lockfile         = true
  }
}

locals {
  # The cluster's minor and the pins that follow it (spec.kubernetes, installation.schema.json); a version without a key is
  # the one EKS installs by default for the minor, and later plans keep it.
  kubernetes   = local.spec.kubernetes.minor
  addons       = try(local.spec.kubernetes.addons, {})
  node_release = try(local.spec.kubernetes.nodeRelease, null)

  # Only XS exists so far; S/M/L bring Karpenter pools (spec 11). The node count is spec.systemKnoten (identity.tf).
  groessen = {
    XS = { instance_type = "t4g.large", capacity = "ON_DEMAND" }
  }
  groesse = local.groessen[local.spec.groesse]
}

# The render of the Cell's directory reads security_group_id, certificate_authority and karpenter_subnet_id back
# (tools/cell_host/render.py, SOURCES; spec 11 "Verzeichnis der Cell als Render"). The CA is null where a provider gives
# none, as the mock providers of the tests do.
output "cluster" {
  value = {
    name                  = aws_eks_cluster.cell.name
    endpoint              = aws_eks_cluster.cell.endpoint
    version               = aws_eks_cluster.cell.version
    security_group_id     = aws_eks_cluster.cell.vpc_config[0].cluster_security_group_id
    certificate_authority = try(base64decode(aws_eks_cluster.cell.certificate_authority[0].data), null)
  }

  # E-89 (spec 11, E6.12): the compute this root may run, node groups at max_size and the NAT instance, stays within the
  # limits of spec.kapazitaet of the account file; a larger footprint needs a higher limit there.
  # shortcut: counts this root's instances only; the account's other instances are bounded by spec.quote of the account file
  # (infra/konto) and Karpenter's pools by their NodePool limits; count them here once a live inventory is wanted at plan time.
  precondition {
    condition     = module.kapazitaet.passt
    error_message = "The Cell's node groups and NAT instance exceed spec.kapazitaet of the account file: an instance type without vcpu entry or above vcpuJeInstanz, or more than instanzen or vcpuGesamt."
  }
}

module "kapazitaet" {
  source     = "./kapazitaet"
  kapazitaet = yamldecode(file("${path.module}/../konten/${local.spec.account}.yaml")).spec.kapazitaet
  rechner    = local.rechner
}

locals {
  rechner = concat(
    [for g in [aws_eks_node_group.system, aws_eks_node_group.steuerung] : { typen = g.instance_types, anzahl = g.scaling_config[0].max_size }],
    [{ typen = [aws_instance.nat.instance_type], anzahl = 1 }],
  )
}

# The subnet of the node groups; the CI nodes of Karpenter start in the same one.
output "karpenter_subnet_id" {
  value = aws_subnet.private[0].id
}

# What installation.yaml is computed from (docs/SPEC.md section 5); cluster above and ebs_key_arn stay for the roots that
# read them today.
output "cluster_name" {
  value = aws_eks_cluster.cell.name
}

output "oidc_issuer_url" {
  value = aws_eks_cluster.cell.identity[0].oidc[0].issuer
}

output "private_subnet_cidrs" {
  value = aws_subnet.private[*].cidr_block
}

# The ClusterIP of default/kubernetes: the first address of the service range EKS chose.
output "api_service_ip" {
  value = cidrhost(aws_eks_cluster.cell.kubernetes_network_config[0].service_ipv4_cidr, 1)
}

output "ebs_kms_key_arn" {
  value = local.installation_ebs_key.arn
}

output "node_role_name" {
  value = aws_iam_role.node.name
}

output "steuerung_selector" {
  value = { (local.pool_label) = "steuerung" }
}

output "nat_instance" {
  value = aws_instance.nat.id
}

# infra/installationen/schlaf.py reads it before and after a plan: a change to schlaf, or from it, is a sleep or wake plan (spec 11).
output "betrieb" {
  value = local.betrieb
}
