# Secrets Manager access of a Cell's namespaces for the External Secrets Operator:
# one IRSA role per namespace, trusted only by that namespace's ServiceAccount external-secrets and
# reading only fabrik/<factory>/<installation>/<namespace>/*, plus the secret containers. Values never enter this root or its state.
# While running Secrets move over, a role may also create exactly the entries its PushSecrets take over.
terraform {
  required_version = ">= 1.11.0"
  required_providers {
    aws = { source = "hashicorp/aws", version = "6.69.1" }
  }
  # Only the bucket comes from `tofu init -backend-config=bucket=…`; the workspace is the Cell, so the state lands at
  # installations/<installation>/external-secrets.tfstate.
  backend "s3" {
    key                  = "external-secrets.tfstate"
    workspace_key_prefix = "installations"
    region               = "eu-central-1"
    encrypt              = true
    use_lockfile         = true
  }
}

variable "endet" {
  type        = bool
  nullable    = false
  description = "true for a throw-away Cell: the roll-out runner passes the one decision of infra/installationen/check.py (ende_grund). Its secrets then go without recovery window, so the teardown leaves no name pending; a permanent Cell passes false and keeps it."
  # The variable alone says nothing more; the refusal for a permanent Cell needs its manifest, so it is the precondition on
  # data.aws_eks_cluster.cell (shortcut: a validation naming var.eingabe would hold it earlier, once a plan here proves it).
  validation {
    condition     = contains([true, false], var.endet)
    error_message = "endet is true or false, the decision of infra/installationen/check.py (ende_grund)."
  }
}

variable "eingabe" {
  type        = string
  description = "Input file infra/external-secrets/eingabe/<installation>.yaml (schema eingabe/external-secrets.schema.json); its installation must equal the workspace."
  validation {
    condition     = endswith(var.eingabe, ".yaml")
    error_message = "eingabe is the path of a YAML input file."
  }
}

