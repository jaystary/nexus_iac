# The Zentrale as one OpenTofu root (spec 51 "Wurzel der Zentrale"): RDS, the cnpg and zentrale Helm releases, realm fabrik.
# The EKS endpoint is private: terragrunt.hcl runs this through infra/tunnel.sh, and Keycloak is reached by its Service name.
terraform {
  required_version = ">= 1.11.0"
  required_providers {
    aws        = { source = "hashicorp/aws", version = "6.69.1" }
    helm       = { source = "hashicorp/helm", version = "3.3.0" }
    keycloak   = { source = "keycloak/keycloak", version = "5.10.0" }
    kubernetes = { source = "hashicorp/kubernetes", version = "3.4.0" }
  }
  # Bucket and region come from `tofu init -backend-config=…` (terragrunt.hcl); the workspace is the cell, so the state lands
  # at installations/<installation>/zentrale.tfstate next to the cell's own state.
  backend "s3" {
    key                  = "zentrale.tfstate"
    workspace_key_prefix = "installations"
    encrypt              = true
    use_lockfile         = true
  }
}

variable "endet" {
  type        = bool
  default     = false
  description = "true for a throw-away Cell (spec 11, \"Abbau einer Cell\"), as terragrunt.hcl takes it from root.hcl; its database, secrets and Zentrale volumes go without protection, final snapshot or recovery window from the first apply."
  validation {
    condition     = var.endet != null
    error_message = "endet is true or false, never null: terragrunt.hcl takes it from root.hcl."
  }
}

