# Offline OpenTofu tests for infra/zentrale/keycloak/clients (D-05 Back-Channel Logout & D-10 forge.oidc).
# Run via `tofu test` (included in `make pre-ci`); zero AWS or Keycloak calls.

variables {
  realm                = "nordwind"
  controller_client_id = "workspace-controller"
  entry_domain         = "streams.nordwind.internal"
  kernel_audience      = "nexus-kernel"
  normen_audience      = "nexus-normen-api"
}

run "connect_default_bcl_flags_without_url" {
  command = plan

  variables {
    connect = {
      clientId = "workspace-connect"
    }
  }

  assert {
    condition     = output.valid
    error_message = "Default connect without backchannelLogoutPath must be valid."
  }
  assert {
    condition     = output.connect_origin == "https://connect.streams.nordwind.internal"
    error_message = "Default connect_origin must omit :443."
  }
  assert {
    condition     = output.connect_frontchannel_logout_enabled == false
    error_message = "frontchannel_logout_enabled must stay false."
  }
  assert {
    condition     = output.connect_backchannel_logout_url == null
    error_message = "backchannel_logout_url must stay null when backchannelLogoutPath is omitted."
  }
  assert {
    condition     = output.connect_backchannel_logout_session_required == true
    error_message = "backchannel_logout_session_required must be true."
  }
  assert {
    condition     = output.connect_backchannel_logout_revoke_offline_sessions == true
    error_message = "backchannel_logout_revoke_offline_sessions must be true."
  }
  assert {
    condition     = output.forge_oidc_enabled == false
    error_message = "forge_oidc_enabled must be false when omitted."
  }
}

run "connect_opt_in_bcl_path_locks_to_connect_origin" {
  command = plan

  variables {
    connect = {
      clientId              = "workspace-connect"
      hostname              = "portal.streams.nordwind.internal"
      entryPort             = 8443
      backchannelLogoutPath = "/oauth2/backchannel-logout"
    }
  }

  assert {
    condition     = output.valid
    error_message = "Valid relative backchannelLogoutPath must pass."
  }
  assert {
    condition     = output.connect_backchannel_logout_url == "https://portal.streams.nordwind.internal:8443/oauth2/backchannel-logout"
    error_message = "backchannel_logout_url must append relative path to connect_origin."
  }
}

run "connect_bcl_path_refuses_ssrf_url_and_traversal" {
  command = plan

  variables {
    connect = {
      clientId              = "workspace-connect"
      backchannelLogoutPath = "https://evil.example.invalid/logout"
    }
  }

  assert {
    condition     = !output.valid && output.connect_backchannel_logout_url == null
    error_message = "Full URL in backchannelLogoutPath must be refused to prevent SSRF."
  }
}

run "connect_bcl_path_refuses_dotdot_and_query" {
  command = plan

  variables {
    connect = {
      clientId              = "workspace-connect"
      backchannelLogoutPath = "/oauth2/../admin?x=1"
    }
  }

  assert {
    condition     = !output.valid && output.connect_backchannel_logout_url == null
    error_message = "Traversal and query characters in backchannelLogoutPath must be refused."
  }
}