locals {
  eingabe      = yamldecode(file(var.eingabe))
  installation = local.eingabe.installation
  spec         = yamldecode(file("${path.module}/../installationen/${local.installation}.yaml")).spec
  konto        = yamldecode(file("${path.module}/../konten/${local.spec.account}.yaml")).spec
  # The slash before * keeps zentrale away from zentrale-probe.
  praefix = { for ns, _ in local.eingabe.namensraeume : ns => "fabrik/${local.spec.factory}/${local.installation}/${ns}/" }
  secrets = merge({}, [for ns, names in local.eingabe.namensraeume : { for n in names : "${ns}/${n}" => { ns = ns, name = "${local.praefix[ns]}${n}" } }]...)
  # Namespace -> ECR repository prefixes its role may pull from (Argo CD's repo-creds).
  ecr = try(local.eingabe.ecr, {})
  # Namespace -> running Secrets its PushSecrets copy once; never also a container, see the precondition.
  uebernahme = try(local.eingabe.uebernahme, {})
  # Namespace -> name -> a Secret no running writer has in a new Cell: one random value per Secret for the fields
  # under zufall, fixed fields under fest, where "{zufall}" stands for it. Written write-only, never in the state; a new
  # version writes a new random value (the rotation of docs/SPEC.md 6.8).
  erzeugen = merge({}, [for ns, names in try(local.eingabe.erzeugen, {}) : { for n, s in names : "${ns}/${n}" => {
    ns = ns, name = "${local.praefix[ns]}${n}", felder = merge({ for f in try(s.zufall, []) : f => "{zufall}" }, try(s.fest, {})), version = try(s.version, 1)
  } }]...)
  # The role of zentrale reads the RDS-managed master login of the installation's database for the Job datenbank-rollen of
  # the release zentrale: the secret RDS tags with the instance <installation>-zentrale of infra/datenbank, or with an
  # instance restored from it to a minute, <installation>-zentrale-<YYYYMMDDHHMM> (spec.datenbank.endpunkt). IAM's ? matches
  # any character, so the pattern allows any twelve; infra/installationen/check.py refuses an installation name with
  # -zentrale-, so no other installation's instance has such a name.
  rds_master                            = try(local.eingabe.rdsMaster, false)
  has_core                              = try(local.spec.core, null) != null
  core_adapters_list_valid              = try(local.spec.core, null) == null || !contains(try(keys(local.spec.core), []), "adapters") || (can([for x in local.spec.core.adapters : x]) && !can(keys(local.spec.core.adapters)))
  enterprise_rds_adapters               = [for a in try([for x in local.spec.core.adapters : x], []) : a if try(a.kind, null) == "schema-pg-rds"]
  has_enterprise_db                     = length(local.enterprise_rds_adapters) > 0
  installation_ready                    = try(local.spec.workspaces.installationReady == true, false)
  layer_supports_schema_pg_rds          = contains(try(jsondecode(file("${path.module}/../installation/schema/installation.schema.json"))["$defs"].coreAdapterDeclared.properties.kind.enum, []), "schema-pg-rds")
  enterprise_adapter_ns                 = local.has_enterprise_db ? "adapter-${local.enterprise_rds_adapters[0].name}" : null
  enterprise_db_secret_names            = ["enterprise-owner-db", "enterprise-api-db", "catalog-writer-db"]
  enterprise_seal_key_name              = local.has_enterprise_db ? "fabrik/${local.spec.factory}/${local.installation}/${local.enterprise_adapter_ns}/enterprise-seal-key" : null
  enterprise_seal_key_ver               = local.has_enterprise_db ? coalesce(try(local.enterprise_rds_adapters[0].rds.sealKeyVersion, null), 1) : 1
  enterprise_assertion_key_core_name    = local.has_enterprise_db ? "fabrik/${local.spec.factory}/${local.installation}/core/adapter-assertion-keys" : null
  enterprise_assertion_key_adapter_name = local.has_enterprise_db ? "fabrik/${local.spec.factory}/${local.installation}/${local.enterprise_adapter_ns}/enterprise-assertion-keys" : null
  enterprise_assertion_key_ver          = local.has_enterprise_db ? coalesce(try(local.enterprise_rds_adapters[0].rds.assertionKeyVersion, null), 1) : 1
  has_rule_store_db                     = local.has_core && try(local.spec.core.ruleStore, null) != null
  rule_store_db_secret_names = [
    "rule-store-migrator-db",
    "rule-store-auditor-db",
    "rs-writer-db",
    "rs-reader-db",
    "rs-idp-sync-db",
    "rs-declass-db",
    "t6-rs-writer-db",
    "t6-rs-reader-db",
    "t6-declass-db",
    "vertrag-writer-db",
    "vertrag-reader-db",
    "receipt-registrar-db",
    "cohort-publisher-db",
    "gate-batch-prover-db",
    "audit-verifikator-db",
  ]
  rule_store_seal_key_name    = local.has_rule_store_db ? "fabrik/${local.spec.factory}/${local.installation}/rule-store/rule-store-seal-key" : null
  rule_store_t6_seal_key_name = local.has_rule_store_db ? "fabrik/${local.spec.factory}/${local.installation}/rule-store/rule-store-t6-seal-key" : null
  rule_store_seal_key_ver     = local.has_rule_store_db ? coalesce(try(local.spec.core.ruleStore.sealKeyVersion, null), 1) : 1
  kern_views_key_name         = "fabrik/${local.spec.factory}/${local.installation}/core/kern-views-key"
  kern_views_key_version      = local.has_core ? coalesce(try(local.spec.core.viewsKeyVersion, null), 1) : 1
  kern_subject_hmac_keys_name = "fabrik/${local.spec.factory}/${local.installation}/core/kern-subject-hmac-keys"
  kern_subject_hmac_ver_raw   = local.has_core && contains(try(keys(local.spec.core), []), "subjectHmacKeyVersion") ? local.spec.core.subjectHmacKeyVersion : 1
  kern_subject_hmac_ver_valid = !local.has_core || (
    local.kern_subject_hmac_ver_raw != null &&
    try(local.kern_subject_hmac_ver_raw + 0 == local.kern_subject_hmac_ver_raw, false) &&
    try(floor(local.kern_subject_hmac_ver_raw) == local.kern_subject_hmac_ver_raw && local.kern_subject_hmac_ver_raw >= 1 && local.kern_subject_hmac_ver_raw <= 9007199254740991, false)
  )
  kern_subject_hmac_keys_version  = local.kern_subject_hmac_ver_valid ? local.kern_subject_hmac_ver_raw : 1
  kern_subject_hmac_prev_declared = local.has_core && contains(try(keys(local.spec.core), []), "subjectHmacPreviousKeyVersions")
  kern_subject_hmac_prev_list_valid = !local.kern_subject_hmac_prev_declared || (
    local.spec.core.subjectHmacPreviousKeyVersions != null &&
    can([for x in local.spec.core.subjectHmacPreviousKeyVersions : x]) &&
    !can(keys(local.spec.core.subjectHmacPreviousKeyVersions))
  )
  kern_subject_hmac_prev_raw = local.kern_subject_hmac_prev_declared && local.kern_subject_hmac_prev_list_valid ? local.spec.core.subjectHmacPreviousKeyVersions : (
    local.has_core && local.kern_subject_hmac_ver_valid && local.kern_subject_hmac_keys_version > 1 ? [local.kern_subject_hmac_keys_version - 1] : []
  )
  kern_subject_hmac_prev_valid = !local.has_core || (
    local.kern_subject_hmac_ver_valid &&
    local.kern_subject_hmac_prev_list_valid &&
    length(local.kern_subject_hmac_prev_raw) <= 16 &&
    length(distinct(local.kern_subject_hmac_prev_raw)) == length(local.kern_subject_hmac_prev_raw) &&
    alltrue([
      for v in local.kern_subject_hmac_prev_raw :
      v != null &&
      try(v + 0 == v, false) &&
      try(floor(v) == v && v >= 1 && v <= 9007199254740991 && v < local.kern_subject_hmac_keys_version, false)
    ])
  )
  kern_subject_hmac_all_versions      = local.has_core && local.kern_subject_hmac_ver_valid && local.kern_subject_hmac_prev_valid ? concat([local.kern_subject_hmac_keys_version], local.kern_subject_hmac_prev_raw) : []
  kern_subject_hmac_uses_v1           = local.has_core && contains(local.kern_subject_hmac_all_versions, 1)
  kern_subject_hmac_versioned_secrets = local.has_core ? toset([for v in local.kern_subject_hmac_all_versions : tostring(v) if v >= 2]) : toset([])
  core_gateway_model_secrets = local.has_core ? toset(compact([
    try(local.spec.core.models.hosted.auth.secretName, ""),
    try(local.spec.core.models.selfHosted.auth.secretName, ""),
    try(local.spec.core.models.systemOne.auth.secretName, ""),
  ])) : toset([])
  core_gateway_model_prefix = "fabrik/${local.spec.factory}/${local.installation}/core-gateway/"
  rds_instanz               = "arn:aws:rds:${local.spec.region}:${local.spec.account}:db:${local.installation}-zentrale"
  oidc                      = trimprefix(data.aws_eks_cluster.cell.identity[0].oidc[0].issuer, "https://")
  tags = {
    "fabrik.example.org/installation" = local.installation
    "fabrik.example.org/typ"          = local.spec.typ
    "fabrik.example.org/factory"      = local.spec.factory
    "fabrik.example.org/stream"       = "plattform"
    "fabrik.example.org/task"         = "t-1109-external-secrets"
    "fabrik.example.org/agent"        = "external-secrets"
  }
}

provider "aws" {
  region              = local.spec.region
  allowed_account_ids = [local.spec.account]
  default_tags { tags = merge(yamldecode(templatefile("${path.module}/../tags.yaml", { eigner = "installation.${local.installation}" })), local.tags) }
}

# The installation's KMS key (output ebs_key_arn of infra/cell, applied before this root per terragrunt.hcl),
# used to encrypt core/kern-views-key when spec.core is declared (Issue #71).
data "terraform_remote_state" "cell" {
  count     = local.has_core ? 1 : 0
  backend   = "s3"
  workspace = local.installation
  config = {
    bucket               = local.konto.stateBucket.name
    key                  = "cell.tfstate"
    workspace_key_prefix = "installations"
    region               = local.konto.region
  }
}

