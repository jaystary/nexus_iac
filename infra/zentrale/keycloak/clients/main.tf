# Provider-free Keycloak realm client configuration and invariant guard for infra/zentrale/keycloak (D-05, D-10).
# Zero providers so `tofu test` runs completely offline in `make pre-ci` without AWS or Keycloak access.
# Drives connect OIDC Back-Channel Logout settings and optional spec.core.forge.oidc (RFC 7523 federated-jwt)
# client/scope/audience bindings directly in ../main.tf.

terraform {
  required_version = ">= 1.11.0"
}

variable "realm" {
  description = "spec.identity.realm of the installation manifest."
  type        = string
}

variable "controller_client_id" {
  description = "spec.identity.controllerClientId of the installation manifest."
  type        = string
}

variable "entry_domain" {
  description = "spec.eintritt.domain of the installation manifest."
  type        = string
  default     = null
}

variable "connect" {
  description = "Optional spec.workspaces.connect block (only fields needed for origin and Back-Channel Logout derivation)."
  type = object({
    clientId              = string
    hostname              = optional(string)
    entryPort             = optional(number)
    backchannelLogoutPath = optional(string)
  })
  default = null
}

variable "kernel_audience" {
  description = "Optional spec.core.kernelAudience when spec.core is declared."
  type        = string
  default     = null
}

variable "normen_audience" {
  description = "Optional effective spec.components.normen.audience when spec.components.normen is declared."
  type        = string
  default     = null
}

variable "forge_oidc" {
  description = "Optional spec.core.forge.oidc block for RFC 7523 federated-jwt Forgejo access tokens."
  type = object({
    clientId      = string
    scope         = optional(string)
    audience      = optional(string)
    tokenEndpoint = optional(string)
  })
  default = null
}

variable "werkbank_kernel_direct" {
  description = "Optional spec.eintritt.werkbank.kernelDirect block for Gateway/entry RFC 8693 aud=kernel token exchange (Track 05)."
  type = object({
    enabled                 = bool
    tokenExchangeClientId   = optional(string)
    tokenExchangeSecretName = optional(string)
    kernelAudience          = optional(string)
  })
  default = null
}

