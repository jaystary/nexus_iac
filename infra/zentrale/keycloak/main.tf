# The realm of the installation's identity service (SPEC 4.7), its own root after infra/zentrale/wurzel: what the workspace
# layer needs before its controller starts, and nothing wider. The controller itself registers each Stream: one identity
# provider, the workload client stream-<name>, the login client stream-<name>-login (with its audience, group and human
# mappers), (with spec.core) the token-exchange client stream-<name>-kernel targeting the bearerOnly kernelAudience
# client declared here, and non-platform enterprise role leaf groups under /<factory>/<stream> via Keycloak 26.8.2 FGAP v2.
# This root writes no per-Stream login client; it writes the base group tree (/<factory>, /<factory>/<stream>, platform
# leaves admin/gitops/lead, and /forgejo) of every Stream listed in spec.identity.streams or read from the Stream namespaces
# (with per-Stream read-only FGAP v2 permissions for each Stream's lead group and strictly ebene2-scoped group
# permissions for the controller), the controller client, the optional installation-wide connect page OIDC client (when
# spec.workspaces.connect is set), and the optional bearerOnly kernelAudience client (when spec.core is set). Every secret
# stays write-only or ephemeral: zero secret values enter OpenTofu state.
# Keycloak is reached by its Service name through the port-forward and the proxy of ../wurzel/keycloak_proxy.py (README).
terraform {
  required_version = ">= 1.11.0"
  required_providers {
    aws        = { source = "hashicorp/aws", version = "6.69.1" }
    keycloak   = { source = "keycloak/keycloak", version = "5.10.0" }
    kubernetes = { source = "hashicorp/kubernetes", version = "3.4.0" }
  }
  # Bucket and region come from the unit (root.hcl); the workspace is the installation, so the state lands at
  # installations/<installation>/zentrale-keycloak.tfstate.
  backend "s3" {
    key                  = "zentrale-keycloak.tfstate"
    workspace_key_prefix = "installations"
    encrypt              = true
    use_lockfile         = true
  }
}

variable "installation" {
  type        = string
  description = "Installation name; its manifest infra/installationen/<installation>.yaml is the only input."
}

variable "endet" {
  type        = bool
  nullable    = false
  description = "A throw-away installation (root.hcl, endet): only it may carry the synthetic probe user, and its secret goes without a recovery window."
}

variable "abbau" {
  type        = bool
  default     = false
  nullable    = false
  description = "true only during throw-away teardown (root.hcl, abbau): tolerates absent keycloak-tls / bootstrap secret when infra/zentrale/wurzel was already destroyed on an earlier teardown run."
}

locals {
  spec     = yamldecode(file("${path.module}/../../installationen/${var.installation}.yaml")).spec
  identity = local.spec.identity
  realm    = local.identity.realm
  # The name Keycloak gives itself (KC_HOSTNAME of the release): every token's issuer and the layer's identity.issuer.
  base_url = "https://${local.spec.eintritt.identityHost}:8443"

  # The layer's two Stream access roles (admin, gitops) plus the read-only Stream lead group (SPEC 4.7, Issue #59).
  rollen       = ["admin", "gitops", "lead"]
  label_prefix = local.spec.workspaces.labelPrefix
  listed       = toset(try(local.identity.streams, []))
  streams      = module.streams.streams
  # shortcut: three levels /{factory}/{stream}/{role}, matching the layer's example and FGAP v2 hierarchy (ebene1 = factory
  # root, ebene2 = per-Stream group, blatt = role); another depth or layout is refused by the precondition below.
  schema_segments = split("/", trimprefix(local.identity.groupScheme, "/"))
  # Base group hierarchy paths computed and invariant-checked offline by ./fgap (fgap/fgap.tftest.hcl).
  blaetter           = module.fgap.blaetter
  ebene1             = module.fgap.ebene1
  ebene2             = module.fgap.ebene2
  stream_lead_path   = module.fgap.stream_lead_path
  stream_ebene1_path = module.fgap.stream_ebene1_path

  # Optional self-service Stream connect page client (SPEC 4.7, Issue #59).
  connect                = try(local.spec.workspaces.connect, null)
  connect_host           = local.connect == null ? null : coalesce(try(local.connect.hostname, null), "connect.${local.spec.eintritt.domain}")
  connect_host_label     = local.connect == null ? null : (endswith(local.connect_host, ".${local.spec.eintritt.domain}") ? trimsuffix(local.connect_host, ".${local.spec.eintritt.domain}") : "")
  connect_port           = local.connect == null ? null : coalesce(try(local.connect.entryPort, null), 443)
  connect_origin         = local.connect == null ? null : (local.connect_port == 443 ? "https://${local.connect_host}" : "https://${local.connect_host}:${local.connect_port}")
  connect_redirect_uri   = local.connect == null ? null : "${local.connect_origin}/oauth2/callback"
  connect_secret_name    = local.connect == null ? null : coalesce(try(local.connect.credentialsSecretName, null), "workspace-connect-oauth2")
  connect_secret_version = local.connect == null ? null : coalesce(try(local.connect.secretVersion, null), 1)
  connect_secret_path    = local.connect == null ? null : "fabrik/${local.spec.factory}/${var.installation}/${local.controller.namespace}/${local.connect_secret_name}"

  # Optional core block (W5 bearerOnly kernelAudience realm client and optional D-10 forge.oidc federated-jwt client).
  core       = try(local.spec.core, null)
  forge_oidc = try(local.spec.core.forge.oidc, null)

  # Optional Edge Gateway TCB Werkbank /kernel-direct RFC 8693 token-exchange client (Track 05, Issue #199).
  werkbank_kd             = try(local.spec.eintritt.werkbank.kernelDirect, null)
  werkbank_kd_secret_path = module.clients.werkbank_kernel_direct_enabled ? "fabrik/${local.spec.factory}/${var.installation}/agentgateway-system/${module.clients.werkbank_kernel_direct_secret_name}" : null

  # Optional normen component block (D19 bearerOnly audience realm client, Issue #153).
  normen          = try(local.spec.components.normen, null)
  normen_audience = local.normen == null ? null : coalesce(try(local.normen.audience, null), "nexus-normen-api")

  # Only a throw-away installation has the probe user; never a real person.
  probe          = var.endet ? try(local.identity.probeUser, null) : null
  probe_secret   = "fabrik/${local.spec.factory}/${var.installation}/zentrale/probe-user"
  admin_secret   = "fabrik/${local.spec.factory}/${var.installation}/zentrale/keycloak-bootstrap"
  controller     = local.spec.workspaces.controller
  controller_sub = "system:serviceaccount:${local.controller.namespace}:${local.controller.serviceAccount}"
  # Fail-closed Forgejo >= 17.0.1 + forgejoOidcBearerSupported capability gate for opt-in spec.core.forge.oidc (D-10, Issue #188).
  zentrale_values_doc       = yamldecode(file("${path.module}/../values.yaml"))
  zentrale_forgejo_semver   = try(regex(":([0-9]+)\\.([0-9]+)\\.([0-9]+)(?:[-@]|$)", local.zentrale_values_doc.images.forgejo), null)
  zentrale_forgejo_ge_17    = local.zentrale_forgejo_semver != null && (tonumber(local.zentrale_forgejo_semver[0]) > 17 || (tonumber(local.zentrale_forgejo_semver[0]) == 17 && (tonumber(local.zentrale_forgejo_semver[1]) > 0 || tonumber(local.zentrale_forgejo_semver[2]) >= 1)))
  zentrale_supports_oidc_bt = try(local.zentrale_values_doc.forgejoOidcBearerSupported == true, false) && local.zentrale_forgejo_ge_17
}

