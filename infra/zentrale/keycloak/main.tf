# Realm fabrik, the whole group tree below /fabrik/<f>/ and one Admin-API service account per factory (spec 10 "Rechte-Modell nach
# der Probe", E-87; spec 46 §3.1). This root writes groups, clients and permissions; memberships belong to the Factory Operator alone.
terraform {
  required_version = ">= 1.11.0"
  required_providers {
    keycloak = {
      source  = "keycloak/keycloak"
      version = "5.10.0"
    }
  }
}

variable "rollen" {
  type = object({
    factory = list(string)
    stream  = list(string)
  })
  description = "Role names of a factory and of a stream, one leaf group each; they come from the roles of the pinned template (E-97), never from this code."
  validation {
    condition = alltrue([
      for r in concat(var.rollen.factory, var.rollen.stream) : can(regex("^[a-z][a-z0-9-]{0,30}$", r)) && !contains(["stream", "gruppe", "nur-lesen"], r)
    ]) && length(distinct(var.rollen.factory)) == length(var.rollen.factory) && length(distinct(var.rollen.stream)) == length(var.rollen.stream)
    error_message = "Role names are distinct lower-case DNS labels and not stream or gruppe (the container groups of the tree) or nur-lesen (the read-only marker)."
  }
}

variable "factories" {
  type = map(object({
    streams = optional(list(string), [])
    gruppen = optional(list(string), [])
    login   = optional(object({ name = string, loginTarget = string }))
  }))
  description = "Per factory: streams and groups as in its manifest; optional login publishes only a display name and fixed BFF target. Each factory gets its tree, operator client and rights."
  validation {
    condition = alltrue([
      for f, v in var.factories : can(regex("^[a-z][a-z0-9-]{0,30}$", f)) &&
      alltrue([for n in concat(v.streams, v.gruppen) : can(regex("^[a-z][a-z0-9-]{0,55}$", n))]) &&
      length(distinct(v.streams)) == length(v.streams) && length(distinct(v.gruppen)) == length(v.gruppen)
    ])
    error_message = "Factory names are lower-case DNS labels; stream and group names are distinct DNS labels of at most 56 characters."
  }
  validation {
    condition = alltrue([for f in values(var.factories) : f.login == null ? true : try(
      length(f.login.name) > 0 && length(f.login.name) <= 120 && trimspace(f.login.name) == f.login.name &&
      length(regexall("[\\x00-\\x1F\\x7F-\\x9F]", f.login.name)) == 0 &&
      can(regex("^(https://[a-z0-9]([a-z0-9.-]*[a-z0-9])?|http://(127\\.0\\.0\\.1|localhost))(:[0-9]{1,5})?/auth/login$", f.login.loginTarget)) &&
      contains(var.management_plane.origins, trimsuffix(f.login.loginTarget, "/auth/login")) &&
      tonumber(try(regex(":([0-9]+)/auth/login$", f.login.loginTarget)[0], "443")) >= 1 &&
      tonumber(try(regex(":([0-9]+)/auth/login$", f.login.loginTarget)[0], "443")) <= 65535,
    false)])
    error_message = "Public logins need a bounded name and an exact /auth/login URL at an explicitly allowed Management Plane origin."
  }
  validation {
    condition = (length([for f in values(var.factories) : f.login if f.login != null]) <= 100 &&
      length(distinct([for f in values(var.factories) : f.login.name if f.login != null])) == length([for f in values(var.factories) : f.login if f.login != null]) &&
    length(distinct([for f in values(var.factories) : f.login.loginTarget if f.login != null])) == length([for f in values(var.factories) : f.login if f.login != null]))
    error_message = "At most 100 public logins with unique names and targets."
  }
  validation {
    condition     = length(var.factories) == 0 || length(var.rollen.factory) > 0
    error_message = "A factory needs at least one factory role: its rights are bound to its leaf groups."
  }
}

variable "management_plane" {
  type = object({
    origins      = list(string)
    name         = string
    einwilligung = optional(list(string), [])
  })
  default     = null
  description = "Origins at which the browser reaches the Management Plane BFF (spec 47); each gets <origin>/auth/callback as redirect URI. name is the Factory the BFF signs in to, the client's display name on the login page. einwilligung are the agent clients whose consent the BFF may obtain by Token Exchange: each fleet-delegate-<client> scope (made by the delegation client job) becomes optional at the client; the clients of the agents ausfuehrer come from var.ausfuehrer with the scope this module writes, never from this list. Null: no client."
  validation {
    condition = var.management_plane == null || try(length(var.management_plane.einwilligung) <= 32 && length(distinct(var.management_plane.einwilligung)) == length(var.management_plane.einwilligung) && alltrue([
      for c in var.management_plane.einwilligung : can(regex("^agent-[a-z][a-z0-9-]{0,40}$", c)) && !contains(["agent-api", "agent-runtime"], c) && !startswith(c, "agent-ausfuehrer-")
    ]), false)
    error_message = "management_plane.einwilligung are at most 32 distinct agent clients agent-<name>, never agent-api, agent-runtime or a client agent-ausfuehrer-<f>-<s> (that one comes from ausfuehrer)."
  }
  validation {
    # Plain HTTP only on loopback (the port-forward through the tunnel, E-117 point 3), as the BFF itself allows.
    condition = var.management_plane == null || try(length(var.management_plane.origins) > 0 && alltrue([
      for o in var.management_plane.origins : can(regex("^(https://[a-z0-9]([a-z0-9.-]*[a-z0-9])?|http://(127\\.0\\.0\\.1|localhost))(:[0-9]{1,5})?$", o))
    ]), false)
    error_message = "management_plane.origins are one or more origins without path: https://<host>[:port], or http:// only on 127.0.0.1 or localhost."
  }
}

variable "argo_workflows" {
  type = object({
    origins = list(string)
  })
  default     = null
  description = "Origins at which the browser reaches the Argo Workflows UI of bau-ci through the tunnel (spec 48 section 6.2); each gets <origin>/oauth2/callback as redirect URI. Null: no client."
  validation {
    condition = var.argo_workflows == null ? true : try(length(var.argo_workflows.origins) > 0 && alltrue([
      for o in var.argo_workflows.origins : can(regex("^(https://[a-z0-9]([a-z0-9.-]*[a-z0-9])?|http://(127\\.0\\.0\\.1|localhost))(:[0-9]{1,5})?$", o))
    ]), false)
    error_message = "argo_workflows.origins are one or more origins without path: https://<host>[:port], or http:// only on 127.0.0.1 or localhost."
  }
}

