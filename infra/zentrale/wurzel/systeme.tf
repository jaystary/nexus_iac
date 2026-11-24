# The database of the systems, factory_pilot_systeme (spec 51 section E21.32, spec 59 section 6.1), the same way as the Event Log
# (main.tf): one random password for the CNPG role systeme_api, which reads it in zentrale, and for the Factory API's pgpass in
# stellwerk; plus the password of systeme_schema, the login of the chart's schema Job. Each ESO role reads only its namespace's
# prefix, so the pair holds the same write-only value in two containers with the same version.
locals {
  # Spec 59 section 6.1 "Systeme-Verzeichnis als Eingabe" (E23.340): only the input's entry for the manifest's Factory turns the
  # Systeme database on; its directory holds the files the chart's Jobs mount.
  systeme_eintrag            = one([for e in try(local.eingabe.systeme, []) : e if e.factory == local.spec.factory])
  systeme_api                = local.systeme_eintrag == null ? {} : { for ns, name in local.event_log_reader : ns => replace(name, "/event-log-leser", "/systeme-api") }
  systeme_schema_secret_name = "fabrik/${local.spec.factory}/${local.name}/zentrale/systeme-schema"
  # To the release exactly when eventLog goes there: without the CNPG cluster there is no database to write.
  # systemeRuecksetzen (spec 59 section 6.1, E23.322) with the Cell's datenklasse; without it the values stay as before.
  systeme_values = length(local.systeme_api) == 0 || length(local.event_log_writer) == 0 || local.event_log_ca == "" ? [] : [yamlencode({ systeme = merge({
    schemaSecretName   = local.systeme_schema_secret_name
    apiSecretName      = local.systeme_api.zentrale
    agentAPISecretName = local.systeme_api.stellwerk
    sql                = { for f in fileset("${path.module}/../../../${local.systeme_eintrag.sql}", "**") : f => file("${path.module}/../../../${local.systeme_eintrag.sql}/${f}") if !endswith(f, ".terragrunt-source-manifest") }
    }, contains(keys(local.eingabe), "systemeRuecksetzen") ? {
    ruecksetzen = { revision = local.eingabe.systemeRuecksetzen, datenklasse = local.spec.datenklasse }
  } : {}, length(local.further_systeme) == 0 ? {} : { factories = local.further_systeme }) })]
}

ephemeral "aws_secretsmanager_random_password" "systeme_api" {
  count = length(local.systeme_api) > 0 ? 1 : 0
  # Alphanumeric only: the value stands unquoted in a pgpass line.
  password_length     = 32
  exclude_punctuation = true
}

resource "aws_secretsmanager_secret" "systeme_api" {
  for_each                = local.systeme_api
  name                    = each.value
  description             = "Password of the PostgreSQL role systeme_api, the Factory API's login at factory_pilot_systeme (spec 51 E21.32)"
  recovery_window_in_days = var.endet ? 0 : 7
}

resource "aws_secretsmanager_secret_version" "systeme_api" {
  for_each                 = aws_secretsmanager_secret.systeme_api
  secret_id                = each.value.id
  secret_string_wo         = jsonencode({ password = ephemeral.aws_secretsmanager_random_password.systeme_api[0].random_password })
  secret_string_wo_version = 1
}

ephemeral "aws_secretsmanager_random_password" "systeme_schema" {
  count               = length(local.systeme_api) > 0 ? 1 : 0
  password_length     = 32
  exclude_punctuation = true
}

resource "aws_secretsmanager_secret" "systeme_schema" {
  count                   = length(local.systeme_api) > 0 ? 1 : 0
  name                    = local.systeme_schema_secret_name
  description             = "Password of the PostgreSQL role systeme_schema, the login of the schema Job of factory_pilot_systeme (spec 51 E21.32)"
  recovery_window_in_days = var.endet ? 0 : 7
}