provider "aws" {
  region              = local.spec.region
  allowed_account_ids = [local.spec.account]
  default_tags {
    tags = merge(yamldecode(templatefile("${path.module}/../../tags.yaml", { eigner = "zentrale.${var.installation}" })), {
      "fabrik.example.org/installation" = var.installation
      "fabrik.example.org/typ"          = local.spec.typ
      "fabrik.example.org/factory"      = local.spec.factory
      "fabrik.example.org/stream"       = "plattform"
      "fabrik.example.org/task"         = "t-1031-zentrale"
      "fabrik.example.org/agent"        = "zentrale"
    })
  }
}

data "aws_eks_cluster" "cell" {
  name = var.installation
  lifecycle {
    precondition {
      condition     = terraform.workspace == var.installation
      error_message = "The workspace must be the installation; the state key binds the realm to it."
    }
    precondition {
      condition     = var.endet || !contains(keys(local.identity), "probeUser")
      error_message = "spec.identity.probeUser is for a throw-away installation only; this installation has no end."
    }
    # Checked directly on the split segments (so a scheme is refused also while no Stream exists):
    # exactly /{factory}/{stream}/{role} so ebene1 is strictly the factory root and ebene2 is strictly per-Stream under FGAP v2.
    precondition {
      # Compared as text: `==` between the list of split() and a tuple literal is false even when the elements are equal.
      condition     = join("/", local.schema_segments) == "{factory}/{stream}/{role}"
      error_message = "spec.identity.groupScheme must split to the three segments {factory}, {stream}, {role} (e.g. /{factory}/{stream}/{role})."
    }
    precondition {
      condition     = local.connect == null || (!startswith(local.connect.clientId, "stream-") && local.connect.clientId != local.identity.controllerClientId && local.connect.clientId != "forgejo" && (local.core == null || local.connect.clientId != local.core.kernelAudience))
      error_message = "spec.workspaces.connect.clientId must not start with stream- and must be distinct from controllerClientId, forgejo, and kernelAudience."
    }
    precondition {
      condition     = local.connect == null || (can(regex("^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$", local.connect_host_label)) && !contains(local.listed, local.connect_host_label))
      error_message = "spec.workspaces.connect hostname must equal <dnsLabel>.<spec.eintritt.domain> and must not collide with spec.identity.streams."
    }
    precondition {
      condition     = local.connect == null || (local.connect_secret_name != local.controller.webhookSecretName && local.connect_secret_name != "git-token")
      error_message = "spec.workspaces.connect.credentialsSecretName must be distinct from webhookSecretName and git-token."
    }
    precondition {
      condition     = local.core == null || (!startswith(local.core.kernelAudience, "stream-") && local.core.kernelAudience != local.identity.controllerClientId && local.core.kernelAudience != "forgejo")
      error_message = "spec.core.kernelAudience must not start with stream- and must be distinct from controllerClientId and forgejo."
    }
    precondition {
      condition = local.normen_audience == null || (
        !startswith(local.normen_audience, "stream-") &&
        local.normen_audience != local.identity.controllerClientId &&
        local.normen_audience != "forgejo" &&
        (local.connect == null || local.normen_audience != local.connect.clientId) &&
        (local.core == null || local.normen_audience != local.core.kernelAudience)
      )
      error_message = "spec.components.normen.audience must not start with stream- and must be distinct from controllerClientId, forgejo, connect.clientId, and kernelAudience (D19)."
    }
    precondition {
      condition     = !var.abbau || var.endet
      error_message = "abbau is true only for a throw-away installation (endet = true)."
    }
    precondition {
      condition     = local.forge_oidc == null || local.zentrale_supports_oidc_bt
      error_message = "spec.core.forge.oidc is refused until infra/zentrale/values.yaml pins Forgejo >= 17.0.1 and sets forgejoOidcBearerSupported: true (D-10, Issue #188)."
    }
  }
}

provider "kubernetes" {
  # infra/tunnel.sh forwards the installation's tunnelPort to the private endpoint; the certificate names the EKS host.
  host                   = "https://127.0.0.1:${local.spec.zugang.tunnelPort}"
  tls_server_name        = trimprefix(data.aws_eks_cluster.cell.endpoint, "https://")
  cluster_ca_certificate = base64decode(data.aws_eks_cluster.cell.certificate_authority[0].data)
  insecure               = false
  exec {
    api_version = "client.authentication.k8s.io/v1beta1"
    command     = "aws"
    args        = ["eks", "get-token", "--cluster-name", var.installation, "--region", local.spec.region]
  }
}

# The Streams declared by pull request, as delivery renders them: one namespace stream-<name> per Stream file, labelled with the Stream and
# the installation, kept in every lifecycle and removed only by the Stream's deletion step (the layer's SPEC 4.4 item 1,
# 4.6, 5.7). The groups follow the declarations through this read, one apply after a Stream's namespace appears.
# The read only adds to spec.identity.streams (./streams), so a read that returns too little never removes a group.
data "kubernetes_resources" "streams" {
  api_version    = "v1"
  kind           = "Namespace"
  label_selector = "${local.label_prefix}/installation=${var.installation},${local.label_prefix}/stream"
  lifecycle {
    postcondition {
      condition     = local.connect == null || !contains([for i in range(try(length(self.objects), 0)) : self.objects[i].metadata.labels["${local.label_prefix}/stream"]], local.connect_host_label)
      error_message = "spec.workspaces.connect hostname must not collide with a declared Stream."
    }
  }
}

module "streams" {
  source       = "./streams"
  listed       = local.listed
  namespaces   = data.kubernetes_resources.streams.objects
  label_prefix = local.label_prefix
}

module "fgap" {
  source         = "./fgap"
  factory        = local.spec.factory
  streams        = local.streams
  group_scheme   = local.identity.groupScheme
  platform_roles = local.rollen
}

module "clients" {
  source               = "./clients"
  realm                = local.realm
  controller_client_id = local.identity.controllerClientId
  entry_domain         = try(local.spec.eintritt.domain, null)
  connect = local.connect == null ? null : {
    clientId              = local.connect.clientId
    hostname              = try(local.connect.hostname, null)
    entryPort             = try(local.connect.entryPort, null)
    backchannelLogoutPath = try(local.connect.backchannelLogoutPath, null)
  }
  kernel_audience = local.core == null ? null : local.core.kernelAudience
  normen_audience = local.normen_audience
  forge_oidc = local.forge_oidc == null ? null : {
    clientId      = local.forge_oidc.clientId
    scope         = try(local.forge_oidc.scope, null)
    audience      = try(local.forge_oidc.audience, null)
    tokenEndpoint = try(local.forge_oidc.tokenEndpoint, null)
  }
  werkbank_kernel_direct = local.werkbank_kd == null ? null : {
    enabled                 = local.werkbank_kd.enabled
    tokenExchangeClientId   = try(local.werkbank_kd.tokenExchangeClientId, null)
    tokenExchangeSecretName = try(local.werkbank_kd.tokenExchangeSecretName, null)
    kernelAudience          = try(local.werkbank_kd.kernelAudience, null)
  }
}