locals {
  # Strict relative path segment pattern: rejects ".", "..", "a..b", trailing dots, scheme/host, query, fragment, and whitespace.
  bcl_path_re     = "^/[A-Za-z0-9][A-Za-z0-9_-]*(?:\\.[A-Za-z0-9_-]+)*(?:/[A-Za-z0-9][A-Za-z0-9_-]*(?:\\.[A-Za-z0-9_-]+)*)*$"
  client_id_re    = "^[A-Za-z0-9._-]+$"
  secret_name_re  = "^[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?$"
  single_scope_re = "^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$"
  audience_re     = "^[!-~]+$"

  # Built-in Keycloak realm scopes that a custom forge.oidc audience scope must never shadow or reuse.
  reserved_scopes = toset([
    "openid",
    "basic",
    "profile",
    "email",
    "address",
    "phone",
    "offline_access",
    "roles",
    "web-origins",
    "microprofile-jwt",
    "acr",
    "organization",
    "service_account",
    "kc-admin-api",
    "realm-management",
  ])

  # Connect client origin and OIDC Back-Channel Logout configuration (D-05).
  connect_enabled = var.connect != null
  connect_host = local.connect_enabled ? coalesce(
    try(var.connect.hostname, null),
    var.entry_domain != null ? "connect.${var.entry_domain}" : "",
  ) : null
  connect_port   = local.connect_enabled ? coalesce(try(var.connect.entryPort, null), 443) : null
  connect_origin = local.connect_enabled ? (local.connect_port == 443 ? "https://${local.connect_host}" : "https://${local.connect_host}:${local.connect_port}") : null

  connect_bcl_path_raw   = local.connect_enabled ? try(var.connect.backchannelLogoutPath, null) : null
  connect_bcl_path_valid = local.connect_bcl_path_raw == null || (length(local.connect_bcl_path_raw) <= 256 && can(regex(local.bcl_path_re, local.connect_bcl_path_raw)))
  # Back-Channel Logout URL stays null by default (pinned oauth2-proxy exposes no native BCL route yet) and, when opted
  # in via relative backchannelLogoutPath, is locked strictly to connect_origin so arbitrary-host SSRF is impossible.
  connect_backchannel_logout_url                     = local.connect_enabled && local.connect_bcl_path_raw != null && local.connect_bcl_path_valid ? "${local.connect_origin}${local.connect_bcl_path_raw}" : null
  connect_frontchannel_logout_enabled                = false
  connect_backchannel_logout_session_required        = true
  connect_backchannel_logout_revoke_offline_sessions = true

  # Optional spec.core.forge.oidc client configuration (D-10, RFC 7523 federated-jwt).
  forge_oidc_enabled                 = var.forge_oidc != null
  forge_oidc_client_id               = local.forge_oidc_enabled ? try(var.forge_oidc.clientId, null) : null
  forge_oidc_scope                   = local.forge_oidc_enabled ? try(var.forge_oidc.scope, null) : null
  forge_oidc_audience                = local.forge_oidc_enabled ? try(var.forge_oidc.audience, null) : null
  forge_oidc_expected_token_endpoint = "https://keycloak.zentrale.svc.cluster.local:8443/realms/${var.realm}/protocol/openid-connect/token"
  forge_oidc_token_endpoint_raw      = local.forge_oidc_enabled ? try(var.forge_oidc.tokenEndpoint, null) : null
  forge_oidc_token_endpoint          = local.forge_oidc_enabled ? coalesce(local.forge_oidc_token_endpoint_raw, local.forge_oidc_expected_token_endpoint) : null
  forge_oidc_subject                 = "system:serviceaccount:core:nexus-kernel-node"
  forge_oidc_default_scopes          = tolist(["basic"])

  forge_oidc_client_id_valid = !local.forge_oidc_enabled || (
    local.forge_oidc_client_id != null &&
    length(local.forge_oidc_client_id) >= 1 &&
    length(local.forge_oidc_client_id) <= 128 &&
    can(regex(local.client_id_re, local.forge_oidc_client_id)) &&
    !startswith(local.forge_oidc_client_id, "stream-") &&
    local.forge_oidc_client_id != "forgejo" &&
    local.forge_oidc_client_id != var.controller_client_id &&
    (!local.connect_enabled || local.forge_oidc_client_id != var.connect.clientId) &&
    (var.kernel_audience == null || local.forge_oidc_client_id != var.kernel_audience) &&
    (var.normen_audience == null || local.forge_oidc_client_id != var.normen_audience)
  )

  forge_oidc_scope_valid = !local.forge_oidc_enabled || local.forge_oidc_scope == null || (
    local.forge_oidc_audience != null &&
    length(local.forge_oidc_scope) >= 1 &&
    length(local.forge_oidc_scope) <= 128 &&
    can(regex(local.single_scope_re, local.forge_oidc_scope)) &&
    !contains(local.reserved_scopes, lower(local.forge_oidc_scope)) &&
    !startswith(lower(local.forge_oidc_scope), "kc-admin-api") &&
    !startswith(lower(local.forge_oidc_scope), "realm-management")
  )

  forge_oidc_audience_valid = !local.forge_oidc_enabled || local.forge_oidc_audience == null || (
    length(local.forge_oidc_audience) >= 1 &&
    length(local.forge_oidc_audience) <= 256 &&
    can(regex(local.audience_re, local.forge_oidc_audience)) &&
    local.forge_oidc_scope != null &&
    length(local.forge_oidc_scope) <= 128 &&
    can(regex(local.single_scope_re, local.forge_oidc_scope)) &&
    !contains(local.reserved_scopes, lower(local.forge_oidc_scope)) &&
    !startswith(lower(local.forge_oidc_scope), "kc-admin-api") &&
    !startswith(lower(local.forge_oidc_scope), "realm-management")
  )

  forge_oidc_token_endpoint_valid = !local.forge_oidc_enabled || local.forge_oidc_token_endpoint_raw == null || (
    local.forge_oidc_token_endpoint_raw == local.forge_oidc_expected_token_endpoint
  )

  # Create the dedicated optional client scope + audience protocol mapper whenever custom scope+audience are declared.
  forge_oidc_custom_scope_name = (
    local.forge_oidc_enabled &&
    local.forge_oidc_scope != null &&
    local.forge_oidc_audience != null &&
    local.forge_oidc_scope_valid &&
    local.forge_oidc_audience_valid
  ) ? local.forge_oidc_scope : null
  forge_oidc_optional_scopes = tolist(local.forge_oidc_custom_scope_name != null ? [local.forge_oidc_custom_scope_name] : [])

  # Optional spec.eintritt.werkbank.kernelDirect confidential RFC 8693 token-exchange client (Track 05, Issue #199).
  werkbank_kd_enabled            = try(var.werkbank_kernel_direct.enabled, false) == true
  werkbank_kd_client_id          = local.werkbank_kd_enabled ? try(var.werkbank_kernel_direct.tokenExchangeClientId, null) : null
  werkbank_kd_secret_name        = local.werkbank_kd_enabled ? try(var.werkbank_kernel_direct.tokenExchangeSecretName, null) : null
  werkbank_kd_audience_raw       = local.werkbank_kd_enabled ? try(var.werkbank_kernel_direct.kernelAudience, null) : null
  werkbank_kd_audience           = local.werkbank_kd_enabled ? (local.werkbank_kd_audience_raw != null ? local.werkbank_kd_audience_raw : var.kernel_audience) : null
  werkbank_kd_default_scopes     = tolist(["basic"])
  werkbank_kd_optional_scopes    = tolist([])
  werkbank_kd_subject_scope_name = local.werkbank_kd_enabled && local.werkbank_kd_client_id != null ? "${local.werkbank_kd_client_id}-subject" : null

  werkbank_kd_client_id_valid = !local.werkbank_kd_enabled || (
    local.werkbank_kd_client_id != null &&
    length(local.werkbank_kd_client_id) >= 1 &&
    length(local.werkbank_kd_client_id) <= 128 &&
    can(regex(local.client_id_re, local.werkbank_kd_client_id)) &&
    !startswith(local.werkbank_kd_client_id, "stream-") &&
    local.werkbank_kd_client_id != "forgejo" &&
    local.werkbank_kd_client_id != var.controller_client_id &&
    (!local.connect_enabled || local.werkbank_kd_client_id != var.connect.clientId) &&
    (var.kernel_audience == null || local.werkbank_kd_client_id != var.kernel_audience) &&
    (var.normen_audience == null || local.werkbank_kd_client_id != var.normen_audience) &&
    (!local.forge_oidc_enabled || local.werkbank_kd_client_id != local.forge_oidc_client_id)
  )

  werkbank_kd_secret_name_valid = !local.werkbank_kd_enabled || (
    local.werkbank_kd_secret_name != null &&
    length(local.werkbank_kd_secret_name) >= 1 &&
    length(local.werkbank_kd_secret_name) <= 63 &&
    can(regex(local.secret_name_re, local.werkbank_kd_secret_name))
  )

  werkbank_kd_audience_valid = !local.werkbank_kd_enabled || (
    var.kernel_audience != null &&
    local.werkbank_kd_audience != null &&
    length(local.werkbank_kd_audience) >= 1 &&
    length(local.werkbank_kd_audience) <= 128 &&
    can(regex(local.audience_re, local.werkbank_kd_audience)) &&
    local.werkbank_kd_audience != local.werkbank_kd_client_id
  )

  findings = compact([
    local.connect_bcl_path_valid
    ? null
    : "spec.workspaces.connect.backchannelLogoutPath must be a clean relative path <= 256 chars without traversal, scheme, host, query, or fragment",
    local.forge_oidc_client_id_valid
    ? null
    : "spec.core.forge.oidc.clientId must be 1..=128 chars matching ^[A-Za-z0-9._-]+$, must not start with stream-, and must be distinct from forgejo, controllerClientId, connect.clientId, kernelAudience, and components.normen.audience",
    local.forge_oidc_scope_valid
    ? null
    : "spec.core.forge.oidc.scope requires spec.core.forge.oidc.audience and must be a single non-reserved scope token (^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$, never kc-admin-api* or realm-management*)",
    local.forge_oidc_audience_valid
    ? null
    : "spec.core.forge.oidc.audience must be 1..=256 visible ASCII chars and requires spec.core.forge.oidc.scope to be a single non-reserved scope token",
    local.forge_oidc_token_endpoint_valid
    ? null
    : "spec.core.forge.oidc.tokenEndpoint must equal ${local.forge_oidc_expected_token_endpoint} when set",
    local.werkbank_kd_client_id_valid
    ? null
    : "spec.eintritt.werkbank.kernelDirect.tokenExchangeClientId must be 1..=128 chars matching ^[A-Za-z0-9._-]+$, must not start with stream-, and must be distinct from forgejo, controllerClientId, connect.clientId, kernelAudience, components.normen.audience, and forge.oidc.clientId",
    local.werkbank_kd_secret_name_valid
    ? null
    : "spec.eintritt.werkbank.kernelDirect.tokenExchangeSecretName must be a 1..=63 char lowercase RFC 1123 DNS label",
    local.werkbank_kd_audience_valid
    ? null
    : "spec.eintritt.werkbank.kernelDirect.enabled requires spec.core.kernelAudience and a valid target kernelAudience distinct from tokenExchangeClientId",
  ])
}