data "aws_eks_cluster" "cell" {
  name = local.installation
  lifecycle {
    precondition {
      condition     = terraform.workspace == local.installation
      error_message = "The workspace must be the Cell of the input; the state key binds the roles to it."
    }
    # A hand-typed -var endet=true never lowers a permanent Cell or a rebuild probe (review 18.11., L1, N2 a, L7); the runner passes ende_grund.
    precondition {
      condition     = !var.endet || (local.spec.lebensdauer != "dauerhaft" && !contains(keys(local.spec), "wiederaufbauVon"))
      error_message = "endet is true only for a throw-away Cell; this Cell's manifest says lebensdauer: dauerhaft or wiederaufbauVon (a rebuild probe ends by infra/cell.sh)."
    }
    # The schema's rules again, because tofu does not read the schema: DNS labels short enough for <installation>-eso-<namespace>.
    precondition {
      condition = alltrue(flatten([for ns, names in local.eingabe.namensraeume : concat(
        [can(regex("^[a-z0-9]([-a-z0-9]{0,38}[a-z0-9])?$", ns))],
        [for n in names : can(regex("^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$", n))]
      )]))
      error_message = "Namespace and secret names must be DNS labels (namespace at most 40 characters)."
    }
    precondition {
      condition = alltrue(flatten([for ns, prefixes in local.ecr : concat([contains(keys(local.eingabe.namensraeume), ns), length(prefixes) > 0],
      [for p in prefixes : can(regex("^[a-z0-9]+([-.][a-z0-9]+)*(/[a-z0-9]+([-.][a-z0-9]+)*)*$", p))])]))
      error_message = "ecr names only namespaces of namensraeume, each with at least one ECR repository prefix."
    }
    # A container without a version makes ESO's CreateSecret fail; the PushSecret creates the entry, this root imports it later.
    precondition {
      condition = alltrue(flatten([for ns, names in local.uebernahme : concat([contains(keys(local.eingabe.namensraeume), ns), length(names) > 0],
      [for n in names : can(regex("^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$", n)) && !contains(keys(local.secrets), "${ns}/${n}")])]))
      error_message = "uebernahme names only namespaces of namensraeume and secret names that are no container of this root."
    }
    # A version raise must still write a value: an entry without fields would write "{}" over the key (docs/SPEC.md 6.8).
    precondition {
      condition = alltrue([for k, s in local.erzeugen : contains(keys(local.eingabe.namensraeume), s.ns) && length(s.felder) > 0
      && can(regex("^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$", split("/", k)[1])) && floor(s.version) == s.version && s.version >= 1])
      error_message = "erzeugen names only namespaces of namensraeume and DNS labels, each with zufall or fest and a whole version of at least 1."
    }
    precondition {
      condition     = (local.rds_master == true || local.rds_master == false) && (!local.rds_master || contains(keys(local.eingabe.namensraeume), "zentrale"))
      error_message = "rdsMaster is a boolean, and true needs zentrale in namensraeume."
    }
    precondition {
      condition = !local.has_core || (
        contains(keys(local.eingabe.namensraeume), "core") &&
        !contains(keys(local.secrets), "core/kern-views-key") &&
        !contains(keys(local.erzeugen), "core/kern-views-key") &&
        !contains(try(local.uebernahme["core"], []), "kern-views-key") &&
        alltrue([for n in try(local.eingabe.namensraeume["core"], []) : !can(regex("^kern-subject-hmac-keys(?:-v[0-9]+)?$", n))]) &&
        alltrue([for n in keys(try(local.eingabe.erzeugen["core"], {})) : !can(regex("^kern-subject-hmac-keys(?:-v[0-9]+)?$", n))]) &&
        alltrue([for n in try(local.uebernahme["core"], []) : !can(regex("^kern-subject-hmac-keys(?:-v[0-9]+)?$", n))])
      )
      error_message = "With spec.core declared, namensraeume must include core and must not declare kern-views-key or kern-subject-hmac-keys(-v<N>) in namensraeume, uebernahme, or erzeugen (owned declaratively by this root)."
    }
    precondition {
      condition     = !local.has_core || (floor(local.kern_views_key_version) == local.kern_views_key_version && local.kern_views_key_version >= 1)
      error_message = "spec.core.viewsKeyVersion must be an integer of at least 1."
    }
    precondition {
      condition     = local.kern_subject_hmac_ver_valid
      error_message = "spec.core.subjectHmacKeyVersion must be an integer in 1..9007199254740991."
    }
    precondition {
      condition     = local.kern_subject_hmac_prev_valid
      error_message = "spec.core.subjectHmacPreviousKeyVersions must be a list of 0..=16 unique integers in 1..9007199254740991 strictly less than spec.core.subjectHmacKeyVersion."
    }
    precondition {
      condition = length(local.core_gateway_model_secrets) == 0 || (
        contains(keys(local.eingabe.namensraeume), "core-gateway") &&
        alltrue([for n in local.core_gateway_model_secrets :
          !contains(keys(local.secrets), "core-gateway/${n}") &&
          !contains(keys(local.erzeugen), "core-gateway/${n}") &&
          !contains(try(local.uebernahme["core-gateway"], []), n)
        ])
      )
      error_message = "With spec.core.models auth.secretName declared, namensraeume must include core-gateway and must not duplicate model secret names in namensraeume, uebernahme, or erzeugen (containers owned declaratively by this root)."
    }
    precondition {
      condition     = local.core_adapters_list_valid
      error_message = "spec.core.adapters must be a list when present."
    }
    precondition {
      condition     = length(local.enterprise_rds_adapters) <= 1
      error_message = "At most one spec.core.adapters entry may declare kind: schema-pg-rds for the shared RDS logical database enterprise."
    }
    precondition {
      condition     = !local.has_enterprise_db || local.installation_ready
      error_message = "kind: schema-pg-rds requires spec.workspaces.installationReady: true because Namespace/adapter-<name> is owned solely by charts/adapter under Application/installation; defer kind: schema-pg-rds to Day-2 after Pass 2."
    }
    precondition {
      condition     = !local.has_enterprise_db || local.layer_supports_schema_pg_rds
      error_message = "kind: schema-pg-rds is refused until infra/installation/schema/installation.schema.json admits schema-pg-rds alongside NW-1 (charts/adapter, A9 admission policies, ResourceQuota)."
    }
    precondition {
      condition = !local.has_enterprise_db || (
        contains(keys(local.eingabe.namensraeume), local.enterprise_adapter_ns) &&
        alltrue([for n in local.enterprise_db_secret_names :
          contains(try(local.uebernahme[local.enterprise_adapter_ns], []), n) &&
          !contains(keys(local.secrets), "${local.enterprise_adapter_ns}/${n}") &&
          !contains(keys(local.erzeugen), "${local.enterprise_adapter_ns}/${n}")
        ]) &&
        !contains(keys(local.secrets), "${local.enterprise_adapter_ns}/enterprise-seal-key") &&
        !contains(keys(local.erzeugen), "${local.enterprise_adapter_ns}/enterprise-seal-key") &&
        !contains(try(local.uebernahme[local.enterprise_adapter_ns], []), "enterprise-seal-key") &&
        !contains(keys(local.secrets), "${local.enterprise_adapter_ns}/enterprise-assertion-keys") &&
        !contains(keys(local.erzeugen), "${local.enterprise_adapter_ns}/enterprise-assertion-keys") &&
        !contains(try(local.uebernahme[local.enterprise_adapter_ns], []), "enterprise-assertion-keys") &&
        !contains(keys(local.secrets), "core/adapter-assertion-keys") &&
        !contains(keys(local.erzeugen), "core/adapter-assertion-keys") &&
        !contains(try(local.uebernahme["core"], []), "adapter-assertion-keys")
      )
      error_message = "With a kind: schema-pg-rds adapter declared, namensraeume must include adapter-<name>, uebernahme[adapter-<name>] must include enterprise-owner-db, enterprise-api-db, and catalog-writer-db (absent from namensraeume/erzeugen), and enterprise-seal-key, enterprise-assertion-keys, and core/adapter-assertion-keys must not be declared in namensraeume, uebernahme, or erzeugen (owned declaratively by this root)."
    }
    precondition {
      condition     = !local.has_enterprise_db || (floor(local.enterprise_seal_key_ver) == local.enterprise_seal_key_ver && local.enterprise_seal_key_ver >= 1 && local.enterprise_seal_key_ver <= 9007199254740991)
      error_message = "spec.core.adapters[].rds.sealKeyVersion must be an integer in 1..9007199254740991."
    }
    precondition {
      condition     = !local.has_enterprise_db || (floor(local.enterprise_assertion_key_ver) == local.enterprise_assertion_key_ver && local.enterprise_assertion_key_ver >= 1 && local.enterprise_assertion_key_ver <= 9007199254740991)
      error_message = "spec.core.adapters[].rds.assertionKeyVersion must be an integer in 1..9007199254740991."
    }
    precondition {
      condition = !local.has_rule_store_db || (
        contains(keys(local.eingabe.namensraeume), "rule-store") &&
        alltrue([for n in local.rule_store_db_secret_names :
          contains(try(local.uebernahme["rule-store"], []), n) &&
          !contains(keys(local.secrets), "rule-store/${n}") &&
          !contains(keys(local.erzeugen), "rule-store/${n}")
        ]) &&
        !contains(keys(local.secrets), "rule-store/rule-store-seal-key") &&
        !contains(keys(local.erzeugen), "rule-store/rule-store-seal-key") &&
        !contains(try(local.uebernahme["rule-store"], []), "rule-store-seal-key") &&
        !contains(keys(local.secrets), "rule-store/rule-store-t6-seal-key") &&
        !contains(keys(local.erzeugen), "rule-store/rule-store-t6-seal-key") &&
        !contains(try(local.uebernahme["rule-store"], []), "rule-store-t6-seal-key")
      )
      error_message = "With spec.core.ruleStore declared, namensraeume must include rule-store, uebernahme[rule-store] must include all 15 rule_store DB login secrets (absent from namensraeume/erzeugen), and rule-store-seal-key and rule-store-t6-seal-key must not be declared in namensraeume, uebernahme, or erzeugen (owned declaratively by this root)."
    }
    precondition {
      condition     = !local.has_rule_store_db || (floor(local.rule_store_seal_key_ver) == local.rule_store_seal_key_ver && local.rule_store_seal_key_ver >= 1 && local.rule_store_seal_key_ver <= 9007199254740991)
      error_message = "spec.core.ruleStore.sealKeyVersion must be an integer in 1..9007199254740991."
    }
  }
}

