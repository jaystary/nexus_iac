# Argo CD Application "installation" for the workspace layer (docs/SPEC.md sections 4.6, 5).
# Gated on spec.workspaces.installationReady = true (set only after installation.yaml is merged onto main of the
# declaration repository). When installationReady is true, preconditions enforce Forgejo's public CA, the layer commit
# pin against infra/installation/schema/PIN.json, and ECR digest matches for the installation chart, controller image,
# and every ring's boundary chart.

locals {
  installation_chart = try(local.spec.workspaces.installationChart, null)
  controller_image   = try(local.spec.workspaces.controller.image, null)
  installation_rings = try(local.spec.workspaces.rings, {})
  adapter_chart      = try(local.spec.core.adapterChart, null)
  core_adapters      = [for a in try([for x in local.spec.core.adapters : x], []) : { name = a.name, port = a.port }]
  scheduler_chart    = try(local.spec.core.schedulerChart, null)
  connect_cfg        = try(local.spec.workspaces.connect, null)
  connect_secret     = local.connect_cfg == null ? null : coalesce(try(local.connect_cfg.credentialsSecretName, null), "workspace-connect-oauth2")
  app_domain         = try(local.spec.eintritt.appDomain, null)
  layer_pin_commit   = jsondecode(file("${path.module}/../installation/schema/PIN.json")).commit
  installation_ready = local.standalone && try(local.spec.workspaces.installationReady == true, false)

  adapter_pin_valid = (
    length(local.core_adapters) == 0 && local.adapter_chart == null
    ? true
    : (
      local.adapter_chart != null &&
      can(regex("^(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)(-[0-9A-Za-z.-]+)?$", local.adapter_chart.version)) &&
      can(regex("^sha256:[0-9a-f]{64}$", local.adapter_chart.digest)) &&
      local.adapter_chart.digest != "sha256:0000000000000000000000000000000000000000000000000000000000000000"
    )
  )

  # kind: schema-pg-rds requires charts/adapter >= 0.2.0 built at the pinned layer commit (even without schedulers).
  enterprise_adapter_chart_pin_valid = !local.has_enterprise_db || (
    local.adapter_chart != null &&
    try(can(regex("^(?:[1-9][0-9]*\\.[0-9]+\\.[0-9]+|0\\.(?:[2-9]|[1-9][0-9]+)\\.[0-9]+)-${substr(local.layer_pin_commit, 0, 7)}$", local.adapter_chart.version)), false)
  )

  scheduler_pin_valid = !local.core_schedulers_list_valid ? false : (
    length(local.core_schedulers) == 0 && local.scheduler_chart == null
    ? true
    : (
      local.scheduler_chart != null &&
      can(regex("^(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)(-[0-9A-Za-z.-]+)?$", local.scheduler_chart.version)) &&
      can(regex("^sha256:[0-9a-f]{64}$", local.scheduler_chart.digest)) &&
      local.scheduler_chart.digest != "sha256:0000000000000000000000000000000000000000000000000000000000000000"
    )
  )

  installation_pin_valid = (
    can(regex("^[0-9a-f]{40}$", local.installation_chart.commit)) &&
    can(regex("^[0-9]+\\.[0-9]+\\.[0-9]+(-[0-9A-Za-z.-]+)?$", local.installation_chart.version)) &&
    can(regex("^sha256:[0-9a-f]{64}$", local.installation_chart.digest)) &&
    can(regex("^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$", local.controller_image.tag)) &&
    can(regex("^sha256:[0-9a-f]{64}$", local.controller_image.digest)) &&
    local.declaration_repo_url != null &&
    length(local.installation_rings) > 0 &&
    alltrue([for _, r in local.installation_rings :
      can(regex("^(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)(-[0-9A-Za-z.-]+)?$", r.boundaryChart.version)) &&
      can(regex("^sha256:[0-9a-f]{64}$", r.boundaryChart.digest))
    ])
  )

  installation_chart_repo = "${local.ecr_pfad}spiegel/nexus-workspaces/charts/installation"
  boundary_chart_repo     = "${local.ecr_pfad}spiegel/nexus-workspaces/charts/boundary"
  adapter_chart_repo      = "${local.ecr_pfad}spiegel/nexus-workspaces/charts/adapter"
  scheduler_chart_repo    = "${local.ecr_pfad}spiegel/nexus-workspaces/charts/scheduler"
  controller_image_repo   = "${local.ecr_pfad}spiegel/nexus-workspaces/workspace-controller"
  installation_ecr_check  = local.installation_ready && local.forgejo_ca != null && local.installation_pin_valid
}

data "aws_ecr_image" "installation_chart" {
  count           = local.installation_ecr_check ? 1 : 0
  repository_name = local.installation_chart_repo
  image_tag       = local.installation_chart.version
}

data "aws_ecr_image" "workspace_controller" {
  count           = local.installation_ecr_check ? 1 : 0
  repository_name = local.controller_image_repo
  image_tag       = local.controller_image.tag
}

data "aws_ecr_image" "boundary_chart" {
  for_each        = local.installation_ecr_check ? local.installation_rings : {}
  repository_name = local.boundary_chart_repo
  image_tag       = each.value.boundaryChart.version
}