variable "temporal" {
  type        = bool
  default     = false
  description = "Temporal runs in the Zentrale (temporal.server of the input): each factory gets its worker client temporal-worker-<f> (spec 51 E5.2k)."
}

variable "ausfuehrer" {
  type        = bool
  default     = false
  description = "Each stream gets the client agent-ausfuehrer-<f>-<s> of its agent ausfuehrer, to which a member of a working group delegates one action round at the standing Task of a Capability (spec 24, Einwilligung am stehenden Task einer Capability)."
  # The bound of management_plane.einwilligung (at most 41 characters after agent-) holds for these clients too; ausfuehrer- takes 11.
  validation {
    condition     = !var.ausfuehrer || alltrue([for f, v in var.factories : alltrue([for s in v.streams : length("${f}-${s}") <= 30])])
    error_message = "With ausfuehrer, <factory>-<stream> has at most 30 characters: the client agent-ausfuehrer-<factory>-<stream> must fit management_plane.einwilligung."
  }
}

variable "person" {
  type        = bool
  default     = false
  description = "The realm's user profile carries the attribute person (spec 24 \"Claim person\", E23.20): set when the input names an organisation; without it this module leaves the profile as Keycloak keeps it."
}

variable "forgejo" {
  type        = bool
  default     = false
  description = "The realm holds the chart's client forgejo (the Zentrale; not the probe's bare realm): the group /forgejo, which alone admits a login to Forgejo, and the client's full-path claim group_paths that Forgejo maps to teams (spec 12 E19.94)."
}

variable "nach" {
  type        = any
  default     = []
  description = "What the realm comes after and is destroyed before: the Keycloak that holds it and the container of the provider's login (spec 11 \"Abbau einer Cell\"). Only an order, never a value; a module-wide depends_on would defer the data sources at every release change."
}

locals {
  # Without a factory there is nothing to delegate: no admin-permissions client, no anchors, so taking over a realm changes no client.
  fgap = length(var.factories) > 0

  # The tree of spec 46 §3.1. Only the containers stream and gruppe are fixed names; every leaf is a role or a name from the input.
  factory_roles = { for p in setproduct(keys(var.factories), var.rollen.factory) : "${p[0]}/${p[1]}" => { factory = p[0], name = p[1] } }
  containers = merge(
    { for f, v in var.factories : "${f}/stream" => { factory = f, name = "stream" } if length(v.streams) > 0 },
    { for f, v in var.factories : "${f}/gruppe" => { factory = f, name = "gruppe" } if length(v.gruppen) > 0 },
  )
  streams      = merge([for f, v in var.factories : { for s in v.streams : "${f}/${s}" => { factory = f, name = s } }]...)
  stream_roles = { for p in setproduct(keys(local.streams), var.rollen.stream) : "${p[0]}/${p[1]}" => { stream = p[0], factory = local.streams[p[0]].factory, name = p[1] } }
  free_groups  = merge([for f, v in var.factories : { for g in v.gruppen : "${f}/${g}" => { factory = f, name = g } }]...)
}

# Adopted from the chart's realm import by the root's import block; the values repeat fabrik-realm.json and the plan guard
# allows nothing else to change on adoption but the brute-force defaults and the language (spec 51 "Wurzel der Zentrale").
resource "keycloak_realm" "fabrik" {
  realm                    = "fabrik"
  enabled                  = true
  ssl_required             = "all"
  registration_allowed     = false
  reset_password_allowed   = false
  access_token_lifespan    = "15m"
  login_theme              = "fabrik"
  login_with_email_allowed = true
  # Fine-Grained Admin Permissions v2 (Keycloak 26.2+); the server then creates the admin-permissions client.
  admin_permissions_enabled = local.fgap
  security_defenses {
    brute_force_detection {}
  }
  # German only (spec 10): Keycloak prefers the browser's Accept-Language over the default, so a second locale would show it.
  internationalization {
    supported_locales = ["de"]
    default_locale    = "de"
  }
  # Every object of the realm, here and in the root, refers to it, so all of them go before the release and the login's container.
  depends_on = [var.nach]
  lifecycle {
    # The Keycloak version that created the realm sets these; the provider would send its own empty defaults instead.
    ignore_changes = [default_signature_algorithm, default_default_client_scopes, default_optional_client_scopes]
  }
}

# Anchors without members or roles: a permission needs existing groups to point at.
resource "keycloak_group" "fabrik" {
  count    = local.fgap ? 1 : 0
  realm_id = keycloak_realm.fabrik.id
  name     = "fabrik"
}

resource "keycloak_group" "factory" {
  for_each  = var.factories
  realm_id  = keycloak_realm.fabrik.id
  parent_id = keycloak_group.fabrik[0].id
  name      = each.key
}

# Leaf groups of the factory (its roles); the containers stream and gruppe hold the streams and the free groups.
resource "keycloak_group" "factory_role" {
  for_each  = local.factory_roles
  realm_id  = keycloak_realm.fabrik.id
  parent_id = keycloak_group.factory[each.value.factory].id
  name      = each.value.name
}

resource "keycloak_group" "container" {
  for_each  = local.containers
  realm_id  = keycloak_realm.fabrik.id
  parent_id = keycloak_group.factory[each.value.factory].id
  name      = each.value.name
}

resource "keycloak_group" "stream" {
  for_each  = local.streams
  realm_id  = keycloak_realm.fabrik.id
  parent_id = keycloak_group.container["${each.value.factory}/stream"].id
  name      = each.value.name
}

resource "keycloak_group" "stream_role" {
  for_each  = local.stream_roles
  realm_id  = keycloak_realm.fabrik.id
  parent_id = keycloak_group.stream[each.value.stream].id
  name      = each.value.name
}

resource "keycloak_group" "free" {
  for_each  = local.free_groups
  realm_id  = keycloak_realm.fabrik.id
  parent_id = keycloak_group.container["${each.value.factory}/gruppe"].id
  name      = each.value.name
}

