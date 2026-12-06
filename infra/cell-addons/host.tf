# The host chart, installed by Argo CD from the installation's registry (infra/host/chart, pushed by make spiegel as
# paket/host-chart): this root hands the chart the installation manifest, what it computes from the inputs, and the outputs
# of the roots before it. Argo CD needs neither the identity nor the Git service for it.
locals {
  konto = yamldecode(file("${path.module}/../konten/${local.spec.account}.yaml"))
  # local.ecr is the complete base of the registry, under which spiegel/ and paket/ lie.
  paket = "${local.ecr}/paket"
  # The two charts this repository delivers, each pinned by spec.host.<key> {version, digest}: repository name under paket/
  # (the name in its Chart.yaml) => pin. A repository name is the reference without the registry host: everything after the
  # first slash, path prefix included.
  pakete = {
    "host-chart"  = { pin = try(local.spec.host.chart, null), key = "chart" }
    observability = { pin = try(local.spec.host.observability, null), key = "observability" }
  }
  paket_repository = { for name, _ in local.pakete : name => regex("^[^/]+/(.+)$", "${local.paket}/${name}")[0] }
  host_chart       = local.pakete["host-chart"].pin
  # A pin is usable when both fields have their form; anything else is refused at plan by the preconditions of helm_release.host.
  pin_gueltig = { for name, p in local.pakete : name => can(regex("^[0-9]+\\.[0-9]+\\.[0-9]+$", p.pin.version)) && can(regex("^sha256:[0-9a-f]{64}$", p.pin.digest)) }
  service     = try(local.spec.netz.serviceCidr, jsondecode(file("${path.module}/../installationen/installation.schema.json")).properties.spec.properties.netz.properties.serviceCidr.default)
  # The entries "<namespace>/<name>" whose Secrets Manager container an OpenTofu root declares (infra/external-secrets
  # containers and erzeugen, the Keycloak login of a Zentrale installed fresh). Their PushSecret keeps deletionPolicy None,
  # so the root that owns the container, and reads it at its destroy, removes it; one writer each.
  eso_doc          = try(yamldecode(file("${path.module}/../external-secrets/eingabe/${var.installation}.yaml")), null)
  zentrale_eingabe = "${path.module}/../zentrale/eingabe/${var.installation}.yaml"
  wurzel_eintraege = sort(distinct(concat(
    flatten([for ns, names in try(local.eso_doc.namensraeume, {}) : [for n in names : "${ns}/${n}"]]),
    flatten([for ns, names in try(local.eso_doc.erzeugen, {}) : [for n, _ in names : "${ns}/${n}"]]),
    try(yamldecode(file(local.zentrale_eingabe)).uebernahme.zentrale, true) ? [] : ["zentrale/keycloak-bootstrap"],
  )))
  # Only a throw-away installation (root.hcl endet, infra/installationen/check.py ende_grund) gives a volume up with its
  # claim, deletes PushSecret entries and cascades Application/host. Fail closed: an account without kontoObjekte or an
  # eigen account without kontoweiteInstallation stops the run, and any null/empty/non-string/invalid owner, unknown
  # kontoObjekte or impossible calendar date counts as permanent.
  konto_eigen  = local.konto.spec.kontoObjekte == "eigen"
  konto_eigner = local.konto_eigen ? local.konto.spec.kontoweiteInstallation : null
  kontoweit    = local.konto.spec.kontoObjekte == "vorhanden" ? false : (local.konto_eigen ? (can(regex("^[a-z][a-z0-9-]{0,19}[a-z0-9]$", local.konto_eigner)) && try(local.konto_eigner == tostring(local.konto_eigner), false) ? local.konto_eigner == var.installation : true) : true)
  wegwerf      = can(regex("^[0-9]{4}-[0-9]{2}-[0-9]{2}$", try(local.spec.lebensdauer, ""))) && can(formatdate("YYYY-MM-DD", "${try(local.spec.lebensdauer, "")}T00:00:00Z")) && local.standalone && !local.kontoweit
  derived = merge(
    {
      registry    = local.ecr
      serviceCidr = local.service
      # EKS gives the first address of the service network to kubernetes.default and the tenth to kube-dns.
      kubernetesApi   = cidrhost(local.service, 1)
      kubeDns         = cidrhost(local.service, 10)
      wegwerf         = local.wegwerf
      wurzelEintraege = local.wurzel_eintraege
    },
    local.kernel_supports_clock_mode ? { kernelSupportsClockMode = true } : {},
    local.kernel_supports_generation ? { kernelSupportsGeneration = true } : {},
    local.kernel_supports_forge_oidc ? { kernelSupportsForgeOidc = true } : {},
    local.kernel_supports_authority_store ? { kernelSupportsAuthorityStore = true } : {},
    local.zentrale_supports_forge_oidc ? { forgejoSupportsOidcBearer = true } : {},
    local.layer_supports_adapter_pgbouncer ? { layerSupportsAdapterPgBouncer = true } : {},
    local.adapter_supports_sync_bundles ? { adapterSupportsSyncBundles = true } : {},
    local.layer_supports_key_authority ? { controllerSupportsKeyAuthority = true } : {},
  )
}

# The outputs of infra/cell, applied before this root.
data "terraform_remote_state" "cell" {
  count     = local.standalone ? 1 : 0
  backend   = "s3"
  workspace = var.installation
  config    = { bucket = local.konto.spec.stateBucket.name, key = "cell.tfstate", workspace_key_prefix = "installations", region = local.spec.region }
}