data "aws_ecr_image" "adapter_chart" {
  count           = local.installation_ecr_check && local.adapter_chart != null && local.adapter_pin_valid ? 1 : 0
  repository_name = local.adapter_chart_repo
  image_tag       = local.adapter_chart.version
}

data "aws_ecr_image" "scheduler_chart" {
  count           = local.installation_ecr_check && local.scheduler_chart != null && local.scheduler_pin_valid ? 1 : 0
  repository_name = local.scheduler_chart_repo
  image_tag       = local.scheduler_chart.version
}

resource "helm_release" "installation" {
  count     = local.installation_ready ? 1 : 0
  name      = "installation"
  namespace = kubernetes_namespace_v1.argocd.metadata[0].name
  chart     = "${path.module}/objects"
  values = [yamlencode({ objects = [{
    apiVersion = "argoproj.io/v1alpha1"
    kind       = "Application"
    metadata = {
      name       = "installation"
      namespace  = "argocd"
      labels     = local.labels
      finalizers = local.wegwerf ? ["resources-finalizer.argocd.argoproj.io"] : []
    }
    spec = {
      project = "default"
      sources = [
        {
          repoURL        = coalesce(local.declaration_repo_url, "")
          targetRevision = "main"
          ref            = "values"
        },
        {
          repoURL        = "oci://${local.registry}/nexus-workspaces/charts/installation"
          targetRevision = try(local.installation_chart.digest, "")
          path           = "."
          helm = {
            releaseName = "installation"
            valueFiles  = ["$values/installation.yaml"]
            valuesObject = merge({
              controller = merge({
                image = {
                  repository = "${local.registry}/nexus-workspaces/workspace-controller"
                  tag        = try(local.controller_image.tag, "")
                  digest     = try(local.controller_image.digest, "")
                }
                # Spread the controller's two replicas one per system node (docs/SPEC.md 4.1, charts/installation >= 0.1.6, nexus-workspaces#139).
                nodeSelector = local.basis
                topologySpreadConstraints = [{
                  maxSkew           = 1
                  minDomains        = 2
                  topologyKey       = "kubernetes.io/hostname"
                  whenUnsatisfiable = "DoNotSchedule"
                  nodeTaintsPolicy  = "Honor"
                  matchLabelKeys    = ["pod-template-hash"]
                }]
                caBundles = merge(
                  { gitConfigMap = "git-ca" },
                  local.has_core ? { metricsConfigMap = "metrics-ca" } : {},
                )
                gitTokenSecret = {
                  name = "git-token"
                  key  = "token"
                }
                networkPolicy = merge({
                  webhookIngressFrom = [{
                    namespaceSelector = { matchLabels = { "kubernetes.io/metadata.name" = "zentrale" } }
                    podSelector       = { matchLabels = { "app.kubernetes.io/name" = "forgejo" } }
                  }]
                  gitEgress = [{
                    namespaceSelector = { matchLabels = { "kubernetes.io/metadata.name" = "zentrale" } }
                    podSelector       = { matchLabels = { "app.kubernetes.io/name" = "forgejo" } }
                  }]
                  }, local.has_core ? {
                  metricsQueryEgress = [{
                    namespaceSelector = { matchLabels = { "kubernetes.io/metadata.name" = "observability" } }
                    podSelector       = { matchLabels = { "app.kubernetes.io/name" = "mimir" } }
                  }]
                } : {})
                }, local.has_core ? {
                spire = {
                  helperImage = {
                    repository = "${local.registry}/ghcr.io/spiffe/spiffe-helper"
                    tag        = "0.12.3"
                    digest     = "sha256:58f28329f6be32ab5a80248931845157d858f0aebdf7e462217a43f019e3452f"
                  }
                }
              } : {})
              # One oauth2-proxy pin, the mirrored path: the connect page and, with spec.eintritt.appDomain, every Stream's
              # application login proxy (the layer's loginProxyImage), whose chart default path is not the mirror's.
              }, local.connect_cfg != null || local.app_domain != null ? {
              connect = merge({
                proxy = merge(local.connect_cfg != null ? { gatewaySectionName = "connect" } : {}, {
                  image = {
                    repository = "${local.registry}/quay.io/oauth2-proxy/oauth2-proxy"
                    tag        = "v7.15.6"
                    digest     = "sha256:c3415e8660af553f5e18f5d90db050614c02493c0ac6260ac59442f6d9b12048"
                  }
                })
                }, local.connect_cfg != null ? {
                credentialsSecret = {
                  name = local.connect_secret
                }
              } : {})
            } : {})
          }
        },
      ]
      destination = {
        server    = local.in_cluster
        namespace = try(local.spec.workspaces.controller.namespace, "")
      }
      syncPolicy = local.sync
    }
  }] })]

  wait    = true
  timeout = 1800

  lifecycle {
    prevent_destroy = true
    precondition {
      condition     = local.forgejo_ca != null
      error_message = "spec.workspaces.installationReady is true, but Forgejo's public CA (Certificate zentrale/forgejo-tls) is missing (forgejo_ca is null). Apply infra/zentrale/wurzel and wait for Certificate/forgejo-tls before enabling Application/installation."
    }
    precondition {
      condition     = !local.has_core || local.observability_ca != null
      error_message = "spec.core is set and spec.workspaces.installationReady is true, but Mimir's public CA (Certificate observability/mimir-tls) is missing (observability_ca is null). Wait for Certificate/mimir-tls before enabling Application/installation."
    }
    precondition {
      condition     = !local.has_core || (local.kernel_signer_kms ? local.kernel_ready : try(local.spec.core.keyList, null) != null)
      error_message = "spec.core and spec.workspaces.installationReady are true, so ConfigMap/nexus-cell-key-list must be populated before workspace-controller starts: set spec.core.kernelReady: true when using KMS signing (spec.core.signer.kms: true), or provide spec.core.keyList otherwise."
    }
    precondition {
      condition     = local.installation_pin_valid
      error_message = "spec.workspaces.installationReady requires spec.git.declarationRepo, spec.workspaces.installationChart {commit, version, digest}, spec.workspaces.controller.image {tag, digest}, and spec.workspaces.rings.<id>.boundaryChart {version, digest}."
    }
    precondition {
      condition     = try(local.installation_chart.commit == local.layer_pin_commit, false)
      error_message = "spec.workspaces.installationChart.commit must equal infra/installation/schema/PIN.json commit so the built layer artifacts match the pinned schema."
    }
    precondition {
      condition     = try(endswith(local.installation_chart.version, "-${substr(local.layer_pin_commit, 0, 7)}") && local.controller_image.tag == local.installation_chart.version, false)
      error_message = "spec.workspaces.installationChart.version and spec.workspaces.controller.image.tag must both be <installation chart version>-<first 7 hex of the PIN.json commit>, the tag A6.1 pushes them under."
    }
    precondition {
      condition     = try(data.aws_ecr_image.installation_chart[0].image_digest == local.installation_chart.digest, false)
      error_message = "spec.workspaces.installationChart.digest does not match the digest stored in ECR under spiegel/nexus-workspaces/charts/installation for that version."
    }
    precondition {
      condition     = try(data.aws_ecr_image.workspace_controller[0].image_digest == local.controller_image.digest, false)
      error_message = "spec.workspaces.controller.image.digest does not match the digest stored in ECR under spiegel/nexus-workspaces/workspace-controller for that version."
    }
    precondition {
      condition     = alltrue([for id, r in local.installation_rings : try(data.aws_ecr_image.boundary_chart[id].image_digest == r.boundaryChart.digest, false)])
      error_message = "spec.workspaces.rings.<id>.boundaryChart.digest does not match the digest stored in ECR under spiegel/nexus-workspaces/charts/boundary for that version."
    }
    precondition {
      condition     = local.adapter_pin_valid
      error_message = "spec.core.adapterChart {version, non-zero digest} is required and must be well-formed whenever spec.core.adapters is non-empty or spec.core.adapterChart is set."
    }
    precondition {
      condition     = local.adapter_chart == null || try(data.aws_ecr_image.adapter_chart[0].image_digest == local.adapter_chart.digest, false)
      error_message = "spec.core.adapterChart.digest does not match the digest stored in ECR under spiegel/nexus-workspaces/charts/adapter for that version."
    }
    precondition {
      condition     = length(local.core_schedulers) == 0 || local.adapter_chart == null || try(endswith(local.adapter_chart.version, "-${substr(local.layer_pin_commit, 0, 7)}"), false)
      error_message = "spec.core.adapterChart.version must end with -<first 7 hex of the PIN.json commit> whenever spec.core.schedulers is non-empty so charts/adapter matches the pinned scheduler-aware layer commit."
    }
    precondition {
      condition     = local.enterprise_adapter_chart_pin_valid
      error_message = "spec.core.adapterChart.version must be >= 0.2.0 and end with -<first 7 hex of the PIN.json commit> whenever spec.core.adapters declares kind: schema-pg-rds so charts/adapter supports the RDS runtime profile."
    }
    precondition {
      condition     = local.scheduler_pin_valid
      error_message = "spec.core.schedulerChart {version, non-zero digest} is required and must be well-formed whenever spec.core.schedulers is non-empty or spec.core.schedulerChart is set."
    }
    precondition {
      condition     = local.scheduler_chart == null || try(endswith(local.scheduler_chart.version, "-${substr(local.layer_pin_commit, 0, 7)}"), false)
      error_message = "spec.core.schedulerChart.version must end with -<first 7 hex of the PIN.json commit>, the tag A6.1 pushes it under."
    }
    precondition {
      condition     = local.scheduler_chart == null || try(data.aws_ecr_image.scheduler_chart[0].image_digest == local.scheduler_chart.digest, false)
      error_message = "spec.core.schedulerChart.digest does not match the digest stored in ECR under spiegel/nexus-workspaces/charts/scheduler for that version."
    }
  }

  depends_on = [helm_release.cilium, helm_release.project, helm_release.argocd_registry, helm_release.host, terraform_data.karpenter_drain]
}
