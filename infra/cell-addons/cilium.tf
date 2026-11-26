# Cilium, the network policy enforcer of the host (docs/SPEC.md 4.2 and 6.9). It is the first release of this root and every
# other release depends on it, so every later pod starts under it. Pods that started before it (the EKS add-ons of
# infra/cell) are restarted once by hand: tools/ausrollen/ausserhalb-iac.md.
locals {
  # Chart and images at the catalog's pins, pulled by digest from the installation's mirror.
  cilium_pin = { for s in ["quay.io/cilium/charts/cilium", "quay.io/cilium/cilium", "quay.io/cilium/operator-generic", "quay.io/cilium/cilium-envoy"] :
  trimprefix(s, "quay.io/cilium/") => regex("^([^@]+):([^:/@]+)@(sha256:[0-9a-f]{64})$", one([for l in local.catalog : l if startswith(l, "${s}:")])) }
  cilium_chart  = "oci://${local.registry}/${local.cilium_pin["charts/cilium"][0]}@${local.cilium_pin["charts/cilium"][2]}"
  cilium_image  = { for n, p in local.cilium_pin : n => { repository = "${local.registry}/${p[0]}", tag = p[1], digest = p[2], useDigest = true } }
  cilium_images = [for n, p in local.cilium_pin : "${local.registry}/${p[0]}:${p[1]}@${p[2]}" if n != "charts/cilium"]

  # The one place where the modes differ. Mode eni (decision 2's alternative) would be a second entry here; it is not built,
  # and the release refuses it below.
  cilium_modes = {
    # The VPC CNI stays the IP manager. The four values of https://docs.cilium.io/en/v1.20/installation/cni-chaining-aws-cni/,
    # and ipam cluster-pool as Cilium's own EKS chaining test sets it (.github/workflows/conformance-aws-cni.yaml at v1.20.5).
    chained = { cni = { chainingMode = "aws-cni", exclusive = false }, enableIPv4Masquerade = false, routingMode = "native", ipam = { mode = "cluster-pool" } }
  }
  # An absent key or null is chained.
  cilium_mode = coalesce(try(local.spec.netz.cni, null), "chained")

  cilium_values = [jsonencode(merge(try(local.cilium_modes[local.cilium_mode], {}), {
    image = local.cilium_image["cilium"]
    # The layer's DNS rules need the DNS proxy; kube-proxy stays the EKS add-on of infra/cell.
    l7Proxy              = true
    kubeProxyReplacement = false
    # A denied name gets NXDOMAIN, not REFUSED: musl (Alpine images such as the probe's) gives up the search list on REFUSED but
    # goes on after NXDOMAIN, and EKS pods carry the VPC's search domain after the cluster's (docs/verified.md 1).
    dnsProxy = { dnsRejectResponseCode = "nameError" }
    # A changed value reaches the running pods with the apply, not with a restart by hand.
    rollOutCiliumPods = true
    # The bootstrap labels of the other add-on pods (main.tf).
    podLabels = local.labels
    envoy     = { enabled = true, image = local.cilium_image["cilium-envoy"], podLabels = local.labels, rollOutPods = true }
    operator = {
      # The chart appends the flavour to the repository: operator-generic outside ENI mode.
      image = {
        repository    = "${local.registry}/${trimsuffix(local.cilium_pin["operator-generic"][0], "-generic")}"
        tag           = local.cilium_pin["operator-generic"][1]
        genericDigest = local.cilium_pin["operator-generic"][2]
        useDigest     = true
      }
      # Two system nodes (docs/SPEC.md 4.1, issue #102) run both replicas; the chart keeps its required hostname podAntiAffinity
      # (hostNetwork + hostPort 9234 clash if co-located) with RollingUpdate maxUnavailable 50%, so rollouts never deadlock (issue #109).
      replicas = 2
      # With the base on the system nodes (docs/SPEC.md 4.1); the chart's own selector (linux) stays beside it.
      nodeSelector = local.basis
      podLabels    = local.labels
      rollOutPods  = true
    }
    # Hubble would add a certificate Helm generates anew on every upgrade; drops and DNS verdicts are read with cilium-dbg monitor.
    hubble = { enabled = false }
  }))]

  # The render, parsed: every image of a container, init container or ephemeral container of every workload, every
  # Service that reaches outside the cluster, and every network policy (none may restrict CoreDNS; the chart renders none).
  # A document that is not YAML fails the plan.
  cilium_docs = [for d in split("\n---\n", "\n${data.helm_template.cilium.manifest}\n") : yamldecode(d) if trimspace(replace(d, "/(?m)^#.*$/", "")) != ""]
  cilium_pods = [for d in local.cilium_docs : try(d.spec.jobTemplate.spec.template.spec, d.spec.template.spec, d.spec)
  if contains(["Pod", "Deployment", "DaemonSet", "StatefulSet", "ReplicaSet", "ReplicationController", "Job", "CronJob"], try(d.kind, ""))]
  cilium_rendered = flatten([for p in local.cilium_pods : [for c in concat(try(p.containers, []), try(p.initContainers, []), try(p.ephemeralContainers, [])) : c.image]])
  cilium_outside  = [for d in local.cilium_docs : d.metadata.name if try(d.kind, "") == "Service" && contains(["LoadBalancer", "NodePort"], try(d.spec.type, "ClusterIP"))]
  cilium_policies = [for d in local.cilium_docs : d.metadata.name if contains(["NetworkPolicy", "CiliumNetworkPolicy", "CiliumClusterwideNetworkPolicy"], try(d.kind, ""))]
}