# The Cell owns the OIDC provider (infra/cell/karpenter.tf); this root only references it.
data "aws_iam_openid_connect_provider" "host" {
  url = data.aws_eks_cluster.cell.identity[0].oidc[0].issuer
}

# Permissions and boundary in one document.
resource "aws_iam_policy" "leser" {
  for_each = local.praefix
  name     = "${local.installation}-eso-${each.key}"
  policy = jsonencode({ Version = "2012-10-17", Statement = concat([{
    Sid      = "ReadOwnNamespace"
    Effect   = "Allow"
    Action   = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
    Resource = ["arn:aws:secretsmanager:${local.spec.region}:${local.spec.account}:secret:${each.value}*"]
    }], contains(keys(local.ecr), each.key) ? [
    # GetAuthorizationToken has no resource; the token pulls only what the next statement allows.
    { Sid = "EcrToken", Effect = "Allow", Action = ["ecr:GetAuthorizationToken"], Resource = ["*"] },
    {
      Sid    = "EcrPull"
      Effect = "Allow"
      Action = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
      # The repository the prefix names and those below it: spiegel and paket are trees.
      Resource = flatten([for p in local.ecr[each.key] : [for r in [p, "${p}/*"] : "arn:aws:ecr:${local.spec.region}:${local.spec.account}:repository/${try(local.spec.registry.pfad, yamldecode(file("${path.module}/../installationen/${local.spec.wiederaufbauVon}.yaml")).spec.registry.pfad, "")}${r}"]])
    },
    ] : [], contains(keys(local.uebernahme), each.key) ? [{
      # ESO's PushSecret creates each named entry once with the running value and its managed-by tag. No PutSecretValue,
      # so an existing value is never overwritten. DeleteSecret only in a Cell with an end, whose PushSecrets delete their entry
      # when the teardown deletes them. The six ? are exactly the suffix Secrets Manager appends.
      Sid      = "TakeOver"
      Effect   = "Allow"
      Action   = concat(["secretsmanager:CreateSecret", "secretsmanager:TagResource"], var.endet ? ["secretsmanager:DeleteSecret"] : [])
      Resource = [for n in local.uebernahme[each.key] : "arn:aws:secretsmanager:${local.spec.region}:${local.spec.account}:secret:${each.value}${n}-??????"]
    }] : [],
    # The two statements differ in their attributes (one has a Condition), so the conditional carries them as
    # JSON strings, which always unify, and the for decodes each one back into the statement list.
    [for statement in(local.rds_master && each.key == "zentrale" ? [jsonencode({
      # The master login of the installation's database for the Job datenbank-rollen, read only: RDS names its managed
      # secret rds!db-<id> and tags it with the instance's ARN, which this root knows before the instance exists, so the
      # grant needs no read of infra/datenbank, applied after this root.
      Sid       = "ReadRdsMaster"
      Effect    = "Allow"
      Action    = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
      Resource  = ["arn:aws:secretsmanager:${local.spec.region}:${local.spec.account}:secret:rds!db-*"]
      Condition = { StringLike = { "secretsmanager:ResourceTag/aws:rds:primaryDBInstanceArn" = [local.rds_instanz, "${local.rds_instanz}-????????????"] } }
      }), jsonencode({
      # Its key (aws/secretsmanager, infra/datenbank sets none) decrypts only through Secrets Manager of the region and only
      # for an RDS-managed secret, which the statement above narrows to the one of this instance.
      Sid      = "DecryptRdsMaster"
      Effect   = "Allow"
      Action   = ["kms:Decrypt"]
      Resource = ["arn:aws:kms:${local.spec.region}:${local.spec.account}:key/*"]
      Condition = {
        StringEquals = { "kms:ViaService" = "secretsmanager.${local.spec.region}.amazonaws.com" }
        StringLike   = { "kms:EncryptionContext:SecretARN" = "arn:aws:secretsmanager:${local.spec.region}:${local.spec.account}:secret:rds!db-*" }
      }
    })] : []) : jsondecode(statement)],
    local.has_core && each.key == "zentrale" ? [{
      # When spec.core is declared, the Job datenbank-rollen in namespace zentrale bootstraps kern_owner and kern_node
      # (bootstrap-kern.sql) using its RDS master access, so namespace core never holds rds!db-*. Scoped strictly to those
      # two DB role password entries (never core/forge-token or core/*).
      Sid      = "ReadKernDbRoles"
      Effect   = "Allow"
      Action   = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
      Resource = [for n in ["kern-migration-db", "kern-node-db"] : "arn:aws:secretsmanager:${local.spec.region}:${local.spec.account}:secret:fabrik/${local.spec.factory}/${local.installation}/core/${n}-??????"]
    }] : [],
    local.has_enterprise_db && each.key == "zentrale" ? [{
      # When a kind: schema-pg-rds adapter is declared, the Job datenbank-rollen in namespace zentrale bootstraps
      # enterprise_owner, enterprise_api, catalog_writer, and NOLOGIN outbox_worker / siegel_eigner
      # (bootstrap-enterprise.sql) using its RDS master access, so neither core nor adapter-<name> ever holds rds!db-*.
      # Scoped strictly to those three login DB role password entries (never adapter-<name>/*).
      Sid      = "ReadEnterpriseDbRoles"
      Effect   = "Allow"
      Action   = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
      Resource = [for n in ["enterprise-owner-db", "enterprise-api-db", "catalog-writer-db"] : "arn:aws:secretsmanager:${local.spec.region}:${local.spec.account}:secret:fabrik/${local.spec.factory}/${local.installation}/${local.enterprise_adapter_ns}/${n}-??????"]
    }] : [],
    local.has_rule_store_db && each.key == "zentrale" ? [{
      # When spec.core.ruleStore is declared, the Job datenbank-rollen in namespace zentrale bootstraps the unified
      # rule_store database (Slice 1 + Track 6, bootstrap-rule-store.sql) using its RDS master access, so namespace
      # rule-store never holds rds!db-*. Scoped strictly to the exact 15 DB login role secret entries (never rule-store/*).
      Sid      = "ReadRuleStoreDbRoles"
      Effect   = "Allow"
      Action   = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
      Resource = [for n in local.rule_store_db_secret_names : "arn:aws:secretsmanager:${local.spec.region}:${local.spec.account}:secret:fabrik/${local.spec.factory}/${local.installation}/rule-store/${n}-??????"]
    }] : [],
    local.has_core && each.key == "core" ? [{
      # core/kern-views-key is encrypted under the installation's KMS key (ebs_key_arn); grant kms:Decrypt strictly
      # through Secrets Manager for this exact secret ARN so ESO in namespace core can read it (Issue #71).
      Sid      = "DecryptKernViewsKey"
      Effect   = "Allow"
      Action   = ["kms:Decrypt"]
      Resource = [data.terraform_remote_state.cell[0].outputs.ebs_key_arn]
      Condition = {
        StringEquals = {
          "kms:ViaService"                  = "secretsmanager.${local.spec.region}.amazonaws.com"
          "kms:EncryptionContext:SecretARN" = aws_secretsmanager_secret.kern_views_key[0].arn
        }
      }
    }] : [],
    local.has_core && each.key == "core" ? [{
      # core/kern-subject-hmac-keys (v1) and core/kern-subject-hmac-keys-v<N> (v >= 2) are encrypted under the
      # installation's KMS key (ebs_key_arn); grant kms:Decrypt strictly through Secrets Manager for the exact active
      # and retained previous secret ARNs only so ESO in namespace core can compose AssertionKeyring JSON while retired
      # or purged versions lose decrypt access immediately (N11c, D-11).
      Sid      = "DecryptKernSubjectHmacKeys"
      Effect   = "Allow"
      Action   = ["kms:Decrypt"]
      Resource = [data.terraform_remote_state.cell[0].outputs.ebs_key_arn]
      Condition = {
        StringEquals = {
          "kms:ViaService"                  = "secretsmanager.${local.spec.region}.amazonaws.com"
          "kms:EncryptionContext:SecretARN" = concat(local.kern_subject_hmac_uses_v1 ? [aws_secretsmanager_secret.kern_subject_hmac_keys[0].arn] : [], [for v in sort(tolist(local.kern_subject_hmac_versioned_secrets)) : aws_secretsmanager_secret.kern_subject_hmac_key_version[v].arn])
        }
      }
    }] : [],
    local.has_enterprise_db && each.key == "core" ? [{
      # core/adapter-assertion-keys is encrypted under the installation's KMS key (ebs_key_arn); grant
      # kms:Decrypt strictly through Secrets Manager for this exact secret ARN so ESO in namespace core can read it (Issue #134).
      Sid      = "DecryptCoreAdapterAssertionKeys"
      Effect   = "Allow"
      Action   = ["kms:Decrypt"]
      Resource = [data.terraform_remote_state.cell[0].outputs.ebs_key_arn]
      Condition = {
        StringEquals = {
          "kms:ViaService"                  = "secretsmanager.${local.spec.region}.amazonaws.com"
          "kms:EncryptionContext:SecretARN" = aws_secretsmanager_secret.kern_adapter_assertion_keys[0].arn
        }
      }
    }] : [],
    local.has_enterprise_db && each.key == local.enterprise_adapter_ns ? [{
      # adapter-<name>/enterprise-seal-key is encrypted under the installation's KMS key (ebs_key_arn); grant
      # kms:Decrypt strictly through Secrets Manager for this exact secret ARN so ESO in adapter-<name> can read it (Issue #119).
      Sid      = "DecryptEnterpriseSealKey"
      Effect   = "Allow"
      Action   = ["kms:Decrypt"]
      Resource = [data.terraform_remote_state.cell[0].outputs.ebs_key_arn]
      Condition = {
        StringEquals = {
          "kms:ViaService"                  = "secretsmanager.${local.spec.region}.amazonaws.com"
          "kms:EncryptionContext:SecretARN" = aws_secretsmanager_secret.enterprise_seal_key[0].arn
        }
      }
      }, {
      # adapter-<name>/enterprise-assertion-keys is encrypted under the installation's KMS key (ebs_key_arn); grant
      # kms:Decrypt strictly through Secrets Manager for this exact secret ARN so ESO in adapter-<name> can read it (Issue #134).
      Sid      = "DecryptEnterpriseAssertionKeys"
      Effect   = "Allow"
      Action   = ["kms:Decrypt"]
      Resource = [data.terraform_remote_state.cell[0].outputs.ebs_key_arn]
      Condition = {
        StringEquals = {
          "kms:ViaService"                  = "secretsmanager.${local.spec.region}.amazonaws.com"
          "kms:EncryptionContext:SecretARN" = aws_secretsmanager_secret.enterprise_assertion_keys[0].arn
        }
      }
    }] : [],
    length(local.core_gateway_model_secrets) > 0 && each.key == "core-gateway" ? [{
      # core-gateway model provider secret containers are encrypted under the installation's KMS key (ebs_key_arn);
      # grant kms:Decrypt strictly through Secrets Manager for those exact secret ARNs only (Issue #107).
      Sid      = "DecryptCoreGatewayModelSecrets"
      Effect   = "Allow"
      Action   = ["kms:Decrypt"]
      Resource = [data.terraform_remote_state.cell[0].outputs.ebs_key_arn]
      Condition = {
        StringEquals = {
          "kms:ViaService"                  = "secretsmanager.${local.spec.region}.amazonaws.com"
          "kms:EncryptionContext:SecretARN" = [for k in sort(tolist(local.core_gateway_model_secrets)) : aws_secretsmanager_secret.core_gateway_model[k].arn]
        }
      }
    }] : [],
    local.has_rule_store_db && each.key == "rule-store" ? [{
      # rule-store/{rule-store-seal-key,rule-store-t6-seal-key} are encrypted under the installation's KMS key
      # (ebs_key_arn); grant kms:Decrypt strictly through Secrets Manager for those exact two secret ARNs (Issue #137).
      Sid      = "DecryptRuleStoreSealKeys"
      Effect   = "Allow"
      Action   = ["kms:Decrypt"]
      Resource = [data.terraform_remote_state.cell[0].outputs.ebs_key_arn]
      Condition = {
        StringEquals = {
          "kms:ViaService"                  = "secretsmanager.${local.spec.region}.amazonaws.com"
          "kms:EncryptionContext:SecretARN" = [aws_secretsmanager_secret.rule_store_seal_key[0].arn, aws_secretsmanager_secret.rule_store_t6_seal_key[0].arn]
        }
      }
  }] : []) })
}

