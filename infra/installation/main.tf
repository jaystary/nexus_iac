# Output-only root computing the workspace layer's installation.yaml (SPEC.md section 5).
# Writes zero resources and never commits to Git; its output reaches the declaration repository via a pull request.

terraform {
  required_version = ">= 1.11.0"
  backend "s3" {
    key                  = "installation.tfstate"
    workspace_key_prefix = "installations"
    region               = "eu-central-1"
    encrypt              = true
    use_lockfile         = true
  }
}

locals {
  images_txt_file                        = var.images_txt_path != null ? var.images_txt_path : "${path.module}/../spiegel/images.txt"
  schema_file                            = var.schema_path != null ? var.schema_path : "${path.module}/schema/installation.schema.json"
  layer_schema                           = jsondecode(file(local.schema_file))
  layer_gateway_props                    = try(local.layer_schema["$defs"].coreGatewayEndpoint.properties, {})
  layer_supports_internal_gateway        = try(local.layer_gateway_props.internalGatewayName, null) != null
  layer_adapter_declared_props           = try(local.layer_schema["$defs"].coreAdapterDeclared.properties, {})
  layer_supports_adapter_kind            = try(local.layer_adapter_declared_props.kind, null) != null
  layer_scheduler_props                  = try(local.layer_schema["$defs"].coreScheduler.properties, {})
  layer_supports_scheduler_read_bindings = try(local.layer_scheduler_props.readBindings, null) != null
  layer_supports_scheduler_project_caps  = try(local.layer_scheduler_props.projectCapabilities, null) != null
  layer_supports_connect_components      = try(local.layer_schema.properties.installation.properties.connect.properties.components, null) != null
  layer_supports_host_services           = try(local.layer_schema.properties.installation.properties.core.properties.hostServices, null) != null

  mirror_lines = [
    for raw in split("\n", file(local.images_txt_file)) : trimspace(raw)
    if trimspace(raw) != "" && !startswith(trimspace(raw), "#")
  ]

  # Fail closed on unpinned lines or duplicate "<repo>:<tag>" entries in the mirror catalog.
  mirror_by_tag = {
    for line in local.mirror_lines :
    "${regex("^([^@]+):([^:/@]+)@(sha256:[0-9a-f]{64})$", line)[0]}:${regex("^([^@]+):([^:/@]+)@(sha256:[0-9a-f]{64})$", line)[1]}" => line
  }

  spiegel_base = "${var.registry}/spiegel"

  rings = {
    for ring_id, ring in var.workspaces.rings : ring_id => {
      vclusterChart     = "oci://${local.spiegel_base}/${local.mirror_by_tag["charts.loft.sh/vcluster:${ring.vclusterVersion}"]}"
      boundaryChart     = "oci://${local.spiegel_base}/nexus-workspaces/charts/boundary:${ring.boundaryChart.version}@${ring.boundaryChart.digest}"
      kubernetesVersion = ring.kubernetesVersion
      images = merge(
        {
          vcluster   = "${local.spiegel_base}/${local.mirror_by_tag["ghcr.io/loft-sh/vcluster-oss:${ring.vclusterVersion}"]}"
          kubernetes = "${local.spiegel_base}/${local.mirror_by_tag["ghcr.io/loft-sh/kubernetes:v${ring.kubernetesVersion}"]}"
          coredns    = "${local.spiegel_base}/${local.mirror_by_tag["docker.io/coredns/coredns:${ring.corednsVersion}"]}"
        },
        ring.rewriteHostsVersion != null ? {
          rewriteHosts = "${local.spiegel_base}/${local.mirror_by_tag["mirror.gcr.io/library/alpine:${ring.rewriteHostsVersion}"]}"
        } : {},
        ring.snapshotVersion != null ? {
          snapshot = "${local.spiegel_base}/${local.mirror_by_tag["docker.io/library/python:${ring.snapshotVersion}"]}"
        } : {},
      )
    }
  }

  # Match infra/host/chart/vorlagen/karpenter/pools.yaml and infra/installationen/{installation.schema.json,check.py}:
  # nestedVirtualization defaults to true everywhere; when spec.knoten.sandboxed is declared, omitted instanceFamilies defaults to ["m7i"].
  sandboxed_nested_virtualization = var.sandboxed == null ? true : var.sandboxed.nestedVirtualization
  sandboxed_instance_families     = var.sandboxed == null ? null : var.sandboxed.instanceFamilies

  identity = merge(
    {
      issuer      = var.identity_issuer
      service     = "zentrale/keycloak"
      port        = 8443
      podSelector = { "app.kubernetes.io/name" = "keycloak" }
      adminUrl    = var.identity_admin_url
      # (proposal) SPEC.md section 5 fallback required by the layer schema also in standalone mode.
      tokenProxyPath = var.core != null ? var.core.tokenProxyPath : "/identity/token"
      groupClaim     = var.identity.groupClaim
      groupScheme    = var.identity.groupScheme
    },
    var.issuer_ca_pem != null && trimspace(var.issuer_ca_pem) != "" ? {
      certificateAuthority = "${trimspace(var.issuer_ca_pem)}\n"
    } : {},
  )

  installation_base = {
    name              = var.installation
    factory           = var.factory
    modelTokensPerDay = var.workspaces.modelTokensPerDay
    capacity = {
      cpu    = var.workspaces.capacity.cpu
      memory = var.workspaces.capacity.memory
    }
    identity = local.identity
    git = {
      declarationRepo = var.git_declaration_repo_url
      apiUrl          = var.git_api_url
      provider        = "forgejo"
      statusContext   = var.git_status_context
    }
    delivery = {
      namespace      = "argocd"
      podSelector    = { "app.kubernetes.io/name" = "argocd-application-controller" }
      catalogSources = var.workspaces.catalogSources
    }
    controller = {
      namespace         = var.workspaces.controller.namespace
      podSelector       = { "app.kubernetes.io/name" = "workspace-controller" }
      serviceAccount    = var.workspaces.controller.serviceAccount
      identityClientId  = var.identity.controllerClientId
      webhookSecretName = var.workspaces.controller.webhookSecretName
    }
    registry = {
      url = "oci://${local.spiegel_base}"
    }
    entry = merge({
      gateway            = "agentgateway-system/entry"
      dataPlaneNamespace = "agentgateway-system"
      podSelector        = { "gateway.networking.k8s.io/gateway-name" = "entry" }
      domain             = var.entry_domain
    }, var.entry_app_domain != null ? { appDomain = var.entry_app_domain } : {})
    host = {
      apiServerEgress = "cniEntity"
      cniPolicyKind   = "CiliumNetworkPolicy"
      dns = {
        namespace   = "kube-system"
        podSelector = { "k8s-app" = "kube-dns" }
        port        = 53
      }
    }
    storage = {
      controlPlaneClass   = "gp3-retain"
      volumeSnapshotClass = "ebs-delete"
    }
    rings = local.rings
    sizes = var.workspaces.sizes
    pools = {
      controlPlane = {
        nodeSelector = var.steuerung_selector
        tolerations = [
          for k in sort(keys(var.steuerung_selector)) : {
            key      = k
            operator = "Equal"
            value    = var.steuerung_selector[k]
            effect   = "NoSchedule"
          }
        ]
      }
      shared = {
        nodeSelector = {
          "${var.workspaces.labelPrefix}/pool" = "shared"
        }
      }
      own = merge(
        {
          provisioner                   = "karpenter"
          nodeClass                     = "default"
          sandboxedNodeClass            = "sandboxed"
          sandboxedNestedVirtualization = local.sandboxed_nested_virtualization
        },
        local.sandboxed_instance_families != null ? {
          sandboxedInstanceFamilies = local.sandboxed_instance_families
        } : {},
      )
    }
    runtimes = {
      allowed   = var.workspaces.runtimesAllowed
      sandboxed = "kata-clh-runtime-rs"
    }
    dataClasses          = var.workspaces.dataClasses
    hostedModelClearance = var.workspaces.hostedModelClearance
    snapshots = {
      everyHours = var.workspaces.snapshots.everyHours
      keep       = var.workspaces.snapshots.keep
    }
    labelPrefix = var.workspaces.labelPrefix
  }

  installation_declassifications = var.workspaces.declassifications == null ? {} : {
    declassifications = var.workspaces.declassifications
  }

  # Optional deployed installation-level component links surfaced on Connect Portal (SPEC.md section 5, Issue #153).
  # Gated on ready: true so Connect Portal never advertises a dead link before the component is deployed.
  normen_connect_cfg        = try(var.components.normen, null)
  normen_connect_ready      = coalesce(try(local.normen_connect_cfg.ready, null), false)
  normen_connect_enabled    = local.layer_supports_connect_components && local.normen_connect_cfg != null && local.normen_connect_ready && var.workspaces.connect != null && var.entry_app_domain != null && coalesce(try(local.normen_connect_cfg.connectComponent.enabled, null), true)
  connect_entry_port_suffix = try(var.workspaces.connect.entryPort, null) != null && try(var.workspaces.connect.entryPort, 443) != 443 ? ":${var.workspaces.connect.entryPort}" : ""
  connect_components = local.normen_connect_enabled ? [
    {
      id          = coalesce(try(local.normen_connect_cfg.connectComponent.id, null), "normen")
      label       = coalesce(try(local.normen_connect_cfg.connectComponent.label, null), "Normen")
      url         = "https://${local.normen_connect_cfg.stream}.${var.entry_app_domain}${local.connect_entry_port_suffix}${coalesce(try(local.normen_connect_cfg.connectComponent.path, null), "/normen")}"
      description = coalesce(try(local.normen_connect_cfg.connectComponent.description, null), "Norm-Katalog und effektive Normen-Linse")
      category    = coalesce(try(local.normen_connect_cfg.connectComponent.category, null), "Governance")
    }
  ] : []

  # Optional self-service Stream connect page block (SPEC.md section 5, Issue #59); credentialsSecretName and
  # secretVersion remain AWS/IaC-side only and are not emitted into installation.yaml.
  installation_connect = var.workspaces.connect == null ? {} : {
    connect = merge(
      { clientId = var.workspaces.connect.clientId },
      var.workspaces.connect.hostname != null ? { hostname = var.workspaces.connect.hostname } : {},
      var.workspaces.connect.entryPort != null ? { entryPort = var.workspaces.connect.entryPort } : {},
      var.workspaces.connect.rightsFile != null ? { rightsFile = var.workspaces.connect.rightsFile } : {},
      var.workspaces.connect.identityGroupUrlTemplate != null ? { identityGroupUrlTemplate = var.workspaces.connect.identityGroupUrlTemplate } : {},
      length(local.connect_components) > 0 ? { components = local.connect_components } : {},
    )
  }

  # Optional W1 binding-adapter runtime slot (SPEC.md 4.11, 5, Issue #49, nexus-workspaces SPEC.md §8.5):
  # emitted only when spec.core is declared AND spec.core.adapterChart (or non-empty spec.core.adapters) is configured.
  installation_core_adapters = var.core == null ? {} : (
    var.core.adapterChart == null && length(coalesce(var.core.adapters, [])) == 0 ? {} : {
      adapters = {
        adapterChart       = "oci://${local.spiegel_base}/nexus-workspaces/charts/adapter:${var.core.adapterChart.version}@${var.core.adapterChart.digest}"
        spiffeHelperImage  = "${local.spiegel_base}/${local.mirror_by_tag["ghcr.io/spiffe/spiffe-helper:0.12.3"]}"
        podSecurityVersion = "v${var.kubernetes_minor}"
        declared = [
          for a in coalesce(var.core.adapters, []) : merge(
            { name = a.name, port = a.port },
            local.layer_supports_adapter_kind && a.kind != null ? { kind = a.kind } : {},
          )
        ]
        nodeSelector = var.system_selector
      }
    }
  )

  # Optional dedicated non-stream scheduler runtime slot (SPEC.md 4.11, 5, Issue #120, nexus-workspaces SPEC.md §8.6):
  # emitted only when spec.core is declared AND spec.core.schedulerChart (or non-empty spec.core.schedulers) is configured.
  # Uses var.system_selector (eks.amazonaws.com/nodegroup=system-ondemand, matching core.adapters, controller, and kernel;
  # system-ondemand carries zero <labelPrefix>/pool labels so no Stream pool can ever select it, basis_test.py).
  installation_core_scheduler_runtime = var.core == null ? {} : (
    var.core.schedulerChart == null && length(coalesce(var.core.schedulers, [])) == 0 ? {} : {
      schedulerRuntime = {
        schedulerChart     = "oci://${local.spiegel_base}/nexus-workspaces/charts/scheduler:${var.core.schedulerChart.version}@${var.core.schedulerChart.digest}"
        spiffeHelperImage  = "${local.spiegel_base}/${local.mirror_by_tag["ghcr.io/spiffe/spiffe-helper:0.12.3"]}"
        podSecurityVersion = "v${var.kubernetes_minor}"
        nodeSelector       = var.system_selector
      }
    }
  )
  installation_core_schedulers = var.core == null ? {} : (
    length(coalesce(var.core.schedulers, [])) == 0 ? {} : {
      schedulers = [
        for s in var.core.schedulers : merge(
          {
            name              = s.name
            bindings          = s.bindings
            startCapabilities = s.startCapabilities
            adapters          = [for sa in s.adapters : { name = sa.name, port = sa.port }]
          },
          s.lifecycle != null ? { lifecycle = s.lifecycle } : {},
          local.layer_supports_scheduler_read_bindings && s.readBindings != null ? { readBindings = s.readBindings } : {},
          local.layer_supports_scheduler_project_caps && s.projectCapabilities != null ? { projectCapabilities = s.projectCapabilities } : {},
        )
      ]
    }
  )

  # Optional internal W9 gateway coordinates (SPEC.md 4.11, 5, Issue #120, nexus-workspaces SPEC.md §8.7):
  # emitted automatically once the pinned layer schema defines coreGatewayEndpoint.internalGatewayName (zero drift before then).
  # Keep each optional key as a separate merge argument into the heterogeneous gateway object so HCL never unifies
  # string + number maps into map(string).
  installation_core_gateway_internal_name = local.layer_supports_internal_gateway ? {
    internalGatewayName = "model-gateway-internal"
  } : {}
  installation_core_gateway_internal_port = local.layer_supports_internal_gateway && try(local.layer_gateway_props.internalPort, null) != null ? {
    internalPort = 9443
  } : {}
  installation_core_gateway_internal_max_bytes = local.layer_supports_internal_gateway && var.core != null && var.core.maxRequestBytes != null && try(local.layer_gateway_props.internalMaxRequestBytes, null) != null ? {
    internalMaxRequestBytes = min(var.core.maxRequestBytes, 8388608)
  } : {}
  installation_core_gateway_internal_access_log = local.layer_supports_internal_gateway && var.kosten_enabled && try(local.layer_gateway_props.internalAccessLogCollector, null) != null ? {
    internalAccessLogCollector = "http://otel-collector.observability.svc.cluster.local:4321"
  } : {}

  # Optional host-cluster Services replicated into matching Streams as workspace/<alias> with boundary egress NP and
  # optional D19 single-audience RFC 8693 exchange client stream-<name>-host-<alias> (nexus-workspaces@16031f2, Issue #153).
  kosten_api_enabled = var.kosten_enabled && var.kosten_api != null && var.kosten_api.enabled
  normen_host_services = local.normen_connect_cfg != null && local.normen_connect_ready ? [
    {
      alias   = "normen-api"
      service = "rule-store/normen-api"
      port    = 8443
      podLabels = {
        "app.kubernetes.io/name"     = "normen-api"
        "app.kubernetes.io/instance" = "normen"
      }
      streams           = [local.normen_connect_cfg.stream]
      workloadNamespace = local.normen_connect_cfg.werkbankNamespace
      audience          = coalesce(try(local.normen_connect_cfg.audience, null), "nexus-normen-api")
    }
  ] : []
  kosten_host_services = local.kosten_api_enabled ? [
    {
      alias   = "kosten-api"
      service = "kosten/kosten-api"
      port    = 8443
      podLabels = {
        "app.kubernetes.io/name" = "kosten-api"
      }
      streams           = [var.kosten_api.stream]
      workloadNamespace = coalesce(try(var.kosten_api.werkbankNamespace, null), "default")
    }
  ] : []
  core_host_services_list = concat(local.normen_host_services, local.kosten_host_services)
  installation_core_host_services = var.core != null && local.layer_supports_host_services && length(local.core_host_services_list) > 0 ? {
    hostServices = local.core_host_services_list
  } : {}

  # Optional core block (SPEC.md 4.11, 5, 6.10, Issues #13, #49, #120, #153): emitted only when spec.core is declared.
  # workspace-controller queries core.metricsQuery directly with ?query=..., so /api/v1/query is appended to metrics_query_url.
  installation_core = var.core == null ? {} : {
    core = merge({
      kernel = {
        service = "core/nexus-kernel-node"
        port    = 8443
        podSelector = {
          "app.kubernetes.io/name"      = "nexus-kernel"
          "app.kubernetes.io/instance"  = "nexus-kernel"
          "app.kubernetes.io/component" = "node"
        }
      }
      gateway = merge(
        {
          service           = "core-gateway/model-gateway"
          port              = 8443
          podSelector       = { "gateway.networking.k8s.io/gateway-name" = "model-gateway" }
          gatewayName       = "model-gateway"
          hostedBackend     = "hosted-models"
          selfHostedBackend = "self-hosted-models"
          identityBackend   = "identity-token-endpoint"
          identityTokenPath = "${regex("^https?://[^/]+(/.+)$", var.identity_issuer)[0]}/protocol/openid-connect/token"
          tokenLimitService = {
            name   = "gateway-ratelimit"
            port   = 8081
            domain = "workspace-tokens"
          }
        },
        local.installation_core_gateway_internal_name,
        local.installation_core_gateway_internal_port,
        local.installation_core_gateway_internal_max_bytes,
        local.installation_core_gateway_internal_access_log,
      )
      telemetry = {
        service     = "observability/otel-collector"
        port        = 4320
        podSelector = { "app.kubernetes.io/name" = "otel-collector" }
      }
      kernelAudience             = var.core.kernelAudience
      trustDomain                = var.trust_domain
      kernelSpiffeId             = "spiffe://${var.trust_domain}/${var.core.kernelPath}"
      controllerSpiffeId         = "spiffe://${var.trust_domain}/${var.core.controllerPath}"
      spiffeTrustBundleConfigMap = var.spiffe_bundle_configmap
      metricsQuery               = "${trimsuffix(var.metrics_query_url, "/")}/api/v1/query"
      usageKinds                 = var.core.usageKinds
    }, local.installation_core_adapters, local.installation_core_scheduler_runtime, local.installation_core_schedulers, local.installation_core_host_services)
  }

  # Optional monthly epic budget enforcement switch (SPEC.md 6.12, workspace layer SPEC.md 9.8, nexus-workspaces#137).
  installation_budgets_cm = var.workspaces.budgets == null ? {} : (
    var.workspaces.budgets.spendConfigMap == null ? {} : {
      spendConfigMap = merge(
        var.workspaces.budgets.spendConfigMap.namespace != null ? { namespace = var.workspaces.budgets.spendConfigMap.namespace } : {},
        var.workspaces.budgets.spendConfigMap.name != null ? { name = var.workspaces.budgets.spendConfigMap.name } : {},
      )
    }
  )
  installation_budgets = var.workspaces.budgets == null ? {} : {
    budgets = merge(
      { required = var.workspaces.budgets.required },
      length(try(local.installation_budgets_cm.spendConfigMap, {})) > 0 ? local.installation_budgets_cm : {},
    )
  }

  installation_doc = {
    schema       = "workspaces/v1"
    installation = merge(local.installation_base, local.installation_declassifications, local.installation_connect, local.installation_core, local.installation_budgets)
  }
}