output "connect_origin" {
  description = "Canonical origin https://<connectHost>[:<entryPort>] for connect OIDC redirects and Back-Channel Logout."
  value       = local.connect_origin
}

output "connect_frontchannel_logout_enabled" {
  description = "Always false: Back-Channel Logout replaces browser-dependent front-channel logout (D-05)."
  value       = local.connect_frontchannel_logout_enabled
}

output "connect_backchannel_logout_url" {
  description = "Same-origin OIDC Back-Channel Logout URL for keycloak_openid_client.connect, or null when backchannelLogoutPath is omitted."
  value       = local.connect_backchannel_logout_url
}

output "connect_backchannel_logout_session_required" {
  description = "Always true: include sid claim in OIDC Back-Channel Logout tokens."
  value       = local.connect_backchannel_logout_session_required
}

output "connect_backchannel_logout_revoke_offline_sessions" {
  description = "Always true: revoke offline sessions on OIDC Back-Channel Logout."
  value       = local.connect_backchannel_logout_revoke_offline_sessions
}

output "forge_oidc_enabled" {
  description = "True when spec.core.forge.oidc is declared."
  value       = local.forge_oidc_enabled
}

output "forge_oidc_client_id" {
  description = "Keycloak client_id for the kernel's RFC 7523 federated-jwt Forgejo OAuth2 client."
  value       = local.forge_oidc_client_id
}