# The public CA of the Certificate keycloak-tls is status.ca of the one CertificateRequest it owns at its current revision:
# never a Secret with a private key. It verifies the provider's TLS and is the output issuer_ca_pem.
data "kubernetes_resources" "zertifikat" {
  api_version    = "cert-manager.io/v1"
  kind           = "Certificate"
  namespace      = "zentrale"
  field_selector = "metadata.name=keycloak-tls"
  lifecycle {
    postcondition {
      condition     = (self.objects == null ? 0 : length(self.objects)) == 1 || (var.abbau && (self.objects == null ? 0 : length(self.objects)) == 0)
      error_message = "zentrale has no Certificate keycloak-tls: apply infra/zentrale/wurzel first."
    }
  }
}

locals {
  # The Certificate's identity and current revision; null while cert-manager has not issued it yet or after Zentrale teardown.
  zertifikat = try({
    uid      = data.kubernetes_resources.zertifikat.objects[0].metadata.uid
    revision = tostring(data.kubernetes_resources.zertifikat.objects[0].status.revision)
  }, null)
}

data "kubernetes_resources" "zertifikatsanfrage" {
  api_version = "cert-manager.io/v1"
  kind        = "CertificateRequest"
  namespace   = "zentrale"
  lifecycle {
    # Before the provider below dials Keycloak with it: exactly one issued request of the current revision (or absent during
    # a teardown rerun after infra/zentrale/wurzel already removed keycloak-tls).
    postcondition {
      condition = (var.abbau && local.zertifikat == null) || (local.zertifikat != null && length([
        for i in range(try(length(self.objects), 0)) : i
        if try(self.objects[i].metadata.ownerReferences[0].uid == local.zertifikat.uid && self.objects[i].metadata.annotations["cert-manager.io/certificate-revision"] == local.zertifikat.revision && self.objects[i].status.ca != "", false)
      ]) == 1)
      error_message = "The Certificate keycloak-tls in zentrale has no issued CertificateRequest of its current revision yet: wait for cert-manager (kubectl -n zentrale get certificate keycloak-tls), then run again."
    }
  }
}

locals {
  # try() only sets aside requests of other owners and requests not yet issued; the postcondition above holds the count.
  # By index: requests of different shapes (a CA's, a leaf's) are a tuple that neither coalesce() nor a conditional unifies with [].
  zertifikatsanfragen = [for i in range(try(length(data.kubernetes_resources.zertifikatsanfrage.objects), 0)) : data.kubernetes_resources.zertifikatsanfrage.objects[i]]
  keycloak_ca = local.zertifikat == null ? null : one([
    for r in local.zertifikatsanfragen : base64decode(r.status.ca)
    if try(r.metadata.ownerReferences[0].uid == local.zertifikat.uid && r.metadata.annotations["cert-manager.io/certificate-revision"] == local.zertifikat.revision && r.status.ca != "", false)
  ])
}

# The provider logs in as Keycloak's bootstrap admin from its Secrets Manager entry, read as an ephemeral value at plan and
# again at apply; it reaches neither state, plan file nor a person's environment. The PushSecret keycloak-bootstrap of the
# namespace zentrale makes the entry once from its Password generator (host chart). Skipped on a teardown rerun once
# infra/zentrale/wurzel already removed Certificate/keycloak-tls (the PushSecret drain may already have deleted the secret).
ephemeral "aws_secretsmanager_secret_version" "keycloak_admin" {
  count     = var.abbau && local.zertifikat == null ? 0 : 1
  secret_id = local.admin_secret
}

# External Secrets pushes the entry as a binary value (the default of a PushSecret), a person writes it as a string; both hold
# the same JSON document. Without this the provider gets no login and Keycloak answers 400.
locals {
  keycloak_admin = var.abbau && local.zertifikat == null ? {} : try(
    jsondecode(ephemeral.aws_secretsmanager_secret_version.keycloak_admin[0].secret_string),
    jsondecode(ephemeral.aws_secretsmanager_secret_version.keycloak_admin[0].secret_binary),
    jsondecode(base64decode(ephemeral.aws_secretsmanager_secret_version.keycloak_admin[0].secret_binary)),
    {},
  )
}

# admin-cli in realm master with the bootstrap admin's username and password from the entry above.
provider "keycloak" {
  # Always the Service's own name and port: the proxy of ../wurzel/keycloak_proxy.py admits exactly that CONNECT target and
  # carries it to service/keycloak (--context <installation>, or a manual port-forward on spec.zugang.keycloakPort).
  url                 = local.base_url
  root_ca_certificate = local.keycloak_ca
  initial_login       = false
  client_id           = "admin-cli"
  username            = try(local.keycloak_admin.username, null)
  password            = try(local.keycloak_admin.password, null)
}

# Adopted from the chart's realm import (templates/keycloak.yaml), which also holds the client forgejo with its secret; the
# values repeat realm.json. An import of an object already managed changes nothing.
import {
  to = keycloak_realm.realm
  id = local.realm
}

resource "keycloak_realm" "realm" {
  realm                     = local.realm
  enabled                   = true
  admin_permissions_enabled = true
  ssl_required              = "all"
  registration_allowed      = false
  reset_password_allowed    = false
  edit_username_allowed     = false
  # The layer's API servers refuse a token that lives longer than 900 s.
  access_token_lifespan = "15m"
  # Tighten login-session lifespan from Keycloak's 30m default to 15m to align with the 15m token and target oauth2-proxy CSRF window.
  access_code_lifespan_login = "15m"
  login_theme                = "nexus"
  login_with_email_allowed   = true
  security_defenses {
    brute_force_detection {}
  }
  # The controller holds manage-clients only; this realm attribute restricts client administrators to the five mapper
  # types used by stream-<name>-{login,apps,kernel,mcp*} clients (ProtocolMappersResource.requireManageProtocolMappers,
  # adding oidc-usermodel-property-mapper for stream-<name>-apps app-preferred-username while keeping
  # edit_username_allowed = false). oidc-usermodel-client-role-mapper stays enabled during controller rollout until all
  # MCP clients switch onto oidc-group-membership-mapper, after which a follow-up narrows this attribute to four types.
  # The provider sends and reads back only the attribute keys named here.
  attributes = {
    allowedProtocolMapperTypesForClientAdministrators = "oidc-audience-mapper,oidc-group-membership-mapper,oidc-hardcoded-claim-mapper,oidc-usermodel-client-role-mapper,oidc-usermodel-property-mapper"
  }
  lifecycle {
    # The Keycloak version that created the realm sets these; the provider would send its own empty defaults instead.
    ignore_changes = [default_signature_algorithm, default_default_client_scopes, default_optional_client_scopes]
    precondition {
      condition     = !var.abbau
      error_message = "abbau=true is allowed only on throw-away teardown (destroy), never on apply."
    }
    precondition {
      condition     = module.fgap.valid
      error_message = "FGAP v2 group and role invariants failed: ${join("; ", module.fgap.findings)}"
    }
    precondition {
      condition     = module.clients.valid
      error_message = "Keycloak client Back-Channel Logout / forge.oidc invariants failed: ${join("; ", module.clients.findings)}"
    }
  }
}

