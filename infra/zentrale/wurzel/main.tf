# The Zentrale as one OpenTofu root (SPEC 4.7, 4.8): the Helm release zentrale with Keycloak and Forgejo on the installation's
# RDS database (infra/datenbank). The realm is the root infra/zentrale/keycloak, which runs after this one.
# The EKS endpoint is private: the unit runs this through infra/tunnel.sh.
terraform {
  required_version = ">= 1.11.0"
  required_providers {
    aws        = { source = "hashicorp/aws", version = "6.69.1" }
    helm       = { source = "hashicorp/helm", version = "3.3.0" }
    kubernetes = { source = "hashicorp/kubernetes", version = "3.4.0" }
  }
  # Bucket and region come from the unit (root.hcl); the workspace is the installation, so the state lands at
  # installations/<installation>/zentrale.tfstate next to the installation's own state.
  backend "s3" {
    key                  = "zentrale.tfstate"
    workspace_key_prefix = "installations"
    encrypt              = true
    use_lockfile         = true
  }
}

variable "endet" {
  type        = bool
  default     = false
  description = "true for a throw-away installation, as terragrunt.hcl takes it from root.hcl; the claim forgejo-data then goes with the release."
  validation {
    condition     = var.endet != null
    error_message = "endet is true or false, never null: terragrunt.hcl takes it from root.hcl."
  }
}

variable "eingabe" {
  type        = string
  description = "Path of this root's input file infra/zentrale/eingabe/<installation>.yaml; zentrale.schema.json next to it explains every field."
  validation {
    condition = can(yamldecode(file(var.eingabe))) && try(
      length(setsubtract(keys(yamldecode(file(var.eingabe))), ["installation", "datenknoten", "forgejoAdmin", "rotation"])) == 0 &&
      contains(keys(yamldecode(file(var.eingabe))), "installation"),
    false)
    error_message = "The input has exactly the fields of zentrale.schema.json: installation and optionally datenknoten, forgejoAdmin, rotation."
  }
}

