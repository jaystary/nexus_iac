# The Zentrale as one OpenTofu root (SPEC 4.7, 4.8): the Helm release zentrale with Keycloak and Forgejo on the installation's
# RDS database (infra/datenbank). The realm is the root infra/zentrale/keycloak, which runs after this one.
# The EKS endpoint is private: the unit runs this through infra/tunnel.sh.
terraform {
  required_version = ">= 1.11.0"
  required_providers {
    aws  = { source = "hashicorp/aws", version = "6.69.1" }
    helm = { source = "hashicorp/helm", version = "3.3.0" }
  }
  # Bucket and region come from the unit (root.hcl); the workspace is the installation, so the state lands at
  # installations/<installation>/zentrale.tfstate next to the installation's own state.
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
  description = "true for a throw-away installation, as terragrunt.hcl takes it from root.hcl; the claim forgejo-data then goes with the release."
  validation {
    condition     = var.endet != null
    error_message = "endet is true or false, never null: terragrunt.hcl takes it from root.hcl."
  }
}

variable "abbau" {
  type        = bool
  default     = false
  nullable    = false
  description = "true only during throw-away teardown (root.hcl, abbau): skips live RDS, remote-state, node, and helm_template lookups so a destroy plan or partial-teardown rerun succeeds even after infra/datenbank is gone."
}

variable "eingabe" {
  type        = string
  description = "Path of this root's input file infra/zentrale/eingabe/<installation>.yaml; zentrale.schema.json next to it explains every field."
  validation {
    condition = can(yamldecode(file(var.eingabe))) && try(
      length(setsubtract(keys(yamldecode(file(var.eingabe))), ["installation", "forgejoAdmin", "rotation"])) == 0 &&
      contains(keys(yamldecode(file(var.eingabe))), "installation"),
    false)
    error_message = "The input has exactly the fields of zentrale.schema.json: installation and optionally forgejoAdmin, rotation."
  }
}