# ESO asks the API server for a token of <namespace>/external-secrets (SecretStore auth.jwt) and exchanges it for this role.
resource "aws_iam_role" "leser" {
  for_each             = local.praefix
  name                 = "${local.installation}-eso-${each.key}"
  permissions_boundary = aws_iam_policy.leser[each.key].arn
  assume_role_policy = jsonencode({ Version = "2012-10-17", Statement = [{
    Effect    = "Allow"
    Action    = "sts:AssumeRoleWithWebIdentity"
    Principal = { Federated = data.aws_iam_openid_connect_provider.host.arn }
    Condition = { StringEquals = {
      "${local.oidc}:sub" = "system:serviceaccount:${each.key}:external-secrets"
      "${local.oidc}:aud" = "sts.amazonaws.com"
    } }
  }] })
}

resource "aws_iam_role_policy_attachment" "leser" {
  for_each   = local.praefix
  role       = aws_iam_role.leser[each.key].name
  policy_arn = aws_iam_policy.leser[each.key].arn
}

# Container only: the value comes from whoever creates it, never from here, so it never lands in the state.
resource "aws_secretsmanager_secret" "container" {
  for_each                = local.secrets
  name                    = each.value.name
  description             = "Read by namespace ${each.value.ns} of ${local.installation} through the External Secrets Operator (Spec 51)."
  recovery_window_in_days = var.endet ? 0 : 7
  tags                    = merge(local.tags, { "fabrik.example.org/namespace" = each.value.ns })
}