locals {
  eingabe      = yamldecode(file(var.eingabe))
  installation = yamldecode(file("${path.module}/../../installationen/${local.eingabe.installation}.yaml"))
  name         = local.installation.metadata.name
  spec         = local.installation.spec
  ecr          = trimsuffix("${local.spec.account}.dkr.ecr.${local.spec.region}.amazonaws.com/${try(local.spec.registry.pfad, yamldecode(file("${path.module}/../../installationen/${local.spec.wiederaufbauVon}.yaml")).spec.registry.pfad, "")}", "/")

  chart = "${path.module}/.."
  # cert-manager and gp3 come before Forgejo without Argo CD (infra/installationen/installation.schema.json).
  grundlage_vor_forgejo = try(local.spec.grundlageVorForgejo, false)
  has_core              = try(local.spec.core, null) != null
  # The provider does not see a change inside a local chart; the hash in the release description turns one into a plan.
  chart_sha256 = sha256(join("", [for f in sort(fileset(local.chart, "{Chart.yaml,values.yaml,values.schema.json,templates/*}")) : "${f}=${filesha256("${local.chart}/${f}")}\n" if !endswith(f, ".terragrunt-source-manifest")]))

  # Forgejo under its Service name; the layer reads both as git.apiUrl and git.declarationRepo of installation.yaml.
  forgejo_url = "https://forgejo.zentrale.svc.cluster.local:8444"
  # One document per concern: an absent switch leaves its key out.
  zentrale_values = concat(
    [yamlencode({
      phase    = "applications"
      registry = local.ecr
      factory  = local.spec.factory
      identity = { realm = local.spec.identity.realm, host = local.spec.eintritt.identityHost }
      # Forgejo delivers webhooks only to listed hosts: the Service workspace-controller of the layer's chart.
      forgejoWebhookHosts = ["workspace-controller.${local.spec.workspaces.controller.namespace}.svc.cluster.local"]
      controllerNamespace = local.spec.workspaces.controller.namespace
      labelPrefix         = local.spec.workspaces.labelPrefix
      # A new number reruns the Job datenbank-rollen and restarts Keycloak and Forgejo (SPEC 6.8).
      rotation = try(local.eingabe.rotation, 0)
      deklaration = {
        organisation = split("/", local.spec.git.declarationRepo)[0]
        url          = "${local.forgejo_url}/${local.spec.git.declarationRepo}.git"
        region       = local.spec.region
        # The container of infra/external-secrets (namensraeume.argocd) the Forgejo bootstrap fills (infra/forgejo-bau, SCHICHT_LESER).
        secret = "fabrik/${local.spec.factory}/${local.name}/argocd/argocd-deklaration"
      }
      datenbank = {
        host            = data.aws_db_instance.zentrale.address
        masterSecretARN = data.aws_db_instance.zentrale.master_user_secret[0].secret_arn
        netzCIDR        = local.spec.netz.cidr
        caPEM           = file("${path.module}/../../datenbank/rds-ca/${local.spec.region}-bundle.pem")
        rollenSQL       = file("${path.module}/../../datenbank/bootstrap.sql")
      }
    })],
    try(local.eingabe.datenknoten, false) ? [yamlencode({ datenPool = "zentrale-daten" })] : [],
    # gp3 before Forgejo for an installation with spec.grundlageVorForgejo (templates/speicherklasse.yaml), reclaimed as its end says.
    local.grundlage_vor_forgejo ? [yamlencode({ speicherklasse = { kmsKeyId = data.terraform_remote_state.cell[0].outputs.ebs_key_arn, wegwerf = var.endet } })] : [],
    # The claim forgejo-data of an installation with an end goes with the release; every other one keeps it.
    var.endet ? [yamlencode({ wegwerf = true })] : [],
    # The release's policies are the first in such an installation that select kube-dns, Keycloak and Forgejo (templates/grundlage-netz.yaml).
    local.grundlage_vor_forgejo ? [yamlencode({ grundlageNetz = true })] : [],
    # When spec.core is declared, open Keycloak 8443 to model-gateway and nexus-kernel, open Forgejo 8444 to nexus-kernel,
    # and bootstrap database kern + roles kern_owner/kern_node inside zentrale's existing datenbank-rollen Job.
    local.has_core ? [yamlencode({
      coreEnabled = true
      datenbank = {
        kernRollenSQL     = file("${path.module}/../../datenbank/bootstrap-kern.sql")
        kernSecretPraefix = "fabrik/${local.spec.factory}/${local.name}/core"
      }
    })] : [],
    # The Job reaches RDS in the installation's network (spec.netz.cidr); the API server by Cilium's entity.
    try(local.eingabe.forgejoAdmin, false) ? [yamlencode({ forgejoAdmin = {
      enabled  = true
      netzCIDR = local.spec.netz.cidr
    } })] : [],
  )
}

provider "aws" {
  region              = local.spec.region
  allowed_account_ids = [local.spec.account]
  default_tags {
    tags = merge(yamldecode(templatefile("${path.module}/../../tags.yaml", { eigner = "zentrale.${local.name}" })), {
      "fabrik.example.org/installation" = local.name
      "fabrik.example.org/typ"          = local.spec.typ
      "fabrik.example.org/factory"      = local.spec.factory
      "fabrik.example.org/stream"       = "plattform"
      "fabrik.example.org/task"         = "t-1031-zentrale"
      "fabrik.example.org/agent"        = "zentrale"
    })
  }
}

data "aws_eks_cluster" "cell" {
  name = local.name
  lifecycle {
    precondition {
      condition     = terraform.workspace == local.name
      error_message = "The workspace must be the input's installation; the state key binds the Zentrale to it."
    }
    # A person reaches Keycloak (8443) and Forgejo (8444) through port-forwards on 127.0.0.1; the tunnel must leave both free.
    precondition {
      condition     = try(!contains([8443, 8444, try(local.spec.zugang.keycloakPort, 8443)], local.spec.zugang.tunnelPort), false)
      error_message = "spec.zugang.tunnelPort of the installation collides with the Keycloak or Forgejo port-forward (8443, 8444)."
    }
    postcondition {
      condition     = !self.vpc_config[0].endpoint_public_access
      error_message = "The root expects the installation's private-only endpoint behind infra/tunnel.sh."
    }
  }
}