locals {
  eingabe      = yamldecode(file(var.eingabe))
  installation = yamldecode(file("${path.module}/../../installationen/${local.eingabe.installation}.yaml"))
  name         = local.installation.metadata.name
  spec         = local.installation.spec
  ecr          = trimsuffix("${local.spec.account}.dkr.ecr.${local.spec.region}.amazonaws.com/${try(local.spec.registry.pfad, yamldecode(file("${path.module}/../../installationen/${local.spec.wiederaufbauVon}.yaml")).spec.registry.pfad, "")}", "/")

  chart = "${path.module}/.."
  # cert-manager and gp3 come before Forgejo without Argo CD (infra/installationen/installation.schema.json).
  grundlage_vor_forgejo   = try(local.spec.grundlageVorForgejo, false)
  has_core                = try(local.spec.core, null) != null
  enterprise_rds_adapters = local.has_core ? [for a in coalesce(try(local.spec.core.adapters, null), []) : a if try(a.kind, null) == "schema-pg-rds"] : []
  has_enterprise_db       = length(local.enterprise_rds_adapters) > 0
  enterprise_rds_adapter  = local.has_enterprise_db ? local.enterprise_rds_adapters[0] : null
  # The provider does not see a change inside a local chart; the hash in the release description turns one into a plan.
  chart_sha256 = sha256(join("", [for f in sort(fileset(local.chart, "{Chart.yaml,values.yaml,values.schema.json,templates/*}")) : "${f}=${filesha256("${local.chart}/${f}")}\n" if !endswith(f, ".terragrunt-source-manifest")]))

  # Forgejo under its Service name; the layer reads both as git.apiUrl and git.declarationRepo of installation.yaml.
  forgejo_url = "https://forgejo.zentrale.svc.cluster.local:8444"
  # One document per concern: an absent switch leaves its key out.
  zentrale_values = concat(
    [yamlencode({
      phase    = "applications"
      registry = local.ecr
      factory  = local.spec.factory
      identity = { realm = local.spec.identity.realm, host = local.spec.eintritt.identityHost }
      # Forgejo delivers webhooks only to listed hosts: the Service workspace-controller of the layer's chart.
      forgejoWebhookHosts = ["workspace-controller.${local.spec.workspaces.controller.namespace}.svc.cluster.local"]
      controllerNamespace = local.spec.workspaces.controller.namespace
      labelPrefix         = local.spec.workspaces.labelPrefix
      # A new number reruns the Job datenbank-rollen and restarts Keycloak and Forgejo (SPEC 6.8).
      rotation = try(local.eingabe.rotation, 0)
      deklaration = {
        organisation = split("/", local.spec.git.declarationRepo)[0]
        url          = "${local.forgejo_url}/${local.spec.git.declarationRepo}.git"
        region       = local.spec.region
        # The container of infra/external-secrets (namensraeume.argocd) the Forgejo bootstrap fills (infra/forgejo-bau, SCHICHT_LESER).
        secret = "fabrik/${local.spec.factory}/${local.name}/argocd/argocd-deklaration"
      }
      datenbank = {
        host            = var.abbau ? "" : data.aws_db_instance.zentrale[0].address
        masterSecretARN = var.abbau ? "" : data.aws_db_instance.zentrale[0].master_user_secret[0].secret_arn
        netzCIDR        = local.spec.netz.cidr
        caPEM           = file("${path.module}/../../datenbank/rds-ca/${local.spec.region}-bundle.pem")
        rollenSQL       = file("${path.module}/../../datenbank/bootstrap.sql")
      }
    })],
    # gp3 before Forgejo for an installation with spec.grundlageVorForgejo (templates/speicherklasse.yaml), reclaimed as its end says.
    !var.abbau && local.grundlage_vor_forgejo ? [yamlencode({ speicherklasse = { kmsKeyId = data.terraform_remote_state.cell[0].outputs.ebs_key_arn, wegwerf = var.endet, installation = local.name } })] : [],
    # The claim forgejo-data of an installation with an end goes with the release; every other one keeps it.
    var.endet ? [yamlencode({ wegwerf = true })] : [],
    # The release's policies are the first in such an installation that select kube-dns, Keycloak and Forgejo (templates/grundlage-netz.yaml).
    local.grundlage_vor_forgejo ? [yamlencode({ grundlageNetz = true })] : [],
    # Each Stream's application login proxy reaches Keycloak (templates/grundlage-netz.yaml, docs/SPEC.md 4.4).
    try(local.spec.eintritt.appDomain, null) != null ? [yamlencode({ applicationsEnabled = true })] : [],
    # The cost ledger's publisher reads the declaration repository (templates/grundlage-netz.yaml, docs/SPEC.md 6.12).
    try(local.spec.kosten, null) != null ? [yamlencode({ kostenEnabled = true })] : [],
    # When spec.core is declared, open Keycloak 8443 to model-gateway and nexus-kernel, open Forgejo 8444 to nexus-kernel,
    # and bootstrap database kern + roles kern_owner/kern_node inside zentrale's existing datenbank-rollen Job.
    local.has_core ? [yamlencode({
      coreEnabled = true
      datenbank = {
        kernRollenSQL     = file("${path.module}/../../datenbank/bootstrap-kern.sql")
        kernSecretPraefix = "fabrik/${local.spec.factory}/${local.name}/core"
      }
    })] : [],
    # When a spec.core.adapters entry declares kind: schema-pg-rds, bootstrap logical database enterprise (with
    # btree_gist) and its four least-privilege roles inside zentrale's existing datenbank-rollen Job (Issue #119).
    local.has_enterprise_db ? [yamlencode({
      enterpriseDbEnabled = true
      datenbank = {
        enterpriseRollenSQL     = file("${path.module}/../../datenbank/bootstrap-enterprise.sql")
        enterpriseSecretPraefix = "fabrik/${local.spec.factory}/${local.name}/adapter-${local.enterprise_rds_adapter.name}"
      }
    })] : [],
    # The Job reaches RDS in the installation's network (spec.netz.cidr); the API server by Cilium's entity.
    try(local.eingabe.forgejoAdmin, false) ? [yamlencode({ forgejoAdmin = {
      enabled  = true
      netzCIDR = local.spec.netz.cidr
    } })] : [],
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
      error_message = "The workspace must be the input's installation; the state key binds the Zentrale to it."
    }
    # A person reaches Keycloak (8443) and Forgejo (8444) through port-forwards on 127.0.0.1; the tunnel must leave both free.
    precondition {
      condition     = try(!contains([8443, 8444, try(local.spec.zugang.keycloakPort, 8443)], local.spec.zugang.tunnelPort), false)
      error_message = "spec.zugang.tunnelPort of the installation collides with the Keycloak or Forgejo port-forward (8443, 8444)."
    }
    precondition {
      condition     = !var.abbau || var.endet
      error_message = "abbau is true only for a throw-away installation (endet = true)."
    }
    precondition {
      condition     = length(local.enterprise_rds_adapters) <= 1
      error_message = "At most one spec.core.adapters entry may declare kind: schema-pg-rds for the shared RDS logical database enterprise."
    }
    postcondition {
      condition     = !self.vpc_config[0].endpoint_public_access
      error_message = "The root expects the installation's private-only endpoint behind infra/tunnel.sh."
    }
  }
}