# The release's render, like data.helm_template.argocd: read at plan; the release below holds it to the pinned digests.
data "helm_template" "cilium" {
  name         = "cilium"
  namespace    = "kube-system"
  chart        = local.cilium_chart
  values       = local.cilium_values
  validate     = false
  kube_version = data.aws_eks_cluster.cell.version
}

resource "helm_release" "cilium" {
  name      = "cilium"
  namespace = "kube-system"
  chart     = local.cilium_chart
  values    = local.cilium_values
  # A failed install is uninstalled and leaves no state, so the next apply installs again; without it the failed release
  # stays tainted and prevent_destroy refuses its replacement. A failed upgrade is rolled back.
  atomic = true
  wait   = true
  # (proposal) the first pull of three images onto every node; the provider's default is 300 seconds.
  timeout = 600

  lifecycle {
    # Without the enforcer every policy of the host is void. A throw-away teardown sets destroy = false in abbau_override.tf
    # (terragrunt.hcl): OpenTofu forgets the release from state while Cilium stays running until the cluster goes.
    prevent_destroy = true
    precondition {
      condition     = contains(keys(local.cilium_modes), local.cilium_mode)
      error_message = "spec.netz.cni eni is not built. It needs infra/cell without the vpc-cni add-on, an IAM role for the Cilium operator with the EC2 interface rights, the taint node.cilium.io/agent-not-ready on every node, and Cilium's ENI values here (docs/SPEC.md 4.2). Leave the key out or set chained."
    }
    precondition {
      condition     = length(local.cilium_rendered) > 0 && alltrue([for i in local.cilium_rendered : contains(local.cilium_images, i)]) && length(local.cilium_outside) == 0 && length(local.cilium_policies) == 0
      error_message = "Every Cilium container runs a pinned digest of infra/spiegel/images.txt from the installation's mirror, no Service reaches outside the cluster, and the release writes no network policy."
    }
  }
}

# A Cilium release left behind by a partial or failed teardown (destroy = false in abbau_override.tf) is adopted back on
# the next apply on both standalone and wiederaufbauVon installations; checks its public ServiceAccount (never a Secret).
data "kubernetes_resources" "cilium_release" {
  api_version    = "v1"
  kind           = "ServiceAccount"
  namespace      = "kube-system"
  field_selector = "metadata.name=cilium"
  label_selector = "app.kubernetes.io/managed-by=Helm"
}

import {
  for_each = length([
    for o in coalesce(data.kubernetes_resources.cilium_release.objects, []) : o
    if try(o.metadata.annotations["meta.helm.sh/release-name"], "") == "cilium"
    && try(o.metadata.annotations["meta.helm.sh/release-namespace"], "") == "kube-system"
  ]) == 1 ? toset(["kube-system/cilium"]) : toset([])
  to = helm_release.cilium
  id = each.value
}
