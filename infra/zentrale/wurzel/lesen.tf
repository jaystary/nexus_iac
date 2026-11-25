# What the root reads from the running installation on every plan and apply: only public objects, never a Secret.

provider "kubernetes" {
  host                   = local.api_host
  tls_server_name        = local.api_name
  cluster_ca_certificate = local.api_ca
  insecure               = false
  exec {
    api_version = "client.authentication.k8s.io/v1beta1"
    command     = "aws"
    args        = ["eks", "get-token", "--cluster-name", local.name, "--region", local.spec.region]
  }
}

# Forgejo moves to the installation's data node with datenknoten; without a Ready node of that pool it stays Pending after
# Recreate removed the running pod.
data "kubernetes_resources" "datenknoten" {
  count          = !var.abbau && try(local.eingabe.datenknoten, false) ? 1 : 0
  api_version    = "v1"
  kind           = "Node"
  label_selector = "fabrik.example.org/node-pool=zentrale-daten"
}

locals {
  # A Ready data node exists when declared. The provider answers a list without objects with an empty tuple or with null.
  gelesen_vollstaendig = alltrue([
    for n in data.kubernetes_resources.datenknoten : n.objects == null ? false : anytrue([for node in n.objects : anytrue([
      for c in node.status.conditions : c.type == "Ready" && c.status == "True"
    ])])
  ])
}