locals {
  # infra/tunnel.sh forwards the installation's tunnelPort to the private endpoint; the certificate names the EKS host.
  api_host = "https://127.0.0.1:${local.spec.zugang.tunnelPort}"
  api_name = trimprefix(data.aws_eks_cluster.cell.endpoint, "https://")
  api_ca   = base64decode(data.aws_eks_cluster.cell.certificate_authority[0].data)
}

# The chart is local and has no dependencies, so Helm logs in to no registry; the nodes pull the images.
provider "helm" {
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

# The instance of infra/datenbank, named <installation>-zentrale and read back fresh; without it the plan fails, so this root
# follows its apply. spec.datenbank.endpunkt names an instance restored to a point in time instead (SPEC 6.7). Skipped during
# throw-away teardown (var.abbau) so a destroy rerun succeeds after infra/datenbank is already gone.
data "aws_db_instance" "zentrale" {
  count                  = var.abbau ? 0 : 1
  db_instance_identifier = try(local.spec.datenbank.endpunkt, "${local.name}-zentrale")
  lifecycle {
    postcondition {
      condition     = length(self.master_user_secret) == 1
      error_message = "The instance has no RDS-managed master secret (manage_master_user_password of infra/datenbank)."
    }
  }
}

# The installation's key for gp3: the state of infra/cell in the account's state bucket (infra/konten/<account>.yaml), read only
# for an installation with spec.grundlageVorForgejo.
data "terraform_remote_state" "cell" {
  count     = !var.abbau && local.grundlage_vor_forgejo ? 1 : 0
  backend   = "s3"
  workspace = local.name
  config = {
    bucket               = yamldecode(file("${path.module}/../../konten/${local.spec.account}.yaml")).spec.stateBucket.name
    key                  = "cell.tfstate"
    workspace_key_prefix = "installations"
    region               = yamldecode(file("${path.module}/../../konten/${local.spec.account}.yaml")).spec.region
  }
}

locals {
  # Shared between helm_release.zentrale and terraform_data.kern_db_secrets.triggers_replace so changing a release-only
  # setting also reruns the core DB secret readiness wait before Helm upgrades.
  zentrale_release = {
    wait_for_jobs = true
    # A first install that failed late leaves a failed record the state does not know: the next create installs over it. Helm
    # replaces only a failed or uninstalled last record, never a deployed release.
    replace = true
    # Each release record holds the whole rendered chart; many of them made the provider's read fail through the tunnel.
    max_history = 3
    # shortcut: one install brought the database roles, Keycloak and Forgejo up in 20 min on one small node; raise if a probe waits longer.
    timeout = 1200
  }
}

# When spec.core is declared, datenbank-rollen's pre-install/pre-upgrade ExternalSecrets read core/kern-migration-db and
# core/kern-node-db, which Application/host's core PushSecrets write asynchronously after infra/cell-addons applies.
# Wait for active AWSCURRENT versions (metadata-only via describe-secret; never reads secret values) on first core-enabled
# install and on every Zentrale chart, values, rotation, or release-setting upgrade before Helm runs the hook (a retry of
# an otherwise unchanged failed release uses -replace='terraform_data.kern_db_secrets[0]'). Zero resources on standalone
# installations (count = 0) and zero diff on a no-op plan.
resource "terraform_data" "kern_db_secrets" {
  count = local.has_core ? 1 : 0

  triggers_replace = [
    local.chart_sha256,
    try(local.eingabe.rotation, 0),
    sha256(jsonencode(local.zentrale_values)),
    local.zentrale_release.timeout,
    local.zentrale_release.max_history,
    local.zentrale_release.replace,
    local.zentrale_release.wait_for_jobs,
  ]

  input = {
    account = local.spec.account
    region  = local.spec.region
    prefix  = "fabrik/${local.spec.factory}/${local.name}/core"
    secrets = ["kern-migration-db", "kern-node-db"]
  }

  provisioner "local-exec" {
    interpreter = ["/bin/sh", "-c"]
    environment = {
      AWS_PAGER                           = ""
      AWS_CLI_AUTO_PROMPT                 = "off"
      AWS_IGNORE_CONFIGURED_ENDPOINT_URLS = "true"
      ACCOUNT                             = self.input.account
      REGION                              = self.input.region
      PREFIX                              = self.input.prefix
      SECRETS                             = join(" ", self.input.secrets)
    }
    command = <<-EOT
      set -efu
      TIMEOUT="$${KERN_DB_WAIT_TIMEOUT:-300}"
      INTERVAL="$${KERN_DB_WAIT_INTERVAL:-5}"
      ACCOUNT="$${ACCOUNT:-}"
      REGION="$${REGION:-}"
      PREFIX="$${PREFIX:-}"
      SECRETS="$${SECRETS:-}"

      if [ -z "$ACCOUNT" ] || [ -z "$REGION" ] || [ -z "$PREFIX" ] || [ -z "$SECRETS" ]; then
        printf 'kern-db-secrets wait: ACCOUNT, REGION, PREFIX, and SECRETS must be non-empty\n' >&2
        exit 1
      fi
      # Reject leading zeros so POSIX $((...)) never parses octal or crashes on 08/09.
      case "$TIMEOUT" in
        ''|*[!0-9]*|0?*)
          printf 'kern-db-secrets wait: KERN_DB_WAIT_TIMEOUT must be a non-negative decimal integer without leading zeros, got %s\n' "$TIMEOUT" >&2
          exit 1
          ;;
      esac
      case "$INTERVAL" in
        ''|*[!0-9]*|0*)
          printf 'kern-db-secrets wait: KERN_DB_WAIT_INTERVAL must be a positive decimal integer without leading zeros, got %s\n' "$INTERVAL" >&2
          exit 1
          ;;
      esac

      tmpdir=$(mktemp -d)
      cleanup() { rm -rf "$tmpdir"; }
      trap cleanup EXIT
      trap 'cleanup; exit 130' INT
      trap 'cleanup; exit 143' TERM

      start=$(date +%s)
      deadline=$((start + TIMEOUT))

      while :; do
        pending=""
        ready=""
        for name in $SECRETS; do
          id="$PREFIX/$name"
          out_file="$tmpdir/out"
          err_file="$tmpdir/err"
          rc=0
          aws secretsmanager describe-secret \
            --region "$REGION" \
            --secret-id "$id" \
            --output json >"$out_file" 2>"$err_file" || rc=$?
          if [ "$rc" -ne 0 ]; then
            if grep -Fq '(ResourceNotFoundException)' "$err_file"; then
              pending="$${pending:+$pending, }$id (not found)"
              continue
            fi
            if grep -Fq \
              -e '(ThrottlingException)' \
              -e '(InternalServiceError)' \
              -e 'ServiceUnavailable' \
              -e 'Service Unavailable' "$err_file" || {
                [ "$rc" -eq 255 ] && grep -Fq \
                  -e 'Could not connect to the endpoint URL' \
                  -e 'Connect timeout' \
                  -e 'Read timeout' \
                  -e 'Read timed out' \
                  -e 'ConnectTimeoutError' \
                  -e 'ReadTimeoutError' \
                  -e 'Connection was closed before we received a valid response' \
                  -e 'EndpointConnectionError' \
                  -e 'ConnectionClosedError' "$err_file"
              }; then
              err_msg=$(LC_ALL=C tr '\n' ' ' <"$err_file")
              pending="$${pending:+$pending, }$id (transient AWS error: $err_msg)"
              continue
            fi
            err_msg=$(LC_ALL=C tr '\n' ' ' <"$err_file")
            printf 'kern-db-secrets wait: aws secretsmanager describe-secret failed for %s (exit %s): %s\n' \
              "$id" "$rc" "$err_msg" >&2
            exit 1
          fi
          p_rc=0
          status=$(python3 -c '
      import json, sys
      region, account, secret_id = sys.argv[1], sys.argv[2], sys.argv[3]
      try:
          doc = json.load(sys.stdin)
      except Exception as exc:
          print(f"invalid_json:{exc}")
          sys.exit(2)
      if not isinstance(doc, dict):
          print("invalid_json:expected object")
          sys.exit(2)
      arn = doc.get("ARN")
      want_prefix = f"arn:aws:secretsmanager:{region}:{account}:secret:{secret_id}-"
      if not isinstance(arn, str) or not arn.startswith(want_prefix):
          print(f"invalid_response:unexpected ARN {arn!r}")
          sys.exit(2)
      name = doc.get("Name")
      if name != secret_id:
          print(f"invalid_response:unexpected Name {name!r}")
          sys.exit(2)
      deleted = doc.get("DeletedDate")
      if deleted is not None and deleted != "":
          print(f"deleted:{deleted}")
          sys.exit(0)
      stages = doc.get("VersionIdsToStages")
      if isinstance(stages, dict) and any(
          isinstance(v, list) and "AWSCURRENT" in v for v in stages.values()
      ):
          print("ready")
          sys.exit(0)
      print("no_current")
      ' "$REGION" "$ACCOUNT" "$id" <"$out_file") || p_rc=$?
          if [ "$p_rc" -ne 0 ]; then
            printf 'kern-db-secrets wait: invalid describe-secret metadata for %s: %s\n' "$id" "$status" >&2
            exit 1
          fi
          case "$status" in
            ready)
              ready="$${ready:+$ready }$id"
              ;;
            deleted:*)
              printf 'kern-db-secrets wait: secret %s is scheduled for deletion (DeletedDate=%s); restore or force-delete it and ensure Application/host syncs PushSecret/%s in namespace core\n' \
                "$id" "$${status#deleted:}" "$name" >&2
              exit 1
              ;;
            no_current)
              pending="$${pending:+$pending, }$id (no AWSCURRENT version)"
              ;;
            *)
              printf 'kern-db-secrets wait: unexpected metadata status for %s: %s\n' "$id" "$status" >&2
              exit 1
              ;;
          esac
        done

        if [ -z "$pending" ]; then
          printf 'kern-db-secrets ready: %s\n' "$ready"
          exit 0
        fi

        now=$(date +%s)
        if [ "$now" -ge "$deadline" ]; then
          printf 'kern-db-secrets wait timed out after %ss; still missing or not ready: %s. Verify Application/host has synced PushSecret/kern-migration-db and PushSecret/kern-node-db in namespace core before applying infra/zentrale/wurzel.\n' \
            "$TIMEOUT" "$pending" >&2
          exit 1
        fi

        rem=$((deadline - now))
        if [ "$rem" -lt "$INTERVAL" ]; then
          sleep "$rem"
        else
          sleep "$INTERVAL"
        fi
      done
    EOT
  }
}