# The read-only marker of each factory (spec 46 §3.1 "Nur lesende Konten", E14.53): no role, no leaf; internal/scope refuses its
# members every verb that is not a read. Members come only from the Zentrale root's acceptance identities: no group permission
# names it, so neither the Factory Operator nor the Factory API's reader sees or changes them.
resource "keycloak_group" "nur_lesen" {
  for_each  = var.factories
  realm_id  = keycloak_realm.fabrik.id
  parent_id = keycloak_group.factory[each.key].id
  name      = "nur-lesen"
}

# shortcut: Keycloak generates the client secret and it lands in this root's encrypted state; switch to signed-JWT client authentication with the operator's SPIRE JWT-SVID once Keycloak supports it without a preview flag.
resource "keycloak_openid_client" "operator" {
  for_each                     = var.factories
  realm_id                     = keycloak_realm.fabrik.id
  client_id                    = "factory-operator-${each.key}"
  access_type                  = "CONFIDENTIAL"
  service_accounts_enabled     = true
  standard_flow_enabled        = false
  implicit_flow_enabled        = false
  direct_access_grants_enabled = false
}

# The Factory API's own reader of groups and members (spec 47 "Mitglieder und Gruppen aus Keycloak", E18.15). Without any
# realm-management role Keycloak 26.8.1 skips the FGAP v2 search filter for it (PartialEvaluator), so group-by-path needs only
# view on the leaf itself, not on the groups above it.
# shortcut: the secret lands in this root's encrypted state as for the operator clients; revisit with their switch to JWT-SVIDs.
resource "keycloak_openid_client" "reader" {
  for_each                     = var.factories
  realm_id                     = keycloak_realm.fabrik.id
  client_id                    = "factory-api-members-${each.key}"
  access_type                  = "CONFIDENTIAL"
  service_accounts_enabled     = true
  standard_flow_enabled        = false
  implicit_flow_enabled        = false
  direct_access_grants_enabled = false
  full_scope_allowed           = false
}

# The Gate Service's own client at the Factory API (spec 56 section 12.1, E23.114): after a passage CapabilityNutzen it starts B at
# startCapability, and the Factory API takes the token only there and only with the receipt. Not federated-jwt: the subject
# stellwerk/gate-service already has the bootstrap's client gate-service-native-pilot, and the bootstrap refuses a second client
# with the same provider and ServiceAccount (spec 24).
# shortcut: the secret lands in this root's encrypted state as for the operator and reader clients; revisit with their switch to JWT-SVIDs.
resource "keycloak_openid_client" "gate" {
  for_each                     = var.factories
  realm_id                     = keycloak_realm.fabrik.id
  client_id                    = "gate-service-${each.key}"
  access_type                  = "CONFIDENTIAL"
  service_accounts_enabled     = true
  standard_flow_enabled        = false
  implicit_flow_enabled        = false
  direct_access_grants_enabled = false
  full_scope_allowed           = false
}

# The Factory API refuses a gate token with any claim of a delegation (VerifyHuman); without these the realm defaults decide its claims.
resource "keycloak_openid_client_default_scopes" "gate" {
  for_each       = keycloak_openid_client.gate
  realm_id       = keycloak_realm.fabrik.id
  client_id      = each.value.id
  default_scopes = ["basic"]
}

resource "keycloak_openid_client_optional_scopes" "gate" {
  for_each        = keycloak_openid_client.gate
  realm_id        = keycloak_realm.fabrik.id
  client_id       = each.value.id
  optional_scopes = []
}

resource "keycloak_openid_audience_protocol_mapper" "gate" {
  for_each                 = keycloak_openid_client.gate
  realm_id                 = keycloak_realm.fabrik.id
  client_id                = each.value.id
  name                     = "audience-agent-api"
  included_custom_audience = "agent-api"
  add_to_access_token      = true
  add_to_id_token          = false
}

# Built into every realm, so it is read by the realm's fixed name: a reference to the realm resource would postpone the read
# whenever the realm changes and plan the role assignments below as delete and create.
data "keycloak_openid_client" "realm_management" {
  realm_id  = "fabrik"
  client_id = "realm-management"
}

# Search endpoints only; FGAP v2 filters the results down to what the permissions below allow.
resource "keycloak_openid_client_service_account_role" "query" {
  for_each                = { for p in setproduct(keys(var.factories), ["query-groups", "query-users"]) : "${p[0]}/${p[1]}" => p }
  realm_id                = keycloak_realm.fabrik.id
  service_account_user_id = keycloak_openid_client.operator[each.value[0]].service_account_user_id
  client_id               = data.keycloak_openid_client.realm_management.id
  role                    = each.value[1]
}

data "keycloak_openid_client" "admin_permissions" {
  count      = local.fgap ? 1 : 0
  realm_id   = keycloak_realm.fabrik.id
  client_id  = "admin-permissions"
  depends_on = [keycloak_realm.fabrik]
}

resource "keycloak_openid_client_client_policy" "operator" {
  for_each           = var.factories
  resource_server_id = data.keycloak_openid_client.admin_permissions[0].id
  realm_id           = keycloak_realm.fabrik.id
  name               = "factory-operator-${each.key}"
  clients            = [keycloak_openid_client.operator[each.key].id]
  decision_strategy  = "UNANIMOUS"
  logic              = "POSITIVE"
}

# The same service account by its user: with query-groups or query-users Keycloak 26.8.1 filters every group and member query
# (group-by-path walks the path with one) by partial evaluation, which reads user, role and group policies only, never a
# client policy (PartialEvaluator, ClientPolicyProvider). Without it the operator finds no group by path (404, E18.20) and no
# member in a listing. Each permission below names both policies; UNANIMOUS keeps the client policy as a second condition.
resource "keycloak_openid_client_user_policy" "operator" {
  for_each           = var.factories
  resource_server_id = data.keycloak_openid_client.admin_permissions[0].id
  realm_id           = keycloak_realm.fabrik.id
  name               = "factory-operator-${each.key}-service-account"
  users              = [keycloak_openid_client.operator[each.key].service_account_user_id]
  decision_strategy  = "UNANIMOUS"
  logic              = "POSITIVE"
}