variable "eingabe" {
  type        = string
  description = "Path of this level's input file infra/zentrale/eingabe/<installation>.yaml; zentrale.schema.json next to it explains every field."
  validation {
    condition = can(yamldecode(file(var.eingabe))) && try(
      length(setsubtract(keys(yamldecode(file(var.eingabe))), ["installation", "rds", "saat", "datenknoten", "postgresWartung", "systeme", "systemeRuecksetzen", "bootstrapImage", "fleetClientSetup", "forgejoAdmin", "loginTheme", "contextReaderClient", "managementPlaneImage", "keycloakProvider", "keycloak", "keycloakBereit", "uebernahme", "temporal", "temporalRolle", "forgejoBootstrap"])) == 0 &&
      length(setsubtract(["installation", "saat", "keycloak", "uebernahme"], keys(yamldecode(file(var.eingabe))))) == 0,
    false)
    error_message = "The input has exactly the fields of zentrale.schema.json: installation, saat, keycloak, uebernahme and optionally rds, datenknoten, postgresWartung, systeme, systemeRuecksetzen, bootstrapImage, fleetClientSetup, forgejoAdmin, loginTheme, contextReaderClient, managementPlaneImage, keycloakProvider, keycloakBereit, temporal, temporalRolle and forgejoBootstrap."
  }
  validation {
    condition     = try(contains([true, false], lookup(yamldecode(file(var.eingabe)), "keycloakBereit", true)), false)
    error_message = "keycloakBereit is a boolean: false only for the first pass of an empty Cell, before the wait keycloak-admin."
  }
  validation {
    condition = try(
      !contains(keys(yamldecode(file(var.eingabe))), "keycloakProvider") || (
        toset(keys(yamldecode(file(var.eingabe)).keycloakProvider)) == toset(["ergebnis", "commit", "sha256"]) &&
        can(regex("^s3://[a-z0-9.-]+/results/[a-z0-9][a-z0-9.-]*/image/result\\.json$", yamldecode(file(var.eingabe)).keycloakProvider.ergebnis)) &&
        can(regex("^[0-9a-f]{40}$", yamldecode(file(var.eingabe)).keycloakProvider.commit)) &&
        can(regex("^[0-9a-f]{64}$", yamldecode(file(var.eingabe)).keycloakProvider.sha256))
    ), false)
    error_message = "keycloakProvider is {ergebnis: s3://<build-bucket>/results/<run>/image/result.json, commit: <40 hex>, sha256: <64 hex>}."
  }
  validation {
    condition = try(
      !contains(keys(yamldecode(file(var.eingabe))), "temporal") || (
        contains(keys(yamldecode(file(var.eingabe))), "rds") && length(yamldecode(file(var.eingabe)).keycloak.factories) > 0 &&
        toset(keys(yamldecode(file(var.eingabe)).temporal)) == toset(["retentionTage", "server"]) &&
        floor(yamldecode(file(var.eingabe)).temporal.retentionTage) == yamldecode(file(var.eingabe)).temporal.retentionTage &&
        yamldecode(file(var.eingabe)).temporal.retentionTage >= 1 && yamldecode(file(var.eingabe)).temporal.retentionTage <= 30 &&
        (yamldecode(file(var.eingabe)).temporal.server == true || yamldecode(file(var.eingabe)).temporal.server == false)
      ),
    false)
    error_message = "temporal is {retentionTage: 1..30, server: boolean} and needs rds and at least one factory in keycloak.factories."
  }
  # Spec 51 (E23.321): the Job of the role temporal needs the instance and the password entry it sets.
  validation {
    condition = try(
      !contains(keys(yamldecode(file(var.eingabe))), "temporalRolle") || (
        contains(["pruefen", "schreiben"], yamldecode(file(var.eingabe)).temporalRolle) &&
        contains(keys(yamldecode(file(var.eingabe))), "rds") && contains(keys(yamldecode(file(var.eingabe))), "temporal")
      ),
    false)
    error_message = "temporalRolle is pruefen or schreiben and needs rds and temporal."
  }
  # Spec 51 (E23.321): the Job forgejo-bootstrap reads the token the Job forgejo-admin stores.
  validation {
    condition = try(
      !contains(keys(yamldecode(file(var.eingabe))), "forgejoBootstrap") || (
        contains(["pruefen", "schreiben"], yamldecode(file(var.eingabe)).forgejoBootstrap) &&
        try(yamldecode(file(var.eingabe)).forgejoAdmin, false) == true
      ),
    false)
    error_message = "forgejoBootstrap is pruefen or schreiben and needs forgejoAdmin: true."
  }
  validation {
    # Spec 10 "Temporal-Namespace je Stream" (E-194 question 9): factory a-b and factory a with stream b would share fab-a-b, and
    # the pinned chart names an init container create-<name>-namespace, a DNS label of at most 63 characters.
    condition = try(alltrue([
      for names in [flatten([for f, v in yamldecode(file(var.eingabe)).keycloak.factories : concat(["fab-${f}"], [for s in try(v.streams, []) : "fab-${f}-${s}"])])] :
      length(distinct(names)) == length(names) && alltrue([for n in names : length(n) <= 46])
    ]), false)
    error_message = "The Temporal namespaces fab-<factory> and fab-<factory>-<stream> of keycloak.factories must all differ and have at most 46 characters each."
  }
  validation {
    condition = try(
      can(regex("^[a-z][a-z0-9-]{0,19}[a-z0-9]$", yamldecode(file(var.eingabe)).installation)) &&
      fileexists("${path.module}/../../installationen/${yamldecode(file(var.eingabe)).installation}.yaml"),
    false)
    error_message = "installation names an existing cell manifest infra/installationen/<installation>.yaml."
  }
  validation {
    condition = try(
      !contains(keys(yamldecode(file(var.eingabe))), "rds") || (
        toset(keys(yamldecode(file(var.eingabe)).rds)) == toset(["klasse", "speicherGb", "sicherungTage"]) &&
        contains(["db.t4g.micro", "db.t4g.small", "db.t4g.medium"], yamldecode(file(var.eingabe)).rds.klasse) &&
        floor(yamldecode(file(var.eingabe)).rds.speicherGb) == yamldecode(file(var.eingabe)).rds.speicherGb &&
        yamldecode(file(var.eingabe)).rds.speicherGb >= 20 && yamldecode(file(var.eingabe)).rds.speicherGb <= 100 &&
        floor(yamldecode(file(var.eingabe)).rds.sicherungTage) == yamldecode(file(var.eingabe)).rds.sicherungTage &&
        yamldecode(file(var.eingabe)).rds.sicherungTage >= 1 && yamldecode(file(var.eingabe)).rds.sicherungTage <= 35
      ),
    false)
    error_message = "rds is {klasse: db.t4g.micro|small|medium, speicherGb: 20..100, sicherungTage: 1..35}."
  }
  validation {
    condition = try(
      (yamldecode(file(var.eingabe)).saat == true || yamldecode(file(var.eingabe)).saat == false) &&
      alltrue([for k, v in yamldecode(file(var.eingabe)).uebernahme : v == true || v == false]) &&
      toset(keys(yamldecode(file(var.eingabe)).uebernahme)) == toset(["cnpg", "zentrale", "realm"]),
    false)
    error_message = "saat is a boolean; uebernahme has exactly the booleans cnpg, zentrale and realm."
  }
  # Spec 10 "Forgejo und PostgreSQL auf dem Datenknoten": the pods move only to a node the cell manifest declares.
  validation {
    condition = try(
      !contains(keys(yamldecode(file(var.eingabe))), "datenknoten") || yamldecode(file(var.eingabe)).datenknoten == false || (
        yamldecode(file(var.eingabe)).datenknoten == true &&
        yamldecode(file("${path.module}/../../installationen/${yamldecode(file(var.eingabe)).installation}.yaml")).spec.datenKnoten == 1
      ),
    false)
    error_message = "datenknoten is a boolean, and true needs spec.datenKnoten: 1 in the cell manifest: the node comes first, and leaves last."
  }
  # Spec 10 "Wartungsfenster von PostgreSQL beim Knotenwechsel": a boolean, so reusePVC: false (an empty volume) cannot be given.
  validation {
    condition = try(
      !contains(keys(yamldecode(file(var.eingabe))), "postgresWartung") ||
      yamldecode(file(var.eingabe)).postgresWartung == true || yamldecode(file(var.eingabe)).postgresWartung == false,
    false)
    error_message = "postgresWartung is a boolean."
  }
  # Spec 59 section 6.1 "Systeme-Verzeichnis als Eingabe" (E23.340): one entry per Factory with a Systeme database, a Stream of it
  # and its directory here; the manifest's Factory has one as soon as any does, and a further Factory mounts the same files.
  validation {
    condition = try(
      !contains(keys(yamldecode(file(var.eingabe))), "systeme") || (
        length(distinct([for e in yamldecode(file(var.eingabe)).systeme : e.factory])) == length(yamldecode(file(var.eingabe)).systeme) &&
        length(distinct([for e in yamldecode(file(var.eingabe)).systeme : e.sql])) == 1 &&
        contains([for e in yamldecode(file(var.eingabe)).systeme : e.factory], yamldecode(file("${path.module}/../../installationen/${yamldecode(file(var.eingabe)).installation}.yaml")).spec.factory) &&
        alltrue([for e in yamldecode(file(var.eingabe)).systeme : toset(keys(e)) == toset(["factory", "stream", "sql"]) &&
          contains(yamldecode(file(var.eingabe)).keycloak.factories[e.factory].streams, e.stream) &&
        can(regex("^[a-z0-9][a-z0-9_-]*(/[a-z0-9][a-z0-9_-]*)*$", e.sql)) && fileexists("${path.module}/../../../${e.sql}/job.sh")])
    ), false)
    error_message = "systeme is a list of {factory, stream, sql}: each factory a key of keycloak.factories and named once, stream one of its streams, sql a directory of this repository holding job.sh; the cell manifest's factory has an entry, and all entries name the same directory."
  }
  # Spec 59 section 6.1 (E23.322): a reset deletes rows, so only in a Cell whose manifest declares synthetic data.
  validation {
    condition = try(
      !contains(keys(yamldecode(file(var.eingabe))), "systemeRuecksetzen") || (
        contains(keys(yamldecode(file(var.eingabe))), "systeme") &&
        floor(yamldecode(file(var.eingabe)).systemeRuecksetzen) == yamldecode(file(var.eingabe)).systemeRuecksetzen &&
        yamldecode(file(var.eingabe)).systemeRuecksetzen >= 1 &&
        yamldecode(file("${path.module}/../../installationen/${yamldecode(file(var.eingabe)).installation}.yaml")).spec.datenklasse == "synthetisch"
    ), false)
    error_message = "systemeRuecksetzen is a whole number from 1, needs systeme, and only a Cell with datenklasse synthetisch resets its stock."
  }
  validation {
    condition = try(
      !contains(keys(yamldecode(file(var.eingabe))), "bootstrapImage") ||
      can(regex("^eigenbau/zentrale-bootstrap@sha256:[0-9a-f]{64}$", yamldecode(file(var.eingabe)).bootstrapImage)),
    false)
    error_message = "bootstrapImage is eigenbau/zentrale-bootstrap@sha256:<digest>, without registry."
  }
  # Spec 24 "Einschalten in der Zentrale" (E23.309): the chart renders the Job only with the bootstrap image, so the input names both.
  validation {
    condition = try(
      !contains(keys(yamldecode(file(var.eingabe))), "fleetClientSetup") || yamldecode(file(var.eingabe)).fleetClientSetup == false || (
        yamldecode(file(var.eingabe)).fleetClientSetup == true && contains(keys(yamldecode(file(var.eingabe))), "bootstrapImage")
      ),
    false)
    error_message = "fleetClientSetup is a boolean, and true needs bootstrapImage: the Job fleet-client-setup runs that image."
  }
  # Spec 51 (E23.321): each Job switch of the bootstrap program is a boolean, and true needs the image the Job runs.
  validation {
    condition = alltrue([for k in ["forgejoAdmin", "loginTheme", "contextReaderClient"] : try(
      !contains(keys(yamldecode(file(var.eingabe))), k) || yamldecode(file(var.eingabe))[k] == false || (
        yamldecode(file(var.eingabe))[k] == true && contains(keys(yamldecode(file(var.eingabe))), "bootstrapImage")
      ),
    false)])
    error_message = "forgejoAdmin, loginTheme and contextReaderClient are booleans, and true needs bootstrapImage: their Jobs run that image."
  }
  validation {
    condition = try(
      !contains(keys(yamldecode(file(var.eingabe))), "managementPlaneImage") || (
        can(regex("^eigenbau/management-plane@sha256:[0-9a-f]{64}$", yamldecode(file(var.eingabe)).managementPlaneImage)) &&
        contains(keys(yamldecode(file(var.eingabe)).keycloak), "managementPlane")
      ),
    false)
    error_message = "managementPlaneImage is eigenbau/management-plane@sha256:<digest>, without registry, and needs keycloak.managementPlane."
  }
  validation {
    condition = try(
      length(setsubtract(keys(yamldecode(file(var.eingabe)).keycloak), ["factories", "rollen", "managementPlane", "argoWorkflows", "abnahme", "lokalerAgent", "ausfuehrer", "organisation"])) == 0 &&
      can(tobool(try(yamldecode(file(var.eingabe)).keycloak.lokalerAgent, false))) &&
      can(tobool(try(yamldecode(file(var.eingabe)).keycloak.ausfuehrer, false))) &&
      # Spec 12 "Organisation des Streams unternehmen": the Stream names the generated file, so it must be a plain name.
      (!contains(keys(yamldecode(file(var.eingabe)).keycloak), "organisation") || (
        keys(yamldecode(file(var.eingabe)).keycloak.organisation) == ["factories", "stream", "version"] &&
        can(regex("^[a-z][a-z0-9-]{0,55}$", yamldecode(file(var.eingabe)).keycloak.organisation.stream)) &&
        # Spec 11 "Keine gebundenen Namen" (AK-11-67), spec 59 section 12.5: the input names every Factory whose groups the
        # accounts hold, at least one, each one of keycloak.factories with the Stream; the generated file names none.
        length(yamldecode(file(var.eingabe)).keycloak.organisation.factories) > 0 &&
        length(distinct(yamldecode(file(var.eingabe)).keycloak.organisation.factories)) == length(yamldecode(file(var.eingabe)).keycloak.organisation.factories) &&
        alltrue([for f in yamldecode(file(var.eingabe)).keycloak.organisation.factories :
          contains(try(yamldecode(file(var.eingabe)).keycloak.factories[f].streams, []), yamldecode(file(var.eingabe)).keycloak.organisation.stream)
        ]) &&
        floor(yamldecode(file(var.eingabe)).keycloak.organisation.version) == yamldecode(file(var.eingabe)).keycloak.organisation.version &&
        yamldecode(file(var.eingabe)).keycloak.organisation.version >= 1
      )) &&
      alltrue([
        for f, v in yamldecode(file(var.eingabe)).keycloak.factories :
        can(regex("^[a-z][a-z0-9-]{0,30}$", f)) && length(setsubtract(keys(v), ["streams", "gruppen", "login"])) == 0 &&
        (!contains(keys(v), "login") || try(keys(v.login) == ["loginTarget", "name"], false))
      ]) &&
      (!contains(keys(yamldecode(file(var.eingabe)).keycloak), "rollen") || toset(keys(yamldecode(file(var.eingabe)).keycloak.rollen)) == toset(["factory", "stream"])),
    false)
    error_message = "keycloak.factories maps DNS-label factory names to {streams, gruppen, optional login {name, loginTarget}}; keycloak.rollen, if given, is {factory, stream}; keycloak.lokalerAgent and keycloak.ausfuehrer, if given, are booleans; keycloak.organisation, if given, is {stream, version >= 1, factories: at least one key of keycloak.factories with that stream, each once}; the module checks the names inside."
  }
  validation {
    condition = try(
      !contains(keys(yamldecode(file(var.eingabe)).keycloak), "managementPlane") || (
        contains(keys(yamldecode(file(var.eingabe)).keycloak.managementPlane), "origins") &&
        length(setsubtract(keys(yamldecode(file(var.eingabe)).keycloak.managementPlane), ["origins", "einwilligung"])) == 0 &&
        alltrue([for c in try(yamldecode(file(var.eingabe)).keycloak.managementPlane.einwilligung, []) : can(regex("^agent-[a-z][a-z0-9-]*$", c))]) &&
        length(yamldecode(file(var.eingabe)).keycloak.managementPlane.origins) > 0 &&
        alltrue([for o in yamldecode(file(var.eingabe)).keycloak.managementPlane.origins :
        can(regex("^(https://[a-z0-9]([a-z0-9.-]*[a-z0-9])?|http://(127\\.0\\.0\\.1|localhost))(:[0-9]{1,5})?$", o))])
      ),
    false)
    error_message = "keycloak.managementPlane is {origins: [...], einwilligung: [agent-<name>, ...]}: origins without path, https or plain http only on 127.0.0.1 or localhost; einwilligung optional."
  }
  validation {
    condition = try(
      !contains(keys(yamldecode(file(var.eingabe)).keycloak), "argoWorkflows") || (
        keys(yamldecode(file(var.eingabe)).keycloak.argoWorkflows) == ["origins"] &&
        length(yamldecode(file(var.eingabe)).keycloak.argoWorkflows.origins) > 0
      ),
    false)
    error_message = "keycloak.argoWorkflows is {origins: [...]}; the Keycloak module checks each origin."
  }
  validation {
    # Spec 12 "Abnahme-Identität in Cell 01": every name the entry uses must stand elsewhere in this input; no role name lives in code (E-97).
    condition = try(alltrue([
      for a in try(yamldecode(file(var.eingabe)).keycloak.abnahme, []) :
      length(setsubtract(keys(a), ["name", "factory", "factoryRollen", "streamRollen", "gruppen", "version", "freigabe", "forgejo", "nurLesen"])) == 0 &&
      # kigs: the owner's name for the governance acceptance account, the one name without the prefix, only with its record (E-228).
      (can(regex("^abnahme-[a-z][a-z0-9-]{0,40}$", a.name)) || (a.name == "kigs" && try(a.freigabe, "") == "E-228")) &&
      length(setsubtract(a.factoryRollen, yamldecode(file(var.eingabe)).keycloak.rollen.factory)) == 0 &&
      contains(keys(yamldecode(file(var.eingabe)).keycloak.factories), a.factory) &&
      length(setsubtract(keys(a.streamRollen), try(yamldecode(file(var.eingabe)).keycloak.factories[a.factory].streams, []))) == 0 &&
      alltrue([for s, rollen in a.streamRollen : length(rollen) > 0 && length(setsubtract(rollen, yamldecode(file(var.eingabe)).keycloak.rollen.stream)) == 0]) &&
      length(setsubtract(try(a.gruppen, []), try(yamldecode(file(var.eingabe)).keycloak.factories[a.factory].gruppen, []))) == 0 &&
      length(a.factoryRollen) + length(a.streamRollen) > 0 &&
      floor(a.version) == a.version && a.version >= 1 &&
      (!contains(keys(a), "freigabe") || can(regex("^(E-[1-9][0-9]{0,4}|offen)$", a.freigabe))) &&
      try(a.forgejo, true) == true &&
      try(a.nurLesen, true) == true
      ]) && length(distinct([for a in try(yamldecode(file(var.eingabe)).keycloak.abnahme, []) : a.name])) == length(try(yamldecode(file(var.eingabe)).keycloak.abnahme, [])),
    false)
    error_message = "keycloak.abnahme is a list of {name: abnahme-<kurz> (or kigs with freigabe: E-228), factory, factoryRollen, streamRollen, version >= 1, optional gruppen, optional freigabe: E-<n> or offen, optional forgejo: true, optional nurLesen: true} with distinct names, at least one role each, a factory, streams and free groups of keycloak.factories and roles of keycloak.rollen."
  }
  # Spec 12 "Abnahme-Identität in Cell 01", E19.94, E21.138: a role beyond the scope the schema names without a record
  # (x-ohne-freigabe), the group /forgejo and free groups each need the record that allows the identity.
  validation {
    condition = try(alltrue([
      for a in try(yamldecode(file(var.eingabe)).keycloak.abnahme, []) : contains(keys(a), "freigabe") || (
        length(setsubtract(a.factoryRollen, jsondecode(file("${path.module}/../eingabe/zentrale.schema.json")).properties.keycloak.properties.abnahme["x-ohne-freigabe"].factory)) == 0 &&
        length(setsubtract(flatten(values(a.streamRollen)), jsondecode(file("${path.module}/../eingabe/zentrale.schema.json")).properties.keycloak.properties.abnahme["x-ohne-freigabe"].stream)) == 0 &&
        !try(a.forgejo, false) && length(try(a.gruppen, [])) == 0
      )
    ]), false)
    error_message = "keycloak.abnahme: roles beyond x-ohne-freigabe of zentrale.schema.json, forgejo and gruppen each need freigabe with the record that allows the identity."
  }
  # Spec 12 "Organisation des Streams unternehmen" (E23.20): the generated accounts hold Stream roles only in the organisation's
  # Stream, at most one beyond the scope without a record (the synthetic Stream Lead), no person at two accounts; a Factory whose
  # accounts the Cell already holds (bestand in infra/cell-addons/factory-host.json) stays in organisation.factories.
  validation {
    condition = try(
      !contains(keys(yamldecode(file(var.eingabe)).keycloak), "organisation") || (
        alltrue([for k in jsondecode(file("${path.module}/../eingabe/organisation/${yamldecode(file(var.eingabe)).keycloak.organisation.stream}.json")).konten :
          length(setsubtract(keys(k.streamRollen), [yamldecode(file(var.eingabe)).keycloak.organisation.stream])) == 0
        ]) &&
        length([for k in jsondecode(file("${path.module}/../eingabe/organisation/${yamldecode(file(var.eingabe)).keycloak.organisation.stream}.json")).konten : k.name
          if length(setsubtract(try(k.streamRollen[yamldecode(file(var.eingabe)).keycloak.organisation.stream], []), jsondecode(file("${path.module}/../eingabe/zentrale.schema.json")).properties.keycloak.properties.abnahme["x-ohne-freigabe"].stream)) > 0
        ]) <= 1 &&
        length(distinct([for k in jsondecode(file("${path.module}/../eingabe/organisation/${yamldecode(file(var.eingabe)).keycloak.organisation.stream}.json")).konten : k.person if can(k.person)])) ==
        length([for k in jsondecode(file("${path.module}/../eingabe/organisation/${yamldecode(file(var.eingabe)).keycloak.organisation.stream}.json")).konten : k.person if can(k.person)]) &&
        (try(jsondecode(file("${path.module}/../../cell-addons/factory-host.json"))[yamldecode(file(var.eingabe)).installation][yamldecode(file("${path.module}/../../installationen/${yamldecode(file(var.eingabe)).installation}.yaml")).spec.factory].bestand, false) != true ||
        contains(yamldecode(file(var.eingabe)).keycloak.organisation.factories, yamldecode(file("${path.module}/../../installationen/${yamldecode(file(var.eingabe)).installation}.yaml")).spec.factory))
    ), false)
    error_message = "keycloak.organisation: Stream roles only in its stream, at most one account beyond x-ohne-freigabe, each person once, and the cell manifest's factory stays in factories while factory-host.json marks it bestand."
  }
}