run "forge_oidc_valid_with_custom_audience_scope" {
  command = plan

  variables {
    connect = {
      clientId = "workspace-connect"
    }
    forge_oidc = {
      clientId = "nexus-kernel-forge"
      scope    = "forgejo-git"
      audience = "https://forgejo.zentrale.svc.cluster.local:8444"
    }
  }

  assert {
    condition     = output.valid
    error_message = "Valid forge_oidc with custom scope and audience must pass."
  }
  assert {
    condition     = output.forge_oidc_enabled == true
    error_message = "forge_oidc_enabled must be true."
  }
  assert {
    condition     = output.forge_oidc_subject == "system:serviceaccount:core:nexus-kernel-node"
    error_message = "forge_oidc_subject must pin core/nexus-kernel-node."
  }
  assert {
    condition     = output.forge_oidc_token_endpoint == "https://keycloak.zentrale.svc.cluster.local:8443/realms/nordwind/protocol/openid-connect/token"
    error_message = "Default token endpoint must match in-cluster Keycloak realm endpoint."
  }
  assert {
    condition     = output.forge_oidc_default_scopes == tolist(["basic"])
    error_message = "Default scopes must be strictly [basic]."
  }
  assert {
    condition     = output.forge_oidc_custom_scope_name == "forgejo-git"
    error_message = "Custom scope name must equal scope when audience is set."
  }
  assert {
    condition     = output.forge_oidc_optional_scopes == tolist(["forgejo-git"])
    error_message = "Optional scopes must carry only the custom audience scope."
  }
}

run "forge_oidc_valid_without_scope_or_audience_creates_no_custom_scope" {
  command = plan

  variables {
    forge_oidc = {
      clientId = "nexus-kernel-forge"
    }
  }

  assert {
    condition     = output.valid
    error_message = "forge_oidc without scope or audience must pass (uses default [basic] scope)."
  }
  assert {
    condition     = output.forge_oidc_custom_scope_name == null && length(output.forge_oidc_optional_scopes) == 0
    error_message = "No custom client scope should be created when scope and audience are omitted."
  }
}

run "forge_oidc_refuses_scope_without_audience" {
  command = plan

  variables {
    forge_oidc = {
      clientId = "nexus-kernel-forge"
      scope    = "forgejo-git"
    }
  }

  assert {
    condition     = !output.valid && output.forge_oidc_custom_scope_name == null
    error_message = "forge_oidc.scope without audience must be refused (would fail with invalid_scope at Keycloak)."
  }
}

run "forge_oidc_refuses_kc_admin_api_and_realm_management_scopes" {
  command = plan

  variables {
    forge_oidc = {
      clientId = "nexus-kernel-forge"
      scope    = "kc-admin-api"
      audience = "https://forgejo.zentrale.svc.cluster.local:8444"
    }
  }

  assert {
    condition     = !output.valid
    error_message = "kc-admin-api scope must be refused fail-closed."
  }
}

run "forge_oidc_refuses_realm_management_prefix" {
  command = plan

  variables {
    forge_oidc = {
      clientId = "nexus-kernel-forge"
      scope    = "realm-management.admin"
      audience = "https://forgejo.zentrale.svc.cluster.local:8444"
    }
  }

  assert {
    condition     = !output.valid
    error_message = "realm-management prefix scope must be refused fail-closed."
  }
}

run "forge_oidc_refuses_audience_without_single_non_reserved_scope" {
  command = plan

  variables {
    forge_oidc = {
      clientId = "nexus-kernel-forge"
      scope    = "basic"
      audience = "https://forgejo.zentrale.svc.cluster.local:8444"
    }
  }

  assert {
    condition     = !output.valid && output.forge_oidc_custom_scope_name == null
    error_message = "Reserved scope name 'basic' with audience must be refused."
  }
}

run "forge_oidc_refuses_client_id_collisions" {
  command = plan

  variables {
    connect = {
      clientId = "workspace-connect"
    }
    forge_oidc = {
      clientId = "nexus-kernel"
    }
  }

  assert {
    condition     = !output.valid
    error_message = "forge.oidc.clientId colliding with kernelAudience must be refused."
  }
}

run "forge_oidc_refuses_stream_prefix_client_id" {
  command = plan

  variables {
    forge_oidc = {
      clientId = "stream-forge"
    }
  }

  assert {
    condition     = !output.valid
    error_message = "forge.oidc.clientId starting with stream- must be refused."
  }
}