# When a spec.core.adapters entry declares kind: schema-pg-rds, datenbank-rollen's pre-install/pre-upgrade
# ExternalSecrets read adapter-<name>/{enterprise-owner-db,enterprise-api-db,catalog-writer-db}, which
# Application/host's PushSecrets write asynchronously after infra/cell-addons applies. Wait metadata-only via
# describe-secret (never reading secret values) before Helm runs the hook. Zero resources when absent.
resource "terraform_data" "enterprise_db_secrets" {
  count = local.has_enterprise_db ? 1 : 0

  triggers_replace = [
    local.chart_sha256,
    try(local.eingabe.rotation, 0),
    sha256(jsonencode(local.zentrale_values)),
    local.zentrale_release.timeout,
    local.zentrale_release.max_history,
    local.zentrale_release.replace,
    local.zentrale_release.wait_for_jobs,
  ]

  input = {
    account = local.spec.account
    region  = local.spec.region
    prefix  = "fabrik/${local.spec.factory}/${local.name}/adapter-${local.enterprise_rds_adapter.name}"
    secrets = ["enterprise-owner-db", "enterprise-api-db", "catalog-writer-db"]
  }

  provisioner "local-exec" {
    interpreter = ["/bin/sh", "-c"]
    environment = {
      AWS_PAGER                           = ""
      AWS_CLI_AUTO_PROMPT                 = "off"
      AWS_IGNORE_CONFIGURED_ENDPOINT_URLS = "true"
      ACCOUNT                             = self.input.account
      REGION                              = self.input.region
      PREFIX                              = self.input.prefix
      SECRETS                             = join(" ", self.input.secrets)
    }
    command = <<-EOT
      set -efu
      TIMEOUT="$${ENTERPRISE_DB_WAIT_TIMEOUT:-300}"
      INTERVAL="$${ENTERPRISE_DB_WAIT_INTERVAL:-5}"
      ACCOUNT="$${ACCOUNT:-}"
      REGION="$${REGION:-}"
      PREFIX="$${PREFIX:-}"
      SECRETS="$${SECRETS:-}"

      if [ -z "$ACCOUNT" ] || [ -z "$REGION" ] || [ -z "$PREFIX" ] || [ -z "$SECRETS" ]; then
        printf 'enterprise-db-secrets wait: ACCOUNT, REGION, PREFIX, and SECRETS must be non-empty\n' >&2
        exit 1
      fi
      case "$TIMEOUT" in
        ''|*[!0-9]*|0?*)
          printf 'enterprise-db-secrets wait: ENTERPRISE_DB_WAIT_TIMEOUT must be a non-negative decimal integer without leading zeros, got %s\n' "$TIMEOUT" >&2
          exit 1
          ;;
      esac
      case "$INTERVAL" in
        ''|*[!0-9]*|0*)
          printf 'enterprise-db-secrets wait: ENTERPRISE_DB_WAIT_INTERVAL must be a positive decimal integer without leading zeros, got %s\n' "$INTERVAL" >&2
          exit 1
          ;;
      esac

      tmpdir=$(mktemp -d)
      cleanup() { rm -rf "$tmpdir"; }
      trap cleanup EXIT
      trap 'cleanup; exit 130' INT
      trap 'cleanup; exit 143' TERM

      start=$(date +%s)
      deadline=$((start + TIMEOUT))

      while :; do
        pending=""
        ready=""
        for name in $SECRETS; do
          id="$PREFIX/$name"
          out_file="$tmpdir/out"
          err_file="$tmpdir/err"
          rc=0
          aws secretsmanager describe-secret \
            --region "$REGION" \
            --secret-id "$id" \
            --output json >"$out_file" 2>"$err_file" || rc=$?
          if [ "$rc" -ne 0 ]; then
            if grep -Fq '(ResourceNotFoundException)' "$err_file"; then
              pending="$${pending:+$pending, }$id (not found)"
              continue
            fi
            if grep -Fq \
              -e '(ThrottlingException)' \
              -e '(InternalServiceError)' \
              -e 'ServiceUnavailable' \
              -e 'Service Unavailable' "$err_file" || {
                [ "$rc" -eq 255 ] && grep -Fq \
                  -e 'Could not connect to the endpoint URL' \
                  -e 'Connect timeout' \
                  -e 'Read timeout' \
                  -e 'Read timed out' \
                  -e 'ConnectTimeoutError' \
                  -e 'ReadTimeoutError' \
                  -e 'Connection was closed before we received a valid response' \
                  -e 'EndpointConnectionError' \
                  -e 'ConnectionClosedError' "$err_file"
              }; then
              err_msg=$(LC_ALL=C tr '\n' ' ' <"$err_file")
              pending="$${pending:+$pending, }$id (transient AWS error: $err_msg)"
              continue
            fi
            err_msg=$(LC_ALL=C tr '\n' ' ' <"$err_file")
            printf 'enterprise-db-secrets wait: aws secretsmanager describe-secret failed for %s (exit %s): %s\n' \
              "$id" "$rc" "$err_msg" >&2
            exit 1
          fi
          p_rc=0
          status=$(python3 -c '
      import json, sys
      region, account, secret_id = sys.argv[1], sys.argv[2], sys.argv[3]
      try:
          doc = json.load(sys.stdin)
      except Exception as exc:
          print(f"invalid_json:{exc}")
          sys.exit(2)
      if not isinstance(doc, dict):
          print("invalid_json:expected object")
          sys.exit(2)
      arn = doc.get("ARN")
      want_prefix = f"arn:aws:secretsmanager:{region}:{account}:secret:{secret_id}-"
      if not isinstance(arn, str) or not arn.startswith(want_prefix):
          print(f"invalid_response:unexpected ARN {arn!r}")
          sys.exit(2)
      name = doc.get("Name")
      if name != secret_id:
          print(f"invalid_response:unexpected Name {name!r}")
          sys.exit(2)
      deleted = doc.get("DeletedDate")
      if deleted is not None and deleted != "":
          print(f"deleted:{deleted}")
          sys.exit(0)
      stages = doc.get("VersionIdsToStages")
      if isinstance(stages, dict) and any(
          isinstance(v, list) and "AWSCURRENT" in v for v in stages.values()
      ):
          print("ready")
          sys.exit(0)
      print("no_current")
      ' "$REGION" "$ACCOUNT" "$id" <"$out_file") || p_rc=$?
          if [ "$p_rc" -ne 0 ]; then
            printf 'enterprise-db-secrets wait: invalid describe-secret metadata for %s: %s\n' "$id" "$status" >&2
            exit 1
          fi
          case "$status" in
            ready)
              ready="$${ready:+$ready }$id"
              ;;
            deleted:*)
              printf 'enterprise-db-secrets wait: secret %s is scheduled for deletion (DeletedDate=%s); restore or force-delete it and ensure Application/host syncs PushSecret/%s\n' \
                "$id" "$${status#deleted:}" "$name" >&2
              exit 1
              ;;
            no_current)
              pending="$${pending:+$pending, }$id (no AWSCURRENT version)"
              ;;
            *)
              printf 'enterprise-db-secrets wait: unexpected metadata status for %s: %s\n' "$id" "$status" >&2
              exit 1
              ;;
          esac
        done

        if [ -z "$pending" ]; then
          printf 'enterprise-db-secrets ready: %s\n' "$ready"
          exit 0
        fi

        now=$(date +%s)
        if [ "$now" -ge "$deadline" ]; then
          printf 'enterprise-db-secrets wait timed out after %ss; still missing or not ready: %s. Verify Application/host has synced the enterprise DB PushSecrets before applying infra/zentrale/wurzel.\n' \
            "$TIMEOUT" "$pending" >&2
          exit 1
        fi

        rem=$((deadline - now))
        if [ "$rem" -lt "$INTERVAL" ]; then
          sleep "$rem"
        else
          sleep "$INTERVAL"
        fi
      done
    EOT
  }
}