locals {
  has_core                 = local.standalone && try(local.spec.core, null) != null
  kernel_ready             = local.has_core && try(local.spec.core.kernelReady, false)
  kernel_signer_kms        = local.has_core && try(local.spec.core.signer.kms, false)
  kernel_chart             = try(local.spec.core.kernelChart, null)
  kernel_image             = try(local.spec.core.kernelImage, null)
  kernel_pin_doc           = jsondecode(file("${path.module}/../host/chart/ci/kernel-contract/PIN.json"))
  kernel_pin_commit        = local.kernel_pin_doc.commit
  kernel_pin_version       = tostring(yamldecode(file("${path.module}/../host/chart/ci/kernel-contract/Chart.yaml.pinned")).version)
  kernel_pin_image_digest  = local.kernel_pin_doc.imageDigest
  kernel_pin_image_tag     = "${local.kernel_pin_version}-${substr(local.kernel_pin_commit, 0, 7)}"
  kernel_schema_file       = "${path.module}/../host/chart/ci/kernel-contract/values.schema.json"
  has_eintritt_mcp         = local.standalone && try(local.spec.eintritt.mcp, null) != null
  layer_contract_pin_doc   = jsondecode(file("${path.module}/../host/chart/ci/layer-contract/PIN.json"))
  layer_schema_pin_doc     = jsondecode(file("${path.module}/../installation/schema/PIN.json"))
  layer_contract_apps_file = "${path.module}/../host/chart/ci/layer-contract/templates/applications.yaml"
  layer_contract_apps_pin_valid = try(
    filesha256(local.layer_contract_apps_file) == local.layer_contract_pin_doc.files["templates/applications.yaml"],
    false,
  )
  layer_contract_apps_text    = file(local.layer_contract_apps_file)
  layer_contract_supports_mcp = local.layer_contract_apps_pin_valid && strcontains(local.layer_contract_apps_text, "allow-app-mcp-ingress") && strcontains(local.layer_contract_apps_text, "allow-entry-mcp-backend")
  layer_pin_key_authority_type_valid = (
    !contains(keys(local.layer_contract_pin_doc), "controllerKeyAuthority") ||
    try(
      local.layer_contract_pin_doc.controllerKeyAuthority != null &&
      can(tobool(local.layer_contract_pin_doc.controllerKeyAuthority)) &&
      local.layer_contract_pin_doc.controllerKeyAuthority == tobool(local.layer_contract_pin_doc.controllerKeyAuthority),
      false,
    )
  )
  layer_contract_commit_matches_schema_pin = try(
    local.layer_contract_pin_doc.commit == local.layer_schema_pin_doc.commit &&
    local.layer_contract_pin_doc.commit == tostring(local.layer_contract_pin_doc.commit) &&
    length(local.layer_contract_pin_doc.commit) == 40,
    false,
  )
  layer_supports_key_authority = local.layer_contract_apps_pin_valid && local.layer_contract_commit_matches_schema_pin && local.layer_pin_key_authority_type_valid && try(local.layer_contract_pin_doc.controllerKeyAuthority == true, false)
  core_has_key_authority = local.has_core && anytrue(try([
    for k in local.spec.core.keyList.list.keys : try(contains(k.kinds, "key-authority"), false)
  ], []))
  kernel_chart_repo        = "${local.ecr_pfad}spiegel/nexus-v2/charts/nexus-kernel"
  kernel_image_repo        = "${local.ecr_pfad}spiegel/nexus-v2/kernel-node"
  core_adapters_list_valid = try(local.spec.core, null) == null || !contains(try(keys(local.spec.core), []), "adapters") || (can([for x in local.spec.core.adapters : x]) && !can(keys(local.spec.core.adapters)))
  core_schedulers_list_valid = (
    try(local.spec.core, null) == null ||
    !contains(try(keys(local.spec.core), []), "schedulers") ||
    (
      can([for x in local.spec.core.schedulers : true]) &&
      !can(keys(local.spec.core.schedulers)) &&
      alltrue([
        for s in local.spec.core.schedulers :
        can(keys(s)) &&
        try(s.name == tostring(s.name) && length(s.name) > 0, false) &&
        (!contains(keys(s), "lifecycle") || try(contains(["active", "disabled"], s.lifecycle) && s.lifecycle == tostring(s.lifecycle), false))
      ])
    )
  )
  # Normalize each scheduler entry to a uniform object shape without coalesce(..., "") so neither mixed omitted/explicit
  # lifecycle nor a single malformed entry can collapse the entire list to [] and hide active siblings from the pin gates.
  core_schedulers = local.standalone ? try([
    for s in local.spec.core.schedulers : {
      name      = try(tostring(s.name), "")
      lifecycle = try(s.lifecycle != null && tostring(s.lifecycle) != "" ? tostring(s.lifecycle) : "active", "active")
    }
  ], []) : []
  has_schedulers_slot                    = local.has_core && (length(local.core_schedulers) > 0 || try(local.spec.core.schedulerChart, null) != null)
  has_active_schedulers                  = length([for s in local.core_schedulers : s if s.lifecycle != "disabled"]) > 0
  has_scheduler_project_or_read          = local.has_core && anytrue([for s in try([for x in local.spec.core.schedulers : x], []) : contains(try(keys(s), []), "projectCapabilities") || contains(try(keys(s), []), "readBindings")])
  layer_supports_core_schedulers         = try(jsondecode(file("${path.module}/../installation/schema/installation.schema.json")).properties.installation.properties.core.properties.schedulers, null) != null && try(jsondecode(file("${path.module}/../installation/schema/installation.schema.json")).properties.installation.properties.core.properties.schedulerRuntime, null) != null
  layer_supports_scheduler_project_caps  = try(jsondecode(file("${path.module}/../installation/schema/installation.schema.json"))["$defs"].coreScheduler.properties.projectCapabilities, null) != null && try(jsondecode(file("${path.module}/../installation/schema/installation.schema.json"))["$defs"].coreScheduler.properties.readBindings, null) != null
  kernel_schema_pin_valid                = try(filesha256(local.kernel_schema_file) == local.kernel_pin_doc.files["values.schema.json"], false)
  kernel_contract_schema                 = jsondecode(file(local.kernel_schema_file))
  kernel_supports_installation_authority = try(local.kernel_contract_schema.properties.installationAuthority, null) != null
  kernel_inst_props                      = try(local.kernel_contract_schema.properties.installation.properties, {})
  kernel_schema_has_typ_key              = try(contains(keys(local.kernel_inst_props), "typ"), false)
  kernel_schema_has_clock_mode_key       = try(contains(keys(local.kernel_inst_props), "clockMode"), false)
  kernel_schema_typ_is_object            = local.kernel_schema_has_typ_key && can(keys(local.kernel_inst_props["typ"]))
  kernel_schema_clock_mode_is_object     = local.kernel_schema_has_clock_mode_key && can(keys(local.kernel_inst_props["clockMode"]))
  kernel_clock_mode_schema_consistent    = (local.kernel_schema_has_typ_key == local.kernel_schema_has_clock_mode_key) && (!local.kernel_schema_has_typ_key || (local.kernel_schema_typ_is_object && local.kernel_schema_clock_mode_is_object))
  kernel_supports_clock_mode             = local.kernel_schema_pin_valid && local.kernel_clock_mode_schema_consistent && local.kernel_schema_typ_is_object && local.kernel_schema_clock_mode_is_object
  kernel_schema_has_generation_key       = try(contains(keys(local.kernel_inst_props), "generation"), false)
  kernel_schema_generation_is_object     = local.kernel_schema_has_generation_key && can(keys(local.kernel_inst_props["generation"]))
  kernel_pin_generation_type_valid       = !contains(keys(local.kernel_pin_doc), "kernelGeneration") || try(local.kernel_pin_doc.kernelGeneration != null && can(tobool(local.kernel_pin_doc.kernelGeneration)) && local.kernel_pin_doc.kernelGeneration == tobool(local.kernel_pin_doc.kernelGeneration), false)
  kernel_pin_has_generation_flag         = local.kernel_pin_generation_type_valid && try(local.kernel_pin_doc.kernelGeneration == true, false)
  kernel_generation_contract_consistent  = local.kernel_pin_generation_type_valid && (local.kernel_pin_has_generation_flag == local.kernel_schema_has_generation_key) && (!local.kernel_schema_has_generation_key || local.kernel_schema_generation_is_object)
  kernel_supports_generation             = local.kernel_schema_pin_valid && local.kernel_generation_contract_consistent && local.kernel_pin_has_generation_flag && local.kernel_schema_generation_is_object
  # Fail-closed triple-gated non-prod wall (default = prod; Issue #175).
  spec_typ_is_nonprod = try(contains(["bau", "exp"], local.spec.typ) && local.spec.typ == tostring(local.spec.typ), false)
  spec_is_synthetic   = try(local.spec.datenklasse == "synthetisch" && local.spec.datenklasse == tostring(local.spec.datenklasse), false)
  has_nonprod_block   = contains(try(keys(local.spec), []), "nonprod")
  nonprod_block_valid = !local.has_nonprod_block || (
    local.standalone &&
    local.spec_typ_is_nonprod &&
    local.spec.nonprod != null &&
    can(keys(local.spec.nonprod)) &&
    length(setsubtract(keys(local.spec.nonprod), ["allowCellReset"])) == 0 &&
    (
      !contains(keys(local.spec.nonprod), "allowCellReset") ||
      (
        local.spec.nonprod.allowCellReset != null &&
        can(tobool(local.spec.nonprod.allowCellReset)) &&
        local.spec.nonprod.allowCellReset == tobool(local.spec.nonprod.allowCellReset) &&
        (!local.spec.nonprod.allowCellReset || local.spec_is_synthetic)
      )
    )
  )
  has_core_generation = try(local.spec.core, null) != null && contains(try(keys(local.spec.core), []), "generation")
  core_generation_valid = !local.has_core_generation || (
    local.standalone &&
    local.spec_typ_is_nonprod &&
    local.spec_is_synthetic &&
    local.spec.core.generation != null &&
    try(local.spec.core.generation == tostring(local.spec.core.generation), false) &&
    can(regex("^gen-[0-9]{4}$", local.spec.core.generation)) &&
    local.spec.core.generation != "gen-0000"
  )
  # Fail-closed managed-tenant booking provenance guard (Issue #201).
  has_shop_provenance        = contains(try(keys(local.spec), []), "shopProvenance")
  shop_provenance_cfg        = local.has_shop_provenance ? local.spec.shopProvenance : null
  shop_provenance_hold_roles = ["betriebsrat", "ciso-sicherheit", "datenschutzbeauftragte", "geschaeftsleitung"]
  shop_provenance_sku_max_seats = {
    "dk-nexus-tenant-exp"    = 500
    "dk-nexus-tenant-prod-s" = 100
    "dk-nexus-tenant-prod-m" = 500
  }
  shop_provenance_valid = !local.has_shop_provenance ? true : (
    local.standalone &&
    local.shop_provenance_cfg != null &&
    can(keys(local.shop_provenance_cfg)) &&
    length(setsubtract(try(keys(local.shop_provenance_cfg), []), ["bookingId", "sku", "seatLimit", "expPromotionHolds"])) == 0 &&
    try(
      contains(keys(local.shop_provenance_cfg), "bookingId") &&
      local.shop_provenance_cfg.bookingId != null &&
      local.shop_provenance_cfg.bookingId == tostring(local.shop_provenance_cfg.bookingId) &&
      !strcontains(local.shop_provenance_cfg.bookingId, "\n") &&
      !strcontains(local.shop_provenance_cfg.bookingId, "\r") &&
      can(regex("^db-[0-9]{6}$", local.shop_provenance_cfg.bookingId)),
      false,
    ) &&
    try(
      contains(keys(local.shop_provenance_cfg), "sku") &&
      local.shop_provenance_cfg.sku != null &&
      local.shop_provenance_cfg.sku == tostring(local.shop_provenance_cfg.sku) &&
      contains(keys(local.shop_provenance_sku_max_seats), local.shop_provenance_cfg.sku),
      false,
    ) &&
    try(
      contains(keys(local.shop_provenance_cfg), "seatLimit") &&
      local.shop_provenance_cfg.seatLimit != null &&
      local.shop_provenance_cfg.seatLimit + 0 == local.shop_provenance_cfg.seatLimit &&
      floor(local.shop_provenance_cfg.seatLimit) == local.shop_provenance_cfg.seatLimit &&
      local.shop_provenance_cfg.seatLimit >= 1 &&
      local.shop_provenance_cfg.seatLimit <= local.shop_provenance_sku_max_seats[local.shop_provenance_cfg.sku],
      false,
    ) &&
    (
      try(local.shop_provenance_cfg.sku == "dk-nexus-tenant-exp", false) ? (
        try(local.spec.typ == "exp" && local.spec.typ == tostring(local.spec.typ), false) &&
        local.spec_is_synthetic &&
        try(local.spec.lebensdauer == tostring(local.spec.lebensdauer) && !strcontains(local.spec.lebensdauer, "\n") && !strcontains(local.spec.lebensdauer, "\r"), false) &&
        can(regex("^[0-9]{4}-[0-9]{2}-[0-9]{2}$", try(local.spec.lebensdauer, ""))) &&
        can(formatdate("YYYY-MM-DD", "${try(local.spec.lebensdauer, "")}T00:00:00Z")) &&
        try(timecmp("${local.spec.lebensdauer}T00:00:00Z", "${formatdate("YYYY-MM-DD", plantimestamp())}T00:00:00Z") >= 0, false) &&
        try(timecmp("${local.spec.lebensdauer}T00:00:00Z", timeadd("${formatdate("YYYY-MM-DD", plantimestamp())}T00:00:00Z", "4464h")) <= 0, false) &&
        !contains(try(keys(local.shop_provenance_cfg), []), "expPromotionHolds")
        ) : (
        try(local.spec.typ == "prod" && local.spec.typ == tostring(local.spec.typ), false) &&
        try(local.spec.lebensdauer == "dauerhaft" && local.spec.lebensdauer == tostring(local.spec.lebensdauer), false) &&
        (
          try(local.spec.core, null) == null ||
          (
            can(keys(local.spec.core)) &&
            (
              !contains(try(keys(local.spec.core), []), "simMode") ||
              try(local.spec.core.simMode != null && local.spec.core.simMode == tobool(local.spec.core.simMode) && local.spec.core.simMode == false, false)
            )
          )
        ) &&
        (
          !contains(try(keys(local.shop_provenance_cfg), []), "expPromotionHolds") ? true : try(
            local.shop_provenance_cfg.expPromotionHolds != null &&
            can(keys(local.shop_provenance_cfg.expPromotionHolds)) &&
            toset(keys(local.shop_provenance_cfg.expPromotionHolds)) == toset(local.shop_provenance_hold_roles) &&
            alltrue([
              for role in local.shop_provenance_hold_roles :
              local.shop_provenance_cfg.expPromotionHolds[role] != null &&
              try(local.shop_provenance_cfg.expPromotionHolds[role] == tostring(local.shop_provenance_cfg.expPromotionHolds[role]), false) &&
              try(length(local.shop_provenance_cfg.expPromotionHolds[role]) >= 1 && length(local.shop_provenance_cfg.expPromotionHolds[role]) <= 128, false) &&
              try(!strcontains(local.shop_provenance_cfg.expPromotionHolds[role], "\n") && !strcontains(local.shop_provenance_cfg.expPromotionHolds[role], "\r"), false) &&
              try(can(regex("^[A-Za-z0-9]+(?:[-._:/][A-Za-z0-9]+)*$", local.shop_provenance_cfg.expPromotionHolds[role])), false) &&
              (role != "betriebsrat" || try(!can(regex("(?i)(deadline|timeout|deemed|implied|fiktion|fristablauf|stillschweig|verfrist|auto[-._:/]?(?:approve|consent|zustimm|accept|grant|pass|release|freigabe))", local.shop_provenance_cfg.expPromotionHolds[role])), false))
            ]) &&
            length(distinct([for role in local.shop_provenance_hold_roles : lower(local.shop_provenance_cfg.expPromotionHolds[role])])) == 4,
            false,
          )
        )
      )
    )
  )
  # 0.2.13+ proxy for S3 PutObject x-amz-checksum-sha256 (landed together with trustKeys in d3129b5); split if upstream ever separates them.
  kernel_supports_trust_keys = local.kernel_schema_pin_valid && try(can(keys(local.kernel_contract_schema.properties.trustKeys.properties.configMap)), false)
  kernel_forge_oidc_props    = try(local.kernel_contract_schema.properties.forge.properties.oidc.properties, {})
  kernel_supports_forge_oidc = (
    local.kernel_schema_pin_valid &&
    try(can(keys(local.kernel_forge_oidc_props["clientId"])), false) &&
    try(can(keys(local.kernel_forge_oidc_props["scope"])), false) &&
    try(can(keys(local.kernel_forge_oidc_props["tokenEndpoint"])), false)
  )
  # Store-2 Authority Store contract pin-gate (Issue #189, MF-8, OD-5): fail closed on partial schema.
  kernel_authority_store_fields = [
    "ledgerPrefix",
    "identityLinkPrefix",
    "dekBucket",
    "dekEndpoint",
    "dekRegion",
    "dekPrefix",
    "dekKmsKeyArn",
    "dekEncryptionContextPurpose",
    "dekEncryptionContextInstallation",
  ]
  kernel_schema_has_authority_store = contains(try(keys(local.kernel_contract_schema.properties), []), "authorityStore")
  kernel_authority_store_props      = try(local.kernel_contract_schema.properties.authorityStore.properties, {})
  kernel_authority_store_exact_keys = (
    can(keys(local.kernel_authority_store_props)) &&
    toset(keys(local.kernel_authority_store_props)) == toset(local.kernel_authority_store_fields) &&
    alltrue([
      for f in local.kernel_authority_store_fields : try(can(keys(local.kernel_authority_store_props[f])), false)
    ])
  )
  kernel_authority_store_contract_consistent = !local.kernel_schema_has_authority_store || local.kernel_authority_store_exact_keys
  kernel_supports_authority_store            = local.kernel_schema_pin_valid && local.kernel_schema_has_authority_store && local.kernel_authority_store_exact_keys
  authority_store_declared                   = local.has_core && contains(try(keys(local.spec.core), []), "authorityStore")
  authority_store_cfg                        = local.authority_store_declared ? local.spec.core.authorityStore : null
  authority_store_prefix_re                  = "^[a-z0-9][a-z0-9._-]{0,31}(/[a-z0-9][a-z0-9._-]{0,31}){0,3}$"
  authority_store_shape_valid = !local.authority_store_declared || (
    local.authority_store_cfg != null &&
    can(keys(local.authority_store_cfg)) &&
    length(setsubtract(keys(local.authority_store_cfg), ["enabled", "ready", "ledgerPrefix", "identityLinkPrefix", "dekPrefix"])) == 0 &&
    contains(keys(local.authority_store_cfg), "enabled") &&
    local.authority_store_cfg.enabled != null &&
    try(local.authority_store_cfg.enabled == tobool(local.authority_store_cfg.enabled), false) &&
    (!contains(keys(local.authority_store_cfg), "ready") || (local.authority_store_cfg.ready != null && try(local.authority_store_cfg.ready == tobool(local.authority_store_cfg.ready), false)))
  )
  has_authority_store                  = local.authority_store_declared && local.authority_store_shape_valid && local.authority_store_cfg.enabled == true
  authority_store_ready                = local.authority_store_declared && local.authority_store_shape_valid && try(local.authority_store_cfg.ready == true, false)
  authority_store_ledger_prefix        = try(local.authority_store_cfg.ledgerPrefix, "epoche/befugnis")
  authority_store_identity_link_prefix = try(local.authority_store_cfg.identityLinkPrefix, "identity-links")
  authority_store_dek_prefix           = try(local.authority_store_cfg.dekPrefix, "subject-deks")
  authority_store_prefixes_valid = !local.authority_store_declared || (
    local.authority_store_shape_valid &&
    try(local.authority_store_ledger_prefix == tostring(local.authority_store_ledger_prefix), false) &&
    try(local.authority_store_identity_link_prefix == tostring(local.authority_store_identity_link_prefix), false) &&
    try(local.authority_store_dek_prefix == tostring(local.authority_store_dek_prefix), false) &&
    length(local.authority_store_ledger_prefix) <= 96 &&
    length(local.authority_store_identity_link_prefix) <= 96 &&
    length(local.authority_store_dek_prefix) <= 96 &&
    can(regex(local.authority_store_prefix_re, local.authority_store_ledger_prefix)) &&
    can(regex(local.authority_store_prefix_re, local.authority_store_identity_link_prefix)) &&
    can(regex(local.authority_store_prefix_re, local.authority_store_dek_prefix)) &&
    !contains(["tlog-tiles", "checkpoints"], split("/", local.authority_store_ledger_prefix)[0]) &&
    !contains(["tlog-tiles", "checkpoints"], split("/", local.authority_store_identity_link_prefix)[0]) &&
    local.authority_store_ledger_prefix != local.authority_store_identity_link_prefix &&
    !startswith("${local.authority_store_ledger_prefix}/", "${local.authority_store_identity_link_prefix}/") &&
    !startswith("${local.authority_store_identity_link_prefix}/", "${local.authority_store_ledger_prefix}/") &&
    local.authority_store_dek_prefix != local.authority_store_ledger_prefix &&
    local.authority_store_dek_prefix != local.authority_store_identity_link_prefix &&
    !startswith("${local.authority_store_dek_prefix}/", "${local.authority_store_ledger_prefix}/") &&
    !startswith("${local.authority_store_ledger_prefix}/", "${local.authority_store_dek_prefix}/") &&
    !startswith("${local.authority_store_dek_prefix}/", "${local.authority_store_identity_link_prefix}/") &&
    !startswith("${local.authority_store_identity_link_prefix}/", "${local.authority_store_dek_prefix}/")
  )
  core_has_forge_oidc       = local.has_core && contains(try(keys(local.spec.core.forge), []), "oidc")
  core_subject_hmac_ver_raw = local.has_core && contains(try(keys(local.spec.core), []), "subjectHmacKeyVersion") ? local.spec.core.subjectHmacKeyVersion : 1
  core_subject_hmac_ver_valid = !local.has_core || (
    local.core_subject_hmac_ver_raw != null &&
    try(local.core_subject_hmac_ver_raw + 0 == local.core_subject_hmac_ver_raw, false) &&
    try(floor(local.core_subject_hmac_ver_raw) == local.core_subject_hmac_ver_raw && local.core_subject_hmac_ver_raw >= 1 && local.core_subject_hmac_ver_raw <= 9007199254740991, false)
  )
  core_subject_hmac_prev_declared = local.has_core && contains(try(keys(local.spec.core), []), "subjectHmacPreviousKeyVersions")
  core_subject_hmac_prev_valid = !local.core_subject_hmac_prev_declared || (
    local.core_subject_hmac_ver_valid &&
    local.spec.core.subjectHmacPreviousKeyVersions != null &&
    can([for x in local.spec.core.subjectHmacPreviousKeyVersions : x]) &&
    !can(keys(local.spec.core.subjectHmacPreviousKeyVersions)) &&
    length(local.spec.core.subjectHmacPreviousKeyVersions) <= 16 &&
    length(distinct(local.spec.core.subjectHmacPreviousKeyVersions)) == length(local.spec.core.subjectHmacPreviousKeyVersions) &&
    alltrue([
      for v in local.spec.core.subjectHmacPreviousKeyVersions :
      v != null &&
      try(v + 0 == v, false) &&
      try(floor(v) == v && v >= 1 && v <= 9007199254740991 && v < local.core_subject_hmac_ver_raw, false)
    ])
  )
  core_sim_mode_valid = (
    try(local.spec.core, null) == null ||
    !contains(try(keys(local.spec.core), []), "simMode") ||
    (
      local.spec.core.simMode != null &&
      can(tobool(local.spec.core.simMode)) &&
      local.spec.core.simMode == tobool(local.spec.core.simMode) &&
      (!local.spec.core.simMode || try(contains(["bau", "exp"], local.spec.typ) && local.spec.typ == tostring(local.spec.typ), false))
    )
  )
  core_sim_mode = local.has_core && try(local.spec.core.simMode != null && local.spec.core.simMode == tobool(local.spec.core.simMode) && local.spec.core.simMode, false)
  core_operator_calls_list_valid = (
    try(local.spec.core, null) == null ||
    !contains(try(keys(local.spec.core), []), "operatorCalls") ||
    (
      can([for x in local.spec.core.operatorCalls : true]) &&
      !can(keys(local.spec.core.operatorCalls)) &&
      alltrue([
        for c in local.spec.core.operatorCalls :
        can(keys(c)) &&
        try(c.call == tostring(c.call) && length(c.call) > 0, false)
      ])
    )
  )
  core_has_sim_clock_call = local.has_core && anytrue(try([
    for c in local.spec.core.operatorCalls : try(c.call == "sim-clock", false)
  ], []))
  zentrale_values_doc              = yamldecode(file("${path.module}/../zentrale/values.yaml"))
  zentrale_forgejo_semver          = try(regex(":([0-9]+)\\.([0-9]+)\\.([0-9]+)(?:[-@]|$)", local.zentrale_values_doc.images.forgejo), null)
  zentrale_forgejo_ge_17           = local.zentrale_forgejo_semver != null && (tonumber(local.zentrale_forgejo_semver[0]) > 17 || (tonumber(local.zentrale_forgejo_semver[0]) == 17 && (tonumber(local.zentrale_forgejo_semver[1]) > 0 || tonumber(local.zentrale_forgejo_semver[2]) >= 1)))
  zentrale_supports_forge_oidc     = try(local.zentrale_values_doc.forgejoOidcBearerSupported == true, false) && local.zentrale_forgejo_ge_17
  enterprise_rds_adapters          = [for a in try([for x in local.spec.core.adapters : x], []) : a if local.standalone && try(a.kind, null) == "schema-pg-rds"]
  has_enterprise_db                = length(local.enterprise_rds_adapters) > 0
  layer_supports_schema_pg_rds     = contains(try(jsondecode(file("${path.module}/../installation/schema/installation.schema.json"))["$defs"].coreAdapterDeclared.properties.kind.enum, []), "schema-pg-rds")
  layer_supports_adapter_pgbouncer = contains(try(keys(jsondecode(file("${path.module}/../installation/schema/installation.schema.json"))["$defs"].coreAdapterDeclared.properties), []), "usePgBouncer") || contains(try(keys(jsondecode(file("${path.module}/../installation/schema/installation.schema.json"))["$defs"].coreAdapterDeclared.properties), []), "pgbouncer")
  layer_supports_host_services     = contains(try(keys(jsondecode(file("${path.module}/../installation/schema/installation.schema.json")).properties.installation.properties.core.properties), []), "hostServices")
  installation_emits_host_services = can(regex("installation_core_host_services", file("${path.module}/../installation/main.tf"))) && can(regex("rule-store/normen-api", file("${path.module}/../installation/main.tf")))
  adapter_supports_sync_bundles    = try(local.kernel_pin_doc.adapterSyncBundles == true, false)
  enterprise_rds_adapter           = local.has_enterprise_db ? local.enterprise_rds_adapters[0] : null
  enterprise_rds_ready             = local.has_enterprise_db && try(local.enterprise_rds_adapter.rds.ready, false)
  enterprise_rds_use_pgbouncer     = local.has_enterprise_db && try(local.enterprise_rds_adapter.rds.usePgBouncer, false)
  enterprise_schema_file           = local.has_enterprise_db ? coalesce(try(local.enterprise_rds_adapter.rds.schemaFile, null), "schema-bundle.json") : null
  enterprise_catalog_cm            = local.has_enterprise_db ? try(local.enterprise_rds_adapter.rds.catalogConfigMap, null) : null
  enterprise_catalog_file          = local.has_enterprise_db ? try(local.enterprise_rds_adapter.rds.catalogFile, null) : null
  enterprise_adapter_repo          = "${local.ecr_pfad}spiegel/nexus-v2/schema-pg-adapter"
  enterprise_adapter_pin_valid = !local.has_enterprise_db ? true : (
    try(local.enterprise_rds_adapter.rds.image.tag, null) != null &&
    can(regex("^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$", local.enterprise_rds_adapter.rds.image.tag)) &&
    try(local.enterprise_rds_adapter.rds.image.digest, null) != null &&
    can(regex("^sha256:[0-9a-f]{64}$", local.enterprise_rds_adapter.rds.image.digest)) &&
    local.enterprise_rds_adapter.rds.image.digest != "sha256:0000000000000000000000000000000000000000000000000000000000000000"
  )
  has_rule_store_db = local.has_core && try(local.spec.core.ruleStore, null) != null
  rule_store_ready  = local.has_rule_store_db && try(local.spec.core.ruleStore.ready, false)
  rule_store_repo   = "${local.ecr_pfad}spiegel/nexus-normen/rule-store-ddl"
  rule_store_pin_valid = !local.has_rule_store_db ? true : (
    try(local.spec.core.ruleStore.image.tag, null) != null &&
    can(regex("^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$", local.spec.core.ruleStore.image.tag)) &&
    try(local.spec.core.ruleStore.image.digest, null) != null &&
    can(regex("^sha256:[0-9a-f]{64}$", local.spec.core.ruleStore.image.digest)) &&
    local.spec.core.ruleStore.image.digest != "sha256:0000000000000000000000000000000000000000000000000000000000000000"
  )
  has_normen_component  = local.has_core && try(local.spec.components.normen, null) != null
  normen_ready          = local.has_normen_component && try(local.spec.components.normen.ready, false)
  normen_chart_repo     = "${local.ecr_pfad}spiegel/nexus-normen/charts/normen"
  normen_api_repo       = "${local.ecr_pfad}spiegel/nexus-normen/normen-api"
  normen_intake_repo    = "${local.ecr_pfad}spiegel/nexus-normen/normen-intake"
  normen_has_intake_img = local.has_normen_component && try(local.spec.components.normen.images.intake, null) != null
  normen_pin_valid = !local.has_normen_component ? true : (
    try(local.spec.components.normen.chart.version, null) != null &&
    can(regex("^(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)(-[0-9A-Za-z.-]+)?$", local.spec.components.normen.chart.version)) &&
    try(local.spec.components.normen.chart.digest, null) != null &&
    can(regex("^sha256:[0-9a-f]{64}$", local.spec.components.normen.chart.digest)) &&
    local.spec.components.normen.chart.digest != "sha256:0000000000000000000000000000000000000000000000000000000000000000" &&
    try(local.spec.components.normen.images.api.tag, null) != null &&
    can(regex("^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$", local.spec.components.normen.images.api.tag)) &&
    try(local.spec.components.normen.images.api.digest, null) != null &&
    can(regex("^sha256:[0-9a-f]{64}$", local.spec.components.normen.images.api.digest)) &&
    local.spec.components.normen.images.api.digest != "sha256:0000000000000000000000000000000000000000000000000000000000000000" &&
    (!local.normen_has_intake_img || (
      try(local.spec.components.normen.images.intake.tag, null) != null &&
      can(regex("^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$", local.spec.components.normen.images.intake.tag)) &&
      try(local.spec.components.normen.images.intake.digest, null) != null &&
      can(regex("^sha256:[0-9a-f]{64}$", local.spec.components.normen.images.intake.digest)) &&
      local.spec.components.normen.images.intake.digest != "sha256:0000000000000000000000000000000000000000000000000000000000000000"
    ))
  )
  has_pgbouncer            = local.has_core && try(local.spec.core.pgbouncer.enabled, false)
  has_enterprise_pgbouncer = local.has_pgbouncer && local.enterprise_rds_use_pgbouncer && local.layer_supports_adapter_pgbouncer
  has_rule_store_pgbouncer = local.has_pgbouncer && local.has_rule_store_db
  has_journal_pgbouncer    = local.has_pgbouncer && try(local.spec.core.pgbouncer.journalSessionPool, false)
  kernel_pin_valid = !local.has_core ? true : (
    can(regex("^[0-9a-f]{40}$", local.kernel_chart.commit)) &&
    can(regex("^(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)(-[0-9A-Za-z.-]+)?$", local.kernel_chart.version)) &&
    can(regex("^sha256:[0-9a-f]{64}$", local.kernel_chart.digest)) &&
    can(regex("^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$", local.kernel_image.tag)) &&
    can(regex("^sha256:[0-9a-f]{64}$", local.kernel_image.digest))
  )

  # Certificate: the public CA certificates of current CertificateRequest revisions (never reads a Secret).
  zertifikate = merge(
    { for k, v in {
      zentraleCa = { namespace = "zentrale", name = "forgejo-tls", feld = "ca" }
    } : k => v if local.standalone },
    { for k, v in {
      observabilityCa = { namespace = "observability", name = "mimir-tls", feld = "ca" }
    } : k => v if local.has_core },
    local.has_enterprise_pgbouncer ? {
      pgbouncerEnterpriseCa = { namespace = "adapter-${local.enterprise_rds_adapter.name}", name = "pgbouncer-enterprise-tls", feld = "ca" }
    } : {},
    local.has_rule_store_pgbouncer ? {
      pgbouncerRuleStoreCa = { namespace = "rule-store", name = "pgbouncer-rule-store-tls", feld = "ca" }
    } : {},
    local.has_journal_pgbouncer ? {
      pgbouncerJournalCa = { namespace = "core", name = "pgbouncer-journal-tls", feld = "ca" }
    } : {},
  )
}

