# Cilium, the network policy enforcer of the host (docs/SPEC.md 4.2 and 6.9). It is the first release of this root and every
# other release depends on it, so every later pod starts under it. Pods that started before it (the EKS add-ons of
# infra/cell) are restarted once by hand: tools/ausrollen/ausserhalb-iac.md.
locals {
  # Chart and images at the catalog's pins, pulled by digest from the installation's mirror.
  cilium_pin = { for n in ["charts/cilium", "cilium", "operator-generic", "operator-aws", "cilium-envoy"] :
  n => regex("^([^@]+):([^:/@]+)@(sha256:[0-9a-f]{64})$", one([for l in local.catalog : l if startswith(l, "quay.io/cilium/${n}:")])) }
  cilium_chart  = "oci://${local.registry}/${local.cilium_pin["charts/cilium"][0]}@${local.cilium_pin["charts/cilium"][2]}"
  cilium_image  = { for n, p in local.cilium_pin : n => { repository = "${local.registry}/${p[0]}", tag = p[1], digest = p[2], useDigest = true } }
  cilium_images = [for n, p in local.cilium_pin : "${local.registry}/${p[0]}:${p[1]}@${p[2]}" if n != "charts/cilium"]

  # The one place where the two modes differ; spec.netz.cni of the manifest chooses.
  cilium_modes = {
    # The VPC CNI stays the IP manager and Cilium attaches to the pod interfaces it made
    # (https://docs.cilium.io/en/v1.20/installation/cni-chaining-aws-cni/).
    chained = { cni = { chainingMode = "aws-cni", exclusive = false }, enableIPv4Masquerade = false, routingMode = "native" }
    # Cilium manages interfaces and addresses in place of the VPC CNI (proposal: rendered, never applied;
    # https://docs.cilium.io/en/v1.20/installation/k8s-install-helm/, tab EKS).
    eni = { eni = { enabled = true } }
  }
  cilium_mode = try(local.spec.netz.cni, "chained")

  cilium_values = [jsonencode(merge(local.cilium_modes[local.cilium_mode], {
    image = local.cilium_image["cilium"]
    # The layer's DNS rules need the DNS proxy; kube-proxy stays the EKS add-on of infra/cell.
    l7Proxy              = true
    kubeProxyReplacement = "false"
    # A changed value reaches the running pods with the apply, not with a restart by hand.
    rollOutCiliumPods = true
    # images-aus-ecr admits only pods with these four labels.
    podLabels = local.labels
    envoy     = { enabled = true, image = local.cilium_image["cilium-envoy"], podLabels = local.labels, rollOutPods = true }
    operator = {
      # The chart appends the flavour of the mode to the repository: operator-generic or operator-aws.
      image = {
        repository    = "${local.registry}/quay.io/cilium/operator"
        tag           = local.cilium_pin["operator-generic"][1]
        genericDigest = local.cilium_pin["operator-generic"][2]
        awsDigest     = local.cilium_pin["operator-aws"][2]
        useDigest     = true
      }
      # shortcut: one operator, because the chart's two need two untainted nodes and the smallest installation has one; raise it with a second system node.
      replicas    = 1
      podLabels   = local.labels
      rollOutPods = true
    }
    # Hubble would add a certificate Helm generates anew on every upgrade; drops and DNS verdicts are read with cilium-dbg monitor.
    hubble = { enabled = false }
  }))]
}

# The VPC CNI's DaemonSet. Two IP managers on one node break pod networking, so mode eni waits until infra/cell no longer
# installs the add-on vpc-cni.
data "kubernetes_resources" "aws_node" {
  api_version    = "apps/v1"
  kind           = "DaemonSet"
  namespace      = "kube-system"
  field_selector = "metadata.name=aws-node"
}

# The release's render, like data.helm_template.argocd: read at plan and held to the pinned digests from the mirror.
data "helm_template" "cilium" {
  name         = "cilium"
  namespace    = "kube-system"
  chart        = local.cilium_chart
  values       = local.cilium_values
  validate     = false
  kube_version = data.aws_eks_cluster.cell.version

  lifecycle {
    postcondition {
      condition     = alltrue([for m in regexall(local.bild, self.manifest) : contains(local.cilium_images, m[0])]) && length(regexall(local.aussen, self.manifest)) == 0
      error_message = "Every Cilium pod runs a pinned digest of infra/spiegel/images.txt from the installation's mirror, and no Service reaches outside the cluster."
    }
  }
}

resource "helm_release" "cilium" {
  name      = "cilium"
  namespace = "kube-system"
  chart     = local.cilium_chart
  values    = local.cilium_values

  lifecycle {
    # Without the enforcer every policy of the host is void. A teardown excludes the release (terragrunt.hcl): it stays
    # until the cluster goes.
    prevent_destroy = true
    precondition {
      condition     = local.cilium_mode == "chained" || length(coalesce(data.kubernetes_resources.aws_node.objects, [])) == 0
      error_message = "spec.netz.cni eni needs a host without the VPC CNI: the DaemonSet kube-system/aws-node still exists."
    }
  }
}
