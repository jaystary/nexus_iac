# Provider-free Keycloak 26.8.2 FGAP v2 role/permission matrix and invariant guard for infra/zentrale/keycloak.
# Zero providers so `tofu test` runs completely offline in `make pre-ci` without AWS or Keycloak access.
# Drives policy names, permission names, decision strategies, scopes, and group bindings directly in ../main.tf.

terraform {
  required_version = ">= 1.11.0"
}

variable "factory" {
  description = "spec.factory of the installation manifest."
  type        = string
}

variable "streams" {
  description = "Set of Stream names (union of spec.identity.streams and declared Stream namespaces)."
  type        = set(string)
  default     = []
}

variable "group_scheme" {
  description = "spec.identity.groupScheme of the installation manifest."
  type        = string
  default     = "/{factory}/{stream}/{role}"
}

variable "platform_roles" {
  description = "Installation-base-owned platform leaf roles under /{factory}/{stream}."
  type        = list(string)
  default     = ["admin", "gitops", "lead"]
}

locals {
  # Superset of installation.schema.json (^[a-z][a-z0-9-]{0,29}$) and streams/main.tf (up to 35 chars), rejecting uppercase, slashes, commas, and spaces.
  slug_re         = "^[a-z][a-z0-9-]{0,62}$"
  reserved_names  = toset(["forgejo", "realm-management"])
  expected_roles  = ["admin", "gitops", "lead"]
  schema_segments = split("/", trimprefix(var.group_scheme, "/"))
  schema_valid    = join("/", local.schema_segments) == "{factory}/{stream}/{role}"
  # Compared via tolist(): in OpenTofu, list(string) == tuple literal is false even with equal elements.
  roles_valid = var.platform_roles == tolist(local.expected_roles)

  # Strict allowlists for realm-management roles and FGAP v2 group scopes.
  allowed_controller_roles = toset(["manage-clients", "manage-identity-providers", "query-groups"])
  allowed_fgap_scopes      = toset(["view", "view-members", "manage"])

  # Least-privilege realm-management client roles for workspace-controller's service account.
  # query-groups is added only when at least one Stream exists (in lockstep with kc-admin-api mapping
  # admin_api_lead and the FGAP v2 admin-permissions policies).
  controller_base_roles = toset(["manage-clients", "manage-identity-providers"])
  controller_roles = length(var.streams) > 0 ? setunion(
    local.controller_base_roles,
    toset(["query-groups"]),
  ) : local.controller_base_roles

  # Group hierarchy paths (without leading slash) derived strictly from group_scheme when valid.
  blaetter = local.schema_valid && local.roles_valid ? toset(flatten([
    for s in var.streams : [
      for r in var.platform_roles : trimprefix(
        replace(replace(replace(var.group_scheme, "{factory}", var.factory), "{stream}", s), "{role}", r),
        "/",
      )
    ]
  ])) : toset([])
  ebene1 = toset([for p in local.blaetter : split("/", p)[0]])
  ebene2 = toset([for p in local.blaetter : join("/", slice(split("/", p), 0, 2))])

  stream_leaf_paths = local.schema_valid && local.roles_valid ? {
    for s in var.streams : s => [
      for r in var.platform_roles : trimprefix(
        replace(replace(replace(var.group_scheme, "{factory}", var.factory), "{stream}", s), "{role}", r),
        "/",
      )
    ]
  } : {}
  stream_lead_path = local.schema_valid && local.roles_valid ? {
    for s in var.streams : s => trimprefix(
      replace(replace(replace(var.group_scheme, "{factory}", var.factory), "{stream}", s), "{role}", "lead"),
      "/",
    )
  } : {}
  stream_ebene1_path = {
    for s, p in local.stream_lead_path : s => split("/", p)[0]
  }
  stream_ebene2_path = {
    for s, p in local.stream_lead_path : s => join("/", slice(split("/", p), 0, 2))
  }
  factory_roots = toset(distinct(values(local.stream_ebene1_path)))

  # Authoritative FGAP v2 policy names on the internal admin-permissions resource server (consumed directly by ../main.tf).
  # Every policy and permission shares one unique name namespace in Keycloak.
  controller_sa_policy_name           = "workspace-controller-sa"
  stream_lead_policy_names            = { for s in var.streams : s => "stream-lead-${s}" }
  factory_leads_policy_names          = { for f in local.factory_roots : f => "factory-leads-${f}" }
  factory_view_agg_policy_names       = { for f in local.factory_roots : f => "factory-agg-view-${f}" }
  stream_ebene2_view_agg_policy_names = { for s in var.streams : s => "stream-agg-view-${s}" }

  policy_names = local.schema_valid && local.roles_valid ? concat(
    length(var.streams) > 0 ? [local.controller_sa_policy_name] : [],
    [for s in sort(tolist(var.streams)) : local.stream_lead_policy_names[s]],
    [for f in sort(tolist(local.factory_roots)) : local.factory_leads_policy_names[f]],
    [for f in sort(tolist(local.factory_roots)) : local.factory_view_agg_policy_names[f]],
    [for s in sort(tolist(var.streams)) : local.stream_ebene2_view_agg_policy_names[s]],
  ) : []

  # Authoritative FGAP v2 group permissions (consumed directly by ../main.tf for name, decision_strategy, scopes, group_ids).
  # Disjoint per (group_path, scope) pair because Keycloak 26.8.2 rejects duplicates with HTTP 409.
  permissions = local.schema_valid && local.roles_valid ? merge(
    {
      for f in local.factory_roots : "factory_view:${f}" => {
        name              = "factory-view-${f}"
        decision_strategy = "UNANIMOUS"
        group_paths       = toset([f])
        scopes            = toset(["view"])
        principals        = setunion(toset(["controller_sa"]), toset([for s in var.streams : "stream_lead:${s}" if local.stream_ebene1_path[s] == f]))
      }
    },
    {
      for s in var.streams : "stream_ebene2_view:${s}" => {
        name              = "stream-ebene2-view-${s}"
        decision_strategy = "UNANIMOUS"
        group_paths       = toset([local.stream_ebene2_path[s]])
        scopes            = toset(["view"])
        principals        = toset(["stream_lead:${s}", "controller_sa"])
      }
    },
    {
      for s in var.streams : "stream_lead_members:${s}" => {
        name              = "stream-ebene2-members-${s}"
        decision_strategy = "UNANIMOUS"
        group_paths       = toset([local.stream_ebene2_path[s]])
        scopes            = toset(["view-members"])
        principals        = toset(["stream_lead:${s}"])
      }
    },
    {
      for s in var.streams : "stream_controller_manage:${s}" => {
        name              = "stream-controller-manage-${s}"
        decision_strategy = "UNANIMOUS"
        group_paths       = toset([local.stream_ebene2_path[s]])
        scopes            = toset(["manage"])
        principals        = toset(["controller_sa"])
      }
    },
    {
      for s in var.streams : "stream_lead:${s}" => {
        name              = "stream-lead-read-${s}"
        decision_strategy = "UNANIMOUS"
        group_paths       = toset(local.stream_leaf_paths[s])
        scopes            = toset(["view", "view-members"])
        principals        = toset(["stream_lead:${s}"])
      }
    },
  ) : {}

  permission_names = [for k in sort(keys(local.permissions)) : local.permissions[k].name]
  all_authz_names  = concat(local.policy_names, local.permission_names)
  duplicate_authz_names = sort(distinct([
    for n in local.all_authz_names : n
    if length([for m in local.all_authz_names : m if m == n]) > 1
  ]))

  # Cartesian expansion of every (group_path, scope) pair owned across all FGAP v2 permissions.
  group_scope_pairs = flatten([
    for k in sort(keys(local.permissions)) : [
      for g in sort(tolist(local.permissions[k].group_paths)) : [
        for sc in sort(tolist(local.permissions[k].scopes)) : "${g}|${sc}"
      ]
    ]
  ])

  # Effective grant table: principal => group_path => set(scope).
  all_principals = concat(
    ["controller_sa"],
    [for s in sort(tolist(var.streams)) : "stream_lead:${s}"],
  )
  all_group_paths = sort(tolist(setunion(
    toset(["forgejo"]),
    local.ebene1,
    local.ebene2,
    local.blaetter,
  )))
  effective_grants = {
    for principal in local.all_principals : principal => {
      for g in local.all_group_paths : g => toset(flatten([
        for perm in values(local.permissions) : tolist(perm.scopes)
        if contains(perm.principals, principal) && contains(perm.group_paths, g)
      ]))
      if length(flatten([
        for perm in values(local.permissions) : tolist(perm.scopes)
        if contains(perm.principals, principal) && contains(perm.group_paths, g)
      ])) > 0
    }
  }

  # Fail-closed invariant findings (must be empty).
  findings = compact(concat(
    [
      local.schema_valid
      ? null
      : "group_scheme must split strictly to {factory}/{stream}/{role}",
      local.roles_valid
      ? null
      : "platform_roles must be exactly [admin, gitops, lead]",
      can(regex(local.slug_re, var.factory)) && !contains(local.reserved_names, var.factory)
      ? null
      : "factory must be a lowercase slug distinct from forgejo and realm-management",
      length(setsubtract(local.controller_roles, local.allowed_controller_roles)) == 0
      ? null
      : "controller_roles must stay strictly within allowlist [manage-clients, manage-identity-providers, query-groups]",
      length(local.duplicate_authz_names) == 0
      ? null
      : "admin-permissions policy and permission names must be unique (duplicate: ${join(", ", local.duplicate_authz_names)})",
      length(local.group_scope_pairs) == length(distinct(local.group_scope_pairs))
      ? null
      : "FGAP v2 permissions must not duplicate any (group, scope) pair",
      alltrue([for p in values(local.permissions) : p.decision_strategy == "UNANIMOUS"])
      ? null
      : "every keycloak_group_admin_permissions resource must use decision_strategy UNANIMOUS",
      alltrue([for p in values(local.permissions) : length(p.group_paths) > 0])
      ? null
      : "every keycloak_group_admin_permissions resource must target explicit group_ids (never empty all-groups wildcard)",
      alltrue([for p in values(local.permissions) : length(setsubtract(p.scopes, local.allowed_fgap_scopes)) == 0])
      ? null
      : "FGAP v2 group permissions must stay strictly within allowlist [view, view-members, manage]",
      !contains(keys(local.effective_grants["controller_sa"]), "forgejo")
      ? null
      : "controller_sa must have zero permissions on /forgejo",
      alltrue([for g in local.blaetter : !contains(keys(local.effective_grants["controller_sa"]), g)])
      ? null
      : "controller_sa must have zero permissions on platform leaf groups",
      alltrue([for g in local.ebene1 : lookup(local.effective_grants["controller_sa"], g, toset([])) == toset(["view"])])
      ? null
      : "controller_sa must have strictly [view] on ebene1 factory roots",
      alltrue([for g in local.ebene2 : lookup(local.effective_grants["controller_sa"], g, toset([])) == toset(["view", "manage"])])
      ? null
      : "controller_sa must have strictly [view, manage] on ebene2 Stream groups",
    ],
    [
      for s in sort(tolist(var.streams)) : (
        can(regex(local.slug_re, s)) && !contains(local.reserved_names, s)
        ? null
        : "stream '${s}' must be a lowercase slug distinct from forgejo and realm-management"
      )
    ],
    local.schema_valid && local.roles_valid ? [
      for s in sort(tolist(var.streams)) : (
        !contains(keys(local.effective_grants["stream_lead:${s}"]), "forgejo") &&
        alltrue([for scopes in values(local.effective_grants["stream_lead:${s}"]) : !contains(scopes, "manage")]) &&
        lookup(local.effective_grants["stream_lead:${s}"], local.stream_ebene1_path[s], toset([])) == toset(["view"]) &&
        lookup(local.effective_grants["stream_lead:${s}"], local.stream_ebene2_path[s], toset([])) == toset(["view", "view-members"]) &&
        alltrue([for p in local.stream_leaf_paths[s] : lookup(local.effective_grants["stream_lead:${s}"], p, toset([])) == toset(["view", "view-members"])]) &&
        toset(keys(local.effective_grants["stream_lead:${s}"])) == setunion(toset([local.stream_ebene1_path[s], local.stream_ebene2_path[s]]), toset(local.stream_leaf_paths[s]))
        ? null
        : "stream_lead:${s} must stay strictly read-only on its own factory view, Stream, and platform leaves"
      )
    ] : [],
  ))
}