# The base group tree of spec.identity.groupScheme (/<factory>, /<factory>/<stream>, and platform leaves admin, gitops,
# lead) for the listed and declared Streams: this root owns these base groups (the layer's SPEC 5.7), while the
# controller additively creates non-platform enterprise role leaf groups strictly under /<factory>/<stream> via the
# FGAP v2 permissions below. Memberships belong to a realm admin; the controller holds zero membership or user roles.
# A Stream's base groups go, with their members, only once it is off spec.identity.streams and its namespace is gone
# (README, "Removing a Stream's groups").
resource "keycloak_group" "ebene1" {
  for_each = local.ebene1
  realm_id = keycloak_realm.realm.id
  name     = each.key
}

resource "keycloak_group" "ebene2" {
  for_each  = local.ebene2
  realm_id  = keycloak_realm.realm.id
  parent_id = keycloak_group.ebene1[split("/", each.key)[0]].id
  name      = split("/", each.key)[1]
}

resource "keycloak_group" "blatt" {
  for_each  = local.blaetter
  realm_id  = keycloak_realm.realm.id
  parent_id = keycloak_group.ebene2[join("/", slice(split("/", each.key), 0, 2))].id
  name      = split("/", each.key)[2]
}

# Forgejo's login: only members of /forgejo sign in (required claim of its login source, templates/forgejo.yaml). The client
# and its group_paths mapper stay the chart's realm import's: the provider's client data source would read the client's
# secret into the state (keycloak/openid_client.go, GetOpenidClientByClientId).
resource "keycloak_group" "forgejo" {
  realm_id = keycloak_realm.realm.id
  name     = "forgejo"
}

# The host cluster as an identity provider: Keycloak verifies a service account token of the cluster against the keys the
# public EKS issuer publishes. The Keycloak pod mounts no token, so it asks the issuer without one (templates/keycloak.yaml,
# keycloak/keycloak#54193).
resource "keycloak_kubernetes_identity_provider" "host" {
  realm   = keycloak_realm.realm.id
  alias   = "host-kubernetes"
  issuer  = data.aws_eks_cluster.cell.identity[0].oidc[0].issuer
  enabled = true
}

# Keycloak gives every confidential client a secret (RepresentationToModel, generateSecret) and the provider would read it
# into the state. A write-only random one takes its place: the state keeps only its version, nobody ever learns the value,
# and the authenticator below never asks for it.
ephemeral "aws_secretsmanager_random_password" "controller" {
  password_length = 64
}

# The layer's controller: no usable secret, no flow of its own. It signs in with a fresh token of its service account as
# client assertion (RFC 7523); Keycloak accepts exactly that subject from the provider above.
resource "keycloak_openid_client" "controller" {
  client_secret_wo             = ephemeral.aws_secretsmanager_random_password.controller.random_password
  client_secret_wo_version     = "1"
  realm_id                     = keycloak_realm.realm.id
  client_id                    = local.identity.controllerClientId
  access_type                  = "CONFIDENTIAL"
  client_authenticator_type    = "federated-jwt"
  service_accounts_enabled     = true
  standard_flow_enabled        = false
  implicit_flow_enabled        = false
  direct_access_grants_enabled = false
  full_scope_allowed           = false
  extra_config = {
    "jwt.credential.issuer" = keycloak_kubernetes_identity_provider.host.alias
    "jwt.credential.sub"    = local.controller_sub
  }
}

# Keycloak's own scope for the admin API: every realm has it, it puts the admin API's audience into a token, and Keycloak
# 26.8.2 refuses an admin REST call without it. It is shared, and its role mappings decide whose tokens carry it: a scope
# with role mappings stays out of the token of a user who holds none of the mapped roles. manage-clients and
# manage-identity-providers let it into the controller's token (asked for with this scope; a token of the same client
# without it, as the Git service receives one, carries neither role). When Streams exist, query-groups is mapped onto
# kc-admin-api (admin_api_lead below) and assigned both to each Stream's lead group and to the controller's service
# account so admin REST group calls reach the FGAP v2 permissions below (SPEC 4.7). A mapping grants no role.
data "keycloak_openid_client_scope" "admin_api" {
  realm_id = keycloak_realm.realm.id
  name     = "kc-admin-api"
}

data "keycloak_openid_client" "realm_management" {
  realm_id  = keycloak_realm.realm.id
  client_id = "realm-management"
}

data "keycloak_role" "admin_api" {
  for_each  = module.fgap.controller_base_roles
  realm_id  = keycloak_realm.realm.id
  client_id = data.keycloak_openid_client.realm_management.id
  name      = each.key
}

resource "keycloak_generic_role_mapper" "admin_api" {
  for_each        = data.keycloak_role.admin_api
  realm_id        = keycloak_realm.realm.id
  client_scope_id = data.keycloak_openid_client_scope.admin_api.id
  role_id         = each.value.id
}

resource "keycloak_openid_client_service_account_role" "controller" {
  # Values resolve through the role data sources so OpenTofu verifies every role exists in realm-management before binding it.
  for_each = {
    for role in module.fgap.controller_roles :
    role => (role == "query-groups" ? data.keycloak_role.query_groups[0].name : data.keycloak_role.admin_api[role].name)
  }
  realm_id                = keycloak_realm.realm.id
  service_account_user_id = keycloak_openid_client.controller.service_account_user_id
  client_id               = data.keycloak_openid_client.realm_management.id
  role                    = each.value
}

# Exhaustive: the realm's other optional scopes leave the client.
resource "keycloak_openid_client_optional_scopes" "controller" {
  realm_id        = keycloak_realm.realm.id
  client_id       = keycloak_openid_client.controller.id
  optional_scopes = [data.keycloak_openid_client_scope.admin_api.name]
}

# Exhaustive too: a token of the controller carries its roles and the basic claims, none of the realm's profile scopes.
resource "keycloak_openid_client_default_scopes" "controller" {
  realm_id       = keycloak_realm.realm.id
  client_id      = keycloak_openid_client.controller.id
  default_scopes = ["basic", "roles"]
}

# Per-Stream lead-group read-only permissions and controller ebene2 group permissions (Keycloak 26.8.2 FGAP v2,
# SPEC 4.7, Issue #59). Each Stream's lead group receives strictly query-groups plus FGAP v2 view + view-members on its
# own Stream group (ebene2) and platform leaf groups (admin, gitops, lead), and view-only on the shared factory parent
# (ebene1), never manage or any user/member-management scope. The controller service account receives strictly
# query-groups plus FGAP v2 view on ebene1 and view + manage strictly on ebene2: Keycloak 26.8.2 FGAP v2 never cascades
# manage on ebene2 to /forgejo, ebene1, platform leaves (admin/gitops/lead), /members, or /users, and GroupResource.addChild
# enforces requireManage(child) on move-by-id (blocking moving /forgejo or platform leaves). Residual scope: Keycloak 26.8.2
# has no finer create-child scope beneath manage, so manage on ebene2 also authorizes PUT/DELETE on ebene2 itself (where
# DELETE would also remove its platform leaves and memberships) and reparenting one ebene2 under another ebene2
# (GroupResource.java at tag 26.8.2); additive create-only behavior and comma-free RFC 1123 leaf names are enforced by
# workspace-controller as a trusted host component.
data "keycloak_role" "query_groups" {
  count     = length(local.streams) > 0 ? 1 : 0
  realm_id  = keycloak_realm.realm.id
  client_id = data.keycloak_openid_client.realm_management.id
  name      = "query-groups"
}