locals {
  eingabe      = yamldecode(file(var.eingabe))
  installation = yamldecode(file("${path.module}/../../installationen/${local.eingabe.installation}.yaml"))
  name         = local.installation.metadata.name
  spec         = local.installation.spec
  ecr          = trimsuffix("${local.spec.account}.dkr.ecr.${local.spec.region}.amazonaws.com/${try(local.spec.registry.pfad, yamldecode(file("${path.module}/../../installationen/${local.spec.wiederaufbauVon}.yaml")).spec.registry.pfad, "")}", "/")
  # The chart is an OCI artifact in the account's ECR mirror, pinned once by digest in the mirror catalog (E14.10).
  cnpg_pin    = one([for l in split("\n", file("${path.module}/../../spiegel/images.txt")) : trimspace(l) if startswith(trimspace(l), "ghcr.io/cloudnative-pg/charts/cloudnative-pg:")])
  cnpg_source = regex("^([^@]+):[^:/@]+@(sha256:[0-9a-f]{64})$", local.cnpg_pin)
  cnpg_chart  = "oci://${local.ecr}/spiegel/${local.cnpg_source[0]}@${local.cnpg_source[1]}"
  cnpg_values = [
    file("${path.module}/../cnpg-values.yaml"),
    yamlencode({ image = { repository = "${local.ecr}/spiegel/ghcr.io/cloudnative-pg/cloudnative-pg" } }),
  ]

  chart = "${path.module}/.."
  # cert-manager and gp3 come before Forgejo without Argo CD (infra/installationen/installation.schema.json, spec 11, E23.342).
  grundlage_vor_forgejo = try(local.spec.grundlageVorForgejo, false)
  # The provider does not see a change inside a local chart; the hash in the release description turns one into a plan.
  chart_sha256 = sha256(join("", [for f in sort(fileset(local.chart, "{Chart.yaml,values.yaml,values.schema.json,templates/*,stand/*,sql/**}")) : "${f}=${filesha256("${local.chart}/${f}")}\n" if !endswith(f, ".terragrunt-source-manifest")]))
  # One document per concern: an absent switch leaves its key out, so the values equal what the live release was given.
  zentrale_values = concat(
    # E23.342: the chart's Factory is the Cell's spec.factory; the chart has no default for it.
    [yamlencode({ phase = "applications", registry = local.ecr, factory = local.spec.factory })],
    local.keycloak_mapper == null ? [] : [jsonencode(merge({ keycloakMapper = local.keycloak_mapper }, local.keycloak_trust))],
    try(local.eingabe.datenknoten, false) ? [yamlencode({ datenPool = "zentrale-daten" })] : [],
    # E23.342: gp3 before Forgejo for a Cell with spec.grundlageVorForgejo (templates/speicherklasse.yaml), reclaimed as its end says.
    local.grundlage_vor_forgejo ? [yamlencode({ speicherklasse = { kmsKeyId = data.terraform_remote_state.cell[0].outputs.ebs_key_arn, wegwerf = var.endet } })] : [],
    # Spec 11 "Abbau einer Cell": the volumes of a Cell with an end go with the release (templates/database.yaml); Cell 01 keeps them.
    var.endet ? [yamlencode({ wegwerf = true })] : [],
    # The release's policies are the first in such a Cell that select kube-dns, PostgreSQL and Keycloak (templates/grundlage-netz.yaml).
    local.grundlage_vor_forgejo ? [yamlencode({ grundlageNetz = true })] : [],
    try(local.eingabe.postgresWartung, false) ? [yamlencode({ postgresWartung = true })] : [],
    try(local.eingabe.fleetClientSetup, false) ? [yamlencode({ fleetClientSetup = true })] : [],
    try(local.eingabe.loginTheme, false) ? [yamlencode({ loginThemeSetup = true })] : [],
    try(local.eingabe.contextReaderClient, false) ? [yamlencode({ contextReaderClientSetup = true })] : [],
    # The Job's API egress: the Service IP of default/kubernetes is the first host of the cell's service network (spec.netz).
    try(local.eingabe.forgejoAdmin, false) ? [yamlencode({ forgejoAdmin = {
      enabled      = true
      apiServiceIP = try(cidrhost(local.spec.netz.serviceCidr, 1), "")
      netzCIDR     = local.spec.netz.cidr
    } })] : [],
    # The state bucket is the account's (infra/konten/<account>.yaml), which holds the states of every Cell of the account (E23.342);
    # a further Cell's stand-writer may list only its own prefixes there (infra/saat), the account-wide Cell lists all of it.
    local.eingabe.saat ? [yamlencode({ saat = merge({
      bucket          = "${local.name}-${local.spec.account}-saat"
      stateBucket     = yamldecode(file("${path.module}/../../konten/${local.spec.account}.yaml")).spec.stateBucket.name
      sicherungBucket = "${local.name}-${local.spec.account}-forgejo-sicherung"
      }, local.name == try(yamldecode(file("${path.module}/../../konten/${local.spec.account}.yaml")).spec.kontoweiteInstallation, "") ? {} : {
      statePrefixe = ["installations/${local.name}/"]
    }) })] : [],
    contains(keys(local.eingabe), "bootstrapImage") ? [yamlencode({ bootstrapImage = "${local.ecr}/${local.eingabe.bootstrapImage}" })] : [],
    # Spec 47 "Ausrollen in der Zentrale": the BFF serves the first origin; without the CA (no Factory API yet) it waits (E23.342).
    contains(keys(local.eingabe), "managementPlaneImage") && local.factory_api_bereit ? [yamlencode({ managementPlane = {
      image         = "${local.ecr}/${local.eingabe.managementPlaneImage}"
      publicURL     = local.management_plane.origins[0]
      factoryLogins = [for f in values(local.eingabe.keycloak.factories) : f.login if try(f.login, null) != null]
      secretName    = local.management_plane_secret_name
      agentAPI      = { caPEM = local.agent_api_ca, sha256 = sha256(local.agent_api_ca) }
    } })] : [],
    length(local.event_log_reader) == 0 || !local.factory_api_bereit ? [] : [yamlencode({ eventLogReader = {
      secretName         = local.event_log_reader.zentrale
      agentAPISecretName = local.event_log_reader.stellwerk
    } })],
    length(local.event_log_writer) == 0 || local.event_log_ca == "" ? [] : [yamlencode({ eventLog = merge({
      writerSecretName         = local.event_log_writer.zentrale
      agentAPIWriterSecretName = local.event_log_writer.stellwerk
      schemaSecretName         = local.event_log_schema_secret_name
      caPEM                    = local.event_log_ca
      sha256                   = sha256(local.event_log_ca)
      }, contains(keys(local.event_log_writer), "fab-${local.spec.factory}") ? {
      agentControllerWriterSecretName = local.event_log_writer["fab-${local.spec.factory}"]
      } : {}, length(local.further_writers) == 0 ? {} : {
      # Spec 59 section 12.5: the further Factories' Agent Controllers, each with its own login (systeme.tf).
      agentControllerFactories = local.further_writers
      }, length(local.further_event_log) == 0 ? {} : {
      # E23.340: the further Factories without a Systeme database keep their Event Log (systeme.tf).
      factories = local.further_event_log
    }) })],
    local.systeme_values,
    # Spec 51 (E23.321): the Job of the role temporal logs in as the RDS master from the instance's own secret.
    contains(keys(local.eingabe), "temporalRolle") ? [yamlencode({ temporalRolle = {
      modus           = local.eingabe.temporalRolle
      masterSecretARN = module.rds[0].database.master_secret
      host            = module.rds[0].database.address
      sqlSecretName   = local.temporal_secret_name
      netzCIDR        = local.spec.netz.cidr
      rdsCaPEM        = file("${path.module}/../../temporal/rds-ca/${local.spec.region}-bundle.pem")
      rolleSQL        = file("${path.module}/../../temporal/rolle.sql")
    } })] : [],
    local.forgejo_bootstrap_values,
  )
}

