# Offline FGAP v2 role/permission matrix and boundary invariants for infra/zentrale/keycloak (plan only, zero providers).

run "multi_stream_positive_and_negative_fgap_v2" {
  command = plan
  variables {
    factory      = "werk"
    streams      = ["alpha", "beta"]
    group_scheme = "/{factory}/{stream}/{role}"
  }

  assert {
    condition     = output.valid
    error_message = "Expected valid FGAP v2 matrix for two Streams; findings: ${join("; ", output.findings)}"
  }

  # Positive: controller SA gets query-groups alongside manage-clients and manage-identity-providers.
  assert {
    condition     = output.controller_roles == toset(["manage-clients", "manage-identity-providers", "query-groups"])
    error_message = "Controller must hold exactly manage-clients, manage-identity-providers, and query-groups."
  }

  # Positive: controller SA gets view on ebene1 and view+manage strictly on ebene2.
  assert {
    condition = output.effective_grants["controller_sa"] == {
      "werk"       = toset(["view"])
      "werk/alpha" = toset(["view", "manage"])
      "werk/beta"  = toset(["view", "manage"])
    }
    error_message = "Controller FGAP v2 grants must be strictly view on ebene1 and view+manage on ebene2."
  }

  # Negative: controller SA never gets /forgejo, platform leaves, or view-members.
  assert {
    condition     = !contains(keys(output.effective_grants["controller_sa"]), "forgejo")
    error_message = "Controller must have zero permissions on /forgejo."
  }
  assert {
    condition     = alltrue([for p in output.blaetter : !contains(keys(output.effective_grants["controller_sa"]), p)])
    error_message = "Controller must have zero permissions on platform leaf groups (admin, gitops, lead)."
  }
  assert {
    condition     = alltrue([for scopes in values(output.effective_grants["controller_sa"]) : !contains(scopes, "view-members")])
    error_message = "Controller must never receive view-members on any group."
  }

  # Positive + negative: each Stream lead preserves read-only view on ebene1 and view+view-members strictly on own Stream + leaves.
  assert {
    condition = output.effective_grants["stream_lead:alpha"] == {
      "werk"              = toset(["view"])
      "werk/alpha"        = toset(["view", "view-members"])
      "werk/alpha/admin"  = toset(["view", "view-members"])
      "werk/alpha/gitops" = toset(["view", "view-members"])
      "werk/alpha/lead"   = toset(["view", "view-members"])
    }
    error_message = "stream_lead:alpha must keep exact read-only access strictly on factory view and its own Stream."
  }
  assert {
    condition = output.effective_grants["stream_lead:beta"] == {
      "werk"             = toset(["view"])
      "werk/beta"        = toset(["view", "view-members"])
      "werk/beta/admin"  = toset(["view", "view-members"])
      "werk/beta/gitops" = toset(["view", "view-members"])
      "werk/beta/lead"   = toset(["view", "view-members"])
    }
    error_message = "stream_lead:beta must keep exact read-only access strictly on factory view and its own Stream."
  }

  # Exact resource-driving outputs consumed by ../main.tf (names, scopes, UNANIMOUS, non-empty explicit group_paths).
  assert {
    condition     = output.controller_sa_policy_name == "workspace-controller-sa"
    error_message = "Unexpected controller SA policy name."
  }
  assert {
    condition     = output.permissions["factory_view:werk"].name == "factory-view-werk" && output.permissions["factory_view:werk"].scopes == toset(["view"]) && output.permissions["factory_view:werk"].group_paths == toset(["werk"])
    error_message = "factory_view permission spec must target werk with view only."
  }
  assert {
    condition     = output.permissions["stream_lead:alpha"].name == "stream-lead-read-alpha" && output.permissions["stream_lead:alpha"].scopes == toset(["view", "view-members"]) && output.permissions["stream_lead:alpha"].group_paths == toset(["werk/alpha/admin", "werk/alpha/gitops", "werk/alpha/lead"])
    error_message = "stream_lead permission spec must target strictly the three platform leaves."
  }
  assert {
    condition     = output.permissions["stream_ebene2_view:alpha"].scopes == toset(["view"]) && output.permissions["stream_ebene2_view:alpha"].group_paths == toset(["werk/alpha"])
    error_message = "stream_ebene2_view permission spec must target ebene2 with view only."
  }
  assert {
    condition     = output.permissions["stream_lead_members:alpha"].scopes == toset(["view-members"]) && output.permissions["stream_lead_members:alpha"].group_paths == toset(["werk/alpha"])
    error_message = "stream_lead_members permission spec must target ebene2 with view-members only."
  }
  assert {
    condition     = output.permissions["stream_controller_manage:alpha"].scopes == toset(["manage"]) && output.permissions["stream_controller_manage:alpha"].group_paths == toset(["werk/alpha"])
    error_message = "stream_controller_manage permission spec must target ebene2 with manage only."
  }

  # Disjoint (group, scope) ownership (Keycloak 26.8.2 rejects duplicates with HTTP 409) and unique authz names.
  assert {
    condition     = length(output.group_scope_pairs) == length(distinct(output.group_scope_pairs))
    error_message = "Duplicate (group, scope) pair across FGAP v2 permissions."
  }
  assert {
    condition     = length(output.all_authz_names) == length(distinct(output.all_authz_names))
    error_message = "Duplicate policy or permission name on admin-permissions."
  }
}