# Provider 5.10.0's keycloak_openid_client data source calls /client-secret on admin-permissions, which Keycloak 26.8.2
# refuses with HTTP 403 for internal clients; keycloak_saml_client reads GET /realms/{realm}/clients?clientId=admin-permissions
# without touching /client-secret and keeps zero secret in state.
data "keycloak_saml_client" "admin_permissions" {
  count      = length(local.streams) > 0 ? 1 : 0
  realm_id   = keycloak_realm.realm.id
  client_id  = "admin-permissions"
  depends_on = [keycloak_realm.realm]
}

resource "keycloak_generic_role_mapper" "admin_api_lead" {
  count           = length(local.streams) > 0 ? 1 : 0
  realm_id        = keycloak_realm.realm.id
  client_scope_id = data.keycloak_openid_client_scope.admin_api.id
  role_id         = data.keycloak_role.query_groups[0].id
}

resource "keycloak_openid_client_user_policy" "controller_sa" {
  count              = length(local.streams) > 0 ? 1 : 0
  realm_id           = keycloak_realm.realm.id
  resource_server_id = data.keycloak_saml_client.admin_permissions[0].id
  name               = module.fgap.controller_sa_policy_name
  logic              = "POSITIVE"
  decision_strategy  = "UNANIMOUS"
  users              = [keycloak_openid_client.controller.service_account_user_id]
}

resource "keycloak_group_roles" "stream_lead" {
  for_each   = local.streams
  realm_id   = keycloak_realm.realm.id
  group_id   = keycloak_group.blatt[local.stream_lead_path[each.key]].id
  role_ids   = [data.keycloak_role.query_groups[0].id]
  exhaustive = true
}

resource "keycloak_openid_client_group_policy" "stream_lead" {
  for_each           = local.streams
  realm_id           = keycloak_realm.realm.id
  resource_server_id = data.keycloak_saml_client.admin_permissions[0].id
  name               = module.fgap.stream_lead_policy_names[each.key]
  logic              = "POSITIVE"
  decision_strategy  = "UNANIMOUS"

  groups {
    id              = keycloak_group.blatt[local.stream_lead_path[each.key]].id
    path            = "/${local.stream_lead_path[each.key]}"
    extend_children = false
  }
}

# Combines a Stream's lead group policy with the controller service account policy via AFFIRMATIVE so one UNANIMOUS
# FGAP v2 view permission can serve both principals on /<factory>/<stream> without colliding on (ebene2, view).
resource "keycloak_openid_client_aggregate_policy" "stream_ebene2_view" {
  for_each           = local.streams
  realm_id           = keycloak_realm.realm.id
  resource_server_id = data.keycloak_saml_client.admin_permissions[0].id
  name               = module.fgap.stream_ebene2_view_agg_policy_names[each.key]
  logic              = "POSITIVE"
  decision_strategy  = "AFFIRMATIVE"
  policies = [
    keycloak_openid_client_group_policy.stream_lead[each.key].id,
    keycloak_openid_client_user_policy.controller_sa[0].id,
  ]
}

# Stream-lead-only read access to platform leaf groups (admin, gitops, lead). Narrowed in place off ebene2 so
# standing installations update without destroy and keep controller_sa excluded from all platform leaves.
# Depends on the aggregate policy first so a rejected aggregate fails before Stream leads lose ebene2 access.
resource "keycloak_group_admin_permissions" "stream_lead" {
  for_each          = local.streams
  realm_id          = keycloak_realm.realm.id
  name              = module.fgap.permissions["stream_lead:${each.key}"].name
  decision_strategy = module.fgap.permissions["stream_lead:${each.key}"].decision_strategy
  scopes            = module.fgap.permissions["stream_lead:${each.key}"].scopes
  policies          = [keycloak_openid_client_group_policy.stream_lead[each.key].id]
  group_ids         = [for p in module.fgap.permissions["stream_lead:${each.key}"].group_paths : keycloak_group.blatt[p].id]
  depends_on        = [keycloak_openid_client_aggregate_policy.stream_ebene2_view]
}

# Shared view permission on /<factory>/<stream> (ebene2) for that Stream's lead group OR workspace-controller.
resource "keycloak_group_admin_permissions" "stream_ebene2_view" {
  for_each          = local.streams
  realm_id          = keycloak_realm.realm.id
  name              = module.fgap.permissions["stream_ebene2_view:${each.key}"].name
  decision_strategy = module.fgap.permissions["stream_ebene2_view:${each.key}"].decision_strategy
  scopes            = module.fgap.permissions["stream_ebene2_view:${each.key}"].scopes
  policies          = [keycloak_openid_client_aggregate_policy.stream_ebene2_view[each.key].id]
  group_ids         = [for p in module.fgap.permissions["stream_ebene2_view:${each.key}"].group_paths : keycloak_group.ebene2[p].id]
  # Narrow stream_lead off ebene2 first on standing installations so Keycloak 26.8.2 never returns 409 Duplicate resource error.
  depends_on = [keycloak_group_admin_permissions.stream_lead]
}

# Stream-lead-only view-members permission on /<factory>/<stream> (ebene2); controller_sa is never granted view-members.
resource "keycloak_group_admin_permissions" "stream_lead_members" {
  for_each          = local.streams
  realm_id          = keycloak_realm.realm.id
  name              = module.fgap.permissions["stream_lead_members:${each.key}"].name
  decision_strategy = module.fgap.permissions["stream_lead_members:${each.key}"].decision_strategy
  scopes            = module.fgap.permissions["stream_lead_members:${each.key}"].scopes
  policies          = [keycloak_openid_client_group_policy.stream_lead[each.key].id]
  group_ids         = [for p in module.fgap.permissions["stream_lead_members:${each.key}"].group_paths : keycloak_group.ebene2[p].id]
  # Narrow stream_lead off ebene2 first on standing installations so Keycloak 26.8.2 never returns 409 Duplicate resource error.
  depends_on = [keycloak_group_admin_permissions.stream_lead]
}

# Controller-only manage permission strictly on /<factory>/<stream> (ebene2); see comment above for residual scope.
resource "keycloak_group_admin_permissions" "stream_controller_manage" {
  for_each          = local.streams
  realm_id          = keycloak_realm.realm.id
  name              = module.fgap.permissions["stream_controller_manage:${each.key}"].name
  decision_strategy = module.fgap.permissions["stream_controller_manage:${each.key}"].decision_strategy
  scopes            = module.fgap.permissions["stream_controller_manage:${each.key}"].scopes
  policies          = [keycloak_openid_client_user_policy.controller_sa[0].id]
  group_ids         = [for p in module.fgap.permissions["stream_controller_manage:${each.key}"].group_paths : keycloak_group.ebene2[p].id]
}

# One view-only permission per factory root: each lead and the controller can traverse /<factory> without seeing
# /<factory>/members, managing /<factory>, or accessing a sibling Stream or /forgejo. Keycloak 26.8.2 allows one
# permission per group and scope (a second is refused with 409 "Duplicate resource error") and requires UNANIMOUS on
# admin permissions, so factory_leads and controller_sa are combined through an AFFIRMATIVE aggregate policy.
resource "keycloak_openid_client_group_policy" "factory_leads" {
  for_each           = module.fgap.factory_roots
  realm_id           = keycloak_realm.realm.id
  resource_server_id = data.keycloak_saml_client.admin_permissions[0].id
  name               = module.fgap.factory_leads_policy_names[each.key]
  logic              = "POSITIVE"
  decision_strategy  = "UNANIMOUS"

  # Ordered by group id, the order in which Keycloak returns them, so a later plan shows no change.
  dynamic "groups" {
    for_each = sort([for s in local.streams : "${keycloak_group.blatt[local.stream_lead_path[s]].id}|/${local.stream_lead_path[s]}" if local.stream_ebene1_path[s] == each.key])
    content {
      id              = split("|", groups.value)[0]
      path            = split("|", groups.value)[1]
      extend_children = false
    }
  }
}