# Only query aws_db_instance directly when a PITR-restored endpoint override (spec.datenbank.endpunkt) is set;
# otherwise read the address from infra/datenbank's remote state so make abbauen (which destroys infra/datenbank
# before infra/cell-addons) never fails with DBInstanceNotFound.
data "aws_db_instance" "zentrale" {
  count                  = local.kernel_ready && try(local.spec.datenbank.endpunkt, null) != null ? 1 : 0
  db_instance_identifier = local.spec.datenbank.endpunkt
}

data "terraform_remote_state" "datenbank" {
  count     = local.kernel_ready ? 1 : 0
  backend   = "s3"
  workspace = var.installation
  config    = { bucket = local.konto.spec.stateBucket.name, key = "datenbank.tfstate", workspace_key_prefix = "installations", region = local.spec.region }
}

data "aws_ecr_image" "kernel_chart" {
  count           = local.kernel_ready && local.kernel_pin_valid ? 1 : 0
  repository_name = local.kernel_chart_repo
  image_tag       = local.kernel_chart.version
}

data "aws_ecr_image" "kernel_image" {
  count           = local.kernel_ready && local.kernel_pin_valid ? 1 : 0
  repository_name = local.kernel_image_repo
  image_tag       = local.kernel_image.tag
}

data "aws_ecr_image" "enterprise_adapter" {
  count           = local.enterprise_rds_ready && local.enterprise_adapter_pin_valid ? 1 : 0
  repository_name = local.enterprise_adapter_repo
  image_tag       = local.enterprise_rds_adapter.rds.image.tag
}

data "aws_ecr_image" "rule_store" {
  count           = local.rule_store_ready && local.rule_store_pin_valid ? 1 : 0
  repository_name = local.rule_store_repo
  image_tag       = local.spec.core.ruleStore.image.tag
}

data "aws_ecr_image" "normen_chart" {
  count           = local.normen_ready && local.normen_pin_valid ? 1 : 0
  repository_name = local.normen_chart_repo
  image_tag       = local.spec.components.normen.chart.version
}

data "aws_ecr_image" "normen_api" {
  count           = local.normen_ready && local.normen_pin_valid ? 1 : 0
  repository_name = local.normen_api_repo
  image_tag       = local.spec.components.normen.images.api.tag
}

data "aws_ecr_image" "normen_intake" {
  count           = local.normen_ready && local.normen_pin_valid && local.normen_has_intake_img ? 1 : 0
  repository_name = local.normen_intake_repo
  image_tag       = local.spec.components.normen.images.intake.tag
}

data "kubernetes_resources" "normen_jwks_cm" {
  count          = local.normen_ready ? 1 : 0
  api_version    = "v1"
  kind           = "ConfigMap"
  namespace      = "rule-store"
  field_selector = "metadata.name=${coalesce(try(local.spec.components.normen.jwksConfigMapName, null), "normen-keycloak-jwks")}"
}