locals {
  # infra/tunnel.sh forwards the installation's tunnelPort to the private endpoint; the certificate names the EKS host.
  api_host = "https://127.0.0.1:${local.spec.zugang.tunnelPort}"
  api_name = trimprefix(data.aws_eks_cluster.cell.endpoint, "https://")
  api_ca   = base64decode(data.aws_eks_cluster.cell.certificate_authority[0].data)
}

# The chart is local and has no dependencies, so Helm logs in to no registry; the nodes pull the images.
provider "helm" {
  kubernetes = {
    host                   = local.api_host
    tls_server_name        = local.api_name
    cluster_ca_certificate = local.api_ca
    insecure               = false
    exec = {
      api_version = "client.authentication.k8s.io/v1beta1"
      command     = "aws"
      args        = ["eks", "get-token", "--cluster-name", local.name, "--region", local.spec.region]
    }
  }
}

# The instance of infra/datenbank, named <installation>-zentrale and read back fresh; without it the plan fails, so this root
# follows its apply. spec.datenbank.endpunkt names an instance restored to a point in time instead (SPEC 6.7).
data "aws_db_instance" "zentrale" {
  db_instance_identifier = try(local.spec.datenbank.endpunkt, "${local.name}-zentrale")
  lifecycle {
    postcondition {
      condition     = length(self.master_user_secret) == 1
      error_message = "The instance has no RDS-managed master secret (manage_master_user_password of infra/datenbank)."
    }
  }
}

# The installation's key for gp3: the state of infra/cell in the account's state bucket (infra/konten/<account>.yaml), read only
# for an installation with spec.grundlageVorForgejo.
data "terraform_remote_state" "cell" {
  count     = local.grundlage_vor_forgejo ? 1 : 0
  backend   = "s3"
  workspace = local.name
  config = {
    bucket               = yamldecode(file("${path.module}/../../konten/${local.spec.account}.yaml")).spec.stateBucket.name
    key                  = "cell.tfstate"
    workspace_key_prefix = "installations"
    region               = yamldecode(file("${path.module}/../../konten/${local.spec.account}.yaml")).spec.region
  }
}

resource "helm_release" "zentrale" {
  name      = "zentrale"
  namespace = "zentrale"
  # The host chart is the namespace's one writer.
  create_namespace = false
  chart            = local.chart
  values           = local.zentrale_values
  description      = "chart ${local.chart_sha256}"
  wait_for_jobs    = true
  # A first install that failed late leaves a failed record the state does not know: the next create installs over it. Helm
  # replaces only a failed or uninstalled last record, never a deployed release.
  replace = true
  # Each release record holds the whole rendered chart; many of them made the provider's read fail through the tunnel.
  max_history = 3
  # shortcut: one install brought the database roles, Keycloak and Forgejo up in 20 min on one small node; raise if a probe waits longer.
  timeout = 1200
  lifecycle {
    precondition {
      condition     = local.gelesen_vollstaendig
      error_message = "datenknoten is set, but no node of the pool zentrale-daten is Ready (apply spec.datenKnoten of the installation first)."
    }
  }
}

# The same chart and values rendered without a cluster, so the plan shows the objects the release would hold.
data "helm_template" "zentrale" {
  name      = "zentrale"
  namespace = "zentrale"
  chart     = local.chart
  values    = local.zentrale_values
  # CRDs and the cluster's API list are not needed to render; a fresh installation has neither at plan time.
  validate = false
}

output "api_url" {
  description = "Forgejo's API under its Service name: git.apiUrl of the layer's installation.yaml."
  value       = "${local.forgejo_url}/api/v1"
  depends_on  = [helm_release.zentrale]
}

output "declaration_repo_url" {
  description = "The declaration repository spec.git.declarationRepo (<owner>/<repository>) in Forgejo: git.declarationRepo of the layer's installation.yaml. The bootstrap step creates it."
  value       = "${local.forgejo_url}/${local.spec.git.declarationRepo}.git"
  depends_on  = [helm_release.zentrale]
}