# A Secret of erzeugen that is no container gets its entry here; one that is a container gets only its value.
resource "aws_secretsmanager_secret" "erzeugt" {
  for_each                = { for k, s in local.erzeugen : k => s if !contains(keys(local.secrets), k) }
  name                    = each.value.name
  description             = "Value generated once by OpenTofu for namespace ${each.value.ns} of ${local.installation} (Spec 51)."
  recovery_window_in_days = var.endet ? 0 : 7
  tags                    = merge(local.tags, { "fabrik.example.org/namespace" = each.value.ns })
}

ephemeral "aws_secretsmanager_random_password" "erzeugt" {
  for_each            = local.erzeugen
  password_length     = 40
  exclude_punctuation = true
}

resource "aws_secretsmanager_secret_version" "erzeugt" {
  for_each                 = local.erzeugen
  secret_id                = contains(keys(local.secrets), each.key) ? aws_secretsmanager_secret.container[each.key].id : aws_secretsmanager_secret.erzeugt[each.key].id
  secret_string_wo         = jsonencode({ for feld, wert in each.value.felder : feld => replace(wert, "{zufall}", ephemeral.aws_secretsmanager_random_password.erzeugt[each.key].random_password) })
  secret_string_wo_version = each.value.version
}

# Kernel views cursor sealing key (Issue #71, nexus_v2@60f28c5 N21a): 64 lowercase hex digits (32 random bytes
# derived via sha256 over a 64-char CSPRNG password), kept in Secrets Manager under the installation's KMS key
# (ebs_key_arn), written write-only so the key never enters OpenTofu state or plan output. Raise
# spec.core.viewsKeyVersion to rotate.
resource "aws_secretsmanager_secret" "kern_views_key" {
  count                   = local.has_core ? 1 : 0
  name                    = local.kern_views_key_name
  description             = "Cursor sealing key (64 lower-hex) for nexus-kernel-node views in namespace core of ${local.installation} (Issue #71)."
  kms_key_id              = data.terraform_remote_state.cell[0].outputs.ebs_key_arn
  recovery_window_in_days = var.endet ? 0 : 7
  tags                    = merge(local.tags, { "fabrik.example.org/namespace" = "core" })
}

ephemeral "aws_secretsmanager_random_password" "kern_views_key" {
  count           = local.has_core ? 1 : 0
  password_length = 64
}