data "kubernetes_resources" "normen_writer_trust_cm" {
  count          = local.normen_ready && try(local.spec.components.normen.seed.enabled, false) ? 1 : 0
  api_version    = "v1"
  kind           = "ConfigMap"
  namespace      = "rule-store"
  field_selector = "metadata.name=${coalesce(try(local.spec.components.normen.seed.writerTrustKeysConfigMapName, null), "normen-writer-trust-keys")}"
}

data "kubernetes_resources" "normen_witness_att_cm" {
  count          = local.normen_ready && try(local.spec.components.normen.seed.enabled, false) && !try(local.spec.components.normen.seed.allowLocalWitness, false) && try(local.spec.components.normen.seed.witnessAttestationsConfigMapName, null) != null ? 1 : 0
  api_version    = "v1"
  kind           = "ConfigMap"
  namespace      = "rule-store"
  field_selector = "metadata.name=${local.spec.components.normen.seed.witnessAttestationsConfigMapName}"
}

data "kubernetes_resources" "normen_corpus_pvc" {
  count          = local.normen_ready && try(local.spec.components.normen.seed.enabled, false) && try(local.spec.components.normen.seed.corpusPvc, null) != null ? 1 : 0
  api_version    = "v1"
  kind           = "PersistentVolumeClaim"
  namespace      = "rule-store"
  field_selector = "metadata.name=${local.spec.components.normen.seed.corpusPvc}"
}

data "kubernetes_resources" "normen_intake_corpus_pvc" {
  count          = local.normen_ready && try(local.spec.components.normen.intake.enabled, false) && try(local.spec.components.normen.intake.corpusPvc, null) != null ? 1 : 0
  api_version    = "v1"
  kind           = "PersistentVolumeClaim"
  namespace      = "rule-store"
  field_selector = "metadata.name=${local.spec.components.normen.intake.corpusPvc}"
}

data "kubernetes_resources" "normen_governance_corpus_pvc" {
  count          = local.normen_ready && try(local.spec.components.normen.governance.enabled, false) && try(local.spec.components.normen.governance.corpusPvc, null) != null ? 1 : 0
  api_version    = "v1"
  kind           = "PersistentVolumeClaim"
  namespace      = "rule-store"
  field_selector = "metadata.name=${local.spec.components.normen.governance.corpusPvc}"
}

data "kubernetes_resources" "normen_governance_state_pvc" {
  count          = local.normen_ready && try(local.spec.components.normen.governance.enabled, false) && try(local.spec.components.normen.governance.statePvc, null) != null ? 1 : 0
  api_version    = "v1"
  kind           = "PersistentVolumeClaim"
  namespace      = "rule-store"
  field_selector = "metadata.name=${local.spec.components.normen.governance.statePvc}"
}

data "kubernetes_resources" "normen_governance_prover_tools_pvc" {
  count          = local.normen_ready && try(local.spec.components.normen.governance.enabled, false) && try(local.spec.components.normen.governance.proverTools.pvcName, null) != null ? 1 : 0
  api_version    = "v1"
  kind           = "PersistentVolumeClaim"
  namespace      = "rule-store"
  field_selector = "metadata.name=${local.spec.components.normen.governance.proverTools.pvcName}"
}

data "kubernetes_resources" "normen_ast_trust_cm" {
  count          = local.normen_ready && try(local.spec.components.normen.governance.enabled, false) ? 1 : 0
  api_version    = "v1"
  kind           = "ConfigMap"
  namespace      = "rule-store"
  field_selector = "metadata.name=${coalesce(try(local.spec.components.normen.governance.intakeAstTrustKeyConfigMapName, null), "normen-intake-ast-trust-key")}"
}

data "kubernetes_resources" "normen_enterprise_binding_cm" {
  count          = local.normen_ready && try(local.spec.components.normen.enterpriseBinding.configMapName, null) != null ? 1 : 0
  api_version    = "v1"
  kind           = "ConfigMap"
  namespace      = "rule-store"
  field_selector = "metadata.name=${local.spec.components.normen.enterpriseBinding.configMapName}"
}

data "kubernetes_resources" "enterprise_adapter_ns" {
  count          = local.has_enterprise_db ? 1 : 0
  api_version    = "v1"
  kind           = "Namespace"
  field_selector = "metadata.name=adapter-${local.enterprise_rds_adapter.name}"
}

data "kubernetes_resources" "enterprise_schema_cm" {
  count          = local.enterprise_rds_ready ? 1 : 0
  api_version    = "v1"
  kind           = "ConfigMap"
  namespace      = "adapter-${local.enterprise_rds_adapter.name}"
  field_selector = "metadata.name=${local.enterprise_rds_adapter.rds.schemaConfigMap}"
}

data "kubernetes_resources" "enterprise_catalog_cm" {
  count          = local.enterprise_rds_ready && local.enterprise_catalog_cm != null ? 1 : 0
  api_version    = "v1"
  kind           = "ConfigMap"
  namespace      = "adapter-${local.enterprise_rds_adapter.name}"
  field_selector = "metadata.name=${local.enterprise_catalog_cm}"
}

data "kubernetes_resources" "argocd_crd" {
  count          = local.standalone ? 1 : 0
  api_version    = "apiextensions.k8s.io/v1"
  kind           = "CustomResourceDefinition"
  field_selector = "metadata.name=applications.argoproj.io"
}

data "kubernetes_resources" "live_host_app" {
  count          = local.standalone && length(coalesce(try(data.kubernetes_resources.argocd_crd[0].objects, []), [])) == 1 ? 1 : 0
  api_version    = "argoproj.io/v1alpha1"
  kind           = "Application"
  namespace      = "argocd"
  field_selector = "metadata.name=host"
}

data "kubernetes_resources" "zertifikat" {
  for_each       = local.zertifikate
  api_version    = "cert-manager.io/v1"
  kind           = "Certificate"
  namespace      = each.value.namespace
  field_selector = "metadata.name=${each.value.name}"
}

data "kubernetes_resources" "anfragen" {
  for_each    = local.zertifikate
  api_version = "cert-manager.io/v1"
  kind        = "CertificateRequest"
  namespace   = each.value.namespace
}

locals {
  zertifikat = { for k, v in local.zertifikate : k => try(one(data.kubernetes_resources.zertifikat[k].objects), null) }
  # one() refuses two different certificates for one key.
  ca = { for k, v in local.zertifikate : k => one(distinct([for r in try(concat(data.kubernetes_resources.anfragen[k].objects), []) : trimspace(base64decode(r.status[v.feld]))
    if try(r.status[v.feld], null) != null && try(local.zertifikat[k].metadata.uid, null) != null
    && anytrue([for o in try(r.metadata.ownerReferences, []) : o.uid == local.zertifikat[k].metadata.uid])
  && try(r.metadata.annotations["cert-manager.io/certificate-revision"], "") == tostring(try(local.zertifikat[k].status.revision, ""))])) }

  cell_out         = one(data.terraform_remote_state.cell[*].outputs)
  forgejo_ca       = try(local.ca["zentraleCa"], null)
  observability_ca = try(local.ca["observabilityCa"], null)
  datenbank_out    = one(data.terraform_remote_state.datenbank[*].outputs)
  # Single local matching infra/zentrale/wurzel output declaration_repo_url; shared by AppProject sourceRepos and Application installation.
  declaration_repo_url = try(local.spec.git.declarationRepo, null) != null ? "https://forgejo.zentrale.svc.cluster.local:8444/${local.spec.git.declarationRepo}.git" : null
  # Each value of the chart's .Values.rueck: the id part of an ARN the installation's names give (regex refuses another
  # account or region), or an output of infra/cell; while one does not exist yet, the marker the chart's template
  # host.yaml leaves its file out for.
  kms = "^arn:aws:kms:${local.spec.region}:${local.spec.account}:key/([0-9a-f-]{36})$"
  rueck_base = local.standalone ? {
    ebsSchluessel              = regex(local.kms, local.cell_out.ebs_key_arn)[0]
    karpenterSicherheitsgruppe = local.cell_out.cluster.security_group_id
    karpenterSubnetz           = local.cell_out.karpenter_subnet_id
    zentraleCa                 = local.forgejo_ca
  } : {}
  enterprise_adapter_ns_objs = local.has_enterprise_db ? coalesce(try(data.kubernetes_resources.enterprise_adapter_ns[0].objects, []), []) : []
  enterprise_adapter_ns_ready = !local.has_enterprise_db || (
    length(local.enterprise_adapter_ns_objs) == 1 &&
    try(local.spec.workspaces.labelPrefix != null && local.enterprise_adapter_ns_objs[0].metadata.labels["${local.spec.workspaces.labelPrefix}/adapter-kind"] == "schema-pg-rds", false) &&
    try(local.enterprise_adapter_ns_objs[0].metadata.deletionTimestamp, null) == null &&
    try(local.enterprise_adapter_ns_objs[0].status.phase, "Active") == "Active"
  )
  enterprise_schema_data  = local.enterprise_rds_ready ? try(data.kubernetes_resources.enterprise_schema_cm[0].objects[0].data, {}) : {}
  enterprise_catalog_objs = local.enterprise_rds_ready && local.enterprise_catalog_cm != null ? try(data.kubernetes_resources.enterprise_catalog_cm[0].objects, []) : []
  enterprise_catalog_data = length(local.enterprise_catalog_objs) == 1 ? try(local.enterprise_catalog_objs[0].data, {}) : {}
  enterprise_catalog_keys = local.enterprise_catalog_cm == null ? [] : (
    local.enterprise_catalog_file != null ? [local.enterprise_catalog_file] : sort(keys(local.enterprise_catalog_data))
  )
  enterprise_schema_present = local.enterprise_rds_ready && contains(keys(local.enterprise_schema_data), local.enterprise_schema_file) && try(length(trimspace(local.enterprise_schema_data[local.enterprise_schema_file])) > 0, false)
  # Durable live high-water mark for spec.core.generation (Issue #175): read whenever Argo CD CRDs exist on the cluster
  # (even if kernelReady is toggled) and refuses lowering, removing, or skipping generations once set on live Application/argocd/host.
  live_host_app_objs      = length(data.kubernetes_resources.live_host_app) == 1 ? coalesce(try(data.kubernetes_resources.live_host_app[0].objects, []), []) : []
  live_host_app_present   = length(local.live_host_app_objs) == 1
  live_host_app_vals_ok   = !local.live_host_app_present || try(can(keys(yamldecode(local.live_host_app_objs[0].spec.source.helm.values))), false)
  live_host_app_vals      = local.live_host_app_present && local.live_host_app_vals_ok ? yamldecode(local.live_host_app_objs[0].spec.source.helm.values) : null
  live_host_generation    = try(local.live_host_app_vals.spec.core.generation, null)
  live_host_gen_valid     = local.live_host_generation == null || local.live_host_generation == "" || (try(local.live_host_generation == tostring(local.live_host_generation), false) && can(regex("^gen-[0-9]{4}$", local.live_host_generation)) && local.live_host_generation != "gen-0000")
  live_host_gen_ordinal   = (local.live_host_generation != null && local.live_host_generation != "" && local.live_host_gen_valid) ? tonumber(substr(local.live_host_generation, 4, 4)) : 0
  target_core_gen_ordinal = local.has_core_generation && local.core_generation_valid ? tonumber(substr(local.spec.core.generation, 4, 4)) : 0
  core_generation_monotonic = (
    local.live_host_gen_ordinal == 0
    ? (!local.has_core_generation || local.target_core_gen_ordinal == 1)
    : (local.has_core_generation && (local.target_core_gen_ordinal == local.live_host_gen_ordinal || local.target_core_gen_ordinal == local.live_host_gen_ordinal + 1))
  )
  enterprise_catalogs_present = !local.enterprise_rds_ready || local.enterprise_catalog_cm == null || (
    length(local.enterprise_catalog_objs) == 1 && (
      local.enterprise_catalog_file != null
      ? (contains(keys(local.enterprise_catalog_data), local.enterprise_catalog_file) && try(length(trimspace(local.enterprise_catalog_data[local.enterprise_catalog_file])) > 0, false))
      : (length(local.enterprise_catalog_keys) > 0 && alltrue([for f in local.enterprise_catalog_keys : try(length(trimspace(local.enterprise_catalog_data[f])) > 0, false)]))
    )
  )
  enterprise_bundle_digest = local.enterprise_schema_present && local.enterprise_catalogs_present ? (
    "sha256:${sha256(jsonencode({
      schemaFile   = local.enterprise_schema_file
      schemaSha256 = sha256(local.enterprise_schema_data[local.enterprise_schema_file])
      catalogs = [for f in local.enterprise_catalog_keys : {
        file   = f
        sha256 = sha256(local.enterprise_catalog_data[f])
      }]
    }))}"
  ) : null
  rds_host = local.kernel_ready ? (try(local.spec.datenbank.endpunkt, null) != null ? data.aws_db_instance.zentrale[0].address : try(local.datenbank_out.database.address, null)) : null
  rueck_core = local.has_core ? merge(
    {
      observabilityCa      = local.observability_ca
      rdsCa                = file("${path.module}/../datenbank/rds-ca/${local.spec.region}-bundle.pem")
      s3Ca                 = file("${path.module}/../datenbank/s3-ca/amazon-roots.pem")
      rdsHost              = local.rds_host
      kernBlobsBucket      = local.kernel_ready ? try(local.datenbank_out.kern_blobs.bucket, null) : null
      kernBlobsEndpoint    = local.kernel_ready ? try(local.datenbank_out.kern_blobs.endpoint, null) : null
      kernBlobsRegion      = local.kernel_ready ? try(local.datenbank_out.kern_blobs.region, null) : null
      kernSignerRegion     = local.kernel_ready ? try(local.datenbank_out.kern_signer.region, null) : null
      kernSignerServiceKey = local.kernel_ready ? try(local.datenbank_out.kern_signer.key_arn, null) : null
      kernSignerPublicKey  = local.kernel_ready ? try(local.datenbank_out.kern_signer.public_key_hex, null) : null
    },
    local.has_enterprise_pgbouncer ? { pgbouncerEnterpriseCa = try(local.ca["pgbouncerEnterpriseCa"], null) } : {},
    local.has_rule_store_pgbouncer ? { pgbouncerRuleStoreCa = try(local.ca["pgbouncerRuleStoreCa"], null) } : {},
    local.has_journal_pgbouncer ? { pgbouncerJournalCa = try(local.ca["pgbouncerJournalCa"], null) } : {},
    local.enterprise_bundle_digest != null ? { enterpriseBundleDigest = local.enterprise_bundle_digest } : {},
    local.authority_store_ready ? {
      kernAuthorityLedgerPrefix       = try(local.datenbank_out.kern_authority_store.ledger_prefix, null)
      kernAuthorityIdentityLinkPrefix = try(local.datenbank_out.kern_authority_store.identity_link_prefix, null)
      kernAuthorityDekBucket          = try(local.datenbank_out.kern_authority_store.dek_bucket, null)
      kernAuthorityDekEndpoint        = try(local.datenbank_out.kern_authority_store.dek_endpoint, null)
      kernAuthorityDekRegion          = try(local.datenbank_out.kern_authority_store.dek_region, null)
      kernAuthorityDekPrefix          = try(local.datenbank_out.kern_authority_store.dek_prefix, null)
      kernAuthorityDekKmsKeyArn       = try(local.datenbank_out.kern_authority_store.dek_kms_key_arn, null)
      kernAuthorityDekPurpose         = try(local.datenbank_out.kern_authority_store.dek_encryption_context_purpose, null)
      kernAuthorityDekInstallation    = try(local.datenbank_out.kern_authority_store.dek_encryption_context_installation, null)
    } : {},
  ) : {}
  rueck = { for k, v in merge(local.rueck_base, local.rueck_core) : k => coalesce(v, "<<rueck:${k}>>") }

  # Argo CD's access to the registry without a static key: a 12 h token for the role of this namespace
  # (infra/external-secrets, input ecr), written into one credential template per repository prefix.
  generator = { apiVersion = "generators.external-secrets.io/v1alpha1", kind = "ECRAuthorizationToken", name = "ecr" }
  registry_objects = concat([
    {
      apiVersion                   = "v1"
      kind                         = "ServiceAccount"
      metadata                     = { name = "external-secrets", namespace = "argocd", annotations = { "eks.amazonaws.com/role-arn" = "arn:aws:iam::${local.spec.account}:role/${var.installation}-eso-argocd" } }
      automountServiceAccountToken = false
    },
    {
      # The operator may request a token for this one ServiceAccount (rbac.serviceAccountTokenCreate is off in its chart).
      apiVersion = "rbac.authorization.k8s.io/v1"
      kind       = "Role"
      metadata   = { name = "external-secrets-token", namespace = "argocd" }
      rules      = [{ apiGroups = [""], resources = ["serviceaccounts/token"], resourceNames = ["external-secrets"], verbs = ["create"] }]
    },
    {
      apiVersion = "rbac.authorization.k8s.io/v1"
      kind       = "RoleBinding"
      metadata   = { name = "external-secrets-token", namespace = "argocd" }
      roleRef    = { apiGroup = "rbac.authorization.k8s.io", kind = "Role", name = "external-secrets-token" }
      subjects   = [{ kind = "ServiceAccount", name = "external-secrets", namespace = "external-secrets" }]
    },
    {
      apiVersion = local.generator.apiVersion
      kind       = local.generator.kind
      metadata   = { name = local.generator.name, namespace = "argocd" }
      spec       = { region = local.spec.region, auth = { jwt = { serviceAccountRef = { name = "external-secrets" } } } }
    },
    ], [for name, url in { spiegel = local.registry, paket = local.paket } : {
      # Credential template for every source under this prefix; the value exists only in the Secret ESO writes.
      apiVersion = "external-secrets.io/v1"
      kind       = "ExternalSecret"
      metadata   = { name = "${name}-repo-creds", namespace = "argocd" }
      spec = {
        # Half the token's lifetime (proposal).
        refreshInterval = "6h"
        target = {
          name           = "${name}-repo-creds"
          creationPolicy = "Owner"
          deletionPolicy = "Retain"
          template = {
            metadata = { labels = { "argocd.argoproj.io/secret-type" = "repo-creds" } }
            data     = { type = "oci", url = "oci://${url}", username = "{{ .username }}", password = "{{ .password }}" }
          }
        }
        dataFrom = [{ sourceRef = { generatorRef = local.generator } }]
      }
  }])

  # Every object syncs with the rights of rechte.json. Self-heal reverts drift. A file leaving the chart must never delete a
  # CRD or namespace with its data, so Prune=false is the default of every object; prune only opens the path for an object
  # that opts in by annotation. Never drop Prune=false here.
  sync = {
    automated   = { prune = true, selfHeal = true }
    syncOptions = ["ServerSideApply=true", "Prune=false"]
    retry       = { limit = 5, backoff = { duration = "30s", factor = 2, maxDuration = "10m" } }
  }
  in_cluster = "https://kubernetes.default.svc"
}

