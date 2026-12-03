variable "installation" {
  type        = string
  description = "Installation name from metadata.name of infra/installationen/<installation>.yaml."
}

variable "factory" {
  type        = string
  description = "Single Factory name from spec.factory."
}

variable "entry_domain" {
  type        = string
  description = "Entry TLS passthrough domain from spec.eintritt.domain."
}

variable "entry_app_domain" {
  type        = string
  default     = null
  description = "Optional domain of the Streams' applications from spec.eintritt.appDomain (<stream>.<appDomain>, layer SPEC.md 5.9)."
}

variable "identity" {
  type = object({
    groupClaim         = string
    groupScheme        = string
    controllerClientId = string
    streams            = optional(list(string), [])
  })
  description = "Identity settings from spec.identity passed into installation.yaml (streams used for W1 adapter-name collision checks)."
}

variable "kubernetes_minor" {
  type        = string
  default     = "1.36"
  nullable    = false
  description = "Host Kubernetes minor version from spec.kubernetes.minor (e.g. 1.36), rendered as core.adapters.podSecurityVersion = v<minor>."
  validation {
    condition     = can(regex("^1\\.(?:29|[3-9][0-9])$", var.kubernetes_minor))
    error_message = "kubernetes_minor must match ^1\\.(?:29|[3-9][0-9])$ (>= 1.29 for Kubernetes native sidecars)."
  }
}

variable "system_selector" {
  type        = map(string)
  default     = { "eks.amazonaws.com/nodegroup" = "system-ondemand" }
  nullable    = false
  description = "Node selector for the core/system pool where the kernel and W1 binding adapters run (must be non-empty and strictly disjoint from pools.shared, pools.controlPlane, and declared Stream own pools)."
  validation {
    condition = (
      length(var.system_selector) > 0 &&
      !alltrue([for k, v in var.system_selector : try(var.steuerung_selector[k] == v, false)]) &&
      (length(var.steuerung_selector) == 0 || !alltrue([for k, v in var.steuerung_selector : try(var.system_selector[k] == v, false)])) &&
      try(var.system_selector["${var.workspaces.labelPrefix}/pool"], null) != "shared" &&
      try(var.system_selector["${var.workspaces.labelPrefix}/pool"], null) != try(var.steuerung_selector["${var.workspaces.labelPrefix}/pool"], "") &&
      !contains(coalesce(var.identity.streams, []), try(var.system_selector["${var.workspaces.labelPrefix}/pool"], ""))
    )
    error_message = "system_selector must be non-empty and strictly disjoint from pools.shared.nodeSelector, pools.controlPlane.nodeSelector, and declared Stream own pools."
  }
}

variable "git_status_context" {
  type        = string
  description = "Required commit-status prefix from spec.git.statusContext."
}

variable "workspaces" {
  type = object({
    labelPrefix       = string
    modelTokensPerDay = number
    capacity = object({
      cpu    = string
      memory = string
    })
    controller = object({
      namespace         = string
      serviceAccount    = string
      webhookSecretName = string
    })
    connect = optional(object({
      clientId                 = string
      hostname                 = optional(string)
      entryPort                = optional(number)
      rightsFile               = optional(string)
      identityGroupUrlTemplate = optional(string)
      credentialsSecretName    = optional(string)
      secretVersion            = optional(number)
      backchannelLogoutPath    = optional(string)
    }))
    catalogSources = list(string)
    sizes = map(object({
      controlPlane = object({
        cpu              = string
        memory           = string
        storage          = string
        ephemeralStorage = string
      })
      workloads = object({
        cpu              = string
        memory           = string
        storage          = string
        ephemeralStorage = string
        pods             = number
        claims           = number
        objects          = number
      })
    }))
    rings = map(object({
      vclusterVersion = string
      boundaryChart = object({
        version = string
        digest  = string
      })
      kubernetesVersion   = string
      corednsVersion      = string
      snapshotVersion     = optional(string)
      rewriteHostsVersion = optional(string)
    }))
    dataClasses          = list(string)
    hostedModelClearance = string
    declassifications = optional(list(object({
      stream          = string
      service         = string
      outputDataClass = string
    })))
    snapshots = object({
      everyHours = number
      keep       = number
    })
    runtimesAllowed = list(string)
    budgets = optional(object({
      required = bool
      spendConfigMap = optional(object({
        namespace = optional(string)
        name      = optional(string)
      }))
    }))
  })
  description = "Workspace layer settings from spec.workspaces."
  validation {
    condition     = length(var.workspaces.dataClasses) >= 1 && length(var.workspaces.dataClasses) <= 32
    error_message = "workspaces.dataClasses must contain 1..=32 entries (matching installation.schema.json)."
  }
}