provider "aws" {
  region              = local.spec.region
  allowed_account_ids = [local.spec.account]
  default_tags {
    tags = merge(yamldecode(templatefile("${path.module}/../../tags.yaml", { eigner = "zentrale.${local.name}" })), {
      "fabrik.example.org/installation" = local.name
      "fabrik.example.org/typ"          = local.spec.typ
      "fabrik.example.org/factory"      = local.spec.factory
      "fabrik.example.org/stream"       = "plattform"
      "fabrik.example.org/task"         = "t-1031-zentrale"
      "fabrik.example.org/agent"        = "zentrale"
    })
  }
}

data "aws_eks_cluster" "cell" {
  name = local.name
  lifecycle {
    precondition {
      condition     = terraform.workspace == local.name
      error_message = "The workspace must be the input's cell; the state key binds the Zentrale to it."
    }
    # Spec 47 "Ausrollen in der Zentrale": the browser reaches Keycloak (8443) and Forgejo (8444) under their Service names through
    # port-forwards on 127.0.0.1, the BFF on its origin's port; the cell's tunnel must leave all of them free.
    precondition {
      condition = try(!contains(concat([8443, 8444, try(local.spec.zugang.keycloakPort, 8443)], [
        for o in concat(try(local.eingabe.keycloak.managementPlane.origins, []), try(local.eingabe.keycloak.argoWorkflows.origins, [])) :
        tonumber(try(regex(":([0-9]+)$", o)[0], startswith(o, "https:") ? 443 : 80))
      ]), local.spec.zugang.tunnelPort), false)
      error_message = "spec.zugang.tunnelPort of the cell collides with the Keycloak or Forgejo port-forward (8443, 8444), a Management Plane or an Argo Workflows origin."
    }
    postcondition {
      condition     = !self.vpc_config[0].endpoint_public_access
      error_message = "The root expects the cell's private-only endpoint behind infra/tunnel.sh."
    }
  }
}