resource "keycloak_openid_client_aggregate_policy" "factory_view" {
  for_each           = module.fgap.factory_roots
  realm_id           = keycloak_realm.realm.id
  resource_server_id = data.keycloak_saml_client.admin_permissions[0].id
  name               = module.fgap.factory_view_agg_policy_names[each.key]
  logic              = "POSITIVE"
  decision_strategy  = "AFFIRMATIVE"
  policies = [
    keycloak_openid_client_group_policy.factory_leads[each.key].id,
    keycloak_openid_client_user_policy.controller_sa[0].id,
  ]
}

resource "keycloak_group_admin_permissions" "factory_view" {
  for_each          = module.fgap.factory_roots
  realm_id          = keycloak_realm.realm.id
  name              = module.fgap.permissions["factory_view:${each.key}"].name
  decision_strategy = module.fgap.permissions["factory_view:${each.key}"].decision_strategy
  scopes            = module.fgap.permissions["factory_view:${each.key}"].scopes
  policies          = [keycloak_openid_client_aggregate_policy.factory_view[each.key].id]
  group_ids         = [for p in module.fgap.permissions["factory_view:${each.key}"].group_paths : keycloak_group.ebene1[p].id]
}

# Optional self-service Stream connect page confidential OIDC client (SPEC 4.7, Issue #59).
# Both client-secret and 32-byte AES-256 cookie-secret (URL-safe base64 of 32 random chars) are generated ephemerally,
# stored write-only in Secrets Manager under <controller.namespace>/<credentialsSecretName>, and read back ephemerally
# for client_secret_wo so Secrets Manager and Keycloak stay aligned across retries with zero secrets in state.
ephemeral "aws_secretsmanager_random_password" "connect_client" {
  count               = local.connect == null ? 0 : 1
  password_length     = 43
  exclude_punctuation = true
}

ephemeral "aws_secretsmanager_random_password" "connect_cookie" {
  count               = local.connect == null ? 0 : 1
  password_length     = 32
  exclude_punctuation = true
}

resource "aws_secretsmanager_secret" "connect" {
  count                   = local.connect == null ? 0 : 1
  name                    = local.connect_secret_path
  description             = "OIDC client-secret and 32-byte cookie-secret for oauth2-proxy connect sidecar (${local.connect.clientId})"
  recovery_window_in_days = var.endet ? 0 : 7
}

resource "aws_secretsmanager_secret_version" "connect" {
  count     = local.connect == null ? 0 : 1
  secret_id = aws_secretsmanager_secret.connect[0].id
  secret_string_wo = jsonencode({
    "client-secret" = ephemeral.aws_secretsmanager_random_password.connect_client[0].random_password
    "cookie-secret" = replace(replace(base64encode(ephemeral.aws_secretsmanager_random_password.connect_cookie[0].random_password), "+", "-"), "/", "_")
  })
  secret_string_wo_version = local.connect_secret_version
}

ephemeral "aws_secretsmanager_secret_version" "connect" {
  count      = local.connect == null ? 0 : 1
  secret_id  = aws_secretsmanager_secret_version.connect[0].secret_id
  version_id = aws_secretsmanager_secret_version.connect[0].version_id
}

resource "keycloak_openid_client" "connect" {
  count                                      = local.connect == null ? 0 : 1
  client_secret_wo                           = jsondecode(ephemeral.aws_secretsmanager_secret_version.connect[0].secret_string)["client-secret"]
  client_secret_wo_version                   = tostring(local.connect_secret_version)
  realm_id                                   = keycloak_realm.realm.id
  client_id                                  = local.connect.clientId
  enabled                                    = true
  access_type                                = "CONFIDENTIAL"
  standard_flow_enabled                      = true
  implicit_flow_enabled                      = false
  direct_access_grants_enabled               = false
  service_accounts_enabled                   = false
  full_scope_allowed                         = false
  consent_required                           = false
  pkce_code_challenge_method                 = "S256"
  base_url                                   = "${local.connect_origin}/"
  valid_redirect_uris                        = [local.connect_redirect_uri]
  valid_post_logout_redirect_uris            = ["${local.connect_origin}/"]
  web_origins                                = [local.connect_origin]
  frontchannel_logout_enabled                = module.clients.connect_frontchannel_logout_enabled
  backchannel_logout_url                     = module.clients.connect_backchannel_logout_url
  backchannel_logout_session_required        = module.clients.connect_backchannel_logout_session_required
  backchannel_logout_revoke_offline_sessions = module.clients.connect_backchannel_logout_revoke_offline_sessions
}

resource "keycloak_openid_client_default_scopes" "connect" {
  count          = local.connect == null ? 0 : 1
  realm_id       = keycloak_realm.realm.id
  client_id      = keycloak_openid_client.connect[0].id
  default_scopes = ["basic", "profile", "email"]
}

resource "keycloak_openid_client_optional_scopes" "connect" {
  count           = local.connect == null ? 0 : 1
  realm_id        = keycloak_realm.realm.id
  client_id       = keycloak_openid_client.connect[0].id
  optional_scopes = []
}

resource "keycloak_openid_group_membership_protocol_mapper" "connect" {
  count                      = local.connect == null ? 0 : 1
  realm_id                   = keycloak_realm.realm.id
  client_id                  = keycloak_openid_client.connect[0].id
  name                       = "groups"
  claim_name                 = local.identity.groupClaim
  full_path                  = true
  add_to_id_token            = true
  add_to_access_token        = false
  add_to_userinfo            = true
  add_to_token_introspection = false
}

# Optional W5 bearerOnly realm client for spec.core.kernelAudience: target audience of each Stream's RFC 8693
# stream-<name>-kernel token-exchange client. Keycloak 26.8.2 still generates a secret on bearer-only clients
# (RepresentationToModel.determineNewSecret), so client_secret_wo keeps state free of any secret value.
ephemeral "aws_secretsmanager_random_password" "kernel_audience" {
  count           = local.core == null ? 0 : 1
  password_length = 64
}

resource "keycloak_openid_client" "kernel_audience" {
  count                        = local.core == null ? 0 : 1
  client_secret_wo             = ephemeral.aws_secretsmanager_random_password.kernel_audience[0].random_password
  client_secret_wo_version     = "1"
  realm_id                     = keycloak_realm.realm.id
  client_id                    = local.core.kernelAudience
  enabled                      = true
  access_type                  = "BEARER-ONLY"
  standard_flow_enabled        = false
  implicit_flow_enabled        = false
  direct_access_grants_enabled = false
  service_accounts_enabled     = false
  full_scope_allowed           = false
}