# Both readers of a factory's leaves, its operator and its Factory API reader, by client and by service account user. The
# operator keeps its user policy in the shared read permission, or its filtered group-by-path answers 404 again (E18.20).
resource "keycloak_openid_client_client_policy" "readers" {
  for_each           = var.factories
  resource_server_id = data.keycloak_openid_client.admin_permissions[0].id
  realm_id           = keycloak_realm.fabrik.id
  name               = "factory-${each.key}-group-readers"
  clients            = [keycloak_openid_client.operator[each.key].id, keycloak_openid_client.reader[each.key].id]
  decision_strategy  = "UNANIMOUS"
  logic              = "POSITIVE"
}

resource "keycloak_openid_client_user_policy" "readers" {
  for_each           = var.factories
  resource_server_id = data.keycloak_openid_client.admin_permissions[0].id
  realm_id           = keycloak_realm.fabrik.id
  name               = "factory-${each.key}-group-readers-service-accounts"
  users              = [keycloak_openid_client.operator[each.key].service_account_user_id, keycloak_openid_client.reader[each.key].service_account_user_id]
  decision_strategy  = "UNANIMOUS"
  logic              = "POSITIVE"
}

# The leaf groups of each factory, never the groups above them. FGAP v2 does not inherit rights to subgroups (spec 10), so the
# permissions name every leaf.
locals {
  leaf_ids = { for f in keys(var.factories) : f => toset(concat(
    [for k, g in keycloak_group.factory_role : g.id if local.factory_roles[k].factory == f],
    [for k, g in keycloak_group.stream_role : g.id if local.stream_roles[k].factory == f],
    [for k, g in keycloak_group.free : g.id if local.free_groups[k].factory == f],
  )) }
}

# Reading the leaves of its own factory, the group and its members, for both readers (spec 10, E18.15). Its scopes are disjoint
# from the membership permission below, so each resource and scope keeps exactly one permission.
resource "keycloak_group_admin_permissions" "read" {
  for_each          = var.factories
  realm_id          = keycloak_realm.fabrik.id
  name              = "factory-${each.key}-groups-read"
  group_ids         = local.leaf_ids[each.key]
  scopes            = ["view", "view-members"]
  policies          = [keycloak_openid_client_client_policy.readers[each.key].id, keycloak_openid_client_user_policy.readers[each.key].id]
  decision_strategy = "UNANIMOUS"
  lifecycle {
    precondition {
      condition     = length(var.rollen.factory) > 0
      error_message = "A permission without group IDs applies to every group of the realm."
    }
  }
}

# Changing the members of its own leaves, for the operator alone; no manage, so no create, rename or delete of a group.
resource "keycloak_group_admin_permissions" "factory" {
  for_each          = var.factories
  realm_id          = keycloak_realm.fabrik.id
  name              = "factory-operator-${each.key}-groups"
  group_ids         = local.leaf_ids[each.key]
  scopes            = ["manage-membership"]
  policies          = [keycloak_openid_client_client_policy.operator[each.key].id, keycloak_openid_client_user_policy.operator[each.key].id]
  decision_strategy = "UNANIMOUS"
  # Keycloak 26.8.1 creates a group's authorization resource with the first permission that names it (get or create,
  # AdminPermissionsSchema.getOrCreateResource); two permissions on the same group written at once both create it and one
  # gets 409 "Duplicate resource error". Written one after the other they share it. On a realm from before E18.19 this
  # also adds the read permission before this one drops view and view-members, so the operator never lacks them.
  depends_on = [keycloak_group_admin_permissions.read]
  lifecycle {
    precondition {
      condition     = length(var.rollen.factory) > 0
      error_message = "A permission without group IDs applies to every group of the realm."
    }
  }
}

# group-by-path finds a leaf only if the filter lets every group on its path through, so the inner groups of its own factory
# get view alone: no members, no membership change. /fabrik, shared by all factories, is in operators_root below.
resource "keycloak_group_admin_permissions" "factory_path" {
  for_each = var.factories
  realm_id = keycloak_realm.fabrik.id
  name     = "factory-operator-${each.key}-path"
  group_ids = toset(concat(
    [keycloak_group.factory[each.key].id],
    [for k, g in keycloak_group.container : g.id if local.containers[k].factory == each.key],
    [for k, g in keycloak_group.stream : g.id if local.streams[k].factory == each.key],
  ))
  scopes            = ["view"]
  policies          = [keycloak_openid_client_client_policy.operator[each.key].id, keycloak_openid_client_user_policy.operator[each.key].id]
  decision_strategy = "UNANIMOUS"
}

# Adding a user to a group also needs this on the user; the group permission above still limits where. Exactly one such permission
# in the realm: a second one on the same resource and scope makes the operators veto each other (spec 10, UNANIMOUS).
resource "keycloak_openid_client_client_policy" "operators" {
  count              = local.fgap ? 1 : 0
  resource_server_id = data.keycloak_openid_client.admin_permissions[0].id
  realm_id           = keycloak_realm.fabrik.id
  name               = "factory-operators"
  clients            = [for c in keycloak_openid_client.operator : c.id]
  decision_strategy  = "UNANIMOUS"
  logic              = "POSITIVE"
}

resource "keycloak_users_admin_permissions" "operators" {
  count             = local.fgap ? 1 : 0
  realm_id          = keycloak_realm.fabrik.id
  name              = "factory-operators-users"
  scopes            = ["manage-group-membership"]
  policies          = [keycloak_openid_client_client_policy.operators[0].id]
  decision_strategy = "UNANIMOUS"
}

# The first group of every path; one permission for all operators for the same reason as the users permission above.
resource "keycloak_openid_client_user_policy" "operators" {
  count              = local.fgap ? 1 : 0
  resource_server_id = data.keycloak_openid_client.admin_permissions[0].id
  realm_id           = keycloak_realm.fabrik.id
  name               = "factory-operators-service-accounts"
  users              = [for c in keycloak_openid_client.operator : c.service_account_user_id]
  decision_strategy  = "UNANIMOUS"
  logic              = "POSITIVE"
}

resource "keycloak_group_admin_permissions" "operators_root" {
  count             = local.fgap ? 1 : 0
  realm_id          = keycloak_realm.fabrik.id
  name              = "factory-operators-root"
  group_ids         = [keycloak_group.fabrik[0].id]
  scopes            = ["view"]
  policies          = [keycloak_openid_client_client_policy.operators[0].id, keycloak_openid_client_user_policy.operators[0].id]
  decision_strategy = "UNANIMOUS"
}