output "controller_base_roles" {
  description = "Always-present realm-management client roles mapped onto kc-admin-api and assigned to the controller."
  value       = local.controller_base_roles
}

output "controller_roles" {
  description = "Complete set of realm-management client roles assigned to the controller service account."
  value       = local.controller_roles
}

output "ebene1" {
  description = "Factory root group paths (without leading slash)."
  value       = local.ebene1
}

output "ebene2" {
  description = "Per-Stream group paths (without leading slash)."
  value       = local.ebene2
}

output "blaetter" {
  description = "Platform role leaf group paths (without leading slash)."
  value       = local.blaetter
}

output "stream_leaf_paths" {
  description = "Map of Stream name to its platform leaf group paths."
  value       = local.stream_leaf_paths
}

output "stream_lead_path" {
  description = "Map of Stream name to its lead group path."
  value       = local.stream_lead_path
}

output "stream_ebene1_path" {
  description = "Map of Stream name to its factory root path."
  value       = local.stream_ebene1_path
}

output "stream_ebene2_path" {
  description = "Map of Stream name to its Stream group path."
  value       = local.stream_ebene2_path
}

output "factory_roots" {
  description = "Distinct factory root paths across declared Streams."
  value       = local.factory_roots
}

output "controller_sa_policy_name" {
  description = "Unique admin-permissions user policy name for the controller service account."
  value       = local.controller_sa_policy_name
}