output "forge_oidc_subject" {
  description = "Pinned Kubernetes ServiceAccount subject bound on kernel_forge_oidc (system:serviceaccount:core:nexus-kernel-node)."
  value       = local.forge_oidc_subject
}

output "forge_oidc_token_endpoint" {
  description = "Validated in-cluster Keycloak OIDC token endpoint for spec.core.forge.oidc."
  value       = local.forge_oidc_token_endpoint
}

output "forge_oidc_default_scopes" {
  description = "Exhaustive default scopes for kernel_forge_oidc (strictly [basic])."
  value       = local.forge_oidc_default_scopes
}

output "forge_oidc_custom_scope_name" {
  description = "Custom Keycloak client scope name carrying the Forgejo audience mapper when spec.core.forge.oidc.audience is set, else null."
  value       = local.forge_oidc_custom_scope_name
}

output "forge_oidc_audience" {
  description = "Custom JWT audience mapped onto forge_oidc_custom_scope_name when set, else null."
  value       = local.forge_oidc_audience
}

output "forge_oidc_optional_scopes" {
  description = "Exhaustive optional scopes for kernel_forge_oidc ([] or [forge_oidc_custom_scope_name])."
  value       = local.forge_oidc_optional_scopes
}

output "werkbank_kernel_direct_enabled" {
  description = "True when spec.eintritt.werkbank.kernelDirect.enabled is true."
  value       = local.werkbank_kd_enabled
}

output "werkbank_kernel_direct_client_id" {
  description = "Keycloak confidential client_id for Gateway/entry /kernel-direct RFC 8693 token exchange."
  value       = local.werkbank_kd_client_id
}

output "werkbank_kernel_direct_secret_name" {
  description = "Secret name under agentgateway-system holding clientSecret for Gateway/entry /kernel-direct token exchange."
  value       = local.werkbank_kd_secret_name
}

output "werkbank_kernel_direct_audience" {
  description = "Effective aud claim emitted by the Werkbank /kernel-direct RFC 8693 token-exchange client."
  value       = local.werkbank_kd_audience
}

output "werkbank_kernel_direct_default_scopes" {
  description = "Exhaustive default scopes for werkbank_kernel_direct (strictly [basic])."
  value       = local.werkbank_kd_default_scopes
}

output "werkbank_kernel_direct_optional_scopes" {
  description = "Exhaustive optional scopes for werkbank_kernel_direct (strictly [])."
  value       = local.werkbank_kd_optional_scopes
}

output "werkbank_kernel_direct_subject_scope_name" {
  description = "Realm client scope stamping aud=<tokenExchangeClientId> on stream-*-apps subject tokens for Keycloak V2 RFC 8693 token exchange."
  value       = local.werkbank_kd_subject_scope_name
}

output "findings" {
  description = "Invariant violation descriptions; empty when valid."
  value       = local.findings
}

output "valid" {
  description = "True iff all client Back-Channel Logout, forge.oidc, and werkbank.kernelDirect invariants pass."
  value       = length(local.findings) == 0
}