variable "images_txt_path" {
  type        = string
  default     = null
  description = "Path to the digest-pinned mirror catalog; defaults to infra/spiegel/images.txt."
}

variable "schema_path" {
  type        = string
  default     = null
  description = "Path to the pinned workspace-layer installation.schema.json used to gate schema-dependent optional core.gateway fields; defaults to schema/installation.schema.json."
}

variable "kosten_enabled" {
  type        = bool
  default     = false
  nullable    = false
  description = "True when spec.kosten is declared in the installation manifest (enables internalAccessLogCollector on core.gateway once the pinned layer schema admits it)."
}

variable "kosten_api" {
  type = object({
    enabled           = bool
    stream            = optional(string)
    werkbankNamespace = optional(string, "default")
    replicas          = optional(number, 1)
  })
  default     = null
  description = "Optional spec.kosten.api settings from the installation manifest; when enabled = true with spec.core, exposes kosten/kosten-api via core.hostServices."
  validation {
    condition = var.kosten_api == null || !var.kosten_api.enabled ? true : (
      var.kosten_api.stream != null &&
      can(regex("^[a-z]([a-z0-9-]{0,33}[a-z0-9])?$", var.kosten_api.stream)) &&
      var.kosten_api.stream != "unzugeordnet" &&
      (length(coalesce(var.identity.streams, [])) == 0 || contains(var.identity.streams, var.kosten_api.stream)) &&
      var.kosten_api.werkbankNamespace != null &&
      can(regex("^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$", var.kosten_api.werkbankNamespace)) &&
      var.kosten_api.werkbankNamespace != "kube-system" &&
      var.kosten_api.replicas != null &&
      floor(var.kosten_api.replicas) == var.kosten_api.replicas &&
      var.kosten_api.replicas >= 1 && var.kosten_api.replicas <= 4
    )
    error_message = "kosten_api with enabled = true requires a valid RFC 1035 stream (declared in identity.streams and != unzugeordnet), a valid DNS-1123 werkbankNamespace (!= kube-system), and integer replicas in 1..4."
  }
}

variable "registry" {
  type        = string
  description = "Registry base from infra/cell output registry (host with optional path, no scheme or trailing slash)."
  validation {
    condition     = can(regex("^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*(?::[1-9][0-9]{0,4})?(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)*$", var.registry))
    error_message = "registry must be a host[:port] with an optional path and no scheme or trailing slash."
  }
}

variable "steuerung_selector" {
  type        = map(string)
  description = "Control-plane nodeSelector from infra/cell output steuerung_selector."
}

variable "identity_issuer" {
  type        = string
  description = "OIDC issuer URL from infra/zentrale/keycloak output issuer."
}

variable "identity_admin_url" {
  type        = string
  description = "Keycloak realm admin URL from infra/zentrale/keycloak output admin_url."
}

variable "issuer_ca_pem" {
  type        = string
  default     = null
  description = "Public installation CA PEM from infra/zentrale/keycloak output issuer_ca_pem."
}

variable "git_api_url" {
  type        = string
  description = "Forgejo API URL from infra/zentrale/wurzel output api_url."
}

variable "git_declaration_repo_url" {
  type        = string
  description = "Declaration repository HTTPS URL from infra/zentrale/wurzel output declaration_repo_url."
}

variable "sandboxed" {
  type = object({
    nestedVirtualization = optional(bool, true)
    instanceFamilies     = optional(list(string), ["m7i"])
  })
  default     = null
  description = "Optional spec.knoten.sandboxed settings from the installation manifest; omitted nestedVirtualization defaults to true (matching EC2NodeClass sandboxed), and when sandboxed is declared, omitted instanceFamilies defaults to [\"m7i\"] (matching installation.schema.json and the capacity checks)."
  validation {
    condition = var.sandboxed == null ? true : (
      length(var.sandboxed.instanceFamilies) >= 1 &&
      length(var.sandboxed.instanceFamilies) <= 16 &&
      length(distinct(var.sandboxed.instanceFamilies)) == length(var.sandboxed.instanceFamilies) &&
      alltrue([for f in var.sandboxed.instanceFamilies : can(regex("^[a-z][a-z0-9]{1,15}$", f))])
    )
    error_message = "sandboxed.instanceFamilies must contain 1..16 unique lowercase EC2 instance family names matching ^[a-z][a-z0-9]{1,15}$ (matching installation.schema.json)."
  }
}