output "stream_lead_policy_names" {
  description = "Map of Stream name to its admin-permissions lead group policy name."
  value       = local.stream_lead_policy_names
}

output "factory_leads_policy_names" {
  description = "Map of factory root to its admin-permissions factory leads group policy name."
  value       = local.factory_leads_policy_names
}

output "factory_view_agg_policy_names" {
  description = "Map of factory root to its AFFIRMATIVE aggregate policy name for ebene1 view."
  value       = local.factory_view_agg_policy_names
}

output "stream_ebene2_view_agg_policy_names" {
  description = "Map of Stream name to its AFFIRMATIVE aggregate policy name for ebene2 view."
  value       = local.stream_ebene2_view_agg_policy_names
}

output "permissions" {
  description = "Authoritative FGAP v2 group permission specification consumed directly by ../main.tf."
  value       = local.permissions
}

output "all_authz_names" {
  description = "All policy and permission names created on admin-permissions."
  value       = local.all_authz_names
}

output "group_scope_pairs" {
  description = "All (group_path, scope) pairs owned across FGAP v2 group permissions."
  value       = local.group_scope_pairs
}

output "effective_grants" {
  description = "Effective FGAP v2 scope grants per principal and group path."
  value       = local.effective_grants
}

output "findings" {
  description = "Invariant violation descriptions; empty when valid."
  value       = local.findings
}

output "valid" {
  description = "True iff all FGAP v2 positive and negative invariants pass."
  value       = length(local.findings) == 0
}