# The BFF of the Management Plane (spec 47 "Anmeldung über Keycloak"): a person signs in with code and PKCE; its access token is the
# human token of the Factory API (audience agent-api, spec 24), which accepts azp management-plane next to fleet.
# Only the explicit public login projection reaches the theme (E-162); group configuration stays private.
# shortcut: Keycloak generates the secret and it lands in this root's encrypted state, as for the operator clients; a write-only secret
# would leave Keycloak and the Secrets Manager copy apart after a half-failed apply. Revisit with the operators' switch to JWT-SVIDs.
resource "keycloak_openid_client" "management_plane" {
  count                                     = var.management_plane == null ? 0 : 1
  realm_id                                  = keycloak_realm.fabrik.id
  client_id                                 = "management-plane"
  name                                      = var.management_plane.name
  access_type                               = "CONFIDENTIAL"
  standard_flow_enabled                     = true
  pkce_code_challenge_method                = "S256"
  implicit_flow_enabled                     = false
  direct_access_grants_enabled              = false
  service_accounts_enabled                  = false
  oauth2_device_authorization_grant_enabled = false
  full_scope_allowed                        = false
  # Only for the consent approval: the BFF exchanges the session token for fleet-delegate-<client> (spec 47, E22.33).
  standard_token_exchange_enabled = true
  valid_redirect_uris             = [for o in var.management_plane.origins : "${o}/auth/callback"]
  web_origins                     = []
  extra_config                    = { "fabrik.factoryLogins" = jsonencode([for f in values(var.factories) : f.login if f.login != null]) }
}

resource "keycloak_openid_client_default_scopes" "management_plane" {
  count          = length(keycloak_openid_client.management_plane)
  realm_id       = keycloak_realm.fabrik.id
  client_id      = keycloak_openid_client.management_plane[0].id
  default_scopes = ["basic"]
}

# profile is requested at login; as a default scope it would also land in every exchanged consent token.
resource "keycloak_openid_client_optional_scopes" "management_plane" {
  count     = length(keycloak_openid_client.management_plane)
  realm_id  = keycloak_realm.fabrik.id
  client_id = keycloak_openid_client.management_plane[0].id
  optional_scopes = concat(["profile", keycloak_openid_client_scope.management_plane_session[0].name], [for c in var.management_plane.einwilligung : "fleet-delegate-${c}"],
  [for s in keycloak_openid_client_scope.ausfuehrer_delegation : s.name])
}

# Keycloak calls a token inactive at introspection unless the asking client is in its audience (E14.110). The BFF asks for this
# scope at login only: as a mapper of the client the audience would also land in every exchanged consent token, whose audience
# the Factory API checks exactly (spec 47 "Tokenweg des BFF").
resource "keycloak_openid_client_scope" "management_plane_session" {
  count                  = length(keycloak_openid_client.management_plane)
  realm_id               = keycloak_realm.fabrik.id
  name                   = "management-plane-session"
  description            = "Audience management-plane in the session token of the Management Plane BFF"
  include_in_token_scope = true
}

resource "keycloak_openid_audience_protocol_mapper" "management_plane_session" {
  count                    = length(keycloak_openid_client.management_plane)
  realm_id                 = keycloak_realm.fabrik.id
  client_scope_id          = keycloak_openid_client_scope.management_plane_session[0].id
  name                     = "audience-management-plane"
  included_client_audience = keycloak_openid_client.management_plane[0].client_id
  add_to_access_token      = true
  add_to_id_token          = false
}

resource "keycloak_openid_audience_protocol_mapper" "management_plane" {
  count                    = length(keycloak_openid_client.management_plane)
  realm_id                 = keycloak_realm.fabrik.id
  client_id                = keycloak_openid_client.management_plane[0].id
  name                     = "audience-agent-api"
  included_custom_audience = "agent-api"
  add_to_access_token      = true
  add_to_id_token          = false
}

# Full paths: internal/scope decides on /fabrik/<f>/… alone, so only the Factory API reads them, never the BFF.
resource "keycloak_openid_group_membership_protocol_mapper" "management_plane" {
  count               = length(keycloak_openid_client.management_plane)
  realm_id            = keycloak_realm.fabrik.id
  client_id           = keycloak_openid_client.management_plane[0].id
  name                = "groups"
  claim_name          = "groups"
  full_path           = true
  add_to_access_token = true
  add_to_id_token     = false
  add_to_userinfo     = false
}

# The invented person behind an account of the simulated enterprise (spec 24 "Claim person", E23.20): one value from the user
# attribute alone, never from a group; an account without the attribute gets no claim.
resource "keycloak_openid_user_attribute_protocol_mapper" "management_plane_person" {
  count                      = length(keycloak_openid_client.management_plane)
  realm_id                   = keycloak_realm.fabrik.id
  client_id                  = keycloak_openid_client.management_plane[0].id
  name                       = "person"
  user_attribute             = "person"
  claim_name                 = "person"
  claim_value_type           = "String"
  multivalued                = false
  aggregate_attributes       = false
  add_to_access_token        = true
  add_to_id_token            = false
  add_to_userinfo            = false
  add_to_token_introspection = false
}

# The pipeline view of bau-ci (spec 48 section 6.2): Argo's server signs a person in with the code flow and reads the groups as
# full paths from the ID token; its SSO RBAC maps a member of the Cell's factory to a read-only ServiceAccount. Argo sends no PKCE.
# shortcut: the secret lands in this root's encrypted state, as for the management-plane client; revisit with the operators' JWT-SVIDs.
resource "keycloak_openid_client" "argo_workflows" {
  count                                     = var.argo_workflows == null ? 0 : 1
  realm_id                                  = keycloak_realm.fabrik.id
  client_id                                 = "argo-workflows"
  name                                      = "Argo Workflows (bau-ci)"
  access_type                               = "CONFIDENTIAL"
  standard_flow_enabled                     = true
  implicit_flow_enabled                     = false
  direct_access_grants_enabled              = false
  service_accounts_enabled                  = false
  oauth2_device_authorization_grant_enabled = false
  full_scope_allowed                        = false
  valid_redirect_uris                       = [for o in var.argo_workflows.origins : "${o}/oauth2/callback"]
  web_origins                               = []
}

