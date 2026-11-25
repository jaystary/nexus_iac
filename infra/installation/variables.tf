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

variable "identity" {
  type = object({
    groupClaim         = string
    groupScheme        = string
    controllerClientId = string
  })
  description = "Identity settings from spec.identity passed into installation.yaml."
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
  })
  description = "Workspace layer settings from spec.workspaces."
}

variable "images_txt_path" {
  type        = string
  default     = null
  description = "Path to the digest-pinned mirror catalog; defaults to infra/spiegel/images.txt."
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
    kernelAudience = string
    kernelPath     = string
    controllerPath = string
    tokenProxyPath = string
    usageKinds = object({
      cpu     = object({ name = string, unit = string })
      memory  = object({ name = string, unit = string })
      storage = object({ name = string, unit = string })
      ownNode = object({ name = string, unit = string })
    })
  })
  default     = null
  description = "Optional spec.core settings from the installation manifest; null omits core.* from installation.yaml (standalone mode)."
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