# The digest the registry holds under each chart's version; make spiegel pushes it.
data "aws_ecr_image" "paket" {
  for_each        = { for name, p in local.pakete : name => p if local.standalone && local.pin_gueltig[name] }
  repository_name = local.paket_repository[each.key]
  image_tag       = each.value.pin.version
}

resource "helm_release" "argocd_registry" {
  count     = local.standalone ? 1 : 0
  name      = "argocd-registry"
  namespace = kubernetes_namespace_v1.argocd.metadata[0].name
  chart     = "${path.module}/objects"
  values    = [yamlencode({ objects = local.registry_objects })]

  depends_on = [helm_release.external_secrets]
}

# Argo CD Core has no API server, which is what creates the default project elsewhere. A release of its own, so it comes in
# the same apply as Argo CD's CRDs and goes after the Application host.
resource "helm_release" "project" {
  count     = local.standalone ? 1 : 0
  name      = "project"
  namespace = kubernetes_namespace_v1.argocd.metadata[0].name
  chart     = "${path.module}/objects"
  values = [yamlencode({ objects = [{
    apiVersion = "argoproj.io/v1alpha1"
    kind       = "AppProject"
    metadata   = { name = "default", namespace = "argocd", labels = local.labels }
    spec = {
      # This repository's two charts, the charts the host chart's Applications pull by digest from the mirror, and (for an
      # installation with spec.git) the workspace layer's installation chart and declaration repository; this cluster only.
      sourceRepos = concat(
        [for name, _ in local.pakete : "oci://${local.paket}/${name}"],
        [for chart in local.rights.ociCharts : "oci://${local.registry}/${chart}"],
        local.declaration_repo_url != null ? [
          "oci://${local.registry}/nexus-workspaces/charts/installation",
          local.declaration_repo_url,
        ] : [],
        local.has_core ? [
          "oci://${local.registry}/nexus-v2/charts/nexus-kernel",
        ] : [],
        local.has_normen_component ? [
          "oci://${local.registry}/nexus-normen/charts/normen",
        ] : [],
      )
      destinations               = [{ server = local.in_cluster, namespace = "*" }]
      clusterResourceWhitelist   = local.rights.clusterResourceWhitelist
      namespaceResourceWhitelist = local.rights.namespaceResourceWhitelist
    }
  }] })]

  depends_on = [helm_release.argocd]
}