locals {
  # infra/tunnel.sh forwards the cell's tunnelPort to the private endpoint; the certificate names the EKS host.
  api_host                 = "https://127.0.0.1:${local.spec.zugang.tunnelPort}"
  api_name                 = trimprefix(data.aws_eks_cluster.cell.endpoint, "https://")
  api_ca                   = base64decode(data.aws_eks_cluster.cell.certificate_authority[0].data)
  keycloak_provider_source = try(local.eingabe.keycloakProvider, null)
}

# The registry login of the account's ECR for the charts of the mirror: opened for the run, never in state or plan (E14.10).
ephemeral "aws_ecr_authorization_token" "ecr" {}

provider "helm" {
  registries = [{
    url      = "oci://${local.ecr}"
    username = ephemeral.aws_ecr_authorization_token.ecr.user_name
    password = ephemeral.aws_ecr_authorization_token.ecr.password
  }]
  kubernetes = {
    host                   = local.api_host
    tls_server_name        = local.api_name
    cluster_ca_certificate = local.api_ca
    insecure               = false
    exec = {
      api_version = "client.authentication.k8s.io/v1beta1"
      command     = "aws"
      args        = ["eks", "get-token", "--cluster-name", local.name, "--region", local.spec.region]
    }
  }
}

# Spec 51 "Wurzel der Zentrale" (E23.321): the provider logs in as Keycloak's bootstrap admin from its Secrets Manager entry,
# read as an ephemeral value at plan and again at apply; it reaches neither state, plan file nor a person's environment.
# Opened only with keycloakBereit (lesen.tf): between run 1 and the wait keycloak-admin the entry has no current version.
locals {
  keycloak_admin_secret = "fabrik/${local.spec.factory}/${local.name}/zentrale/keycloak-bootstrap"
}

# E23.350: a Zentrale installed fresh declares the entry's container; its value is the person's (wait keycloak-admin). Cell 01
# takes the Zentrale over and keeps the entry its PushSecret made (E14.14k).
resource "aws_secretsmanager_secret" "keycloak_admin" {
  count                   = local.eingabe.uebernahme.zentrale ? 0 : 1
  name                    = local.keycloak_admin_secret
  description             = "Login of Keycloak's bootstrap admin for the Keycloak provider of the Zentrale root (spec 51); the value is put by a person"
  recovery_window_in_days = var.endet ? 0 : 7
}

ephemeral "aws_secretsmanager_secret_version" "keycloak_admin" {
  count     = local.keycloak_bereit ? 1 : 0
  secret_id = local.keycloak_admin_secret
}

# External Secrets pushes the entry as a binary value (the default of a PushSecret), a person writes it as a string; both hold
# the same JSON document. Without this the provider gets no login and Keycloak answers 400 (found in Cell 01, 18.11.2026).
locals {
  keycloak_admin = try(
    jsondecode(ephemeral.aws_secretsmanager_secret_version.keycloak_admin[0].secret_string),
    jsondecode(ephemeral.aws_secretsmanager_secret_version.keycloak_admin[0].secret_binary),
    jsondecode(base64decode(ephemeral.aws_secretsmanager_secret_version.keycloak_admin[0].secret_binary)),
    {},
  )
}

# Reached by its Service name through the port-forward of spec 47 "Ausrollen in der Zentrale" (README), verified against the public
# CA of keycloak-tls (lesen.tf); admin-cli in realm master with the bootstrap admin's username and password from the entry above.
provider "keycloak" {
  # The Cell's own forward (spec.zugang.keycloakPort): a fixed 8443 reached whichever Cell held that forward.
  url                 = "https://keycloak.zentrale.svc.cluster.local:${try(local.spec.zugang.keycloakPort, 8443)}"
  root_ca_certificate = local.keycloak_ca
  initial_login       = false
  client_id           = "admin-cli"
  username            = try(local.keycloak_admin.username, null)
  password            = try(local.keycloak_admin.password, null)
}

module "rds" {
  count          = contains(keys(local.eingabe), "rds") ? 1 : 0
  source         = "../rds"
  installation   = local.name
  wegwerf        = contains(keys(local.spec), "wiederaufbauVon")
  endet          = var.endet
  klasse         = local.eingabe.rds.klasse
  speicher_gb    = local.eingabe.rds.speicherGb
  sicherung_tage = local.eingabe.rds.sicherungTage
}

# The EBS key of the Cell root for gp3 (E23.342): its state in the account's state bucket (infra/konten/<account>.yaml), read only
# for a Cell with spec.grundlageVorForgejo.
data "terraform_remote_state" "cell" {
  count     = local.grundlage_vor_forgejo ? 1 : 0
  backend   = "s3"
  workspace = local.name
  config = {
    bucket               = yamldecode(file("${path.module}/../../konten/${local.spec.account}.yaml")).spec.stateBucket.name
    key                  = "cell.tfstate"
    workspace_key_prefix = "installations"
    region               = yamldecode(file("${path.module}/../../konten/${local.spec.account}.yaml")).spec.region
  }
}

resource "helm_release" "cnpg" {
  name             = "cnpg"
  namespace        = "zentrale"
  create_namespace = true
  chart            = local.cnpg_chart
  values           = local.cnpg_values
  timeout          = 600
}

resource "helm_release" "zentrale" {
  name          = "zentrale"
  namespace     = "zentrale"
  chart         = local.chart
  values        = local.zentrale_values
  description   = "chart ${local.chart_sha256}"
  wait_for_jobs = true
  # A first install that failed late leaves a failed record the state does not know (E23.351): the next create installs over it.
  # Helm replaces only a failed or uninstalled last record, never a deployed release; it adopts the objects of the same release.
  # A Cell that takes the release over (Cell 01) never creates it here, so its plan does not carry the attribute (review of E23.351, C1).
  replace = !local.eingabe.uebernahme.zentrale
  # Each release record holds the whole rendered chart (about 0.7 MB): 76 of them made the provider's read fail through the tunnel (E-488).
  max_history = 3
  # shortcut: one install brings up PostgreSQL, Keycloak and Forgejo in 20 min on the lab node; raise if Cell 99 shows it waits longer.
  timeout    = 1200
  depends_on = [helm_release.cnpg, aws_eks_pod_identity_association.forgejo_bootstrap]
  lifecycle {
    precondition {
      condition     = local.keycloak_provider_ready
      error_message = "keycloakProvider needs a successful aarch64 image result at the pinned commit in the account's build bucket, build info naming that commit and JAR, and hash-bound public trust of the running Keycloak (lesen.tf)."
    }
    precondition {
      condition     = local.gelesen_vollstaendig
      error_message = "A Certificate without the CA in its current CertificateRequest, postgres-public-ca without ca.crt, spire/spire-bundle without bundle.crt for the Temporal server, or datenknoten without a Ready node of the pool zentrale-daten (apply spec.datenKnoten of the cell first)."
    }
    precondition {
      condition     = local.eingabe.uebernahme.zentrale || contains(keys(local.eingabe), "bootstrapImage")
      error_message = "A new zentrale release needs bootstrapImage: its pre-install hook creates the Secrets."
    }
  }
}

# The same chart and values rendered without a cluster, so the plan shows the objects the release would hold.
data "helm_template" "zentrale" {
  name      = "zentrale"
  namespace = "zentrale"
  chart     = local.chart
  values    = local.zentrale_values
  # CRDs and the cluster's API list are not needed to render; a fresh cell has neither at plan time.
  validate = false
  lifecycle {
    precondition {
      condition     = local.keycloak_provider_ready
      error_message = "keycloakProvider needs a successful aarch64 image result at the pinned commit in the account's build bucket, build info naming that commit and JAR, and hash-bound public trust of the running Keycloak (lesen.tf)."
    }
  }
}

