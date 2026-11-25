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
