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
  kubernetes = "1.37"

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
  # owner's limits of stellwerk/kapazitaet.yaml; a larger footprint needs his go as a new limit there.
  # shortcut: counts this root's instances only; the account's other instances are bounded by spec.quote of the account file
  # (infra/konto) and Karpenter's pools by their NodePool limits; count them here once a live inventory is wanted at plan time.
  precondition {
    condition = try(
      alltrue([for r in local.rechner : alltrue([for t in r.typen : lookup(local.kapazitaet.vcpu, t, local.kapazitaet.grenzen.vcpuJeInstanz + 1) <= local.kapazitaet.grenzen.vcpuJeInstanz])]) &&
      sum(concat([0], [for r in local.rechner : r.anzahl])) <= local.kapazitaet.grenzen.instanzen &&
      sum(concat([0], [for r in local.rechner : r.anzahl * max([for t in r.typen : local.kapazitaet.vcpu[t]]...)])) <= local.kapazitaet.grenzen.vcpuGesamt,
      false
    )
    error_message = "The Cell's node groups and NAT instance exceed the capacity limits of stellwerk/kapazitaet.yaml (E-89): an instance type without vcpu entry or above vcpuJeInstanz, or more than instanzen or vcpuGesamt."
  }
}

locals {
  kapazitaet = yamldecode(file("${path.module}/../../stellwerk/kapazitaet.yaml"))
  rechner = concat(
    [for g in concat([aws_eks_node_group.system], aws_eks_node_group.daten, aws_eks_node_group.m1_pilot) : { typen = g.instance_types, anzahl = g.scaling_config[0].max_size }],
    [{ typen = [aws_instance.nat.instance_type], anzahl = 1 }],
  )
}

# The subnet of the node groups; the CI nodes of Karpenter start in the same one.
output "karpenter_subnet_id" {
  value = aws_subnet.private[0].id
}

output "nat_instance" {
  value = aws_instance.nat.id
}

# infra/installationen/schlaf.py reads it before and after a plan: a change to schlaf, or from it, is a sleep or wake plan (spec 11).
output "betrieb" {
  value = local.betrieb
}