# The Application host: its own release, so a destroy of this root removes it first and its finalizer has Argo CD delete
# every object it synced while the operators still run. A Helm release of a one-template chart, not kubernetes_manifest:
# that provider needs the CRD at plan, which arrives in this same apply.
resource "helm_release" "host" {
  count     = local.standalone ? 1 : 0
  name      = "host"
  namespace = kubernetes_namespace_v1.argocd.metadata[0].name
  chart     = "${path.module}/objects"
  values = [yamlencode({ objects = [{
    apiVersion = "argoproj.io/v1alpha1"
    kind       = "Application"
    metadata = {
      name      = "host"
      namespace = "argocd"
      labels    = local.labels
      # Only an installation with an end cascades: there the controller may delete what it synced (controller_rules in main.tf).
      # A permanent one never deletes the Application (prevent_destroy below); without the finalizer a removal by hand leaves
      # the synced objects in place instead of waiting on a cascade the controller has no rights for.
      finalizers = local.wegwerf ? ["resources-finalizer.argocd.argoproj.io"] : []
    }
    spec = {
      project = "default"
      source = {
        repoURL = "oci://${local.paket}/host-chart"
        # By digest: the tag is only what make spiegel pushed it under, the digest is what the precondition checked.
        targetRevision = try(local.host_chart.digest, "")
        path           = "."
        helm           = { releaseName = "host", values = yamlencode(merge(local.manifest, { derived = local.derived, rueck = local.rueck })) }
      }
      destination = { server = local.in_cluster }
      # Applies only what differs (Argo CD selective sync): on a wake that is NodePool shared, so no admission webhook of an
      # unchanged object in an earlier wave can hold it back while its pod still waits for room (docs/SPEC.md 7.1).
      syncPolicy = merge(local.sync, { syncOptions = concat(local.sync.syncOptions, ["ApplyOutOfSyncOnly=true"]) })
    }
  }] })]

  # Argo CD deletes the synced objects before the finalizer goes; the uninstall waits for that up to this long: ten minutes
  # for a running sync to time out (controller.sync.timeout.seconds in main.tf), the rest for the cascade.
  wait    = true
  timeout = 1800

  lifecycle {
    # Never goes with a plan of a permanent installation; the unit lifts it only for one with an end (terragrunt.hcl).
    prevent_destroy = true
    precondition {
      condition     = alltrue(values(local.pin_gueltig))
      error_message = "The installation manifest must name spec.host.chart and spec.host.observability, each with version (x.y.z) and digest (sha256:<64 hex>); make spiegel prints the digests."
    }
    precondition {
      condition     = alltrue([for name, p in local.pakete : try(data.aws_ecr_image.paket[name].image_digest == p.pin.digest, false)])
      error_message = "spec.host.chart.digest or spec.host.observability.digest of the installation manifest is not the digest the registry holds under paket/host-chart or paket/observability at that version. Run make spiegel and copy the digests it prints into the manifest, or raise the chart's version."
    }
    precondition {
      condition     = !local.has_core || local.declaration_repo_url != null
      error_message = "spec.core requires spec.git.declarationRepo so AppProject/default and Application/kernel can read the declaration repository."
    }
    precondition {
      condition     = !local.has_core || try(local.kernel_chart.commit == local.kernel_pin_commit, false)
      error_message = "spec.core.kernelChart.commit must equal infra/host/chart/ci/kernel-contract/PIN.json commit so the deployed nexus-kernel chart matches the pinned contract."
    }
    precondition {
      condition     = !local.has_core || try(local.kernel_chart.version == local.kernel_pin_version, false)
      error_message = "spec.core.kernelChart.version must equal infra/host/chart/ci/kernel-contract/Chart.yaml.pinned version so the deployed nexus-kernel chart matches the pinned contract."
    }
    precondition {
      condition     = !local.has_core || try(local.kernel_image.tag == local.kernel_pin_image_tag, false)
      error_message = "spec.core.kernelImage.tag must equal <Chart.yaml.pinned version>-<first 7 hex of PIN.json commit> so the deployed kernel image matches the pinned contract."
    }
    precondition {
      condition     = !local.has_core || try(local.kernel_image.digest == local.kernel_pin_image_digest, false)
      error_message = "spec.core.kernelImage.digest must equal infra/host/chart/ci/kernel-contract/PIN.json imageDigest so the deployed kernel image matches the pinned contract."
    }
    precondition {
      condition     = local.layer_contract_apps_pin_valid
      error_message = "infra/host/chart/ci/layer-contract/templates/applications.yaml SHA-256 does not match PIN.json; pinned layer contract integrity failed."
    }
    precondition {
      condition     = !local.has_eintritt_mcp || local.layer_contract_supports_mcp
      error_message = "spec.eintritt.mcp is refused until infra/host/chart/ci/layer-contract/templates/applications.yaml renders allow-app-mcp-ingress and allow-entry-mcp-backend."
    }
    precondition {
      condition     = local.layer_pin_key_authority_type_valid
      error_message = "infra/host/chart/ci/layer-contract/PIN.json controllerKeyAuthority must be a boolean when present (Issue #187)."
    }
    precondition {
      condition     = !local.core_has_key_authority || local.layer_supports_key_authority
      error_message = "spec.core.keyList 'key-authority' keys are refused until infra/host/chart/ci/layer-contract/PIN.json matches infra/installation/schema/PIN.json commit and sets controllerKeyAuthority: true (requires KeyAuthority-aware workspace-controller; Issue #187)."
    }
    precondition {
      condition     = !local.kernel_ready || (local.kernel_pin_valid && try(data.aws_ecr_image.kernel_chart[0].image_digest == local.kernel_chart.digest, false) && try(data.aws_ecr_image.kernel_image[0].image_digest == local.kernel_image.digest, false))
      error_message = "spec.core.kernelReady is true, but spec.core.kernelChart.digest or spec.core.kernelImage.digest does not match ECR under spiegel/nexus-v2/{charts/nexus-kernel,kernel-node}."
    }
    precondition {
      condition     = local.core_adapters_list_valid
      error_message = "spec.core.adapters must be a list when present."
    }
    precondition {
      condition     = local.core_schedulers_list_valid
      error_message = "spec.core.schedulers must be a list of objects with non-empty string name and optional lifecycle (active or disabled)."
    }
    precondition {
      condition     = !local.has_schedulers_slot || local.layer_supports_core_schedulers
      error_message = "spec.core.schedulers / spec.core.schedulerChart is refused until infra/installation/schema/installation.schema.json defines installation.core.schedulers and installation.core.schedulerRuntime."
    }
    precondition {
      condition     = !local.has_scheduler_project_or_read || local.layer_supports_scheduler_project_caps
      error_message = "spec.core.schedulers[].{readBindings,projectCapabilities} is refused until infra/installation/schema/installation.schema.json defines $defs.coreScheduler.properties.{readBindings,projectCapabilities}."
    }
    precondition {
      condition     = !local.has_active_schedulers || local.kernel_supports_installation_authority
      error_message = "active spec.core.schedulers is refused until infra/host/chart/ci/kernel-contract/values.schema.json defines top-level installationAuthority."
    }
    precondition {
      condition     = local.kernel_schema_pin_valid
      error_message = "infra/host/chart/ci/kernel-contract/values.schema.json SHA-256 does not match PIN.json files[\"values.schema.json\"]; pinned kernel contract integrity failed."
    }
    precondition {
      condition     = local.kernel_clock_mode_schema_consistent
      error_message = "infra/host/chart/ci/kernel-contract/values.schema.json defines a partial or non-object installation.typ / installation.clockMode contract (refused fail-closed)."
    }
    precondition {
      condition     = local.core_sim_mode_valid
      error_message = "spec.core.simMode must be a boolean and is forbidden (must not be true) when spec.typ is 'prod' (C11)."
    }
    precondition {
      condition     = local.core_operator_calls_list_valid
      error_message = "spec.core.operatorCalls must be a list of objects with non-empty string call when present."
    }
    precondition {
      condition     = !local.core_sim_mode || local.kernel_supports_clock_mode
      error_message = "spec.core.simMode: true is refused until infra/host/chart/ci/kernel-contract/values.schema.json defines installation.typ and installation.clockMode."
    }
    precondition {
      condition     = !local.core_has_sim_clock_call || (local.core_sim_mode && local.kernel_supports_clock_mode)
      error_message = "spec.core.operatorCalls (sim-clock) requires spec.core.simMode: true on a non-prod installation (bau or exp) and a pinned nexus-kernel schema defining installation.typ and installation.clockMode."
    }
    precondition {
      condition     = local.nonprod_block_valid
      error_message = "spec.nonprod is forbidden on spec.typ: prod (or non-bau/exp / disposable rebuilds), accepts only boolean allowCellReset, and requires spec.datenklasse: synthetisch whenever allowCellReset is true (Issue #175)."
    }
    precondition {
      condition     = local.shop_provenance_valid
      error_message = "spec.shopProvenance is forbidden on disposable rebuilds (wiederaufbauVon), requires valid bookingId/sku/seatLimit (prod-s <= 100, exp/prod-m <= 500), binds dk-nexus-tenant-exp to typ: exp + datenklasse: synthetisch + finite calendar lebensdauer within [today_utc, today_utc + 186d] without expPromotionHolds, binds dk-nexus-tenant-prod-{s,m} to typ: prod + lebensdauer: dauerhaft + C11 simMode absent/false, and requires 4 case-insensitively distinct ASCII expPromotionHolds IDs (<= 128 chars) without deemed-consent/deadline/timeout/auto-approval tokens on betriebsrat (Issue #201)."
    }
    precondition {
      condition     = local.core_generation_valid
      error_message = "spec.core.generation must match ^gen-[0-9]{4}$ (excluding gen-0000) and is strictly restricted to non-prod (bau/exp) standalone installations with spec.datenklasse: synthetisch (Issue #175)."
    }
    precondition {
      condition     = local.kernel_generation_contract_consistent
      error_message = "infra/host/chart/ci/kernel-contract/PIN.json kernelGeneration flag and values.schema.json properties.installation.generation disagree or define a non-object schema (refused fail-closed; Issue #175)."
    }
    precondition {
      condition     = !local.has_core_generation || local.kernel_supports_generation
      error_message = "spec.core.generation is refused until infra/host/chart/ci/kernel-contract/PIN.json sets kernelGeneration: true and values.schema.json defines installation.generation (Issue #175)."
    }
    precondition {
      condition     = !local.core_has_forge_oidc || local.kernel_supports_forge_oidc
      error_message = "spec.core.forge.oidc is refused until infra/host/chart/ci/kernel-contract/values.schema.json defines forge.oidc.{clientId,scope,tokenEndpoint} (D-10, Issue #188)."
    }
    precondition {
      condition     = !local.core_has_forge_oidc || local.zentrale_supports_forge_oidc
      error_message = "spec.core.forge.oidc is refused until infra/zentrale/values.yaml pins Forgejo >= 17.0.1 and sets forgejoOidcBearerSupported: true (D-10, Issue #188)."
    }
    precondition {
      condition     = local.core_subject_hmac_ver_valid && local.core_subject_hmac_prev_valid
      error_message = "spec.core.subjectHmacKeyVersion must be an integer in 1..9007199254740991 and spec.core.subjectHmacPreviousKeyVersions must be 0..=16 unique integers strictly less than subjectHmacKeyVersion (D-11, Issue #188)."
    }
    precondition {
      condition     = local.live_host_app_vals_ok && local.live_host_gen_valid && local.core_generation_monotonic
      error_message = "spec.core.generation must progress monotonically in single steps (unset -> gen-0001 -> gen-0002 -> ...) and cannot be lowered or removed once set on live Application/argocd/host (Issue #175)."
    }
    precondition {
      condition     = !local.has_enterprise_db || local.installation_ready
      error_message = "kind: schema-pg-rds requires spec.workspaces.installationReady: true because Namespace/adapter-<name> is owned solely by charts/adapter under Application/installation; defer kind: schema-pg-rds to Day-2 after Pass 2."
    }
    precondition {
      condition     = local.enterprise_adapter_ns_ready
      error_message = "kind: schema-pg-rds requires active Namespace/adapter-<name> labeled <labelPrefix>/adapter-kind=schema-pg-rds to exist before Application/host syncs Wave-0 ESO/CA objects (declare kind: schema-pg-rds from birth so A9 adapter-kind immutability is never violated, render and merge installation.yaml via TG_FILTER=./infra/installation make ausrollen alongside adapters/<name>/{adapter.yaml,binding.json,keys.json}, wait for charts/adapter under Application/installation to create Namespace/adapter-<name>, then run full make ausrollen)."
    }
    precondition {
      condition     = !local.has_enterprise_db || local.layer_supports_schema_pg_rds
      error_message = "kind: schema-pg-rds is refused until infra/installation/schema/installation.schema.json admits schema-pg-rds alongside charts/adapter 0.2.0+, A9 admission policies, and ResourceQuota."
    }
    precondition {
      condition     = local.enterprise_adapter_chart_pin_valid
      error_message = "spec.core.adapterChart.version must be >= 0.2.0 and end with -<first 7 hex of the PIN.json commit> whenever spec.core.adapters declares kind: schema-pg-rds so charts/adapter supports the RDS runtime profile."
    }
    precondition {
      condition     = !local.enterprise_rds_ready || local.kernel_ready
      error_message = "spec.core.adapters[].rds.ready is true, but spec.core.kernelReady must also be true so RDS endpoint outputs are populated."
    }
    precondition {
      condition     = !local.enterprise_rds_ready || (local.enterprise_adapter_pin_valid && try(data.aws_ecr_image.enterprise_adapter[0].image_digest == local.enterprise_rds_adapter.rds.image.digest, false))
      error_message = "spec.core.adapters[].rds.ready is true, but rds.image.digest does not match ECR under spiegel/nexus-v2/schema-pg-adapter."
    }
    precondition {
      condition     = !local.enterprise_rds_ready || (try(local.datenbank_out.enterprise_database.database == "enterprise", false) && try(local.datenbank_out.enterprise_database.adapter_name == local.enterprise_rds_adapter.name, false))
      error_message = "spec.core.adapters[].rds.ready is true, but infra/datenbank output enterprise_database is missing or targets a different adapter; apply infra/datenbank and infra/zentrale/wurzel first."
    }
    precondition {
      condition     = !local.enterprise_rds_use_pgbouncer || local.layer_supports_adapter_pgbouncer
      error_message = "spec.core.adapters[].rds.usePgBouncer: true is refused until the pinned workspace-layer A9 admission policy admits pgbouncer-enterprise in adapter-<name> (Issue #137)."
    }
    precondition {
      condition     = !(local.has_enterprise_db && local.enterprise_catalog_cm != null && local.enterprise_catalog_file == null) || local.enterprise_catalog_cm != local.enterprise_rds_adapter.rds.schemaConfigMap
      error_message = "spec.core.adapters[].rds.catalogConfigMap must differ from rds.schemaConfigMap in directory sync-bundles mode so wave-2 catalog-sync never reads schema-bundle.json as an orphan dataset."
    }
    precondition {
      condition     = !(local.has_enterprise_db && local.enterprise_catalog_cm != null && local.enterprise_catalog_file == null) || (local.adapter_supports_sync_bundles && endswith(try(local.enterprise_rds_adapter.rds.image.tag, ""), "-${substr(local.kernel_pin_commit, 0, 7)}"))
      error_message = "spec.core.adapters[].rds directory sync-bundles mode (catalogConfigMap without catalogFile) is refused until kernel-contract/PIN.json pins a sync-bundles-capable schema-pg-adapter image and rds.image.tag ends with -<PIN commit[:7]> (set rds.catalogFile explicitly for legacy single-file catalog-sync; Issue #174)."
    }
    precondition {
      condition     = !local.enterprise_rds_ready || local.enterprise_schema_present
      error_message = "spec.core.adapters[].rds.ready is true, but ConfigMap adapter-<name>/<schemaConfigMap> or its non-empty <schemaFile> entry is missing; stage the compiled schema bundle ConfigMap before enabling rds.ready."
    }
    precondition {
      condition     = !(local.enterprise_rds_ready && local.enterprise_catalog_cm != null) || local.enterprise_catalogs_present
      error_message = "spec.core.adapters[].rds.ready is true with catalogConfigMap, but ConfigMap adapter-<name>/<catalogConfigMap> is missing, empty, or holds an empty entry (or lacks legacy catalogFile when set); stage the compiled catalog/declarativeSync JSON bundles before enabling rds.ready (or omit catalogConfigMap on 0-dataset fixtures)."
    }
    precondition {
      condition     = !local.rule_store_ready || local.kernel_ready
      error_message = "spec.core.ruleStore.ready is true, but spec.core.kernelReady must also be true so RDS endpoint outputs are populated."
    }
    precondition {
      condition     = !local.rule_store_ready || (local.rule_store_pin_valid && try(data.aws_ecr_image.rule_store[0].image_digest == local.spec.core.ruleStore.image.digest, false))
      error_message = "spec.core.ruleStore.ready is true, but spec.core.ruleStore.image.digest does not match ECR under spiegel/nexus-normen/rule-store-ddl."
    }
    precondition {
      condition     = !local.rule_store_ready || try(local.datenbank_out.rule_store_database.database == "rule_store", false)
      error_message = "spec.core.ruleStore.ready is true, but infra/datenbank output rule_store_database is missing; apply infra/datenbank and infra/zentrale/wurzel first."
    }
    precondition {
      condition     = !local.normen_ready || (local.rule_store_ready && local.has_rule_store_pgbouncer)
      error_message = "spec.components.normen.ready is true, but spec.core.ruleStore.ready and spec.core.pgbouncer.enabled must both be true first."
    }
    precondition {
      condition     = !local.normen_ready || try(local.ca["pgbouncerRuleStoreCa"], null) != null
      error_message = "spec.components.normen.ready is true, but rule-store/pgbouncer-rule-store-tls CA has not been harvested yet; run PgBouncer Pass 1 apply first."
    }
    precondition {
      condition     = !local.normen_ready || (local.normen_pin_valid && try(data.aws_ecr_image.normen_chart[0].image_digest == local.spec.components.normen.chart.digest, false))
      error_message = "spec.components.normen.ready is true, but spec.components.normen.chart.digest does not match ECR under spiegel/nexus-normen/charts/normen."
    }
    precondition {
      condition     = !local.normen_ready || (local.normen_pin_valid && try(data.aws_ecr_image.normen_api[0].image_digest == local.spec.components.normen.images.api.digest, false))
      error_message = "spec.components.normen.ready is true, but spec.components.normen.images.api.digest does not match ECR under spiegel/nexus-normen/normen-api."
    }
    precondition {
      condition     = !(local.normen_ready && local.normen_has_intake_img) || (local.normen_pin_valid && try(data.aws_ecr_image.normen_intake[0].image_digest == local.spec.components.normen.images.intake.digest, false))
      error_message = "spec.components.normen.ready is true with images.intake, but spec.components.normen.images.intake.digest does not match ECR under spiegel/nexus-normen/normen-intake."
    }
    precondition {
      condition     = !local.normen_ready || (local.layer_supports_host_services && local.installation_emits_host_services)
      error_message = "spec.components.normen.ready is true, but the pinned workspace layer + infra/installation do not yet wire core.hostServices (vCluster workspace/normen-api DNS) and D19 stream-<stream>-host-normen-api audience exchange."
    }
    precondition {
      condition     = !local.normen_ready || contains(keys(try(data.kubernetes_resources.normen_jwks_cm[0].objects[0].data, {})), coalesce(try(local.spec.components.normen.jwksConfigMapKey, null), "jwks.json"))
      error_message = "spec.components.normen.ready is true, but ConfigMap rule-store/<jwksConfigMapName> or its <jwksConfigMapKey> entry is missing; stage Keycloak OIDC JWKS before enabling normen."
    }
    precondition {
      condition     = !(local.normen_ready && try(local.spec.components.normen.seed.enabled, false)) || contains(keys(try(data.kubernetes_resources.normen_writer_trust_cm[0].objects[0].data, {})), "writer-trust-keys.json")
      error_message = "spec.components.normen.seed.enabled is true, but ConfigMap rule-store/<writerTrustKeysConfigMapName> or its writer-trust-keys.json entry is missing; stage writer trust keys before enabling normen-seed."
    }
    precondition {
      condition     = !(local.normen_ready && try(local.spec.components.normen.seed.enabled, false) && !try(local.spec.components.normen.seed.allowLocalWitness, false)) || contains(keys(try(data.kubernetes_resources.normen_witness_att_cm[0].objects[0].data, {})), "witness-attestations.json")
      error_message = "spec.components.normen.seed.enabled is true with allowLocalWitness=false, but ConfigMap rule-store/<witnessAttestationsConfigMapName> or its witness-attestations.json entry is missing; stage external witness attestations before enabling normen-seed."
    }
    precondition {
      condition     = !(local.normen_ready && try(local.spec.components.normen.seed.enabled, false) && try(local.spec.components.normen.seed.corpusPvc, null) != null) || length(try(data.kubernetes_resources.normen_corpus_pvc[0].objects, [])) == 1
      error_message = "spec.components.normen.seed.corpusPvc is set, but PersistentVolumeClaim rule-store/<corpusPvc> is missing; stage the signed corpus PVC before enabling normen-seed."
    }
    precondition {
      condition     = !(local.normen_ready && try(local.spec.components.normen.intake.enabled, false) && try(local.spec.components.normen.intake.corpusPvc, null) != null) || length(try(data.kubernetes_resources.normen_intake_corpus_pvc[0].objects, [])) == 1
      error_message = "spec.components.normen.intake.corpusPvc is set, but PersistentVolumeClaim rule-store/<intake.corpusPvc> is missing."
    }
    precondition {
      condition     = !(local.normen_ready && try(local.spec.components.normen.governance.enabled, false) && try(local.spec.components.normen.governance.corpusPvc, null) != null) || length(try(data.kubernetes_resources.normen_governance_corpus_pvc[0].objects, [])) == 1
      error_message = "spec.components.normen.governance.corpusPvc is set, but PersistentVolumeClaim rule-store/<governance.corpusPvc> is missing."
    }
    precondition {
      condition     = !(local.normen_ready && try(local.spec.components.normen.governance.enabled, false)) || length(try(data.kubernetes_resources.normen_governance_state_pvc[0].objects, [])) == 1
      error_message = "spec.components.normen.governance.enabled is true, but durable PersistentVolumeClaim rule-store/<statePvc> is missing; stage the governance state PVC first."
    }
    precondition {
      condition     = !(local.normen_ready && try(local.spec.components.normen.governance.enabled, false) && try(local.spec.components.normen.governance.proverTools.pvcName, null) != null) || length(try(data.kubernetes_resources.normen_governance_prover_tools_pvc[0].objects, [])) == 1
      error_message = "spec.components.normen.governance.proverTools.pvcName is set, but PersistentVolumeClaim rule-store/<pvcName> is missing; stage and populate the read-only proverTools PVC before enabling normen."
    }
    precondition {
      condition     = !(local.normen_ready && try(local.spec.components.normen.governance.enabled, false)) || contains(keys(try(data.kubernetes_resources.normen_ast_trust_cm[0].objects[0].data, {})), "ast-trust-key.json")
      error_message = "spec.components.normen.governance.enabled is true, but ConfigMap rule-store/<intakeAstTrustKeyConfigMapName> or its ast-trust-key.json entry is missing."
    }
    precondition {
      condition     = !(local.normen_ready && try(local.spec.components.normen.enterpriseBinding.configMapName, null) != null) || contains(keys(try(data.kubernetes_resources.normen_enterprise_binding_cm[0].objects[0].data, {})), coalesce(try(local.spec.components.normen.enterpriseBinding.configMapKey, null), "nexus-enterprise.yaml"))
      error_message = "spec.components.normen.enterpriseBinding.configMapName is set, but ConfigMap rule-store/<configMapName> or its <configMapKey> entry is missing; stage the enterprise/v1 installation binding ConfigMap before enabling normen."
    }
    precondition {
      condition     = !local.kernel_ready || local.spec.typ != "prod" || local.kernel_supports_trust_keys
      error_message = "spec.typ: prod with spec.core.kernelReady: true is refused until the kernel pin sends x-amz-checksum-sha256 on S3 PutObject for Object Lock DefaultRetention (Issue #136)."
    }
    precondition {
      condition     = !local.kernel_ready || (try(local.datenbank_out.kern_blobs.bucket, null) != null && local.rds_host != null)
      error_message = "spec.core.kernelReady is true, but infra/datenbank outputs (kern_blobs, database.address) are missing; apply infra/datenbank first."
    }
    precondition {
      condition     = !local.has_core || local.spec.typ != "prod" || try(local.spec.core.signer, null) == null || (try(local.spec.core.signer.kms, false) && try(local.spec.core.signer.endpoint, null) == null)
      error_message = "spec.typ: prod refuses the plain-HTTP stand-in signer (spec.core.signer.endpoint); configure spec.core.signer.kms: true."
    }
    precondition {
      condition = !local.kernel_ready || (
        try(local.spec.core.signer.key, null) != null &&
        (
          (try(local.spec.core.signer.kms, false) && try(local.spec.core.signer.endpoint, null) == null) ||
          (!try(local.spec.core.signer.kms, false) && try(local.spec.core.signer.endpoint, null) != null && try(local.spec.core.keyList, null) != null)
        )
      )
      error_message = "spec.core.kernelReady is true, but spec.core.signer must specify key and either kms: true or endpoint with spec.core.keyList (never both)."
    }
    precondition {
      condition = !(local.kernel_ready && local.kernel_signer_kms) || (
        try(local.datenbank_out.kern_signer.region, null) == local.spec.region &&
        can(regex(local.kms, try(local.datenbank_out.kern_signer.key_arn, ""))) &&
        can(regex("^[0-9a-f]{64}$", try(local.datenbank_out.kern_signer.public_key_hex, ""))) &&
        try(local.datenbank_out.kern_signer.public_key_hex, "") != "0000000000000000000000000000000000000000000000000000000000000000"
      )
      error_message = "spec.core.kernelReady is true with KMS signing, but infra/datenbank output kern_signer (region, key_arn in this account/region, non-zero 64-hex public_key_hex) is missing or invalid; apply infra/datenbank first."
    }
    precondition {
      condition     = local.kernel_authority_store_contract_consistent
      error_message = "infra/host/chart/ci/kernel-contract/values.schema.json defines an incomplete or unknown authorityStore contract; properties must equal the exact 9 Layer-2-pinned fields (Issue #189)."
    }
    precondition {
      condition     = local.authority_store_shape_valid
      error_message = "spec.core.authorityStore must be a mapping with boolean enabled and optional ready/ledgerPrefix/identityLinkPrefix/dekPrefix (Issue #189)."
    }
    precondition {
      condition     = !local.authority_store_ready || local.has_authority_store
      error_message = "spec.core.authorityStore.ready: true requires spec.core.authorityStore.enabled: true."
    }
    precondition {
      condition     = local.authority_store_prefixes_valid
      error_message = "spec.core.authorityStore prefixes must be clean lowercase segments (<= 96 chars), non-reserved, and strictly prefix-disjoint."
    }
    precondition {
      condition     = !local.authority_store_ready || local.kernel_ready
      error_message = "spec.core.authorityStore.ready: true requires spec.core.kernelReady: true."
    }
    precondition {
      condition     = !local.authority_store_ready || local.kernel_supports_authority_store
      error_message = "spec.core.authorityStore.ready: true is refused until the SHA-256-verified pinned nexus-kernel values.schema.json defines authorityStore.* (Issue #189)."
    }
    precondition {
      condition = !local.authority_store_ready || (
        try(local.datenbank_out.kern_authority_store.dek_region, null) == local.spec.region &&
        try(local.datenbank_out.kern_authority_store.dek_endpoint, null) == "https://s3.${local.spec.region}.amazonaws.com" &&
        can(regex(local.kms, try(local.datenbank_out.kern_authority_store.dek_kms_key_arn, ""))) &&
        try(local.datenbank_out.kern_authority_store.dek_kms_key_arn, "") != try(local.cell_out.ebs_key_arn, "") &&
        try(local.datenbank_out.kern_authority_store.dek_kms_key_arn, "") != try(local.datenbank_out.kern_signer.key_arn, "") &&
        try(local.datenbank_out.kern_authority_store.dek_bucket, "") != "" &&
        try(local.datenbank_out.kern_authority_store.dek_bucket, "") != try(local.datenbank_out.kern_blobs.bucket, "") &&
        try(local.datenbank_out.kern_authority_store.ledger_prefix, "") == "${local.authority_store_ledger_prefix}/${local.spec.factory}/" &&
        try(local.datenbank_out.kern_authority_store.identity_link_prefix, "") == "${local.authority_store_identity_link_prefix}/${local.spec.factory}/" &&
        try(local.datenbank_out.kern_authority_store.dek_prefix, "") == "${local.authority_store_dek_prefix}/${local.spec.factory}/" &&
        try(local.datenbank_out.kern_authority_store.dek_encryption_context_purpose, "") == "store2-identity-link-dek" &&
        try(local.datenbank_out.kern_authority_store.dek_encryption_context_installation, "") == var.installation
      )
      error_message = "spec.core.authorityStore.ready is true, but infra/datenbank output kern_authority_store is missing or mismatches the installation's dedicated KMS wrapping key, DEK bucket, region, or Store-2 prefixes; apply infra/datenbank first."
    }
  }

  depends_on = [helm_release.cilium, helm_release.project, helm_release.argocd_registry]
}