# With keycloakBereit: false (lesen.tf) the module and everything written with Keycloak wait; the address stays module.keycloak.
module "keycloak" {
  lifecycle {
    enabled = local.keycloak_bereit
  }
  source    = "../keycloak"
  factories = local.eingabe.keycloak.factories
  rollen    = try(local.eingabe.keycloak.rollen, { factory = [], stream = [] })
  # Spec 47 "Anmeldeseite": the login page names the Factory of the cell manifest, the same one whose secret the BFF reads.
  management_plane = local.management_plane == null ? null : { origins = local.management_plane.origins, name = local.spec.factory, einwilligung = try(local.management_plane.einwilligung, []) }
  argo_workflows   = try(local.eingabe.keycloak.argoWorkflows, null)
  temporal         = try(local.temporal.server, false)
  # Spec 24 "Einwilligung am stehenden Task einer Capability": the client of the agent ausfuehrer of each stream.
  ausfuehrer = try(tobool(local.eingabe.keycloak.ausfuehrer), false)
  # The chart's realm import always holds the client forgejo: group /forgejo and claim group_paths (spec 12 E19.94).
  forgejo = true
  # Spec 24 "Claim person": the user profile carries the attribute as soon as an account can hold it.
  person = local.organisation != null
  # Spec 11 "Abbau einer Cell": a teardown deletes every Keycloak object while Keycloak and its login still stand; a failed call
  # leaves both, so the next teardown can finish.
  nach = [helm_release.zentrale.id, aws_secretsmanager_secret.keycloak_admin[*].id]
}

# Client secret of argo-workflows (spec 48 section 6.2), written only into the container bau-ci/argo-server-sso that
# infra/external-secrets declares without a value; ESO brings it to the Argo server in bau-ci. Raising the version writes again.
resource "aws_secretsmanager_secret_version" "argo_workflows" {
  count                    = try(local.eingabe.keycloak.argoWorkflows, null) == null || !local.keycloak_bereit ? 0 : 1
  secret_id                = "fabrik/${local.spec.factory}/${local.name}/bau-ci/argo-server-sso"
  secret_string_wo         = module.keycloak.argo_workflows_client_secret
  secret_string_wo_version = 1
}

# Client secret and session key of the Management Plane BFF (spec 47 "Anmeldung über Keycloak") in one secret, written only;
# the session key is random and never in the state. ESO brings both into the BFF's Pod as files. Raising the version rotates the key.
# The name lies under fabrik/<factory>/<installation>/zentrale/, the only prefix the ESO role of namespace zentrale reads (spec 51).
locals {
  management_plane             = try(local.eingabe.keycloak.managementPlane, null)
  management_plane_secret_name = "fabrik/${local.spec.factory}/${local.name}/zentrale/management-plane"
  # An input with the BFF waits with what reads the Factory API's namespace (BFF, Event Log, Systeme) until that API runs: before
  # it neither namespace stellwerk nor the stores of External Secrets exist in a new Cell (spec 11, Reihenfolge einer leeren Cell).
  # The CA of the Factory API's Certificate decides (lesen.tf), read fresh on every plan and apply.
  factory_api_bereit = !contains(keys(local.eingabe), "managementPlaneImage") || local.agent_api_ca != null
}

ephemeral "aws_secretsmanager_random_password" "session_key" {
  count           = local.management_plane == null ? 0 : 1
  password_length = 32
}

resource "aws_secretsmanager_secret" "management_plane" {
  count                   = local.management_plane == null ? 0 : 1
  name                    = local.management_plane_secret_name
  description             = "OIDC client secret and session cookie key of the Management Plane BFF (spec 47)"
  recovery_window_in_days = var.endet ? 0 : 7
}

resource "aws_secretsmanager_secret_version" "management_plane" {
  count     = local.keycloak_bereit ? length(aws_secretsmanager_secret.management_plane) : 0
  secret_id = aws_secretsmanager_secret.management_plane[0].id
  # The BFF wants the session key as base64 of 32 bytes; 32 random printable characters are those bytes.
  secret_string_wo = jsonencode({
    client-secret = module.keycloak.management_plane_client_secret
    session-key   = base64encode(ephemeral.aws_secretsmanager_random_password.session_key[0].random_password)
  })
  secret_string_wo_version = 1
}

# Client secret of the cell's Factory Operator account factory-operator-<f> (spec 20 E18.16), written only into the container that
# infra/external-secrets declares without a value; ESO brings it into fabrik-system as a file. Raising the version writes it again.
resource "aws_secretsmanager_secret_version" "factory_operator" {
  count                    = contains(keys(local.eingabe.keycloak.factories), local.spec.factory) && local.keycloak_bereit ? 1 : 0
  secret_id                = "fabrik/${local.spec.factory}/${local.name}/fabrik-system/factory-operator-keycloak"
  secret_string_wo         = module.keycloak.operator_client_secrets[local.spec.factory]
  secret_string_wo_version = 1
}

# Client secret of the Factory API's Keycloak reader factory-api-members-<f> (spec 47 "Mitglieder und Gruppen aus Keycloak", E18.19),
# the same way into the container stellwerk/keycloak-members; ESO brings it into the agent-api Pod as a file.
resource "aws_secretsmanager_secret_version" "members_reader" {
  count                    = contains(keys(local.eingabe.keycloak.factories), local.spec.factory) && local.keycloak_bereit ? 1 : 0
  secret_id                = "fabrik/${local.spec.factory}/${local.name}/stellwerk/keycloak-members"
  secret_string_wo         = module.keycloak.reader_client_secrets[local.spec.factory]
  secret_string_wo_version = 1
}

# Client secret of the Gate Service's client gate-service-<f> (spec 56 section 12.1, E23.114), the same way into the container
# stellwerk/gate-service-keycloak; ESO brings it into stellwerk as the Secret gate-service-keycloak (E23.122).
resource "aws_secretsmanager_secret_version" "gate_client" {
  count                    = contains(keys(local.eingabe.keycloak.factories), local.spec.factory) && local.keycloak_bereit ? 1 : 0
  secret_id                = "fabrik/${local.spec.factory}/${local.name}/stellwerk/gate-service-keycloak"
  secret_string_wo         = module.keycloak.gate_client_secrets[local.spec.factory]
  secret_string_wo_version = 1
}

# Synthetic acceptance identities (spec 12 "Abnahme-Identität in Cell 01", E-195 point 3): this root is the one writer of the user,
# of exactly its memberships and of its password. The password is random, never in the state, and goes write-only to Keycloak and
# to a container under …/abnahme/, a prefix no ESO role reads; raising version in the input rotates both in one plan
# (both take the same version). The module stays without users and memberships (E-87).
#
# The accounts of a declared organisation (spec 12 "Organisation des Streams unternehmen", E23.20) are a second source of the same
# objects: the generated file organisation/<stream>.json beside the input, every account with the input's one password version.
# An account that names its person carries exactly that attribute (spec 24 "Claim person"). Every account holds the same roles and
# groups in each Factory of organisation.factories, the only source of its Factory (spec 11 "Keine gebundenen Namen", spec 59
# section 12.5): one user, one password, the memberships repeated per Factory, so the same role test runs against either.
locals {
  organisation = try(local.eingabe.keycloak.organisation, null)
  # The splat is empty without the key: a conditional would have to unify accounts of different shapes into one type.
  organisation_konten = flatten([for o in local.organisation[*] : [
    for k in jsondecode(file("${path.module}/../eingabe/organisation/${o.stream}.json")).konten : merge(k, {
      version   = o.version
      factories = o.factories
    })
  ]])
  # Spec 12 E21.138: freigabe offen declares an account whose record does not exist yet; none of its objects is applied.
  konten = concat([for a in try(local.eingabe.keycloak.abnahme, []) : merge(a, { factories = [a.factory] }) if try(a.freigabe, "") != "offen"], local.organisation_konten)
  person = { for a in local.konten : a.name => a.person if can(a.person) }
  abnahme = { for a in local.konten : a.name => {
    version = a.version
    gruppen = sort(distinct(concat(
      flatten([for f in a.factories : [for r in a.factoryRollen : "/fabrik/${f}/${r}"]]),
      flatten([for f in a.factories : [for s, rollen in a.streamRollen : [for r in rollen : "/fabrik/${f}/stream/${s}/${r}"]]]),
      try(a.forgejo, false) ? ["/forgejo"] : [],
      # The read-only marker of its factory (spec 46 §3.1 "Nur lesende Konten", E14.53): this root is its only writer.
      try(a.nurLesen, false) ? [for f in a.factories : "/fabrik/${f}/nur-lesen"] : [],
      # A free group of the Factory, the Bearbeitung or a Beteiligte of a Capability (spec 12 E21.138); the plan guard asks its record.
      flatten([for f in a.factories : [for g in try(a.gruppen, []) : "/fabrik/${f}/gruppe/${g}"]]),
    )))
    container = "fabrik/${local.spec.factory}/${local.name}/abnahme/${a.name}"
  } }
  # Written only with Keycloak ready, all four objects of an identity together.
  abnahme_bereit = local.keycloak_bereit ? local.abnahme : {}
}

