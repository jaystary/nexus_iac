# Public plan binding; no resource or state address changes.
locals {
  manifest_path = "${path.module}/../installationen/${terraform.workspace}.yaml"
  manifest      = yamldecode(file(local.manifest_path))
  name          = local.manifest.metadata.name
  spec          = local.manifest.spec
  # Nodes of the system pool, a setting of the Cell beside its size class (spec 11, "Systemknoten je Cell").
  system_knoten = try(local.spec.systemKnoten, 1)
  # wach or schlaf (spec 11, "Schlaf der Cell 01"): asleep, every node group runs no node and the NAT instance is stopped.
  betrieb = try(local.spec.betrieb, "wach")
  schlaf  = local.betrieb == "schlaf"
  # The image registry is an input: eigen creates spiegel/* and paket/* under its pfad, vorhanden uses those of another
  # installation of the account and creates none; a disposable installation never creates them.
  ecr_praefix = try(local.spec.registry.pfad, "")
  # With kontoObjekte vorhanden another repository owns the account-wide objects, the cost report among them (konto.schema.json).
  konto       = yamldecode(file("${path.module}/../konten/${local.spec.account}.yaml"))
  konto_eigen = lookup(local.konto.spec, "kontoObjekte", "eigen") == "eigen"

  disposable_installation = contains(keys(local.spec), "wiederaufbauVon")
  owns_shared_resources   = !local.disposable_installation
  registry_eigen          = local.owns_shared_resources && try(local.spec.registry.art, "") == "eigen"
  shared_owner            = try(local.spec.wiederaufbauVon, local.name)
  shared_owner_valid      = can(regex("^[a-z][a-z0-9-]{0,19}[a-z0-9]$", local.shared_owner))
  shared_manifest_path    = "${path.module}/../installationen/${local.shared_owner_valid ? local.shared_owner : "invalid-installation-name"}.yaml"
  shared_manifest         = try(yamldecode(file(local.shared_manifest_path)), null)
  break_glass             = compact([try(local.spec.zugang.breakGlassRole, "")])
}

output "cell_identity" {
  # A Cell with an end stores its date (spec 11, "Abbau einer Cell"); every other Cell stores none.
  value = merge({
    workspace       = terraform.workspace
    name            = local.name
    account         = local.spec.account
    region          = local.spec.region
    network_cidr    = local.spec.netz.cidr
    manifest_sha256 = filesha256(local.manifest_path)
    ownership = {
      disposable             = local.disposable_installation
      shared_owner           = local.shared_owner
      shared_manifest_sha256 = local.disposable_installation ? try(filesha256(local.shared_manifest_path), "") : filesha256(local.manifest_path)
      factory                = try(local.spec.factory, "")
      admins                 = local.spec.zugang.admins
      expires_at             = local.disposable_installation ? try("${formatdate("YYYY-MM-DD", "${local.spec.lebensdauer}T00:00:00Z")}T00:00:00Z", "") : ""
    }
  }, { for k, v in { lebensdauer = local.spec.lebensdauer } : k => v if !local.disposable_installation && v != "dauerhaft" })

  precondition {
    condition = try(
      local.manifest.apiVersion == "fabrik.example.org/v1alpha1" && local.manifest.kind == "Installation" &&
      local.name == terraform.workspace && can(regex("^[a-z][a-z0-9-]{0,19}[a-z0-9]$", local.name)) &&
      contains(["bau", "exp", "prod"], local.spec.typ) &&
      can(regex("^[a-z]{2}(-[a-z]+)+-[0-9]+$", local.spec.region)),
      false
    )
    error_message = "The installation manifest names its workspace, a type and a region; the name is 2 to 21 lower-case letters, digits and hyphens (installation.schema.json)."
  }

  precondition {
    condition = try(
      can(regex("^[0-9]{12}$", local.spec.account)) &&
      length(local.spec.zugang.admins) > 0 &&
      alltrue([for arn in concat(local.spec.zugang.admins, local.break_glass) : can(regex("^arn:aws:iam::${local.spec.account}:(user|role)/[A-Za-z0-9+=,.@_/-]+$", arn))]),
      false
    )
    error_message = "The account must contain twelve digits, and every admin ARN and the break-glass role must belong to that account."
  }

  precondition {
    condition     = try(contains([1, 2, 3], local.system_knoten), false)
    error_message = "spec.systemKnoten must be 1, 2 or 3 (infra/installationen/installation.schema.json)."
  }

  precondition {
    condition = try(
      # A permanent Cell names its registry (no default), a disposable one has none (review 17.11.).
      (local.disposable_installation ? !can(local.spec.registry) : contains(["eigen", "vorhanden"], try(local.spec.registry.art, ""))) &&
      try(local.spec.registry.account, local.spec.account) == local.spec.account &&
      try(local.spec.registry.region, local.spec.region) == local.spec.region,
      false
    )
    error_message = "A permanent Cell names spec.registry with art eigen or vorhanden in its account and region, a disposable one none (infra/installationen/installation.schema.json)."
  }

  precondition {
    condition     = try(contains(["wach", "schlaf"], local.betrieb) && (!local.disposable_installation || local.betrieb == "wach"), false)
    error_message = "spec.betrieb must be wach or schlaf, and a disposable Cell stays wach (infra/installationen/installation.schema.json)."
  }

  precondition {
    condition = !local.disposable_installation || try(
      local.shared_owner_valid && local.shared_owner != local.name &&
      local.shared_manifest.apiVersion == "fabrik.example.org/v1alpha1" && local.shared_manifest.kind == "Installation" &&
      local.shared_manifest.metadata.name == local.shared_owner &&
      !contains(keys(local.shared_manifest.spec), "wiederaufbauVon") && local.shared_manifest.spec.lebensdauer == "dauerhaft" &&
      local.spec.typ == "bau" && local.shared_manifest.spec.typ == "bau" &&
      local.spec.groesse == "XS" && local.shared_manifest.spec.groesse == "XS" && local.system_knoten == 1 &&
      local.spec.account == local.shared_manifest.spec.account && local.spec.region == local.shared_manifest.spec.region &&
      local.spec.factory == local.shared_manifest.spec.factory && length(local.spec.factory) > 0 &&
      local.spec.budgetDeckel.euroProMonat == local.shared_manifest.spec.budgetDeckel.euroProMonat &&
      toset(local.spec.zugang.admins) == toset(local.shared_manifest.spec.zugang.admins) &&
      local.spec.datenklasse == "synthetisch" && local.spec.connectivity == 0 &&
      local.shared_manifest.spec.datenklasse == "synthetisch" && local.shared_manifest.spec.connectivity == 0 &&
      can(regex("^[0-9]{4}-[0-9]{2}-[0-9]{2}$", local.spec.lebensdauer)) &&
      can(formatdate("YYYY-MM-DD", "${local.spec.lebensdauer}T00:00:00Z")) &&
      !cidrcontains(local.spec.netz.cidr, cidrhost(local.shared_manifest.spec.netz.cidr, 0)) &&
      !cidrcontains(local.shared_manifest.spec.netz.cidr, cidrhost(local.spec.netz.cidr, 0)),
      false
    )
    error_message = "A disposable Cell requires a distinct permanent Build Cell in the same account, region, Factory, budget and access scope, a disjoint network, XS with one system node, synthetic connectivity-0 data and a finite date."
  }
}