resource "keycloak_openid_client_default_scopes" "argo_workflows" {
  count          = length(keycloak_openid_client.argo_workflows)
  realm_id       = keycloak_realm.fabrik.id
  client_id      = keycloak_openid_client.argo_workflows[0].id
  default_scopes = ["basic", "profile"]
}

resource "keycloak_openid_client_optional_scopes" "argo_workflows" {
  count           = length(keycloak_openid_client.argo_workflows)
  realm_id        = keycloak_realm.fabrik.id
  client_id       = keycloak_openid_client.argo_workflows[0].id
  optional_scopes = []
}

resource "keycloak_openid_group_membership_protocol_mapper" "argo_workflows" {
  count               = length(keycloak_openid_client.argo_workflows)
  realm_id            = keycloak_realm.fabrik.id
  client_id           = keycloak_openid_client.argo_workflows[0].id
  name                = "groups"
  claim_name          = "groups"
  full_path           = true
  add_to_id_token     = true
  add_to_access_token = false
  add_to_userinfo     = false
}

# The Temporal worker of a factory, its Agent Controller (spec 51 E5.2k): no secret, Keycloak accepts the vCluster's fresh token of
# stellwerk/temporal-worker through the provider the bootstrap writes for the controller; the token may write fab-<f> only.
resource "keycloak_openid_client" "temporal_worker" {
  for_each                     = var.temporal ? var.factories : {}
  realm_id                     = keycloak_realm.fabrik.id
  client_id                    = "temporal-worker-${each.key}"
  access_type                  = "CONFIDENTIAL"
  client_authenticator_type    = "federated-jwt"
  service_accounts_enabled     = true
  standard_flow_enabled        = false
  implicit_flow_enabled        = false
  direct_access_grants_enabled = false
  full_scope_allowed           = false
  extra_config = {
    "jwt.credential.issuer" = "agent-controller-native-${each.key}-kubernetes"
    "jwt.credential.sub"    = "system:serviceaccount:stellwerk:temporal-worker"
  }
}

# E23.222 (spec 27 point 10, spec 29 "Frage des Gate an der Hold Queue"): the bau passage asks judge questions at the Hold Queue
# with the token of gate-service-<f>, which the queue accepts with azp gate-service-<f> and this audience, beside agent-api.
resource "keycloak_openid_audience_protocol_mapper" "gate_hold_queue" {
  for_each                 = keycloak_openid_client.gate
  realm_id                 = keycloak_realm.fabrik.id
  client_id                = each.value.id
  name                     = "audience-hold-queue"
  included_custom_audience = "hold-queue"
  add_to_access_token      = true
  add_to_id_token          = false
}

resource "keycloak_openid_audience_protocol_mapper" "temporal_worker" {
  for_each                 = keycloak_openid_client.temporal_worker
  realm_id                 = keycloak_realm.fabrik.id
  client_id                = each.value.id
  name                     = "audience-temporal"
  included_custom_audience = "temporal"
  add_to_access_token      = true
  add_to_id_token          = false
}

# E-261 Punkt 1: the platform worker opens the Holds of capabilities at the Hold Queue, which accepts azp temporal-worker-<f> with
# this audience (spec 56 section 11.4); it is a second audience next to temporal, as the management plane has agent-api.
resource "keycloak_openid_audience_protocol_mapper" "temporal_worker_hold_queue" {
  for_each                 = keycloak_openid_client.temporal_worker
  realm_id                 = keycloak_realm.fabrik.id
  client_id                = each.value.id
  name                     = "audience-hold-queue"
  included_custom_audience = "hold-queue"
  add_to_access_token      = true
  add_to_id_token          = false
}

# Temporal's default claim mapper reads permissions as <namespace>:<role>. The controller also serves the platform's activities
# in the namespace of each of its streams (spec 10 "Temporal-Namespace je Stream", E21.14).
resource "keycloak_openid_hardcoded_claim_protocol_mapper" "temporal_worker" {
  for_each            = keycloak_openid_client.temporal_worker
  realm_id            = keycloak_realm.fabrik.id
  client_id           = each.value.id
  name                = "permissions"
  claim_name          = "permissions"
  claim_value         = jsonencode(concat(["fab-${each.key}:write"], [for s in sort(var.factories[each.key].streams) : "fab-${each.key}-${s}:write"]))
  claim_value_type    = "JSON"
  add_to_access_token = true
  add_to_id_token     = false
  add_to_userinfo     = false
}

# The per-Stream worker is gone (E-261 Punkt 7); these clients stay declared until their withdrawal is decided, because this root never deletes.
# The worker of a stream's capabilities (spec 10 "Temporal-Namespace je Stream", E21.14): no secret either, for the token of
# stream-<s>/capability-worker; it may write the stream's own namespace fab-<f>-<s> only, the least role the authorizer offers.
resource "keycloak_openid_client" "temporal_stream_worker" {
  for_each                     = var.temporal ? merge([for f, v in var.factories : { for s in v.streams : "${f}/${s}" => { factory = f, stream = s } }]...) : {}
  realm_id                     = keycloak_realm.fabrik.id
  client_id                    = "temporal-worker-${each.value.factory}-${each.value.stream}"
  access_type                  = "CONFIDENTIAL"
  client_authenticator_type    = "federated-jwt"
  service_accounts_enabled     = true
  standard_flow_enabled        = false
  implicit_flow_enabled        = false
  direct_access_grants_enabled = false
  full_scope_allowed           = false
  extra_config = {
    "jwt.credential.issuer" = "agent-controller-native-${each.value.factory}-kubernetes"
    "jwt.credential.sub"    = "system:serviceaccount:stream-${each.value.stream}:capability-worker"
  }
}

resource "keycloak_openid_audience_protocol_mapper" "temporal_stream_worker" {
  for_each                 = keycloak_openid_client.temporal_stream_worker
  realm_id                 = keycloak_realm.fabrik.id
  client_id                = each.value.id
  name                     = "audience-temporal"
  included_custom_audience = "temporal"
  add_to_access_token      = true
  add_to_id_token          = false
}