ephemeral "aws_secretsmanager_random_password" "abnahme" {
  for_each = local.abnahme_bereit
  # Alphanumeric only: the value is typed into a login form.
  password_length     = 40
  exclude_punctuation = true
}

resource "keycloak_user" "abnahme" {
  for_each = local.abnahme_bereit
  realm_id = module.keycloak.realm
  username = each.key
  enabled  = true
  # The display name and the reserved mail domain mark the account as synthetic in every view; a complete, verified profile
  # keeps Keycloak from asking for one after the password.
  first_name     = "Synthetische Abnahme"
  last_name      = each.key
  email          = "${each.key}@example.invalid"
  email_verified = true
  attributes     = contains(keys(local.person), each.key) ? { person = local.person[each.key] } : null
  initial_password {
    value_wo         = ephemeral.aws_secretsmanager_random_password.abnahme[each.key].random_password
    value_wo_version = each.value.version
    temporary        = false
  }
}

resource "keycloak_user_groups" "abnahme" {
  for_each   = local.abnahme_bereit
  realm_id   = module.keycloak.realm
  user_id    = keycloak_user.abnahme[each.key].id
  group_ids  = [for g in each.value.gruppen : merge(module.keycloak.leaf_ids, module.keycloak.free_ids)[g]]
  exhaustive = true
}

resource "aws_secretsmanager_secret" "abnahme" {
  for_each                = local.abnahme_bereit
  name                    = each.value.container
  description             = "Password of the synthetic acceptance identity ${each.key}; read only by the login module of the live acceptance (spec 12)"
  recovery_window_in_days = var.endet ? 0 : 7
  # With the user: the identity is planned whole or not at all.
  depends_on = [keycloak_user.abnahme]
}

resource "aws_secretsmanager_secret_version" "abnahme" {
  for_each                 = local.abnahme_bereit
  secret_id                = aws_secretsmanager_secret.abnahme[each.key].id
  secret_string_wo         = jsonencode({ password = ephemeral.aws_secretsmanager_random_password.abnahme[each.key].random_password })
  secret_string_wo_version = each.value.version
  # After the user: if Keycloak refuses the password, the container keeps the old one and both still agree.
  depends_on = [keycloak_user.abnahme]
}

# The client of local agents at the Factory MCP (spec 24 "Client für lokale Agents", E-235 point 5): public, device flow only,
# 900 s, no scope at all, so the token carries only the claims of its own four mappers. It grants no role; the Factory API
# reckons rights from the groups of the human who approves the device flow.
resource "keycloak_openid_client" "lokaler_agent" {
  count                                     = try(local.eingabe.keycloak.lokalerAgent, false) && local.keycloak_bereit ? 1 : 0
  realm_id                                  = module.keycloak.realm
  client_id                                 = "lokaler-agent"
  name                                      = "Lokaler Agent"
  access_type                               = "PUBLIC"
  oauth2_device_authorization_grant_enabled = true
  standard_flow_enabled                     = false
  implicit_flow_enabled                     = false
  direct_access_grants_enabled              = false
  service_accounts_enabled                  = false
  standard_token_exchange_enabled           = false
  full_scope_allowed                        = false
  consent_required                          = false
  access_token_lifespan                     = "900"
  extra_config                              = { "access.token.signed.response.alg" = "RS256" }
}

# Empty, so neither basic, profile, roles nor offline_access reach the token.
resource "keycloak_openid_client_default_scopes" "lokaler_agent" {
  count          = length(keycloak_openid_client.lokaler_agent)
  realm_id       = module.keycloak.realm
  client_id      = keycloak_openid_client.lokaler_agent[0].id
  default_scopes = []
}

resource "keycloak_openid_client_optional_scopes" "lokaler_agent" {
  count           = length(keycloak_openid_client.lokaler_agent)
  realm_id        = module.keycloak.realm
  client_id       = keycloak_openid_client.lokaler_agent[0].id
  optional_scopes = []
}

# Without the scope basic the token would have no sub.
resource "keycloak_openid_sub_protocol_mapper" "lokaler_agent" {
  count                      = length(keycloak_openid_client.lokaler_agent)
  realm_id                   = module.keycloak.realm
  client_id                  = keycloak_openid_client.lokaler_agent[0].id
  name                       = "sub"
  add_to_access_token        = true
  add_to_token_introspection = true
}

resource "keycloak_openid_audience_protocol_mapper" "lokaler_agent" {
  count                      = length(keycloak_openid_client.lokaler_agent)
  realm_id                   = module.keycloak.realm
  client_id                  = keycloak_openid_client.lokaler_agent[0].id
  name                       = "audience-factory-mcp"
  included_custom_audience   = "factory-mcp"
  add_to_id_token            = false
  add_to_access_token        = true
  add_to_token_introspection = true
}

resource "keycloak_openid_group_membership_protocol_mapper" "lokaler_agent" {
  count                      = length(keycloak_openid_client.lokaler_agent)
  realm_id                   = module.keycloak.realm
  client_id                  = keycloak_openid_client.lokaler_agent[0].id
  name                       = "groups"
  claim_name                 = "groups"
  full_path                  = true
  add_to_id_token            = false
  add_to_access_token        = true
  add_to_userinfo            = false
  add_to_token_introspection = true
}

# Spec 24 "Claim person" (E23.20): one value from the user attribute alone; an account without it gets no claim.
resource "keycloak_openid_user_attribute_protocol_mapper" "lokaler_agent" {
  count                      = length(keycloak_openid_client.lokaler_agent)
  realm_id                   = module.keycloak.realm
  client_id                  = keycloak_openid_client.lokaler_agent[0].id
  name                       = "person"
  user_attribute             = "person"
  claim_name                 = "person"
  claim_value_type           = "String"
  multivalued                = false
  aggregate_attributes       = false
  add_to_id_token            = false
  add_to_access_token        = true
  add_to_userinfo            = false
  add_to_token_introspection = false
}

# The Factory API's Event Log reader (spec 51 E14.22): one random password for the CNPG role factory_api_leser, which reads it in
# zentrale, and for the Factory API's pgpass in stellwerk. Each ESO role reads only its namespace's prefix, so the same write-only
# value goes into two containers; raising the version rotates both.
locals {
  event_log_reader = contains(keys(local.eingabe.keycloak.factories), local.spec.factory) ? {
    for ns in ["zentrale", "stellwerk"] : ns => "fabrik/${local.spec.factory}/${local.name}/${ns}/event-log-leser"
  } : {}
}

ephemeral "aws_secretsmanager_random_password" "event_log_reader" {
  count = length(local.event_log_reader) > 0 ? 1 : 0
  # Alphanumeric only: the value stands unquoted in a pgpass line.
  password_length     = 32
  exclude_punctuation = true
}

resource "aws_secretsmanager_secret" "event_log_reader" {
  for_each                = local.event_log_reader
  name                    = each.value
  description             = "Password of the PostgreSQL role factory_api_leser, the Factory API's Event Log reader (spec 51 E14.22)"
  recovery_window_in_days = var.endet ? 0 : 7
}

resource "aws_secretsmanager_secret_version" "event_log_reader" {
  for_each                 = aws_secretsmanager_secret.event_log_reader
  secret_id                = each.value.id
  secret_string_wo         = jsonencode({ password = ephemeral.aws_secretsmanager_random_password.event_log_reader[0].random_password })
  secret_string_wo_version = 1
}