resource "aws_secretsmanager_secret_version" "kern_views_key" {
  count                    = local.has_core ? 1 : 0
  secret_id                = aws_secretsmanager_secret.kern_views_key[0].id
  secret_string_wo         = jsonencode({ key = sha256(ephemeral.aws_secretsmanager_random_password.kern_views_key[0].random_password) })
  secret_string_wo_version = local.kern_views_key_version
}

# Kernel N11c subject HMAC pseudonym/digest keyring (nexus_v2 AssertionKeyring JSON, D-11):
# - Version 1 lives immutably in core/kern-subject-hmac-keys ({"keyring":"{\"active\":{\"kid\":\"k1\",\"key\":\"<64-hex>\"}}"},
#   secret_string_wo_version = 1) so standing v1 installations see zero diff and never overwrite k1 during rotation.
# - Every version N >= 2 lives in its own immutable KMS-encrypted secret core/kern-subject-hmac-keys-v<N>
#   ({"kid":"k<N>","key":"<64 lower-hex>"}, secret_string_wo_version = 1). Zero key material ever enters OpenTofu state;
#   ESO assembles {"active":...,"previous":[...]} in ExternalSecret/core/kern-subject-hmac-keys.
resource "aws_secretsmanager_secret" "kern_subject_hmac_keys" {
  count                   = local.kern_subject_hmac_uses_v1 ? 1 : 0
  name                    = local.kern_subject_hmac_keys_name
  description             = "N11c subject HMAC keyring (v1) for nexus-kernel-node in namespace core of ${local.installation}."
  kms_key_id              = data.terraform_remote_state.cell[0].outputs.ebs_key_arn
  recovery_window_in_days = var.endet ? 0 : 7
  tags                    = merge(local.tags, { "fabrik.example.org/namespace" = "core" })
}

ephemeral "aws_secretsmanager_random_password" "kern_subject_hmac_keys" {
  count           = local.kern_subject_hmac_uses_v1 ? 1 : 0
  password_length = 64
}

resource "aws_secretsmanager_secret_version" "kern_subject_hmac_keys" {
  count                    = local.kern_subject_hmac_uses_v1 ? 1 : 0
  secret_id                = aws_secretsmanager_secret.kern_subject_hmac_keys[0].id
  secret_string_wo         = jsonencode({ keyring = jsonencode({ active = { kid = "k1", key = sha256(ephemeral.aws_secretsmanager_random_password.kern_subject_hmac_keys[0].random_password) } }) })
  secret_string_wo_version = 1
  lifecycle {
    # Never overwrite an existing base secret on upgrade from an already-rotated pre-0.1.56 installation
    # (where secret_string_wo_version was N >= 2 in place); see ausserhalb-iac.md B3.12 / 0.1.56 migration gate.
    ignore_changes = [secret_string_wo_version]
  }
}

resource "aws_secretsmanager_secret" "kern_subject_hmac_key_version" {
  for_each                = local.kern_subject_hmac_versioned_secrets
  name                    = "${local.kern_subject_hmac_keys_name}-v${each.key}"
  description             = "N11c subject HMAC key (v${each.key}) for nexus-kernel-node in namespace core of ${local.installation}."
  kms_key_id              = data.terraform_remote_state.cell[0].outputs.ebs_key_arn
  recovery_window_in_days = var.endet ? 0 : 7
  tags                    = merge(local.tags, { "fabrik.example.org/namespace" = "core" })
}

ephemeral "aws_secretsmanager_random_password" "kern_subject_hmac_key_version" {
  for_each        = local.kern_subject_hmac_versioned_secrets
  password_length = 64
}

resource "aws_secretsmanager_secret_version" "kern_subject_hmac_key_version" {
  for_each                 = local.kern_subject_hmac_versioned_secrets
  secret_id                = aws_secretsmanager_secret.kern_subject_hmac_key_version[each.key].id
  secret_string_wo         = jsonencode({ kid = "k${each.key}", key = sha256(ephemeral.aws_secretsmanager_random_password.kern_subject_hmac_key_version[each.key].random_password) })
  secret_string_wo_version = 1
}

# Enterprise schema-pg-rds transaction sealing key (Issue #119, NV2-3 ADAPTER_SEAL_KEY_FILE): 64 lowercase hex digits
# (32 random bytes derived via sha256 over a 64-char CSPRNG password), kept in Secrets Manager under the installation's
# KMS key (ebs_key_arn), written write-only so the key never enters OpenTofu state or plan output. Raise
# spec.core.adapters[].rds.sealKeyVersion to rotate.
resource "aws_secretsmanager_secret" "enterprise_seal_key" {
  count                   = local.has_enterprise_db ? 1 : 0
  name                    = local.enterprise_seal_key_name
  description             = "Transaction sealing key (64 lower-hex) for schema-pg-rds adapter in ${local.enterprise_adapter_ns} of ${local.installation} (Issue #119)."
  kms_key_id              = data.terraform_remote_state.cell[0].outputs.ebs_key_arn
  recovery_window_in_days = var.endet ? 0 : 7
  tags                    = merge(local.tags, { "fabrik.example.org/namespace" = local.enterprise_adapter_ns })
}

ephemeral "aws_secretsmanager_random_password" "enterprise_seal_key" {
  count           = local.has_enterprise_db ? 1 : 0
  password_length = 64
}

resource "aws_secretsmanager_secret_version" "enterprise_seal_key" {
  count                    = local.has_enterprise_db ? 1 : 0
  secret_id                = aws_secretsmanager_secret.enterprise_seal_key[0].id
  secret_string_wo         = jsonencode({ key = sha256(ephemeral.aws_secretsmanager_random_password.enterprise_seal_key[0].random_password) })
  secret_string_wo_version = local.enterprise_seal_key_ver
}

# Shared N21b adapter request-assertion HMAC keyring (Issue #134, nexus_v2 C4 AssertionKeyring):
# one ephemeral 64-char CSPRNG password hashed via sha256 to 64 lowercase hex digits (32 bytes) and written
# identically as write-only JSON under the installation's KMS key (ebs_key_arn) into both namespace-scoped
# Secrets Manager entries (core/adapter-assertion-keys and adapter-<name>/enterprise-assertion-keys) within
# a single tofu apply, preserving strict per-namespace ESO isolation with zero secret literal in state or
# plan output. Cross-container replace_triggered_by keeps both versions paired across adapter renames or
# container replacements; because Secrets Manager has no cross-secret transaction, repair any partial or
# interrupted apply by bumping spec.core.adapters[].rds.assertionKeyVersion and re-applying.
resource "aws_secretsmanager_secret" "kern_adapter_assertion_keys" {
  count                   = local.has_enterprise_db ? 1 : 0
  name                    = local.enterprise_assertion_key_core_name
  description             = "N21b adapter request-assertion HMAC keyring for nexus-kernel-node in core of ${local.installation} (Issue #134)."
  kms_key_id              = data.terraform_remote_state.cell[0].outputs.ebs_key_arn
  recovery_window_in_days = var.endet ? 0 : 7
  tags                    = merge(local.tags, { "fabrik.example.org/namespace" = "core" })
}