# Drain ESO PushSecrets, SPIFFE-CSI workloads (Application/kernel, Gateways), non-system PodDisruptionBudgets, and
# Karpenter objects before helm_release.host cascades Application/host. Argo CD's finalizer cascade deletes all objects
# of Application/host concurrently without honoring sync-wave, which can:
# - remove SecretStore / ServiceAccount / RoleBinding before PushSecret finalizers delete Secrets Manager entries;
# - delete Application/spire (spiffe-csi-driver / csi.spiffe.io) while pods mounting csi.spiffe.io (nexus-kernel-node,
#   core-gateway proxies, etc.) are still terminating, leaving kubelet unable to unmount their SPIFFE volumes;
# - terminate Deployment/karpenter before it deletes the EC2 instances behind its NodeClaims and the EC2 Launch
#   Templates behind its EC2NodeClasses (leaving orphaned nodes, launch templates, stuck EC2NodeClass finalizers and the
#   EKS cluster security group holding infra/cell's private subnets and VPC).
# And because Terragrunt destroys infra/datenbank before infra/cell-addons, RDS-backed workloads on Karpenter nodes
# (such as nexus-kernel-node in core) lose their database and drop their PodDisruptionBudgets to disruptionsAllowed=0,
# blocking Karpenter eviction until timeout. Only throw-away installations carry this resource
# (count = local.wegwerf ? 1 : 0), so permanent installations show zero plan diff and never hold a destroy hook in
# state. On apply this resource is a no-op created after helm_release.host; on destroy it runs after
# helm_release.installation (removing workspace ApplicationSets, workspace-controller and tenant NodePools first) and
# before helm_release.host:
# 1. Pause Application/host automated sync, terminate any active or retrying sync operation (setting
#    status.operationState.phase=Terminating just as `argocd app terminate-op` does in argoproj/argo-cd@v3.6.1), and
#    wait up to 660 s (> controller.sync.timeout.seconds=600) for .operation to clear; then pause every remaining child
#    Application in argocd (kernel, observability, agentgateway, spire, etc.) and clear their operations so none can
#    selfHeal PushSecrets, Application/kernel, Gateways, PodDisruptionBudgets, or workloads back during drain.
# 2. Delete all PushSecrets first while ESO and every namespace's SecretStore / ServiceAccount / RoleBinding still run.
# 3. Delete Application/kernel (if present) and all Gateways (core-gateway/model-gateway*, agentgateway-system/entry)
#    while spiffe-csi-driver and agentgateway still run, wait up to 300 s until zero active or terminating pods anywhere
#    in the cluster mount csi.spiffe.io, and remove all PodDisruptionBudgets outside the protected control-plane
#    namespaces (kube-system, external-secrets, argocd, karpenter) so degraded or zero-disruption workloads on Karpenter
#    nodes cannot block eviction and Application/spire is never removed while a SPIFFE CSI volume is still mounted.
# 4. Delete all Karpenter NodePools, wait until every NodeClaim is gone (clearing any recreated zero-disruption
#    non-system PodDisruptionBudget while waiting, and printing blocking NodeClaims, do-not-disrupt pods, and
#    zero-disruption PDBs on timeout), and delete all EC2NodeClasses while Deployment/karpenter still runs on the
#    managed system node group (karpenter.sh/nodepool DoesNotExist).
# Uses an ephemeral kubeconfig bound directly to data.aws_eks_cluster.cell (never ambient KUBECONFIG / ~/.kube/config),
# and fails closed on any kubectl error or timeout before helm_release.host runs.
resource "terraform_data" "karpenter_drain" {
  count = local.wegwerf ? 1 : 0
  input = {
    installation = var.installation
    region       = local.spec.region
    api_host     = local.api_host
    api_name     = local.api_name
    api_ca_b64   = data.aws_eks_cluster.cell.certificate_authority[0].data
  }

  provisioner "local-exec" {
    when        = destroy
    interpreter = ["/bin/sh", "-c"]
    environment = {
      INST       = self.input.installation
      REGION     = self.input.region
      API_HOST   = self.input.api_host
      API_NAME   = self.input.api_name
      API_CA_B64 = self.input.api_ca_b64
    }
    command = <<-EOT
      set -eu
      for v in "$INST" "$REGION" "$API_HOST" "$API_NAME" "$API_CA_B64"; do
        [ -n "$v" ] || { echo "karpenter_drain: missing cluster connection input" >&2; exit 1; }
      done

      tmp=$(mktemp -d)
      trap 'rm -rf "$tmp"' EXIT
      kubeconfig="$tmp/kubeconfig"
      (
        umask 077
        cat >"$kubeconfig" <<EOF
      apiVersion: v1
      kind: Config
      current-context: $INST
      clusters:
      - name: $INST
        cluster:
          server: $API_HOST
          tls-server-name: $API_NAME
          certificate-authority-data: $API_CA_B64
      contexts:
      - name: $INST
        context:
          cluster: $INST
          user: $INST
      users:
      - name: $INST
        user:
          exec:
            apiVersion: client.authentication.k8s.io/v1beta1
            command: aws
            args:
            - eks
            - get-token
            - --cluster-name
            - $INST
            - --region
            - $REGION
      EOF
      )
      k() { kubectl --kubeconfig "$kubeconfig" --context "$INST" "$@"; }

      # Pause automated sync first; never null .operation directly (argoproj/argo-cd@v3.6.1
      # controller/appcontroller.go:1145-1147 only processes operations while app.Operation != nil, so nulling .operation
      # strands status.operationState.phase=Running). If .operation is set (running or waiting in retry backoff),
      # terminate it as `argocd app terminate-op` does (server/application/application.go:2545-2555; Application CRD
      # manifests/crds/application-crd.yaml:7229 has subresources: {}): set status.operationState.phase=Terminating so
      # the controller preempts retry backoff and calls syncCtx.Terminate (controller/appcontroller.go:1666-1670,
      # controller/sync.go:438-439, gitops-engine/pkg/sync/sync_context.go:743-766), skips retries
      # (controller/appcontroller.go:1747), and clears .operation on completion (controller/appcontroller.go:1805-1817).
      # Re-assert Terminating if an in-flight failure transitioned back into Running retry backoff
      # (controller/appcontroller.go:1746-1759); wait up to 660s (> controller.sync.timeout.seconds=600 in main.tf).
      patch_app() {
        p_app="$1"
        p_json="$2"
        if ! p_err=$(k -n argocd patch application.argoproj.io "$p_app" --type=merge -p "$p_json" 2>&1); then
          if [ -z "$(k -n argocd get application.argoproj.io "$p_app" --ignore-not-found -o name)" ]; then
            return 0
          fi
          printf '%s\n' "$p_err" >&2
          return 1
        fi
      }

      wait_app_op() {
        app_name="$1"
        op_elapsed=0
        while :; do
          op=$(k -n argocd get application.argoproj.io "$app_name" --ignore-not-found -o jsonpath='{.operation}')
          [ -n "$op" ] && [ "$op" != "null" ] || break
          op_phase=$(k -n argocd get application.argoproj.io "$app_name" --ignore-not-found -o jsonpath='{.status.operationState.phase}')
          if [ "$op_elapsed" -ge 660 ]; then
            op_msg=$(k -n argocd get application.argoproj.io "$app_name" --ignore-not-found -o jsonpath='{.status.operationState.message}' || true)
            [ -n "$op_phase" ] || op_phase="<empty>"
            [ -n "$op_msg" ] || op_msg="<none>"
            echo "timed out waiting for Application/$app_name operation to finish (phase=$op_phase, message=$op_msg)" >&2
            exit 1
          fi
          if [ "$op_phase" = "Running" ]; then
            patch_app "$app_name" '{"status":{"operationState":{"phase":"Terminating"}}}'
          fi
          sleep 2
          op_elapsed=$((op_elapsed + 2))
        done
      }

      clear_workload_pdbs() {
        pdb_mode="$1"
        if [ "$pdb_mode" = "blocking" ]; then
          k get poddisruptionbudgets.policy -A -o 'jsonpath={range .items[?(@.status.disruptionsAllowed==0)]}{.metadata.namespace} {.metadata.name}{"\n"}{end}' >"$tmp/pdbs"
        else
          k get poddisruptionbudgets.policy -A -o 'jsonpath={range .items[*]}{.metadata.namespace} {.metadata.name}{"\n"}{end}' >"$tmp/pdbs"
        fi
        while IFS=' ' read -r pdb_ns pdb_name || [ -n "$pdb_ns" ]; do
          [ -n "$pdb_ns" ] && [ -n "$pdb_name" ] || continue
          case "$pdb_ns" in
            kube-system|external-secrets|argocd|karpenter) continue ;;
          esac
          k -n "$pdb_ns" delete poddisruptionbudgets.policy "$pdb_name" --ignore-not-found --wait=true --timeout=60s
        done <"$tmp/pdbs"
      }

      app_crd=$(k get crd applications.argoproj.io --ignore-not-found -o name)
      if [ -n "$app_crd" ]; then
        host_app=$(k -n argocd get application.argoproj.io host --ignore-not-found -o name)
        if [ -n "$host_app" ]; then
          patch_app host '{"spec":{"syncPolicy":{"automated":null}}}'
          wait_app_op host
        fi
        # Pause every remaining child Application in argocd (kernel, observability, agentgateway, spire, etc.) after
        # Application/host is idle so none can selfHeal PushSecrets, PodDisruptionBudgets, or workloads back.
        k -n argocd get applications.argoproj.io -o 'jsonpath={range .items[*]}{.metadata.name}{"\n"}{end}' >"$tmp/child_apps"
        while IFS= read -r child_app || [ -n "$child_app" ]; do
          [ -n "$child_app" ] && [ "$child_app" != "host" ] || continue
          patch_app "$child_app" '{"spec":{"syncPolicy":{"automated":null}}}'
        done <"$tmp/child_apps"
        while IFS= read -r child_app || [ -n "$child_app" ]; do
          [ -n "$child_app" ] && [ "$child_app" != "host" ] || continue
          wait_app_op "$child_app"
        done <"$tmp/child_apps"
      fi

      # Drain PushSecrets first while ESO and each namespace's SecretStore, ServiceAccount and RoleBinding are still intact.
      ps_crd=$(k get crd pushsecrets.external-secrets.io --ignore-not-found -o name)
      if [ -n "$ps_crd" ]; then
        k delete pushsecrets.external-secrets.io -A --all --ignore-not-found --wait=true --timeout=300s
        stray_ps=$(k get pushsecrets.external-secrets.io -A -o name)
        if [ -n "$stray_ps" ]; then
          k delete pushsecrets.external-secrets.io -A --all --ignore-not-found --wait=true --timeout=300s
          stray_ps=$(k get pushsecrets.external-secrets.io -A -o name)
          if [ -n "$stray_ps" ]; then
            echo "ESO PushSecrets still exist after delete: $stray_ps" >&2
            exit 1
          fi
        fi
      fi

      # Remove SPIFFE-CSI consumers (Application/kernel, W1 binding adapters Application/adapter-* plus their non-cascaded
      # adapter-* Deployments, dedicated non-stream schedulers Application/scheduler-* plus their non-cascaded scheduler-*
      # Deployments, and Gateways such as core-gateway/model-gateway*) while spiffe-csi-driver
      # (Application/spire) and agentgateway still run, wait until zero active or terminating pods anywhere mount
      # csi.spiffe.io, and delete every PodDisruptionBudget outside protected control-plane namespaces before deleting
      # Karpenter NodePools so degraded workloads (such as nexus-kernel-node after RDS teardown) or any other
      # zero-disruption PDB on a Karpenter node cannot block eviction and kubelet never hangs unmounting SPIFFE.
      if [ -n "$app_crd" ]; then
        kernel_app=$(k -n argocd get application.argoproj.io kernel --ignore-not-found -o name)
        if [ -n "$kernel_app" ]; then
          k -n argocd delete application.argoproj.io kernel --ignore-not-found --wait=true --timeout=300s
          stray_kernel=$(k -n argocd get application.argoproj.io kernel --ignore-not-found -o name)
          if [ -n "$stray_kernel" ]; then
            echo "Application/kernel still exists after delete: $stray_kernel" >&2
            exit 1
          fi
        fi
        while IFS= read -r child_app || [ -n "$child_app" ]; do
          case "$child_app" in
            adapter-*|scheduler-*|normen) k -n argocd delete application.argoproj.io "$child_app" --ignore-not-found --wait=true --timeout=300s ;;
          esac
        done <"$tmp/child_apps"
      fi
      # Defense-in-depth fallback cleanup: remove any remaining adapter-*, scheduler-*, rule-store normen-*, or kosten kosten-api Deployments explicitly in case an Application lacked a cascading finalizer or left SPIFFE-CSI pods behind.
      k get namespaces -o 'jsonpath={range .items[*]}{.metadata.name}{"\n"}{end}' >"$tmp/namespaces"
      while IFS= read -r ns || [ -n "$ns" ]; do
        case "$ns" in
          adapter-*|scheduler-*) k -n "$ns" delete deployments.apps --all --ignore-not-found --wait=true --timeout=300s ;;
          rule-store) k -n "$ns" delete deployment.apps normen-api normen-intake --ignore-not-found --wait=true --timeout=300s ;;
          kosten) k -n "$ns" delete deployment.apps kosten-api --ignore-not-found --wait=true --timeout=300s ;;
        esac
      done <"$tmp/namespaces"
      gw_crd=$(k get crd gateways.gateway.networking.k8s.io --ignore-not-found -o name)
      if [ -n "$gw_crd" ]; then
        k delete gateways.gateway.networking.k8s.io -A --all --ignore-not-found --wait=true --timeout=300s
        stray_gw=$(k get gateways.gateway.networking.k8s.io -A -o name)
        if [ -n "$stray_gw" ]; then
          echo "Gateways still exist after delete: $stray_gw" >&2
          exit 1
        fi
      fi
      spiffe_elapsed=0
      while :; do
        spiffe_pods=$(k get pods -A -o 'go-template={{range $p := .items}}{{if or $p.metadata.deletionTimestamp (and (ne (or $p.status.phase "") "Succeeded") (ne (or $p.status.phase "") "Failed"))}}{{range $v := $p.spec.volumes}}{{if $v.csi}}{{if eq (or $v.csi.driver "") "csi.spiffe.io"}}{{$p.metadata.namespace}}/{{$p.metadata.name}}{{"\n"}}{{end}}{{end}}{{end}}{{end}}{{end}}')
        [ -n "$spiffe_pods" ] || break
        if [ "$spiffe_elapsed" -ge 300 ]; then
          echo "timed out waiting for pods mounting csi.spiffe.io to terminate before removing spire:" >&2
          printf '%s\n' "$spiffe_pods" >&2
          echo "--- CSIDrivers ---" >&2
          k get csidrivers -o wide >&2 || true
          exit 1
        fi
        sleep 5
        spiffe_elapsed=$((spiffe_elapsed + 5))
      done
      clear_workload_pdbs all

      np_crd=$(k get crd nodepools.karpenter.sh --ignore-not-found -o name)
      if [ -n "$np_crd" ]; then
        k delete nodepools.karpenter.sh --all --ignore-not-found --wait=true --timeout=600s
        stray_np=$(k get nodepools.karpenter.sh -o name)
        if [ -n "$stray_np" ]; then
          k delete nodepools.karpenter.sh --all --ignore-not-found --wait=true --timeout=600s
          stray_np=$(k get nodepools.karpenter.sh -o name)
          if [ -n "$stray_np" ]; then
            echo "Karpenter NodePools still exist after delete: $stray_np" >&2
            exit 1
          fi
        fi
      fi

      nc_crd=$(k get crd nodeclaims.karpenter.sh --ignore-not-found -o name)
      if [ -n "$nc_crd" ]; then
        remaining=$(k get nodeclaims.karpenter.sh -o name)
        if [ -n "$remaining" ]; then
          k delete nodeclaims.karpenter.sh --all --ignore-not-found --wait=false
        fi
        elapsed=0
        while [ -n "$remaining" ]; do
          if [ "$elapsed" -ge 600 ]; then
            echo "timed out waiting for Karpenter NodeClaims to terminate: $remaining" >&2
            echo "--- remaining NodeClaims ---" >&2
            k get nodeclaims.karpenter.sh -o wide >&2 || true
            echo "--- pods with karpenter.sh/do-not-disrupt ---" >&2
            k get pods -A -o 'go-template={{range $p := .items}}{{if $p.metadata.annotations}}{{with index $p.metadata.annotations "karpenter.sh/do-not-disrupt"}}{{$p.metadata.namespace}}/{{$p.metadata.name}} node={{or $p.spec.nodeName "<unscheduled>"}} karpenter.sh/do-not-disrupt={{.}}{{"\n"}}{{end}}{{end}}{{end}}' >&2 || true
            echo "--- PodDisruptionBudgets with disruptionsAllowed=0 ---" >&2
            k get poddisruptionbudgets.policy -A -o 'jsonpath={range .items[?(@.status.disruptionsAllowed==0)]}{.metadata.namespace}/{.metadata.name} disruptionsAllowed={.status.disruptionsAllowed} currentHealthy={.status.currentHealthy} desiredHealthy={.status.desiredHealthy}{"\n"}{end}' >&2 || true
            exit 1
          fi
          clear_workload_pdbs blocking
          sleep 5
          elapsed=$((elapsed + 5))
          remaining=$(k get nodeclaims.karpenter.sh -o name)
        done
      fi

      # Delete EC2NodeClasses after all NodeClaims are gone so Karpenter deletes its Launch Templates and clears finalizers.
      ec2nc_crd=$(k get crd ec2nodeclasses.karpenter.k8s.aws --ignore-not-found -o name)
      if [ -n "$ec2nc_crd" ]; then
        k delete ec2nodeclasses.karpenter.k8s.aws --all --ignore-not-found --wait=true --timeout=300s
        stray_ec2nc=$(k get ec2nodeclasses.karpenter.k8s.aws -o name)
        if [ -n "$stray_ec2nc" ]; then
          k delete ec2nodeclasses.karpenter.k8s.aws --all --ignore-not-found --wait=true --timeout=300s
          stray_ec2nc=$(k get ec2nodeclasses.karpenter.k8s.aws -o name)
          if [ -n "$stray_ec2nc" ]; then
            echo "Karpenter EC2NodeClasses still exist after delete: $stray_ec2nc" >&2
            exit 1
          fi
        fi
      fi
    EOT
  }

  lifecycle {
    # Never goes with a plan of a permanent installation; the unit lifts it only for one with an end (terragrunt.hcl).
    prevent_destroy = true
  }

  depends_on = [helm_release.host]
}