# The Event Log writer (spec 51 E14.23) the same way as the reader: one password for the role factory_api_schreiber and the Factory
# API's pgpass; plus the password of event_log_schema, the login of the chart's schema Job. eventLog goes to the release only with
# the public CNPG CA (lesen.tf), so a fresh cell without the cluster renders no writer.
locals {
  # Spec 51 E5.2k: with the Temporal server the factory's Agent Controller writes too, from the host namespace fab-<factory>.
  event_log_writer = merge(
    { for ns, name in local.event_log_reader : ns => replace(name, "/event-log-leser", "/event-log-schreiber") },
    length(local.event_log_reader) > 0 && try(local.temporal.server, false) ? {
      "fab-${local.spec.factory}" = "fabrik/${local.spec.factory}/${local.name}/fab-${local.spec.factory}/event-log-schreiber"
    } : {},
  )
  # The third container came later; version 2 writes one fresh password into all three in the same plan.
  event_log_writer_version     = contains(keys(local.event_log_writer), "fab-${local.spec.factory}") ? 2 : 1
  event_log_schema_secret_name = "fabrik/${local.spec.factory}/${local.name}/zentrale/event-log-schema"
  # Public CA of the CNPG cluster (lesen.tf); only with the Factory API, whose Event Log reader eventLog needs (E23.342).
  event_log_ca = local.factory_api_bereit && local.postgres_ca != null ? local.postgres_ca : ""
}

ephemeral "aws_secretsmanager_random_password" "event_log_writer" {
  count               = length(local.event_log_writer) > 0 ? 1 : 0
  password_length     = 32
  exclude_punctuation = true
}

resource "aws_secretsmanager_secret" "event_log_writer" {
  for_each                = local.event_log_writer
  name                    = each.value
  description             = "Password of the PostgreSQL role factory_api_schreiber, the Factory API's Event Log writer (spec 51 E14.23)"
  recovery_window_in_days = var.endet ? 0 : 7
}

resource "aws_secretsmanager_secret_version" "event_log_writer" {
  for_each                 = aws_secretsmanager_secret.event_log_writer
  secret_id                = each.value.id
  secret_string_wo         = jsonencode({ password = ephemeral.aws_secretsmanager_random_password.event_log_writer[0].random_password })
  secret_string_wo_version = local.event_log_writer_version
}

ephemeral "aws_secretsmanager_random_password" "event_log_schema" {
  count               = length(local.event_log_writer) > 0 ? 1 : 0
  password_length     = 32
  exclude_punctuation = true
}

resource "aws_secretsmanager_secret" "event_log_schema" {
  count                   = length(local.event_log_writer) > 0 ? 1 : 0
  name                    = local.event_log_schema_secret_name
  description             = "Password of the PostgreSQL role event_log_schema, the login of the Event Log schema Job (spec 51 E14.23)"
  recovery_window_in_days = var.endet ? 0 : 7
}

resource "aws_secretsmanager_secret_version" "event_log_schema" {
  count                    = length(aws_secretsmanager_secret.event_log_schema)
  secret_id                = aws_secretsmanager_secret.event_log_schema[0].id
  secret_string_wo         = jsonencode({ password = ephemeral.aws_secretsmanager_random_password.event_log_schema[0].random_password })
  secret_string_wo_version = 1
}

# Temporal on the Zentrale database (spec 10 "Betrieb in der Zentrale der Cell 01", E5.2i): the role's password is random, never in
# the state, and reaches the release only through ESO; the chart comes from the mirror by digest like cnpg, the values from
# infra/temporal plus what depends on this cell. server: false creates only the secret, so Root can set LOGIN before the release.
locals {
  temporal             = try(local.eingabe.temporal, null)
  temporal_secret_name = "fabrik/${local.spec.factory}/${local.name}/zentrale/temporal-sql"
  temporal_pin         = one([for l in split("\n", file("${path.module}/../../spiegel/images.txt")) : trimspace(l) if startswith(trimspace(l), "go.temporal.io/helm-charts/temporal:")])
  temporal_source      = regex("^([^@]+):[^:/@]+@(sha256:[0-9a-f]{64})$", local.temporal_pin)
  temporal_chart       = "oci://${local.ecr}/spiegel/${local.temporal_source[0]}@${local.temporal_source[1]}"
  # Public trust bundle of SPIRE from spire/spire-bundle (lesen.tf).
  spire_bundle = length(data.kubernetes_resources.spire_bundle) == 0 ? "" : (data.kubernetes_resources.spire_bundle[0].objects == null ? 0 : length(data.kubernetes_resources.spire_bundle[0].objects)) == 1 ? data.kubernetes_resources.spire_bundle[0].objects[0].data["bundle.crt"] : ""
  temporal_values = try(local.temporal.server, false) ? [
    file("${path.module}/../../temporal/values.yaml"),
    yamlencode({
      server = {
        image = { repository = "${local.ecr}/spiegel/docker.io/temporalio/server" }
        config = {
          persistence = { datastores = {
            for store in ["default", "visibility"] : store => { sql = { connectAddr = "${module.rds[0].database.address}:${module.rds[0].database.port}" } }
          } }
          # fab-<f> for the platform's workflows, fab-<f>-<s> for the capabilities of each stream (E-194 question 9).
          namespaces = { namespace = [for n in flatten([for f in sort(keys(local.eingabe.keycloak.factories)) : concat(["fab-${f}"], [for s in sort(try(local.eingabe.keycloak.factories[f].streams, [])) : "fab-${f}-${s}"])]) : { name = n, retention = "${local.temporal.retentionTage}d" }] }
        }
      }
      admintools = { image = { repository = "${local.ecr}/spiegel/docker.io/temporalio/admin-tools" } }
      fabrik = {
        sqlSecretName  = local.temporal_secret_name
        rdsCaPEM       = file("${path.module}/../../temporal/rds-ca/${local.spec.region}-bundle.pem")
        spireBundlePEM = local.spire_bundle
        factories      = sort(keys(local.eingabe.keycloak.factories))
      }
    }),
  ] : []
}

ephemeral "aws_secretsmanager_random_password" "temporal_sql" {
  count               = local.temporal == null ? 0 : 1
  password_length     = 32
  exclude_punctuation = true
}

resource "aws_secretsmanager_secret" "temporal_sql" {
  count                   = local.temporal == null ? 0 : 1
  name                    = local.temporal_secret_name
  description             = "Password of the PostgreSQL role temporal on the Zentrale database (spec 10)"
  recovery_window_in_days = var.endet ? 0 : 7
}

resource "aws_secretsmanager_secret_version" "temporal_sql" {
  count                    = length(aws_secretsmanager_secret.temporal_sql)
  secret_id                = aws_secretsmanager_secret.temporal_sql[0].id
  secret_string_wo         = jsonencode({ password = ephemeral.aws_secretsmanager_random_password.temporal_sql[0].random_password })
  secret_string_wo_version = 1
}

resource "helm_release" "temporal" {
  count         = length(local.temporal_values) > 0 ? 1 : 0
  name          = "temporal"
  namespace     = "zentrale"
  chart         = local.temporal_chart
  values        = local.temporal_values
  wait_for_jobs = true
  # shortcut: schema setup of both databases on db.t4g.micro plus five pods; raise if the first apply shows it waits longer.
  timeout = 900
  # The secret comes from the run with server: false; an empty SPIRE bundle stops the release's precondition and the chart's render.
  depends_on = [helm_release.zentrale]
}

# Takeover of what already runs (spec 51); a switch stays on afterwards, an import of a managed object changes nothing.
import {
  for_each = local.eingabe.uebernahme.cnpg ? toset(["zentrale/cnpg"]) : toset([])
  to       = helm_release.cnpg
  id       = each.value
}

import {
  for_each = local.eingabe.uebernahme.zentrale ? toset(["zentrale/zentrale"]) : toset([])
  to       = helm_release.zentrale
  id       = each.value
}

import {
  for_each = local.eingabe.uebernahme.realm && local.keycloak_bereit ? toset(["fabrik"]) : toset([])
  to       = module.keycloak.keycloak_realm.fabrik
  id       = each.value
}

output "abnahme" {
  description = "Per acceptance identity its leaf groups and the name of its password container; never a value (spec 12)."
  value       = { for name, a in local.abnahme : name => { gruppen = a.gruppen, container = a.container } }
}

output "organisation" {
  description = "Per account of the declared organisation the ID of its Keycloak user, the sub of its tokens (spec 12 \"Organisation des Streams unternehmen\"); never a value of a secret."
  value       = { for k in local.organisation_konten : k.name => keycloak_user.abnahme[k.name].id if contains(keys(keycloak_user.abnahme), k.name) }
}

output "database" {
  description = "Address, port, master secret ARN and final snapshot name of the Zentrale database; null without rds."
  value       = one(module.rds[*].database)
}