resource "aws_secretsmanager_secret" "enterprise_assertion_keys" {
  count                   = local.has_enterprise_db ? 1 : 0
  name                    = local.enterprise_assertion_key_adapter_name
  description             = "N21b adapter request-assertion HMAC keyring for schema-pg-rds adapter in ${local.enterprise_adapter_ns} of ${local.installation} (Issue #134)."
  kms_key_id              = data.terraform_remote_state.cell[0].outputs.ebs_key_arn
  recovery_window_in_days = var.endet ? 0 : 7
  tags                    = merge(local.tags, { "fabrik.example.org/namespace" = local.enterprise_adapter_ns })
}

ephemeral "aws_secretsmanager_random_password" "enterprise_assertion_key" {
  count           = local.has_enterprise_db ? 1 : 0
  password_length = 64
}

resource "aws_secretsmanager_secret_version" "kern_adapter_assertion_keys" {
  count                    = local.has_enterprise_db ? 1 : 0
  secret_id                = aws_secretsmanager_secret.kern_adapter_assertion_keys[0].id
  secret_string_wo         = jsonencode({ keyring = jsonencode({ active = { kid = "k${local.enterprise_assertion_key_ver}", key = sha256(ephemeral.aws_secretsmanager_random_password.enterprise_assertion_key[0].random_password) } }) })
  secret_string_wo_version = local.enterprise_assertion_key_ver
  lifecycle {
    replace_triggered_by = [aws_secretsmanager_secret.enterprise_assertion_keys[count.index].id]
  }
}

resource "aws_secretsmanager_secret_version" "enterprise_assertion_keys" {
  count                    = local.has_enterprise_db ? 1 : 0
  secret_id                = aws_secretsmanager_secret.enterprise_assertion_keys[0].id
  secret_string_wo         = jsonencode({ keyring = jsonencode({ active = { kid = "k${local.enterprise_assertion_key_ver}", key = sha256(ephemeral.aws_secretsmanager_random_password.enterprise_assertion_key[0].random_password) } }) })
  secret_string_wo_version = local.enterprise_assertion_key_ver
  lifecycle {
    replace_triggered_by = [aws_secretsmanager_secret.kern_adapter_assertion_keys[count.index].id]
  }
}

# Model provider credential containers for core-gateway (Issue #107): empty KMS-encrypted Secrets Manager containers
# whose values the installation owner sets out-of-band in one command (tools/ausrollen/ausserhalb-iac.md). Zero
# secret values ever enter OpenTofu state, code, or logs.
resource "aws_secretsmanager_secret" "core_gateway_model" {
  for_each                = local.core_gateway_model_secrets
  name                    = "${local.core_gateway_model_prefix}${each.key}"
  description             = "Model provider credential for core-gateway in ${local.installation} (Issue #107); value set out-of-band by owner."
  kms_key_id              = data.terraform_remote_state.cell[0].outputs.ebs_key_arn
  recovery_window_in_days = var.endet ? 0 : 7
  tags                    = merge(local.tags, { "fabrik.example.org/namespace" = "core-gateway" })
}

# Rule-store Slice 1 and Track 6 context-sealing HMAC keys (Issue #137): two independent 64 lowercase hex keys
# derived via sha256 over ephemeral 64-char CSPRNG passwords, written write-only under the installation's KMS key
# (ebs_key_arn) so zero key material ever enters OpenTofu state or plan output. Bump spec.core.ruleStore.sealKeyVersion to rotate.
resource "aws_secretsmanager_secret" "rule_store_seal_key" {
  count                   = local.has_rule_store_db ? 1 : 0
  name                    = local.rule_store_seal_key_name
  description             = "Slice 1 context sealing key (64 lower-hex) for rule-store in ${local.installation} (Issue #137)."
  kms_key_id              = data.terraform_remote_state.cell[0].outputs.ebs_key_arn
  recovery_window_in_days = var.endet ? 0 : 7
  tags                    = merge(local.tags, { "fabrik.example.org/namespace" = "rule-store" })
}

ephemeral "aws_secretsmanager_random_password" "rule_store_seal_key" {
  count           = local.has_rule_store_db ? 1 : 0
  password_length = 64
}

resource "aws_secretsmanager_secret_version" "rule_store_seal_key" {
  count                    = local.has_rule_store_db ? 1 : 0
  secret_id                = aws_secretsmanager_secret.rule_store_seal_key[0].id
  secret_string_wo         = jsonencode({ key = sha256(ephemeral.aws_secretsmanager_random_password.rule_store_seal_key[0].random_password) })
  secret_string_wo_version = local.rule_store_seal_key_ver
}

resource "aws_secretsmanager_secret" "rule_store_t6_seal_key" {
  count                   = local.has_rule_store_db ? 1 : 0
  name                    = local.rule_store_t6_seal_key_name
  description             = "Track 6 context sealing key (64 lower-hex) for rule-store in ${local.installation} (Issue #137)."
  kms_key_id              = data.terraform_remote_state.cell[0].outputs.ebs_key_arn
  recovery_window_in_days = var.endet ? 0 : 7
  tags                    = merge(local.tags, { "fabrik.example.org/namespace" = "rule-store" })
}

ephemeral "aws_secretsmanager_random_password" "rule_store_t6_seal_key" {
  count           = local.has_rule_store_db ? 1 : 0
  password_length = 64
}

resource "aws_secretsmanager_secret_version" "rule_store_t6_seal_key" {
  count                    = local.has_rule_store_db ? 1 : 0
  secret_id                = aws_secretsmanager_secret.rule_store_t6_seal_key[0].id
  secret_string_wo         = jsonencode({ key = sha256(ephemeral.aws_secretsmanager_random_password.rule_store_t6_seal_key[0].random_password) })
  secret_string_wo_version = local.rule_store_seal_key_ver
}

output "rollen" {
  description = "Role ARN per namespace; the ServiceAccount external-secrets of that namespace carries it as eks.amazonaws.com/role-arn."
  value       = { for ns, role in aws_iam_role.leser : ns => role.arn }
}
