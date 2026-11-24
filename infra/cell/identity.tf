# Public plan binding; no resource or state address changes.
locals {
  manifest_path = "${path.module}/../zellen/${terraform.workspace}.yaml"
  cell          = yamldecode(file(local.manifest_path))
  name          = local.cell.metadata.name
  spec          = local.cell.spec
  # Nodes of the system pool, a setting of the Cell beside its size class (spec 11, "Systemknoten je Cell").
  system_knoten = try(local.spec.systemKnoten, 1)
  # One node for Forgejo and its database (spec 11, "Datenknoten der Zentrale"); the schema allows 0 and 1.
  daten_knoten = try(local.spec.datenKnoten, 0) == 1 ? 1 : 0
  # wach or schlaf (spec 11, "Schlaf der Cell 01"): asleep, every node group runs no node and the NAT instance is stopped.
  betrieb = try(local.spec.betrieb, "wach")
  schlaf  = local.betrieb == "schlaf"
  # Nodes of the Factory pool m1-pilot (spec 11, "Cell als Eingabe"); 0 means no pool, no Karpenter and no EFS.
  factory_knoten = try(local.spec.factoryKnoten, 0)
  # The image registry is an input (spec 11, "Kontoweite Namen"): eigen creates eigenbau/*, spiegel/*, mocks/* under its
  # pfad, vorhanden uses those of another Cell of the account and creates none; a disposable Cell never creates them.
  ecr_praefix = try(local.spec.registry.pfad, "")

  disposable_cell = contains(keys(local.spec), "wiederaufbauVon")
  # cert-manager as the EKS add-on of this root instead of Argo CD (infra/zellen/cell.schema.json, E23.342).
  grundlage_vor_forgejo = try(local.spec.grundlageVorForgejo, false)
  owns_shared_resources = !local.disposable_cell
  registry_eigen        = local.owns_shared_resources && try(local.spec.registry.art, "") == "eigen"
  shared_owner          = try(local.spec.wiederaufbauVon, local.name)
  shared_owner_valid    = can(regex("^(bau|exp|prod)-[a-z]{2}(-[a-z]+)+-[0-9]+-[0-9]{2}$", local.shared_owner)) && try(length(local.shared_owner) <= 63, false)
  shared_manifest_path  = "${path.module}/../zellen/${local.shared_owner_valid ? local.shared_owner : "invalid-cell-name"}.yaml"
  shared_cell           = try(yamldecode(file(local.shared_manifest_path)), null)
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
      disposable             = local.disposable_cell
      shared_owner           = local.shared_owner
      shared_manifest_sha256 = local.disposable_cell ? try(filesha256(local.shared_manifest_path), "") : filesha256(local.manifest_path)
      factory                = try(local.spec.factory, "")
      admins                 = local.spec.zugang.admins
      expires_at             = local.disposable_cell ? try("${formatdate("YYYY-MM-DD", "${local.spec.lebensdauer}T00:00:00Z")}T00:00:00Z", "") : ""
    }
  }, { for k, v in { lebensdauer = local.spec.lebensdauer } : k => v if !local.disposable_cell && v != "dauerhaft" })

  precondition {
    condition = try(
      local.cell.apiVersion == "fabrik.example.org/v1alpha1" && local.cell.kind == "Cell" &&
      local.name == terraform.workspace && length(local.name) <= 63 &&
      contains(["bau", "exp", "prod"], local.spec.typ) &&
      can(regex("^[a-z]{2}(-[a-z]+)+-[0-9]+$", local.spec.region)) &&
      can(regex("^${local.spec.typ}-${local.spec.region}-[0-9]{2}$", local.name)),
      false
    )
    error_message = "The Cell manifest name, type and region must match its workspace and the Cell naming convention."
  }

  precondition {
    condition = try(
      can(regex("^[0-9]{12}$", local.spec.account)) &&
      length(local.spec.zugang.admins) > 0 &&
      alltrue([for arn in local.spec.zugang.admins : can(regex("^arn:aws:iam::${local.spec.account}:(user|role)/[A-Za-z0-9+=,.@_/-]+$", arn))]),
      false
    )
    error_message = "The Cell account must contain twelve digits and every configured admin ARN must belong to that account."
  }

  precondition {
    condition     = try(contains([1, 2, 3], local.system_knoten), false)
    error_message = "spec.systemKnoten must be 1, 2 or 3 (infra/zellen/cell.schema.json)."
  }

  precondition {
    condition = try(
      contains([0, 1, 2], local.factory_knoten) && (!local.disposable_cell || local.factory_knoten == 0) &&
      # A permanent Cell names its registry (no default), a disposable one has none (review 17.11.).
      (local.disposable_cell ? !can(local.spec.registry) : contains(["eigen", "vorhanden"], try(local.spec.registry.art, ""))) &&
      try(local.spec.registry.account, local.spec.account) == local.spec.account &&
      try(local.spec.registry.region, local.spec.region) == local.spec.region,
      false
    )
    error_message = "spec.factoryKnoten must be 0, 1 or 2 and 0 in a disposable Cell; a permanent Cell names spec.registry with art eigen or vorhanden in its account and region, a disposable one none (infra/zellen/cell.schema.json)."
  }

  precondition {
    condition     = try(contains(["wach", "schlaf"], local.betrieb) && (!local.disposable_cell || local.betrieb == "wach"), false)
    error_message = "spec.betrieb must be wach or schlaf, and a disposable Cell stays wach (infra/zellen/cell.schema.json)."
  }

  precondition {
    condition = !local.disposable_cell || try(
      local.shared_owner_valid && local.shared_owner != local.name &&
      can(regex("^bau-${local.spec.region}-[0-9]{2}$", local.shared_owner)) &&
      local.shared_cell.apiVersion == "fabrik.example.org/v1alpha1" && local.shared_cell.kind == "Cell" &&
      local.shared_cell.metadata.name == local.shared_owner &&
      !contains(keys(local.shared_cell.spec), "wiederaufbauVon") && local.shared_cell.spec.lebensdauer == "dauerhaft" &&
      local.spec.typ == "bau" && local.shared_cell.spec.typ == "bau" &&
      local.spec.groesse == "XS" && local.shared_cell.spec.groesse == "XS" && local.system_knoten == 1 &&
      local.spec.account == local.shared_cell.spec.account && local.spec.region == local.shared_cell.spec.region &&
      local.spec.factory == local.shared_cell.spec.factory && length(local.spec.factory) > 0 &&
      local.spec.budgetDeckel.euroProMonat == local.shared_cell.spec.budgetDeckel.euroProMonat &&
      toset(local.spec.zugang.admins) == toset(local.shared_cell.spec.zugang.admins) &&
      local.spec.datenklasse == "synthetisch" && local.spec.connectivity == 0 &&
      local.shared_cell.spec.datenklasse == "synthetisch" && local.shared_cell.spec.connectivity == 0 &&
      can(regex("^[0-9]{4}-[0-9]{2}-[0-9]{2}$", local.spec.lebensdauer)) &&
      can(formatdate("YYYY-MM-DD", "${local.spec.lebensdauer}T00:00:00Z")) &&
      !cidrcontains(local.spec.netz.cidr, cidrhost(local.shared_cell.spec.netz.cidr, 0)) &&
      !cidrcontains(local.shared_cell.spec.netz.cidr, cidrhost(local.spec.netz.cidr, 0)),
      false
    )
    error_message = "A disposable Cell requires a distinct permanent Build Cell in the same account, region, Factory, budget and access scope, a disjoint network, XS with one system node, synthetic connectivity-0 data and a finite date."
  }
}