run "empty_streams_omits_query_groups_and_fgap_permissions" {
  command = plan
  variables {
    factory      = "werk"
    streams      = []
    group_scheme = "/{factory}/{stream}/{role}"
  }

  assert {
    condition     = output.valid
    error_message = "Empty stream set must validate cleanly."
  }
  assert {
    condition     = output.controller_roles == toset(["manage-clients", "manage-identity-providers"])
    error_message = "Without Streams, controller keeps only manage-clients and manage-identity-providers."
  }
  assert {
    condition     = length(output.permissions) == 0 && length(output.all_authz_names) == 0
    error_message = "Without Streams, zero FGAP v2 policies or permissions are created."
  }
  assert {
    condition     = length(output.effective_grants["controller_sa"]) == 0
    error_message = "Without Streams, controller holds zero group permissions."
  }
}

run "colliding_stream_and_factory_names_stay_unique" {
  command = plan
  variables {
    factory      = "alpha"
    streams      = ["alpha", "members-alpha", "view-alpha", "agg-view-alpha", "controller-manage-alpha", "sa", "a-"]
    group_scheme = "/{factory}/{stream}/{role}"
  }

  assert {
    condition     = output.valid
    error_message = "Valid Stream names (including schema-valid trailing hyphen and prefix fragments) must not collide; findings: ${join("; ", output.findings)}"
  }
  assert {
    condition     = length(output.all_authz_names) == length(distinct(output.all_authz_names))
    error_message = "All policy and permission names on admin-permissions must remain strictly unique."
  }
}

run "refuses_legacy_stream_lead_read_name_collision" {
  command = plan
  variables {
    factory      = "werk"
    streams      = ["alpha", "read-alpha"]
    group_scheme = "/{factory}/{stream}/{role}"
  }

  assert {
    condition     = !output.valid && strcontains(join("; ", output.findings), "admin-permissions policy and permission names must be unique (duplicate: stream-lead-read-alpha)")
    error_message = "Existing stream-lead-<stream> vs stream-lead-read-<stream> collision must name the duplicate in findings."
  }
}

run "refuses_forgejo_factory" {
  command = plan
  variables {
    factory      = "forgejo"
    streams      = ["alpha"]
    group_scheme = "/{factory}/{stream}/{role}"
  }

  assert {
    condition     = !output.valid && strcontains(join("; ", output.findings), "factory must be a lowercase slug distinct from forgejo and realm-management")
    error_message = "A factory named forgejo must trigger the reserved-factory finding."
  }
}

run "refuses_forgejo_stream" {
  command = plan
  variables {
    factory      = "werk"
    streams      = ["forgejo"]
    group_scheme = "/{factory}/{stream}/{role}"
  }

  assert {
    condition     = !output.valid && strcontains(join("; ", output.findings), "stream 'forgejo' must be a lowercase slug distinct from forgejo and realm-management")
    error_message = "A Stream named forgejo must trigger the reserved-stream finding."
  }
}

run "refuses_realm_management_stream" {
  command = plan
  variables {
    factory      = "werk"
    streams      = ["realm-management"]
    group_scheme = "/{factory}/{stream}/{role}"
  }

  assert {
    condition     = !output.valid && strcontains(join("; ", output.findings), "stream 'realm-management' must be a lowercase slug distinct from forgejo and realm-management")
    error_message = "A Stream named realm-management must trigger the reserved-stream finding."
  }
}

run "refuses_non_canonical_group_scheme" {
  command = plan
  variables {
    factory      = "werk"
    streams      = ["alpha"]
    group_scheme = "/{factory}/{role}"
  }

  assert {
    condition     = !output.valid && strcontains(join("; ", output.findings), "group_scheme must split strictly to {factory}/{stream}/{role}")
    error_message = "Non-canonical group_scheme must trigger the group_scheme finding."
  }
}

run "refuses_tampered_platform_roles" {
  command = plan
  variables {
    factory        = "werk"
    streams        = ["alpha"]
    group_scheme   = "/{factory}/{stream}/{role}"
    platform_roles = ["admin", "gitops", "lead", "extra"]
  }

  assert {
    condition     = !output.valid && strcontains(join("; ", output.findings), "platform_roles must be exactly [admin, gitops, lead]")
    error_message = "Tampered platform_roles must trigger the platform_roles finding."
  }
}