run "forge_oidc_refuses_external_token_endpoint" {
  command = plan

  variables {
    forge_oidc = {
      clientId      = "nexus-kernel-forge"
      tokenEndpoint = "https://evil.example.invalid/realms/nordwind/protocol/openid-connect/token"
    }
  }

  assert {
    condition     = !output.valid
    error_message = "Non-in-cluster tokenEndpoint must be refused to prevent SA token exfiltration."
  }
}

run "werkbank_kernel_direct_valid_defaults_to_core_kernel_audience" {
  command = plan

  variables {
    connect = {
      clientId = "workspace-connect"
    }
    werkbank_kernel_direct = {
      enabled                 = true
      tokenExchangeClientId   = "werkbank-kernel-direct"
      tokenExchangeSecretName = "entry-kernel-direct-oidc"
    }
  }

  assert {
    condition     = output.valid
    error_message = "Valid werkbank_kernel_direct must pass."
  }
  assert {
    condition     = output.werkbank_kernel_direct_enabled == true
    error_message = "werkbank_kernel_direct_enabled must be true."
  }
  assert {
    condition     = output.werkbank_kernel_direct_client_id == "werkbank-kernel-direct"
    error_message = "werkbank_kernel_direct_client_id must match tokenExchangeClientId."
  }
  assert {
    condition     = output.werkbank_kernel_direct_secret_name == "entry-kernel-direct-oidc"
    error_message = "werkbank_kernel_direct_secret_name must match tokenExchangeSecretName."
  }
  assert {
    condition     = output.werkbank_kernel_direct_audience == "nexus-kernel"
    error_message = "werkbank_kernel_direct_audience must default to spec.core.kernelAudience."
  }
  assert {
    condition     = output.werkbank_kernel_direct_default_scopes == tolist(["basic"]) && length(output.werkbank_kernel_direct_optional_scopes) == 0
    error_message = "werkbank_kernel_direct scopes must be strictly default [basic] and optional []."
  }
  assert {
    condition     = output.werkbank_kernel_direct_subject_scope_name == "werkbank-kernel-direct-subject"
    error_message = "werkbank_kernel_direct_subject_scope_name must equal <tokenExchangeClientId>-subject."
  }
}

run "werkbank_kernel_direct_disabled_is_noop" {
  command = plan

  variables {
    werkbank_kernel_direct = {
      enabled = false
    }
  }

  assert {
    condition     = output.valid && !output.werkbank_kernel_direct_enabled && output.werkbank_kernel_direct_client_id == null && output.werkbank_kernel_direct_subject_scope_name == null
    error_message = "Disabled werkbank_kernel_direct must be a valid no-op."
  }
}

run "werkbank_kernel_direct_refuses_stream_prefix_and_collisions" {
  command = plan

  variables {
    werkbank_kernel_direct = {
      enabled                 = true
      tokenExchangeClientId   = "stream-alpha-kernel"
      tokenExchangeSecretName = "entry-kernel-direct-oidc"
    }
  }

  assert {
    condition     = !output.valid
    error_message = "werkbank.kernelDirect.tokenExchangeClientId starting with stream- must be refused."
  }
}

run "werkbank_kernel_direct_refuses_missing_core_kernel_audience" {
  command = plan

  variables {
    kernel_audience = null
    werkbank_kernel_direct = {
      enabled                 = true
      tokenExchangeClientId   = "werkbank-kernel-direct"
      tokenExchangeSecretName = "entry-kernel-direct-oidc"
    }
  }

  assert {
    condition     = !output.valid
    error_message = "werkbank.kernelDirect.enabled without spec.core.kernelAudience must be refused."
  }
}

run "werkbank_kernel_direct_refuses_invalid_secret_name" {
  command = plan

  variables {
    werkbank_kernel_direct = {
      enabled                 = true
      tokenExchangeClientId   = "werkbank-kernel-direct"
      tokenExchangeSecretName = "Invalid_Secret"
    }
  }

  assert {
    condition     = !output.valid
    error_message = "Non-RFC-1123 tokenExchangeSecretName must be refused."
  }
}