resource "aws_secretsmanager_secret_version" "systeme_schema" {
  count                    = length(aws_secretsmanager_secret.systeme_schema)
  secret_id                = aws_secretsmanager_secret.systeme_schema[0].id
  secret_string_wo         = jsonencode({ password = ephemeral.aws_secretsmanager_random_password.systeme_schema[0].random_password })
  secret_string_wo_version = 1
}

# Spec 59 section 12.5 (E23.316): the further Factories of keycloak.factories beside the cell manifest's. Each gets its own roles
# on pilot's server (systeme_api_<f>, systeme_schema_<f>, factory_api_leser_<f>, factory_api_schreiber_<f>), so one random password
# per login: its systems' API and schema Job, its Factory API's reader and writer of the Event Log and, with the Temporal server,
# the same writer for its Agent Controller; under the manifest's prefix where the ESO roles of zentrale, stellwerk and fab-<f>
# read. Nothing of the manifest's Factory changes.
locals {
  further_factories = length(local.event_log_reader) == 0 ? [] : sort([for f in keys(local.eingabe.keycloak.factories) : f if f != local.spec.factory])
  # E23.340: the logins of the systems only for a further Factory with its own entry under systeme; every further Factory keeps
  # its Event Log, those without an entry through eventLog.factories (main.tf).
  further_systeme   = length(local.systeme_api) == 0 ? [] : sort([for e in local.eingabe.systeme : e.factory if e.factory != local.spec.factory])
  further_event_log = [for f in local.further_factories : f if !contains(local.further_systeme, f)]
  further_writers   = try(local.temporal.server, false) ? local.further_factories : []
  further_logins = merge(concat([{}], [for f in local.further_systeme : {
    "${f}/systeme_api/zentrale"    = "fabrik/${local.spec.factory}/${local.name}/zentrale/systeme-api-${f}"
    "${f}/systeme_api/stellwerk"   = "fabrik/${local.spec.factory}/${local.name}/stellwerk/systeme-api-${f}"
    "${f}/systeme_schema/zentrale" = "fabrik/${local.spec.factory}/${local.name}/zentrale/systeme-schema-${f}"
    }], [for f in local.further_factories : {
    "${f}/event_log_leser/zentrale"      = "fabrik/${local.spec.factory}/${local.name}/zentrale/event-log-leser-${f}"
    "${f}/event_log_leser/stellwerk"     = "fabrik/${local.spec.factory}/${local.name}/stellwerk/event-log-leser-${f}"
    "${f}/event_log_schreiber/zentrale"  = "fabrik/${local.spec.factory}/${local.name}/zentrale/event-log-schreiber-${f}"
    "${f}/event_log_schreiber/stellwerk" = "fabrik/${local.spec.factory}/${local.name}/stellwerk/event-log-schreiber-${f}"
    }], [for f in local.further_writers : {
    "${f}/event_log_schreiber/fab-${f}" = "fabrik/${local.spec.factory}/${local.name}/fab-${f}/event-log-schreiber"
  }])...)
}

ephemeral "aws_secretsmanager_random_password" "further_factory" {
  for_each            = toset([for k in keys(local.further_logins) : join("/", slice(split("/", k), 0, 2))])
  password_length     = 32
  exclude_punctuation = true
}

resource "aws_secretsmanager_secret" "further_factory" {
  for_each                = local.further_logins
  name                    = each.value
  description             = "Password of the PostgreSQL login ${split("/", each.key)[1]} of the further Factory ${split("/", each.key)[0]} (spec 59 section 12.5)"
  recovery_window_in_days = var.endet ? 0 : 7
  # The provider's default tag names the manifest's Factory; this container belongs to the further one.
  tags = { "fabrik.example.org/factory" = split("/", each.key)[0] }
}

resource "aws_secretsmanager_secret_version" "further_factory" {
  for_each                 = aws_secretsmanager_secret.further_factory
  secret_id                = each.value.id
  secret_string_wo         = jsonencode({ password = ephemeral.aws_secretsmanager_random_password.further_factory[join("/", slice(split("/", each.key), 0, 2))].random_password })
  secret_string_wo_version = 1
}
