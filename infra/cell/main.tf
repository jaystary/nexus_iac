# The Cell root of an installation. The workspace name selects the installation manifest.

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
  # The cluster's minor and the pins that follow it (spec.kubernetes, installation.schema.json). Every add-on version and
  # the node release are required: a missing key stops the plan, EKS never picks a version nobody pinned.
  kubernetes   = local.spec.kubernetes.minor
  addons       = local.spec.kubernetes.addons
  node_release = local.spec.kubernetes.nodeRelease

  # Only XS exists so far; S/M/L bring Karpenter pools. The node count is spec.systemKnoten (identity.tf).
  groessen = {
    XS = { instance_type = "t4g.large", capacity = "ON_DEMAND" }
  }
  groesse = local.groessen[local.spec.groesse]
}

# The render of the Cell's directory reads security_group_id, certificate_authority and karpenter_subnet_id back
# (tools/cell_host/render.py, SOURCES). The CA is null where a provider gives
# none, as the mock providers of the tests do.
output "cluster" {
  value = {
    name                  = aws_eks_cluster.cell.name
    endpoint              = aws_eks_cluster.cell.endpoint
    version               = aws_eks_cluster.cell.version
    security_group_id     = aws_eks_cluster.cell.vpc_config[0].cluster_security_group_id
    certificate_authority = try(base64decode(aws_eks_cluster.cell.certificate_authority[0].data), null)
  }

  # The installation's compute (managed node groups at max_size, NAT instance, and declared Karpenter pool CPU limits) stays
  # within spec.kapazitaet of the account file as one sum; a larger footprint needs a higher limit there.
  precondition {
    condition     = module.kapazitaet.passt
    error_message = "The installation's managed compute and Karpenter pool limits exceed spec.kapazitaet of the account file: ${join("; ", module.kapazitaet.befunde)}"
  }
}

module "kapazitaet" {
  source               = "./kapazitaet"
  kapazitaet           = local.konto.spec.kapazitaet
  rechner              = local.rechner
  pools                = local.karpenter_pools
  pool_vcpu_je_instanz = local.karpenter_pool_vcpu_je_instanz
}

locals {
  rechner = concat(
    [for g in [aws_eks_node_group.system, aws_eks_node_group.steuerung] : { typen = g.instance_types, anzahl = g.scaling_config[0].max_size }],
    [{ typen = [aws_instance.nat.instance_type], anzahl = 1 }],
  )
  normen_prover_amd64_active = try(local.spec.components.normen.governance.enabled, false) && try(local.spec.components.normen.governance.proverTools, null) != null
  karpenter_pools = merge(
    {
      for name in try(keys(local.spec.knoten), []) :
      name => (try(local.spec.knoten[name].limits.cpu, null) != null ? try(tostring(local.spec.knoten[name].limits.cpu), "") : "")
      if try(contains(keys(local.spec.knoten[name]), "limits"), false)
    },
    local.normen_prover_amd64_active ? { "normen-prover-amd64" = "4" } : {},
  )
  karpenter_pool_vcpu_je_instanz = local.normen_prover_amd64_active ? { "normen-prover-amd64" = 4 } : {}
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

# A plan that changes it is a sleep or wake plan (docs/SPEC.md 7.1).
output "betrieb" {
  value = local.betrieb
}