resource "keycloak_openid_hardcoded_claim_protocol_mapper" "temporal_stream_worker" {
  for_each            = keycloak_openid_client.temporal_stream_worker
  realm_id            = keycloak_realm.fabrik.id
  client_id           = each.value.id
  name                = "permissions"
  claim_name          = "permissions"
  claim_value         = jsonencode(["fab-${replace(each.key, "/", "-")}:write"])
  claim_value_type    = "JSON"
  add_to_access_token = true
  add_to_id_token     = false
  add_to_userinfo     = false
}

# The agent ausfuehrer of a stream (spec 24 "Einwilligung am stehenden Task einer Capability", E21.171): the Token-Broker
# exchanges the grant of a member of the working group for the token of one action round at the Gate Service. It signs in with
# the token of stellwerk/agent-ausfuehrer-<f>-<s> at the factory's host issuer, has no flow of its own and only Standard Token
# Exchange. Keycloak still generates a secret for a confidential client: no output hands it on and nothing reads it.
resource "keycloak_openid_client" "ausfuehrer" {
  for_each                        = var.ausfuehrer ? local.streams : {}
  realm_id                        = keycloak_realm.fabrik.id
  client_id                       = "agent-ausfuehrer-${each.value.factory}-${each.value.name}"
  access_type                     = "CONFIDENTIAL"
  client_authenticator_type       = "federated-jwt"
  service_accounts_enabled        = true
  standard_flow_enabled           = false
  implicit_flow_enabled           = false
  direct_access_grants_enabled    = false
  full_scope_allowed              = false
  standard_token_exchange_enabled = true
  extra_config = {
    "jwt.credential.issuer" = "agent-api-native-${each.value.factory}-kubernetes"
    "jwt.credential.sub"    = "system:serviceaccount:stellwerk:agent-ausfuehrer-${each.value.factory}-${each.value.name}"
  }
}

# Without these the client inherits the realm defaults, and profile and email would put name and e-mail of the consenting
# person into the token the agent acts with.
resource "keycloak_openid_client_default_scopes" "ausfuehrer" {
  for_each       = keycloak_openid_client.ausfuehrer
  realm_id       = keycloak_realm.fabrik.id
  client_id      = each.value.id
  default_scopes = ["basic"]
}

resource "keycloak_openid_client_optional_scopes" "ausfuehrer" {
  for_each        = keycloak_openid_client.ausfuehrer
  realm_id        = keycloak_realm.fabrik.id
  client_id       = each.value.id
  optional_scopes = []
}

resource "keycloak_openid_audience_protocol_mapper" "ausfuehrer" {
  for_each                 = keycloak_openid_client.ausfuehrer
  realm_id                 = keycloak_realm.fabrik.id
  client_id                = each.value.id
  name                     = "audience-gate-service"
  included_custom_audience = "gate-service"
  add_to_access_token      = true
  add_to_id_token          = false
}

# Token-Broker and Gate Service read the membership in the working group from this claim of the exchanged token (spec 56 Q10):
# Keycloak writes the groups of the person of the grant, and no parameter of the exchange names one.
resource "keycloak_openid_group_membership_protocol_mapper" "ausfuehrer" {
  for_each            = keycloak_openid_client.ausfuehrer
  realm_id            = keycloak_realm.fabrik.id
  client_id           = each.value.id
  name                = "groups"
  claim_name          = "groups"
  full_path           = true
  add_to_access_token = true
  add_to_id_token     = false
  add_to_userinfo     = false
}

# The consent of an action round goes through the Management Plane (spec 24 "Einwilligung am stehenden Task einer Capability",
# AK-24-59): the BFF exchanges the session token for exactly this scope, and the Factory API takes only a token whose audience is
# agent-api and this client. The shape is the delegation client job's for agent-nia; being this root's, management-plane names
# it in the same apply, and the delegation client job refuses these clients, so it never creates the scope before this root.
resource "keycloak_openid_client_scope" "ausfuehrer_delegation" {
  for_each                            = keycloak_openid_client.ausfuehrer
  realm_id                            = keycloak_realm.fabrik.id
  name                                = "fleet-delegate-${each.value.client_id}"
  description                         = "Consent of a member of the working group to one action round of ${each.value.client_id}"
  include_in_token_scope              = true
  include_in_openid_provider_metadata = false
}

resource "keycloak_openid_audience_protocol_mapper" "ausfuehrer_delegation" {
  for_each                   = keycloak_openid_client.ausfuehrer
  realm_id                   = keycloak_realm.fabrik.id
  client_scope_id            = keycloak_openid_client_scope.ausfuehrer_delegation[each.key].id
  name                       = "owner-grant-requester-audience"
  included_client_audience   = each.value.client_id
  add_to_access_token        = true
  add_to_id_token            = false
  add_to_token_introspection = false
}

# The Task claims of the exchanged token come from the broker (Spec 24 "Keycloak-Mapper und Aktivierung", E21.180a): the mapper
# must hang at the client itself, with the public configuration the bootstrap gives agent-nia, and it asks the broker instance
# of exactly this client, the Service token-broker-ausfuehrer-<f>-<s> of the cell (Spec 24, "Ein Broker je Client des
# ausfuehrer", E21.180d).
resource "keycloak_generic_protocol_mapper" "ausfuehrer_delegation" {
  for_each        = keycloak_openid_client.ausfuehrer
  realm_id        = keycloak_realm.fabrik.id
  client_id       = each.value.id
  name            = "factory-delegation"
  protocol        = "openid-connect"
  protocol_mapper = "sfa-delegation-mapper"
  config = {
    "broker-url"     = "https://token-broker-${trimprefix(each.value.client_id, "agent-")}.stellwerk.svc.cluster.local:8447/v1/delegations/resolve"
    "issuer"         = "https://keycloak.zentrale.svc.cluster.local:8443/realms/fabrik"
    "token-file"     = "/run/fabrik-resolver/token"
    "broker-ca-file" = "/run/fabrik-resolver/ca.pem"
  }
}