# Optional RFC 7523 federated-jwt client for spec.core.forge.oidc (D-10): eliminates the static Forgejo PAT by letting
# nexus-kernel-node exchange its projected Kubernetes ServiceAccount JWT at Keycloak for a short-lived Forgejo OAuth2
# access token (supported on Forgejo >= 17.0.1 AuthorizedIntegration; default remains forgeToken for Forgejo 15.0.11).
# Zero realm-management roles, zero kc-admin-api scope, write-only unused client_secret_wo (zero secrets in state).
ephemeral "aws_secretsmanager_random_password" "kernel_forge_oidc" {
  count           = module.clients.forge_oidc_enabled ? 1 : 0
  password_length = 64
}

resource "keycloak_openid_client" "kernel_forge_oidc" {
  count                        = module.clients.forge_oidc_enabled ? 1 : 0
  client_secret_wo             = ephemeral.aws_secretsmanager_random_password.kernel_forge_oidc[0].random_password
  client_secret_wo_version     = "1"
  realm_id                     = keycloak_realm.realm.id
  client_id                    = module.clients.forge_oidc_client_id
  enabled                      = true
  access_type                  = "CONFIDENTIAL"
  client_authenticator_type    = "federated-jwt"
  service_accounts_enabled     = true
  standard_flow_enabled        = false
  implicit_flow_enabled        = false
  direct_access_grants_enabled = false
  full_scope_allowed           = false
  extra_config = {
    "jwt.credential.issuer" = keycloak_kubernetes_identity_provider.host.alias
    "jwt.credential.sub"    = module.clients.forge_oidc_subject
  }
}

resource "keycloak_openid_client_scope" "kernel_forge_oidc" {
  count                  = module.clients.forge_oidc_custom_scope_name != null ? 1 : 0
  realm_id               = keycloak_realm.realm.id
  name                   = module.clients.forge_oidc_custom_scope_name
  include_in_token_scope = true
}

resource "keycloak_openid_audience_protocol_mapper" "kernel_forge_oidc" {
  count                      = module.clients.forge_oidc_custom_scope_name != null ? 1 : 0
  realm_id                   = keycloak_realm.realm.id
  client_scope_id            = keycloak_openid_client_scope.kernel_forge_oidc[0].id
  name                       = "forge-oidc-audience"
  included_custom_audience   = module.clients.forge_oidc_audience
  add_to_id_token            = false
  add_to_access_token        = true
  add_to_token_introspection = false
}

resource "keycloak_openid_client_default_scopes" "kernel_forge_oidc" {
  count          = module.clients.forge_oidc_enabled ? 1 : 0
  realm_id       = keycloak_realm.realm.id
  client_id      = keycloak_openid_client.kernel_forge_oidc[0].id
  default_scopes = module.clients.forge_oidc_default_scopes
}

resource "keycloak_openid_client_optional_scopes" "kernel_forge_oidc" {
  count           = module.clients.forge_oidc_enabled ? 1 : 0
  realm_id        = keycloak_realm.realm.id
  client_id       = keycloak_openid_client.kernel_forge_oidc[0].id
  optional_scopes = module.clients.forge_oidc_optional_scopes
  depends_on      = [keycloak_openid_client_scope.kernel_forge_oidc]
}

# Optional Edge Gateway TCB Werkbank /kernel-direct RFC 8693 token-exchange client (Track 05, Issue #199).
# Generates a write-only clientSecret in Secrets Manager under agentgateway-system/<tokenExchangeSecretName> (synced by
# ESO ExternalSecret/<tokenExchangeSecretName> in the host chart) and binds standard token exchange with exact single
# aud=<kernelAudience>, full group paths into roles, boolean human=true, and String nexus_channel="first-party".
# service_accounts_enabled stays false so grant_type=client_credentials can never mint a human=true kernel token.
ephemeral "aws_secretsmanager_random_password" "werkbank_kernel_direct" {
  count               = module.clients.werkbank_kernel_direct_enabled ? 1 : 0
  password_length     = 43
  exclude_punctuation = true
}

resource "aws_secretsmanager_secret" "werkbank_kernel_direct" {
  count                   = module.clients.werkbank_kernel_direct_enabled ? 1 : 0
  name                    = local.werkbank_kd_secret_path
  description             = "RFC 8693 clientSecret for Gateway/entry /kernel-direct token exchange (${module.clients.werkbank_kernel_direct_client_id})"
  recovery_window_in_days = var.endet ? 0 : 7
}

resource "aws_secretsmanager_secret_version" "werkbank_kernel_direct" {
  count     = module.clients.werkbank_kernel_direct_enabled ? 1 : 0
  secret_id = aws_secretsmanager_secret.werkbank_kernel_direct[0].id
  secret_string_wo = jsonencode({
    "clientSecret" = ephemeral.aws_secretsmanager_random_password.werkbank_kernel_direct[0].random_password
  })
  secret_string_wo_version = 1
}

ephemeral "aws_secretsmanager_secret_version" "werkbank_kernel_direct" {
  count      = module.clients.werkbank_kernel_direct_enabled ? 1 : 0
  secret_id  = aws_secretsmanager_secret_version.werkbank_kernel_direct[0].secret_id
  version_id = aws_secretsmanager_secret_version.werkbank_kernel_direct[0].version_id
}

resource "keycloak_openid_client" "werkbank_kernel_direct" {
  count                                          = module.clients.werkbank_kernel_direct_enabled ? 1 : 0
  client_secret_wo                               = jsondecode(ephemeral.aws_secretsmanager_secret_version.werkbank_kernel_direct[0].secret_string)["clientSecret"]
  client_secret_wo_version                       = "1"
  realm_id                                       = keycloak_realm.realm.id
  client_id                                      = module.clients.werkbank_kernel_direct_client_id
  enabled                                        = true
  access_type                                    = "CONFIDENTIAL"
  standard_flow_enabled                          = false
  implicit_flow_enabled                          = false
  direct_access_grants_enabled                   = false
  service_accounts_enabled                       = false
  full_scope_allowed                             = false
  consent_required                               = false
  use_refresh_tokens                             = false
  access_token_lifespan                          = "300"
  standard_token_exchange_enabled                = true
  allow_refresh_token_in_standard_token_exchange = "NO"
  extra_config = {
    "standard.token.exchange.allowTokenExpirationAfterSubjectTokenExpiration" = "false"
  }
}

resource "keycloak_openid_audience_protocol_mapper" "werkbank_kernel_direct" {
  count                      = module.clients.werkbank_kernel_direct_enabled ? 1 : 0
  realm_id                   = keycloak_realm.realm.id
  client_id                  = keycloak_openid_client.werkbank_kernel_direct[0].id
  name                       = "kernel-audience"
  included_custom_audience   = module.clients.werkbank_kernel_direct_audience
  add_to_id_token            = false
  add_to_access_token        = true
  add_to_token_introspection = false
}

resource "keycloak_openid_group_membership_protocol_mapper" "werkbank_kernel_direct_roles" {
  count                      = module.clients.werkbank_kernel_direct_enabled ? 1 : 0
  realm_id                   = keycloak_realm.realm.id
  client_id                  = keycloak_openid_client.werkbank_kernel_direct[0].id
  name                       = "kernel-roles"
  claim_name                 = "roles"
  full_path                  = true
  add_to_id_token            = false
  add_to_access_token        = true
  add_to_userinfo            = false
  add_to_token_introspection = false
}