resource "helm_release" "zentrale" {
  name      = "zentrale"
  namespace = "zentrale"
  # The host chart is the namespace's one writer.
  create_namespace = false
  chart            = local.chart
  values           = local.zentrale_values
  description      = "chart ${local.chart_sha256}"
  wait_for_jobs    = local.zentrale_release.wait_for_jobs
  replace          = local.zentrale_release.replace
  max_history      = local.zentrale_release.max_history
  timeout          = local.zentrale_release.timeout
  depends_on       = [terraform_data.kern_db_secrets, terraform_data.enterprise_db_secrets]
  lifecycle {
    precondition {
      condition     = !var.abbau
      error_message = "abbau=true is allowed only on throw-away teardown (destroy), never on apply."
    }
  }
}

# The same chart and values rendered without a cluster, so the plan shows the objects the release would hold.
data "helm_template" "zentrale" {
  count     = var.abbau ? 0 : 1
  name      = "zentrale"
  namespace = "zentrale"
  chart     = local.chart
  values    = local.zentrale_values
  # CRDs and the cluster's API list are not needed to render; a fresh installation has neither at plan time.
  validate = false
}

output "api_url" {
  description = "Forgejo's API under its Service name: git.apiUrl of the layer's installation.yaml."
  value       = "${local.forgejo_url}/api/v1"
  depends_on  = [helm_release.zentrale]
}

output "declaration_repo_url" {
  description = "The declaration repository spec.git.declarationRepo (<owner>/<repository>) in Forgejo: git.declarationRepo of the layer's installation.yaml. The bootstrap step creates it."
  value       = "${local.forgejo_url}/${local.spec.git.declarationRepo}.git"
  depends_on  = [helm_release.zentrale]
}