# Forgejo's login (spec 12 E19.94, E-220): only members of /forgejo sign in, and Forgejo maps full group paths to teams, so a
# stream role (leaf engineer) is no team of fabrik. /forgejo lies outside /fabrik: no operator permission reaches it, members
# come only from a realm admin or this root's acceptance identities. The client itself stays the chart's realm import's.
resource "keycloak_group" "forgejo" {
  count    = var.forgejo ? 1 : 0
  realm_id = keycloak_realm.fabrik.id
  name     = "forgejo"
}

data "keycloak_openid_client" "forgejo" {
  count     = var.forgejo ? 1 : 0
  realm_id  = "fabrik"
  client_id = "forgejo"
}

resource "keycloak_openid_group_membership_protocol_mapper" "forgejo" {
  count               = var.forgejo ? 1 : 0
  realm_id            = keycloak_realm.fabrik.id
  client_id           = data.keycloak_openid_client.forgejo[0].id
  name                = "group_paths"
  claim_name          = "group_paths"
  full_path           = true
  add_to_id_token     = true
  add_to_userinfo     = true
  add_to_access_token = false
}

# The realm's user profile (spec 24 "Claim person", E23.20). Keycloak 26 drops a user attribute its profile does not carry, and
# keycloak/keycloak 5.10.0 writes the profile only as a whole and cannot import it, so this is Keycloak 26.8.1's default profile
# restated plus person: never required, no validator, seen and edited by admin alone. No account can be asked to complete its
# profile because of it.
locals {
  profile_everyone = ["admin", "user"]
  profile_default = [
    { name = "username", required = [], validators = { length = { min = "3", max = "255" }, "username-prohibited-characters" = {}, "up-username-not-idn-homograph" = {} } },
    { name = "email", required = ["user"], validators = { email = {}, length = { max = "255" } } },
    { name = "firstName", required = ["user"], validators = { length = { max = "255" }, "person-name-prohibited-characters" = {} } },
    { name = "lastName", required = ["user"], validators = { length = { max = "255" }, "person-name-prohibited-characters" = {} } },
  ]
}

resource "keycloak_realm_user_profile" "fabrik" {
  count    = var.person ? 1 : 0
  realm_id = keycloak_realm.fabrik.id

  dynamic "attribute" {
    for_each = local.profile_default
    content {
      name               = attribute.value.name
      display_name       = "$${${attribute.value.name}}"
      required_for_roles = attribute.value.required
      permissions {
        view = local.profile_everyone
        edit = local.profile_everyone
      }
      dynamic "validator" {
        for_each = attribute.value.validators
        content {
          name   = validator.key
          config = validator.value
        }
      }
    }
  }

  attribute {
    name         = "person"
    display_name = "Person (Testdaten)"
    permissions {
      view = ["admin"]
      edit = ["admin"]
    }
  }

  group {
    name                = "user-metadata"
    display_header      = "User metadata"
    display_description = "Attributes, which refer to user metadata"
  }
}

# Paths of the leaf groups per factory: what its group permission names, and what the Factory Operator may add members to.
output "leaves" {
  value = { for f in keys(var.factories) : f => sort(concat(
    [for k in keys(keycloak_group.factory_role) : "/fabrik/${k}" if startswith(k, "${f}/")],
    [for k in keys(keycloak_group.stream_role) : "/fabrik/${split("/", k)[0]}/stream/${split("/", k)[1]}/${split("/", k)[2]}" if startswith(k, "${f}/")],
    [for k in keys(keycloak_group.free) : "/fabrik/${split("/", k)[0]}/gruppe/${split("/", k)[1]}" if startswith(k, "${f}/")],
  )) }
}

# Group ID per role leaf, of /forgejo and of each read-only marker, for the acceptance identities the Zentrale root declares
# (spec 12 "Abnahme-Identität in Cell 01", E19.94; spec 46 §3.1, E14.53); this module itself still writes neither an account nor a
# membership.
output "leaf_ids" {
  value = merge(
    { for k, g in keycloak_group.factory_role : "/fabrik/${k}" => g.id },
    { for k, g in keycloak_group.stream_role : "/fabrik/${local.stream_roles[k].factory}/stream/${local.streams[local.stream_roles[k].stream].name}/${local.stream_roles[k].name}" => g.id },
    { for g in keycloak_group.forgejo : "/forgejo" => g.id },
    { for f, g in keycloak_group.nur_lesen : "/fabrik/${f}/nur-lesen" => g.id },
  )
}

# The free groups by path, apart from leaf_ids, which offers role leaves only: an acceptance identity in one needs its record
# (spec 12 E21.138, plan guard of the Zentrale root).
output "free_ids" {
  value = { for k, g in keycloak_group.free : "/fabrik/${local.free_groups[k].factory}/gruppe/${local.free_groups[k].name}" => g.id }
}

output "realm" {
  value = keycloak_realm.fabrik.id
}

output "operators" {
  value = { for f, c in keycloak_openid_client.operator : f => { client_id = c.client_id, group = "/fabrik/${f}" } }
}

# Only for the root's write-only copy in the Secrets Manager, from which ESO brings it to the Factory Operator as a file (spec 20 E18.16).
output "operator_client_secrets" {
  value     = { for f, c in keycloak_openid_client.operator : f => c.client_secret }
  sensitive = true
}

# Only for the root's write-only copy in the Secrets Manager, from which ESO brings it to the Factory API as a file (spec 47, E18.15).
output "reader_client_secrets" {
  value     = { for f, c in keycloak_openid_client.reader : f => c.client_secret }
  sensitive = true
}

# Only for the root's write-only copy in the Secrets Manager, from which ESO brings it to the Gate Service as a file (spec 56 section 12.1).
output "gate_client_secrets" {
  value     = { for f, c in keycloak_openid_client.gate : f => c.client_secret }
  sensitive = true
}

output "management_plane" {
  value = one([for c in keycloak_openid_client.management_plane : { client_id = c.client_id, name = c.name, redirect_uris = c.valid_redirect_uris }])
}

# Only for the root's write-only copy in the Secrets Manager, from which ESO brings it to the Argo server in bau-ci.
output "argo_workflows_client_secret" {
  value     = one(keycloak_openid_client.argo_workflows[*].client_secret)
  sensitive = true
}

# Only for the root's write-only copy in the Secrets Manager, from which the BFF reads it.
output "management_plane_client_secret" {
  value     = one(keycloak_openid_client.management_plane[*].client_secret)
  sensitive = true
}