resource "keycloak_openid_hardcoded_claim_protocol_mapper" "werkbank_kernel_direct_human" {
  count               = module.clients.werkbank_kernel_direct_enabled ? 1 : 0
  realm_id            = keycloak_realm.realm.id
  client_id           = keycloak_openid_client.werkbank_kernel_direct[0].id
  name                = "kernel-human"
  claim_name          = "human"
  claim_value         = "true"
  claim_value_type    = "boolean"
  add_to_id_token     = false
  add_to_access_token = true
  add_to_userinfo     = false
}

resource "keycloak_openid_hardcoded_claim_protocol_mapper" "werkbank_kernel_direct_channel" {
  count               = module.clients.werkbank_kernel_direct_enabled ? 1 : 0
  realm_id            = keycloak_realm.realm.id
  client_id           = keycloak_openid_client.werkbank_kernel_direct[0].id
  name                = "kernel-channel"
  claim_name          = "nexus_channel"
  claim_value         = "first-party"
  claim_value_type    = "String"
  add_to_id_token     = false
  add_to_access_token = true
  add_to_userinfo     = false
}

resource "keycloak_openid_client_default_scopes" "werkbank_kernel_direct" {
  count          = module.clients.werkbank_kernel_direct_enabled ? 1 : 0
  realm_id       = keycloak_realm.realm.id
  client_id      = keycloak_openid_client.werkbank_kernel_direct[0].id
  default_scopes = module.clients.werkbank_kernel_direct_default_scopes
}

resource "keycloak_openid_client_optional_scopes" "werkbank_kernel_direct" {
  count           = module.clients.werkbank_kernel_direct_enabled ? 1 : 0
  realm_id        = keycloak_realm.realm.id
  client_id       = keycloak_openid_client.werkbank_kernel_direct[0].id
  optional_scopes = module.clients.werkbank_kernel_direct_optional_scopes
}

# Reusable client scope stamping aud=<tokenExchangeClientId> on stream-<name>-apps subject tokens so Keycloak V2
# standard token exchange (RFC 8693) accepts the subject token before exchanging it for aud=<kernelAudience>.
resource "keycloak_openid_client_scope" "werkbank_kernel_direct_subject" {
  count                  = module.clients.werkbank_kernel_direct_enabled ? 1 : 0
  realm_id               = keycloak_realm.realm.id
  name                   = module.clients.werkbank_kernel_direct_subject_scope_name
  include_in_token_scope = false
}

resource "keycloak_openid_audience_protocol_mapper" "werkbank_kernel_direct_subject" {
  count                      = module.clients.werkbank_kernel_direct_enabled ? 1 : 0
  realm_id                   = keycloak_realm.realm.id
  client_scope_id            = keycloak_openid_client_scope.werkbank_kernel_direct_subject[0].id
  name                       = "werkbank-kernel-direct-subject-audience"
  included_client_audience   = keycloak_openid_client.werkbank_kernel_direct[0].client_id
  add_to_id_token            = false
  add_to_access_token        = true
  add_to_token_introspection = false
}

# Optional D19 bearerOnly realm client for spec.components.normen.audience (Issue #153, disjoint from kernelAudience).
ephemeral "aws_secretsmanager_random_password" "normen_audience" {
  count           = local.normen_audience == null ? 0 : 1
  password_length = 64
}

resource "keycloak_openid_client" "normen_audience" {
  count                        = local.normen_audience == null ? 0 : 1
  client_secret_wo             = ephemeral.aws_secretsmanager_random_password.normen_audience[0].random_password
  client_secret_wo_version     = "1"
  realm_id                     = keycloak_realm.realm.id
  client_id                    = local.normen_audience
  enabled                      = true
  access_type                  = "BEARER-ONLY"
  standard_flow_enabled        = false
  implicit_flow_enabled        = false
  direct_access_grants_enabled = false
  service_accounts_enabled     = false
  full_scope_allowed           = false
}

# The synthetic user of a probe: its password is drawn by Secrets Manager during the apply and written write-only to the
# entry below; the user takes it back from that entry, so the two cannot disagree after a failed apply. In no state, plan
# or file.
ephemeral "aws_secretsmanager_random_password" "probe" {
  count = local.probe == null ? 0 : 1
  # Alphanumeric only: the value is typed into a login form.
  password_length     = 40
  exclude_punctuation = true
}

resource "keycloak_user" "probe" {
  count    = local.probe == null ? 0 : 1
  realm_id = keycloak_realm.realm.id
  username = local.probe.name
  enabled  = true
  # The display name and the reserved mail domain mark the account as synthetic in every view; a complete, verified profile
  # keeps Keycloak from asking for one after the password.
  first_name     = "Synthetic probe"
  last_name      = local.probe.name
  email          = "${local.probe.name}@example.invalid"
  email_verified = true
  initial_password {
    value_wo         = jsondecode(ephemeral.aws_secretsmanager_secret_version.probe[0].secret_string).password
    value_wo_version = 1
    temporary        = false
  }
}

locals {
  probe_group_ids = merge({ for p, group in keycloak_group.blatt : "/${p}" => group.id }, { "/forgejo" = keycloak_group.forgejo.id })
}

resource "keycloak_user_groups" "probe" {
  count      = local.probe == null ? 0 : 1
  realm_id   = keycloak_realm.realm.id
  user_id    = keycloak_user.probe[0].id
  group_ids  = [for g in local.probe.groups : local.probe_group_ids[g]]
  exhaustive = true
  lifecycle {
    precondition {
      condition     = length(setsubtract(toset(local.probe.groups), toset(keys(local.probe_group_ids)))) == 0
      error_message = "spec.identity.probeUser.groups names only /forgejo and groups of spec.identity.groupScheme for spec.identity.streams or a declared Stream."
    }
  }
}

resource "aws_secretsmanager_secret" "probe" {
  count                   = local.probe == null ? 0 : 1
  name                    = local.probe_secret
  description             = "Password of the synthetic probe user ${local.probe.name}; read only by the login check of the live proof"
  recovery_window_in_days = 0
}

resource "aws_secretsmanager_secret_version" "probe" {
  count                    = local.probe == null ? 0 : 1
  secret_id                = aws_secretsmanager_secret.probe[0].id
  secret_string_wo         = jsonencode({ password = ephemeral.aws_secretsmanager_random_password.probe[0].random_password })
  secret_string_wo_version = 1
}

# The stored value, read back for the user above.
ephemeral "aws_secretsmanager_secret_version" "probe" {
  count      = local.probe == null ? 0 : 1
  secret_id  = aws_secretsmanager_secret_version.probe[0].secret_id
  version_id = aws_secretsmanager_secret_version.probe[0].version_id
}

output "issuer" {
  description = "identity.issuer of the layer's installation.yaml: the issuer of every token of the realm."
  value       = "${local.base_url}/realms/${keycloak_realm.realm.realm}"
}

output "admin_url" {
  description = "identity.adminUrl of the layer's installation.yaml: the admin API where the controller registers each Stream."
  value       = "${local.base_url}/admin/realms/${keycloak_realm.realm.realm}"
}

output "realm" {
  value = keycloak_realm.realm.realm
}

output "issuer_ca_pem" {
  description = "Public CA certificate that signed the identity service's certificate; clients of the issuer verify it with this."
  value       = local.keycloak_ca
}

output "probe_user" {
  description = "Name of the synthetic probe user and of the Secrets Manager entry with its password; null without one. Never a value."
  value       = local.probe == null ? null : { name = local.probe.name, secret = local.probe_secret }
}