variable "core" {
  type = object({
    kernelAudience  = string
    kernelPath      = string
    controllerPath  = string
    tokenProxyPath  = string
    maxRequestBytes = optional(number)
    usageKinds = object({
      cpu     = object({ name = string, unit = string })
      memory  = object({ name = string, unit = string })
      storage = object({ name = string, unit = string })
      ownNode = object({ name = string, unit = string })
    })
    adapterChart = optional(object({
      version = string
      digest  = string
    }))
    adapters = optional(list(object({
      name = string
      port = number
      kind = optional(string)
      rds = optional(object({
        ready = optional(bool)
        image = object({
          tag    = string
          digest = string
        })
        schemaConfigMap            = string
        schemaFile                 = optional(string)
        catalogConfigMap           = optional(string)
        catalogFile                = optional(string)
        bundleRevision             = optional(string)
        sealKeyVersion             = optional(number)
        assertionKeyVersion        = optional(number)
        migrationDeadlineSeconds   = optional(number)
        catalogSyncDeadlineSeconds = optional(number)
      }))
    })), [])
    schedulerChart = optional(object({
      version = string
      digest  = string
    }))
    schedulers = optional(list(object({
      name                = string
      lifecycle           = optional(string)
      bindings            = list(string)
      readBindings        = optional(list(string))
      startCapabilities   = list(string)
      projectCapabilities = optional(list(string))
      adapters = list(object({
        name = string
        port = number
      }))
    })), [])
  })
  default     = null
  description = "Optional spec.core settings from the installation manifest; null omits core.* from installation.yaml (standalone mode)."
  validation {
    condition = var.core == null ? true : (
      (var.core.maxRequestBytes == null ? true : (floor(var.core.maxRequestBytes) == var.core.maxRequestBytes && var.core.maxRequestBytes >= 1)) &&
      (length(coalesce(var.core.adapters, [])) == 0 || var.core.adapterChart != null) &&
      (var.core.adapterChart == null ? true : (
        can(regex("^(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)(-[0-9A-Za-z.-]+)?$", var.core.adapterChart.version)) &&
        can(regex("^sha256:[0-9a-f]{64}$", var.core.adapterChart.digest)) &&
        var.core.adapterChart.digest != "sha256:0000000000000000000000000000000000000000000000000000000000000000"
      )) &&
      length(distinct([for a in coalesce(var.core.adapters, []) : a.name])) == length(coalesce(var.core.adapters, [])) &&
      alltrue([for a in coalesce(var.core.adapters, []) :
        a.name != null &&
        can(regex("^[a-z]([a-z0-9-]{0,43}[a-z0-9])?$", a.name)) &&
        a.port != null &&
        floor(a.port) == a.port &&
        a.port >= 1024 && a.port <= 65535 &&
        (a.kind == null || contains(["reference-pg", "schema-pg", "schema-pg-rds", "gateway"], a.kind)) &&
        !contains([
          "agentgateway-system", "argocd", "cert-manager", "core", "core-gateway", "default",
          "external-secrets", "karpenter", "kata-system", "kube-node-lease", "kube-public",
          "kube-system", "observability", "spire", "zentrale",
        ], a.name) &&
        a.name != var.workspaces.controller.namespace &&
        !contains(coalesce(var.identity.streams, []), a.name)
      ])
    )
    error_message = "core.adapters must have unique 1..=45 char RFC 1035 names (not colliding with reserved host namespaces, controller.namespace, or identity.streams), integer ports 1024..=65535, valid optional kind (reference-pg, schema-pg, schema-pg-rds, or gateway), and a valid non-zero core.adapterChart {version, digest} whenever non-empty."
  }
  validation {
    condition = var.core == null ? true : (
      (length(coalesce(var.core.schedulers, [])) == 0 || var.core.schedulerChart != null) &&
      length(coalesce(var.core.schedulers, [])) <= 32 &&
      (var.core.schedulerChart == null ? true : (
        can(regex("^(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)(-[0-9A-Za-z.-]+)?$", var.core.schedulerChart.version)) &&
        can(regex("^sha256:[0-9a-f]{64}$", var.core.schedulerChart.digest)) &&
        var.core.schedulerChart.digest != "sha256:0000000000000000000000000000000000000000000000000000000000000000"
      )) &&
      length(distinct([for s in coalesce(var.core.schedulers, []) : s.name])) == length(coalesce(var.core.schedulers, [])) &&
      alltrue([for s in coalesce(var.core.schedulers, []) :
        s.name != null &&
        can(regex("^[a-z]([a-z0-9-]{0,43}[a-z0-9])?$", s.name)) &&
        !contains([
          "agentgateway-system", "argocd", "cert-manager", "core", "core-gateway", "default",
          "external-secrets", "karpenter", "kata-system", "kube-node-lease", "kube-public",
          "kube-system", "observability", "spire", "zentrale",
        ], s.name) &&
        s.name != var.workspaces.controller.namespace &&
        !contains(coalesce(var.identity.streams, []), s.name) &&
        !contains([for a in coalesce(var.core.adapters, []) : a.name], s.name) &&
        (s.lifecycle == null || contains(["active", "disabled"], s.lifecycle)) &&
        length(s.bindings) >= 1 && length(s.bindings) <= 16 &&
        length(distinct(s.bindings)) == length(s.bindings) &&
        alltrue([for b in s.bindings : b != null && can(regex("^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$", b))]) &&
        (s.readBindings == null || (
          length(s.readBindings) <= 16 &&
          length(distinct(s.readBindings)) == length(s.readBindings) &&
          alltrue([for b in s.readBindings : b != null && can(regex("^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$", b))])
        )) &&
        length(s.startCapabilities) >= 1 && length(s.startCapabilities) <= 16 &&
        length(distinct(s.startCapabilities)) == length(s.startCapabilities) &&
        alltrue([for c in s.startCapabilities : c != null && can(regex("^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$", c))]) &&
        (s.projectCapabilities == null || (
          length(s.projectCapabilities) <= 16 &&
          length(distinct(s.projectCapabilities)) == length(s.projectCapabilities) &&
          alltrue([for c in s.projectCapabilities : c != null && can(regex("^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$", c))])
        )) &&
        length(s.adapters) >= 1 && length(s.adapters) <= 32 &&
        length(distinct([for sa in s.adapters : sa.name])) == length(s.adapters) &&
        alltrue([for sa in s.adapters :
          sa.name != null &&
          sa.port != null &&
          floor(sa.port) == sa.port &&
          anytrue([for a in coalesce(var.core.adapters, []) : a.name == sa.name && a.port == sa.port])
        ])
      ])
    )
    error_message = "core.schedulers must have 1..=32 unique RFC 1035 names (not colliding with reserved host namespaces, controller.namespace, identity.streams, or core.adapters), valid lifecycle, 1..=16 bindings/startCapabilities, adapters matching declared core.adapters {name, port}, a non-colliding system pool label, and a valid non-zero core.schedulerChart {version, digest} whenever non-empty."
  }
}

variable "trust_domain" {
  type        = string
  default     = null
  description = "SPIFFE trust domain from infra/spire/aws output trust_domain (required when core is set)."
}

variable "spiffe_bundle_configmap" {
  type        = string
  default     = null
  description = "SPIFFE trust bundle ConfigMap coordinate from infra/spire/aws output bundle_configmap (required when core is set)."
}

variable "metrics_query_url" {
  type        = string
  default     = null
  description = "Prometheus-compatible query base URL from infra/cell-addons output metrics_query_url (required when core is set)."
}

variable "components" {
  type = object({
    normen = optional(object({
      ready             = optional(bool)
      stream            = string
      werkbankNamespace = string
      audience          = optional(string)
      connectComponent = optional(object({
        enabled     = optional(bool)
        id          = optional(string)
        label       = optional(string)
        description = optional(string)
        category    = optional(string)
        path        = optional(string)
      }))
    }))
  })
  default     = null
  description = "Optional deployed installation-level components from spec.components surfaced on Connect Portal and core.hostServices (Issue #153)."
}
