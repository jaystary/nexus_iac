# Cluster add-ons of a disposable Cell (Spec 11, E-82 Punkt 6) and Argo CD Core of a permanent Cell such as Cell 01 (Spec 51,
# E-119 Punkt 1); the manifest decides which (spec 11, "Cell als Eingabe").
# The EKS endpoint is private, so Root applies this root after the Cell apply through infra/tunnel.sh; the providers talk to
# its local port and still verify the EKS name and CA.
terraform {
  required_version = ">= 1.11.0"
  required_providers {
    aws        = { source = "hashicorp/aws", version = "6.69.1" }
    helm       = { source = "hashicorp/helm", version = "3.3.0" }
    kubernetes = { source = "hashicorp/kubernetes", version = "3.4.0" }
  }
  # Only the bucket comes from `tofu init -backend-config=bucket=…`; the workspace is the Cell, so the state lands
  # at installations/<installation>/addons.tfstate next to the Cell's own installations/<installation>/cell.tfstate.
  backend "s3" {
    key                  = "addons.tfstate"
    workspace_key_prefix = "installations"
    region               = "eu-central-1"
    encrypt              = true
    use_lockfile         = true
  }
}

variable "installation" {
  type        = string
  description = "A disposable Cell (its manifest names wiederaufbauVon) or a permanent one (the pilot); must equal the workspace."
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{0,19}[a-z0-9]$", var.installation))
    error_message = "The Cell must be a Cell name <typ>-<region>-<nn>."
  }
}

variable "forgejo_ca_pem" {
  type        = string
  default     = ""
  description = "Public CA of the Zentrale (key ca.crt of Secret zentrale/forgejo-tls) that the pilot's repo server trusts for Forgejo; the unit terragrunt.hcl reads it fresh for every pilot plan. Empty for a disposable Cell (Spec 51, E14.14c)."
  validation {
    condition     = var.forgejo_ca_pem == "" || can(regex("^-----BEGIN CERTIFICATE-----\n[A-Za-z0-9+/=\n]+-----END CERTIFICATE-----\n?$", var.forgejo_ca_pem))
    error_message = "forgejo_ca_pem is exactly one PEM certificate or empty."
  }
}

variable "argocd_reconciliation_timeout" {
  type        = string
  default     = "60s"
  description = "Argo CD application controller reconciliation interval (argocd-cm key timeout.reconciliation, Go seconds or minutes duration between 10s and 300s; default 60s; E13.161)."
  validation {
    condition = try(
      can(regex("^([1-9][0-9]*s|[1-5]m)$", var.argocd_reconciliation_timeout)) && (
        endswith(var.argocd_reconciliation_timeout, "m")
        ? tonumber(trimsuffix(var.argocd_reconciliation_timeout, "m")) * 60
        : tonumber(trimsuffix(var.argocd_reconciliation_timeout, "s"))
        ) >= 10 && (
        endswith(var.argocd_reconciliation_timeout, "m")
        ? tonumber(trimsuffix(var.argocd_reconciliation_timeout, "m")) * 60
        : tonumber(trimsuffix(var.argocd_reconciliation_timeout, "s"))
      ) <= 300,
      false
    )
    error_message = "argocd_reconciliation_timeout must be a Go duration between 10s and 300s (e.g. 30s, 60s, 180s, 3m)."
  }
}

variable "argocd_reconciliation_jitter" {
  type        = string
  default     = ""
  description = "Optional Argo CD reconciliation jitter (argocd-cm key timeout.reconciliation.jitter, Go seconds or minutes duration between 0s and 120s, at most argocd_reconciliation_timeout; empty omits the key so existing Cells keep zero diff; E13.161)."
  validation {
    condition = var.argocd_reconciliation_jitter == "" || try(
      can(regex("^(0s|[1-9][0-9]*s|[12]m)$", var.argocd_reconciliation_jitter)) && (
        endswith(var.argocd_reconciliation_jitter, "m")
        ? tonumber(trimsuffix(var.argocd_reconciliation_jitter, "m")) * 60
        : tonumber(trimsuffix(var.argocd_reconciliation_jitter, "s"))
      ) <= 120,
      false
    )
    error_message = "argocd_reconciliation_jitter must be empty or a Go duration between 0s and 120s (e.g. 0s, 15s, 60s)."
  }
  validation {
    condition = var.argocd_reconciliation_jitter == "" || try(
      (
        endswith(var.argocd_reconciliation_jitter, "m")
        ? tonumber(trimsuffix(var.argocd_reconciliation_jitter, "m")) * 60
        : tonumber(trimsuffix(var.argocd_reconciliation_jitter, "s"))
        ) <= (
        endswith(var.argocd_reconciliation_timeout, "m")
        ? tonumber(trimsuffix(var.argocd_reconciliation_timeout, "m")) * 60
        : tonumber(trimsuffix(var.argocd_reconciliation_timeout, "s"))
      ),
      false
    )
    error_message = "argocd_reconciliation_jitter must not exceed argocd_reconciliation_timeout."
  }
}

locals {
  manifest = yamldecode(file("${path.module}/../installationen/${var.installation}.yaml"))
  spec     = local.manifest.spec
  # A permanent Cell (the pilot) gets Argo CD Core and the External Secrets Operator (E-119 Punkt 1, E-124 Punkt 2); its SCAD
  # probe and other add-ons have other writers (E14.14h).
  pilot    = !contains(keys(local.spec), "wiederaufbauVon")
  ecr      = "${local.spec.account}.dkr.ecr.${local.spec.region}.amazonaws.com"
  registry = "${local.ecr}/spiegel"
  # Cell 01's reviewed runtime pins; "<repository>@sha256" plus the bare digest as tag renders a pure digest reference
  # and keeps the chart's version label at its appVersion.
  pins = jsondecode(file("${path.module}/../argocd/runtime.json")).images
  # The chart is an OCI artifact in the same mirror, pinned by digest in the mirror catalog (E14.10): one pin, no copy here.
  chart_pin    = one([for l in split("\n", file("${path.module}/../spiegel/images.txt")) : trimspace(l) if startswith(trimspace(l), "ghcr.io/argoproj/argo-helm/argo-cd:")])
  chart_source = regex("^([^@]+):[^:/@]+@(sha256:[0-9a-f]{64})$", local.chart_pin)
  argocd_image = { repository = "${local.registry}/quay.io/argoproj/argocd@sha256", tag = trimprefix(local.pins.argocd.digest, "sha256:") }
  redis_image  = { repository = "${local.registry}/docker.io/library/redis@sha256", tag = trimprefix(local.pins.redis.digest, "sha256:") }

  # The same bootstrap labels as the Cell's EKS add-on pods (infra/cell/eks.tf).
  labels = {
    "fabrik.example.org/factory" = local.spec.factory
    "fabrik.example.org/stream"  = "plattform"
    "fabrik.example.org/task"    = "t-1031-cell-bootstrap"
    "fabrik.example.org/agent"   = "bootstrap"
  }
  pod_security = { runAsNonRoot = true, runAsUser = 999, runAsGroup = 999, fsGroup = 999, seccompProfile = { type = "RuntimeDefault" } }
  # shortcut: CPU requests (Vorschlag) sized to the ~190m left on Cell 01's ARM system node (AK-48-19), because the runtime
  # pins are ARM64 only; move to m1-pilot once the mirror catalogues a multi-arch Argo CD and Redis pin (Spec 51, E14.14a).
  large = { requests = { cpu = "50m", memory = "128Mi" }, limits = { cpu = "500m", memory = "512Mi" } }
  # The application controller caches every object of the host and of each Factory's vCluster; 512Mi got it OOM-killed with one Factory (spec 51, E14.14z).
  steuerung = { requests = { cpu = "50m", memory = "384Mi" }, limits = { cpu = "500m", memory = "1536Mi" } }
  small     = { requests = { cpu = "20m", memory = "64Mi" }, limits = { cpu = "500m", memory = "256Mi" } }
  init      = { requests = { cpu = "10m", memory = "32Mi" }, limits = { cpu = "250m", memory = "128Mi" } }

  # Cell 01's bootstrap (Spec 51 L2, E14.14c). The URL is the one the Forgejo bootstrap writes into the repository secret
  # argocd/fabrik-sfa-repo (host and port as in its bootstrap.py); Argo CD finds the credentials by it.
  forgejo_host = "forgejo.zentrale.svc.cluster.local"
  # The Forgejo input by the rule of infra/installationen/check.py (spec 11, "Eingabe je Cell"); a rebuild probe takes its owner's.
  forgejo_installation = try(local.spec.wiederaufbauVon, var.installation)
  forgejo_datei        = "eingabe/${local.forgejo_installation}.json"
  forgejo              = jsondecode(file("${path.module}/../forgejo-bau/${local.forgejo_datei}"))
  repo_url             = "https://${local.forgejo_host}:8444/${local.forgejo.organisation}/${local.forgejo.repository}.git"
  in_cluster           = "https://kubernetes.default.svc"
  # What the Factory Operator's ApplicationSet of a Factory names: the blueprint chart from the Cell's ECR and the Factory's
  # vCluster (Spec 20 "Was die Cell dafür braucht", Spec 51 E14.14w).
  blueprint = "oci://${local.ecr}/eigenbau/blaupause"
  vclusters = [for f in module.fabriken.namen : { server = "https://fab-${f}.fab-${f}.svc:443", namespace = "*" }]
  # Exactly the kinds the Cell directory and its Applications write (E14.14l), derived and checked by cell_content_test.py:
  # delete only for the cert-manager hooks Argo CD removes after success and for configmaps (the superseded hookd
  # declaration it prunes, E14.30), bind and escalate only on roles, nothing on "*";
  # Each declared Factory (module fabriken) is a vCluster the project admits as destination.
  rights = jsondecode(file("${path.module}/rechte.json"))
  # bootstrap and every Application of factory-host sync the same revision with the same policy. Self-heal reverts drift. A
  # file leaving Git must never delete a CRD or namespace with its data, so Prune=false is the default of every object; prune
  # only opens the path for the one object that opts in by annotation, the superseded hookd declaration (Spec 51, E14.30).
  # Never drop Prune=false here.
  revision = "main"
  sync = {
    automated   = { prune = true, selfHeal = true }
    syncOptions = ["ServerSideApply=true", "Prune=false"]
    retry       = { limit = 5, backoff = { duration = "30s", factor = 2, maxDuration = "10m" } }
  }
  bootstrap = [
    {
      # Argo CD Core has no API server, which is what creates the default project elsewhere.
      apiVersion = "argoproj.io/v1alpha1"
      kind       = "AppProject"
      metadata   = { name = "default", namespace = "argocd", labels = local.labels }
      spec = {
        # Forgejo, the charts the Cell's Applications pull by digest from its ECR mirror and the blueprint chart; this cluster
        # and the vCluster of each Factory.
        sourceRepos              = concat([local.repo_url], [for chart in local.rights.ociCharts : "oci://${local.registry}/${chart}"], [local.blueprint])
        destinations             = concat([{ server = local.in_cluster, namespace = "*" }], local.vclusters)
        clusterResourceWhitelist = local.rights.clusterResourceWhitelist
        # A cellHost-chart Cell's bootstrap also syncs the ApplicationSet factory-host (cell_host.tf).
        namespaceResourceWhitelist = concat(local.rights.namespaceResourceWhitelist, local.cell_host ? [{ group = "argoproj.io", kind = "ApplicationSet" }] : [])
      }
    },
    {
      apiVersion = "argoproj.io/v1alpha1"
      kind       = "Application"
      metadata   = { name = "bootstrap", namespace = "argocd", labels = local.labels }
      spec = {
        project = "default"
        source = {
          repoURL        = local.repo_url
          targetRevision = local.revision
          path           = "blaupause/cells/${var.installation}"
          # Every file syncs with the rights of rechte.json (E14.14l); ESO's operator and CRDs come from this root (E14.14e).
          directory = { recurse = true }
        }
        destination = { server = local.in_cluster }
        syncPolicy  = local.sync
      }
    },
    {
      # The one writer of each Factory's host objects (E23.316, Invariant 9): one Application factory-host-<factory> per
      # Factory of local.host_factories renders the chart blaupause/factory-host/ of the same repository and revision as
      # bootstrap, with the Cell's file zellen/<installation>.yaml and the Factory's values.
      apiVersion = "argoproj.io/v1alpha1"
      kind       = "ApplicationSet"
      metadata   = { name = "factory-host", namespace = "argocd", labels = local.labels }
      spec = {
        goTemplate        = true
        goTemplateOptions = ["missingkey=error"]
        generators        = [{ list = { elements = [for f in local.host_factories : { factory = f, values = jsonencode(local.host_values[f]) } if !local.cell_host || local.host_cell_fertig] } }]
        # A Factory leaving the list takes its Application away, never the objects it synced; in a Cell with an end the
        # cascade of bootstrap deletes the ApplicationSet, each Application and, through its finalizer, its objects
        # (spec 11, "Abbau einer Cell").
        syncPolicy = { preserveResourcesOnDeletion = !local.ende }
        template = {
          metadata = merge({ name = "factory-host-${local.appset.factory}", labels = merge(local.labels, { "fabrik.example.org/factory" = local.appset.factory }) },
          { for k, v in { finalizers = ["resources-finalizer.argocd.argoproj.io"] } : k => v if local.ende })
          spec = {
            project = "default"
            source = {
              repoURL        = local.repo_url
              targetRevision = local.revision
              path           = "blaupause/factory-host"
              # A cellHost-chart Cell has no file zellen/<installation>.yaml: its Cell values come with each element (cell_host.tf).
              helm = merge({ values = local.appset.values }, { for k, v in { valueFiles = ["zellen/${var.installation}.yaml"] } : k => v if !local.cell_host })
            }
            destination = { server = local.in_cluster }
            syncPolicy  = local.sync
          }
        }
      }
    },
  ]
}

# The declared Factories of the Cell (E23.316): each is a vCluster the project admits, and each with hostAusChart gets its
# host objects from the chart through the ApplicationSet factory-host.
module "fabriken" {
  source       = "../fabriken"
  installation = var.installation
}

locals {
  # Switches per Cell and Factory from factory-host.json (schema beside it); a Factory it does not name takes the defaults.
  factory_host_input = jsondecode(file("${path.module}/factory-host.json"))
  factory_host       = { for f in module.fabriken.namen : f => merge({ hostAusChart = true, bestand = false }, lookup(lookup(local.factory_host_input, var.installation, {}), f, {})) }
  host_factories     = [for f in module.fabriken.namen : f if local.factory_host[f].hostAusChart]
  # The argo-cd chart passes extraObjects through tpl, so each Go template of the ApplicationSet is escaped once for Helm;
  # a cellHost-chart Cell hands it to the chart cell-host as a value, which no tpl reads.
  appset = local.cell_host ? { factory = "{{ .factory }}", values = "{{ .values }}" } : { factory = "{{ \"{{\" }} .factory }}", values = "{{ \"{{\" }} .values }}" }
  # A cellHost-chart Cell with an end (cell.wegwerf): its Factory Applications go with the cascade of bootstrap.
  ende = local.cell_host && local.cell_values.wegwerf
  # The controller of a permanent Cell never deletes (rechte.json, Prune=false). In a Cell with an end the cascade of bootstrap
  # deletes what it synced, so there each rule that may create may also delete; without it the teardown is refused (Cell 03, 19.11.).
  # A cellHost-chart Cell's bootstrap syncs the ApplicationSet factory-host, so the controller reads it like an Application:
  # without the rule the cache never saw it (resource.respectRBAC strict), its status stayed Unknown and the cascade of
  # bootstrap left it and each Factory Application behind for the namespace's deletion (Cell 04, 19.11.).
  controller_rules = [for r in concat(local.rights.clusterRules, local.cell_host ? [{ apiGroups = ["argoproj.io"], resources = ["applicationsets"], verbs = ["get", "list", "watch", "create", "update", "patch"] }] : []) :
  merge(r, { verbs = distinct(concat(r.verbs, local.ende && contains(r.verbs, "create") ? ["delete"] : [])) })]
  # The chart's values per Factory, in this one place (blaupause/factory-host/values.schema.json); the Cell's values come
  # from the chart's own zellen/<installation>.yaml.
  host_values = { for f in local.host_factories : f => merge({
    factory  = f
    streams  = module.fabriken.streams[f]
    bestand  = local.factory_host[f].bestand
    memoryId = data.terraform_remote_state.memory[0].outputs.memory[f].memory_id
  }, { for k, v in { cell = local.host_cell, tenantCa = try(one(data.kubernetes_resources.tenant_ca[f].objects).data["ca.crt"], null), hookdClientCa = f == local.spec.factory ? try(local.ca.hookdClientCa, null) : null } : k => v if local.cell_host && v != null }) }
}

# The CA of each Factory's vCluster API, a public object: the vCluster syncs the ConfigMap kube-root-ca.crt of its kube-system
# (where its CoreDNS runs) into fab-<factory>. Until the vCluster runs it is absent and tenantCa stays unset (Spec 11).
data "kubernetes_resources" "tenant_ca" {
  for_each       = toset(local.cell_host ? local.host_factories : [])
  api_version    = "v1"
  kind           = "ConfigMap"
  namespace      = "fab-${each.key}"
  field_selector = "metadata.name=kube-root-ca.crt-x-kube-system-x-fab-${each.key}"
}

# The AgentCore memory of each Factory (infra/context/memory, applied before this root); read only while a Factory takes its
# host objects from the chart, so a Cell without one reads no foreign state. Its state lies where tools/ausrollen runs it (E23.342):
# the account's state bucket, the Cell's own workspace; the state without workspace for a rebuild probe, which reads its owner's.
data "terraform_remote_state" "memory" {
  count     = length(local.host_factories) > 0 ? 1 : 0
  backend   = "s3"
  workspace = local.pilot ? var.installation : "default"
  config = {
    bucket               = yamldecode(file("${path.module}/../konten/${local.spec.account}.yaml")).spec.stateBucket.name
    key                  = "context-memory.tfstate"
    workspace_key_prefix = "installations"
    region               = local.spec.region
  }
}

provider "aws" {
  region              = local.spec.region
  allowed_account_ids = [local.spec.account]
  default_tags { tags = yamldecode(templatefile("${path.module}/../tags.yaml", { eigner = "installation.${var.installation}" })) }
}

data "aws_eks_cluster" "cell" {
  name = var.installation
  lifecycle {
    precondition {
      condition     = terraform.workspace == var.installation && local.manifest.metadata.name == var.installation
      error_message = "The workspace must be this Cell; the state key binds the add-ons to it."
    }
    precondition {
      condition = alltrue([for f, v in lookup(local.factory_host_input, var.installation, {}) :
      contains(module.fabriken.namen, f) && length(setsubtract(keys(v), ["hostAusChart", "bestand"])) == 0 && alltrue([for x in values(v) : x == true || x == false]) && (lookup(v, "bestand", false) == false || f == local.spec.factory)])
      error_message = "factory-host.json names only declared Factories of this Cell, each with the booleans hostAusChart and bestand; bestand, the names from before the chart, only for the Cell's own Factory (spec.factory)."
    }
    precondition {
      condition     = local.pilot == (var.forgejo_ca_pem != "")
      error_message = "The pilot needs forgejo_ca_pem (the unit reads it); a disposable Cell syncs nothing from Forgejo and takes none."
    }
    precondition {
      condition     = try(floor(local.spec.zugang.tunnelPort) == local.spec.zugang.tunnelPort && local.spec.zugang.tunnelPort >= 1024 && local.spec.zugang.tunnelPort <= 65535, false)
      error_message = "The Cell manifest must name spec.zugang.tunnelPort, the local port of infra/tunnel.sh, between 1024 and 65535."
    }
    postcondition {
      condition     = !self.vpc_config[0].endpoint_public_access
      error_message = "The add-on root expects the Cell's private-only endpoint behind infra/tunnel.sh."
    }
  }
}

locals {
  # infra/tunnel.sh forwards the Cell's own local port to the private endpoint; the certificate names the EKS host.
  api_host = "https://127.0.0.1:${local.spec.zugang.tunnelPort}"
  api_name = trimprefix(data.aws_eks_cluster.cell.endpoint, "https://")
  api_ca   = base64decode(data.aws_eks_cluster.cell.certificate_authority[0].data)
  token    = ["eks", "get-token", "--cluster-name", var.installation, "--region", local.spec.region]
}

provider "kubernetes" {
  host                   = local.api_host
  tls_server_name        = local.api_name
  cluster_ca_certificate = local.api_ca
  insecure               = false
  exec {
    api_version = "client.authentication.k8s.io/v1beta1"
    command     = "aws"
    args        = local.token
  }
}

provider "helm" {
  # The unit terragrunt.hcl writes this file: the Cell's ECR host to the credential helper ecr-login, no secret on disk.
  registry_config_path = "${path.module}/.terraform/installations/${var.installation}/registry.json"
  kubernetes = {
    host                   = local.api_host
    tls_server_name        = local.api_name
    cluster_ca_certificate = local.api_ca
    insecure               = false
    exec = {
      api_version = "client.authentication.k8s.io/v1beta1"
      command     = "aws"
      args        = local.token
    }
  }
}

# Argo CD and the External Secrets Operator never go with a plan of a permanent Cell; the unit lifts this only for a Cell with
# an end or a rebuild probe, whose add-ons go before the Cell (spec 11, "Abbau einer Cell").
resource "kubernetes_namespace_v1" "argocd" {
  metadata {
    name = "argocd"
    labels = merge(local.labels, {
      "pod-security.kubernetes.io/enforce"         = "restricted"
      "pod-security.kubernetes.io/enforce-version" = "v1.37"
    })
  }
  lifecycle {
    prevent_destroy = true
  }
}

# Cell 01's namespace comes from the former script install; the plan imports it, the release adopts the rest (E14.14a).
# An empty Cell has none to import: the import would read an object that is not there and fail the plan.
data "kubernetes_resources" "argocd_namespace" {
  api_version    = "v1"
  kind           = "Namespace"
  field_selector = "metadata.name=argocd"
}

import {
  for_each = local.pilot && length(coalesce(data.kubernetes_resources.argocd_namespace.objects, [])) == 1 ? toset(["argocd"]) : toset([])
  to       = kubernetes_namespace_v1.argocd
  id       = each.value
}

# Argo CD Core 3.5.6: application controller, repo server, ApplicationSet controller and Redis. In Cell 01 the release
# adopts the objects of the former script install that the chart renders under the same kind and name (Spec 51, E14.14a).
locals {
  # Pulled by digest from the Cell's own ECR mirror, at the catalog pin.
  chart = "oci://${local.registry}/${local.chart_source[0]}@${local.chart_source[1]}"
  # What a render may hold (Spec 51, E14.14a): pods only from the pinned mirror digests, no Service outside the cluster, only
  # the kinds Argo CD Core and the pilot's bootstrap need.
  argocd_images = ["${local.argocd_image.repository}:${local.argocd_image.tag}", "${local.redis_image.repository}:${local.redis_image.tag}"]
  argocd_kinds = concat(["ConfigMap", "CustomResourceDefinition", "Deployment", "Job", "NetworkPolicy", "Role", "RoleBinding", "Secret", "Service", "ServiceAccount", "StatefulSet"],
  local.pilot ? ["ClusterRole", "ClusterRoleBinding", "AppProject", "Application", "ApplicationSet"] : [])
  # Line by line ([ \t], never \s across a line end): an image value, a top-level kind, a Service type reaching outside.
  bild   = "(?m)^[ \\t]*(?:-[ \\t]+)?image:[ \\t]*\"?([^\"\\s]+)\"?[ \\t]*$"
  art    = "(?m)^kind:[ \\t]*(\\S+)[ \\t]*$"
  aussen = "(?m)^[ \\t]*type:[ \\t]*\"?(LoadBalancer|NodePort)\"?[ \\t]*$"
  values = [jsonencode({
    server        = { enabled = false }
    dex           = { enabled = false }
    notifications = { enabled = false }
    # Only the pilot's controller writes outside argocd, and only what its bootstrap Application syncs (E14.14c).
    createClusterRoles = local.pilot
    global = {
      podLabels       = local.labels
      nodeSelector    = { "kubernetes.io/os" = "linux", "kubernetes.io/arch" = "arm64" }
      securityContext = local.pod_security
      logging         = { format = "json" }
      # Keeps the Kubernetes client off the older x/net HTTP/2 transport (infra/argocd/README.md); Redis ignores it.
      env = [{ name = "DISABLE_HTTP2", value = "true" }]
    }
    # The pilot's repo server trusts the Zentrale's CA for Forgejo, looked up by host without port.
    configs = merge({
      cm = merge({
        "admin.enabled"    = "false"
        "kustomize.enable" = "false"
        # Applications render Helm charts pulled as OCI artifacts by digest from the ECR mirror (Spec 51, E14.14a).
        "helm.enable"          = "true"
        "jsonnet.enable"       = "false"
        "resource.respectRBAC" = "strict"
        # (Vorschlag) Argo CD reads main every timeout.reconciliation (+ optional jitter; default 60s and omitted jitter for
        # zero drift on existing Cells) instead of 180 to 240 s, once the application controller has restarted with it: a root
        # push reaches the cluster declaratively without a manual refresh annotation (E23.294, E13.161, Spec 48 section 3).
        "timeout.reconciliation" = var.argocd_reconciliation_timeout
        # Every kind, written out because the chart drops empty values: the release must own the key that the script
        # install had left at ConfigMaps only; RBAC and the project still bound what Argo CD sees and writes (E14.14c).
        "resource.inclusions" = "- apiGroups: [\"*\"]\n  kinds: [\"*\"]\n"
      }, var.argocd_reconciliation_jitter != "" ? { "timeout.reconciliation.jitter" = var.argocd_reconciliation_jitter } : {})
      }, local.pilot ? { tls = { certificates = { (local.forgejo_host) = trimspace(var.forgejo_ca_pem) } } } : null,
      # A sync that waits for a healthy wave ends after ten minutes (Vorschlag): Argo CD deletes an Application only once its
      # operation is over, so without it the teardown's cascade waits forever behind one unhealthy object (Cell 03, 19.11.).
      local.cell_host ? { params = { "controller.sync.timeout.seconds" = "600" } } : null
    )
    controller     = merge({ image = local.argocd_image, resources = local.steuerung }, local.pilot ? { clusterRoleRules = { enabled = true, rules = local.controller_rules } } : null)
    repoServer     = { image = local.argocd_image, resources = local.large, copyutil = { resources = local.init } }
    applicationSet = { image = local.argocd_image, resources = local.small }
    redis          = { image = local.redis_image, resources = local.small }
    # shortcut: the chart's redis-secret-init Job has no env field, so it runs without DISABLE_HTTP2 unlike Cell 01; set it once the chart offers one.
    redisSecretInit = { image = local.argocd_image, resources = local.init, securityContext = local.pod_security }
    # Egress the repo server needs for Git (Forgejo 8444), OCI charts (ECR endpoints and S3 on 443) and its Redis cache, and
    # the secret-init Job for the API; additive to Cell 01's script policies (default-deny, *-bounded) until E14.18.
    extraObjects = concat([{
      apiVersion = "networking.k8s.io/v1"
      kind       = "NetworkPolicy"
      metadata   = { name = "argocd-egress", namespace = "argocd" }
      spec = {
        podSelector = { matchExpressions = [{ key = "app.kubernetes.io/name", operator = "In", values = ["argocd-repo-server", "argocd-redis-secret-init"] }] }
        policyTypes = ["Egress"]
        egress = [
          { ports = [{ protocol = "UDP", port = 53 }, { protocol = "TCP", port = 53 }, { protocol = "TCP", port = 443 }, { protocol = "TCP", port = 8444 }] },
          { to = [{ podSelector = { matchLabels = { "app.kubernetes.io/name" = "argocd-redis" } } }], ports = [{ protocol = "TCP", port = 6379 }] },
        ]
      }
      }], local.cell_host ? [{
      # The application controller's own egress in a Cell that renders its host chart: the policy of each Factory
      # (argocd-application-controller-fab-<factory>, chart factory-host) is otherwise the first that selects the controller for
      # egress and leaves it only the vCluster, without DNS, the API, the repo server and Redis (first Factory of Cell 04,
      # 19.11.2026). Cell 01 has the same peers in its script policy argocd-application-controller-bounded until E14.18.
      apiVersion = "networking.k8s.io/v1"
      kind       = "NetworkPolicy"
      metadata   = { name = "argocd-application-controller-egress", namespace = "argocd" }
      spec = {
        podSelector = { matchLabels = { "app.kubernetes.io/name" = "argocd-application-controller" } }
        policyTypes = ["Egress"]
        egress = [
          { ports = [{ protocol = "UDP", port = 53 }, { protocol = "TCP", port = 53 }, { protocol = "TCP", port = 443 }] },
          { to = [{ podSelector = { matchLabels = { "app.kubernetes.io/name" = "argocd-repo-server" } } }], ports = [{ protocol = "TCP", port = 8081 }] },
          { to = [{ podSelector = { matchLabels = { "app.kubernetes.io/name" = "argocd-redis" } } }], ports = [{ protocol = "TCP", port = 6379 }] },
        ]
      }
      # A cellHost-chart Cell's Application bootstrap is its own resource and syncs the ApplicationSet (cell_host.tf), so a
      # destroy cascades through both.
    }] : [], [for o in local.bootstrap : o if local.pilot && local.argocd_crds_bereit && !(local.cell_host && contains(["Application", "ApplicationSet"], o.kind))])
  })]
}

# Argo CD's CRDs come with its own release, and Helm cannot build the bootstrap's AppProject and Application in that same first
# install; an empty Cell gets the bootstrap from the next run (make ausrollen), a Cell with the CRDs renders as before.
data "kubernetes_resources" "argocd_crd" {
  api_version    = "apiextensions.k8s.io/v1"
  kind           = "CustomResourceDefinition"
  field_selector = "metadata.name=appprojects.argoproj.io"
}

locals {
  argocd_crds_bereit = length(coalesce(data.kubernetes_resources.argocd_crd.objects, [])) == 1
}

# The release's render, read at plan and held to what it may hold. experiments.manifest would also diff the live objects
# (`resources`, provider 3.1.0+) and never converge (E5.1g). No reference to the release or namespace, so it is read at plan.
data "helm_template" "argocd" {
  name      = "argocd"
  namespace = "argocd"
  chart     = local.chart
  values    = local.values
  # Client-only with the cluster's version: the install dry run behind validate refuses the objects the release adopts
  # (helm_template has no take_ownership), and the chart reads no other capability than the version while metrics are off.
  validate     = false
  kube_version = data.aws_eks_cluster.cell.version

  lifecycle {
    postcondition {
      condition     = alltrue([for m in regexall(local.bild, self.manifest) : contains(local.argocd_images, m[0])])
      error_message = "Every Argo CD pod runs a pinned digest of infra/argocd/runtime.json from the Cell's mirror."
    }
    postcondition {
      condition     = alltrue([for m in regexall(local.art, self.manifest) : contains(local.argocd_kinds, m[0])]) && length(regexall(local.aussen, self.manifest)) == 0
      error_message = "The Argo CD release renders only the kinds of Argo CD Core and the pilot's bootstrap, and no LoadBalancer or NodePort Service."
    }
  }
}

# The pilot's Applications load each chart of rechte.json ociCharts from the mirror at the catalog digest; a chart missing
# there would be a ComparisonError in Argo CD (cert-manager, 09.11.2026), so the plan stops first. make spiegel copies them.
data "aws_ecr_image" "chart" {
  for_each        = local.pilot ? toset(local.rights.ociCharts) : toset([])
  repository_name = "spiegel/${each.key}"
  image_digest    = regex("@(sha256:[0-9a-f]{64})$", one([for l in local.catalog : l if startswith(l, "${each.key}:")]))[0]
}

resource "helm_release" "argocd" {
  name      = "argocd"
  namespace = kubernetes_namespace_v1.argocd.metadata[0].name
  chart     = local.chart
  values    = local.values
  # Adopts objects of the same kind and name that no Helm release owns yet (Cell 01's script install); a no-op elsewhere.
  take_ownership = true

  lifecycle {
    prevent_destroy = true
  }
}

# External Secrets Operator of the pilot (Spec 51, E14.14e): the second release of this root after E-124 Punkt 2, so it needs
# no repo-creds from Argo CD; its stores, generator and ExternalSecrets come from blaupause/installations/<installation>/ through bootstrap.
locals {
  catalog       = [for l in split("\n", file("${path.module}/../spiegel/images.txt")) : trimspace(l)]
  eso_chart_pin = regex("^([^@]+):[^:/@]+@(sha256:[0-9a-f]{64})$", one([for l in local.catalog : l if startswith(l, "ghcr.io/external-secrets/charts/external-secrets:")]))
  eso_image_pin = regex("^([^@]+):[^:/@]+@sha256:([0-9a-f]{64})$", one([for l in local.catalog : l if startswith(l, "ghcr.io/external-secrets/external-secrets:")]))
  eso_chart     = "oci://${local.registry}/${local.eso_chart_pin[0]}@${local.eso_chart_pin[1]}"
  # "<repository>@sha256" plus the bare digest as tag renders a pure digest reference, as for Argo CD.
  eso_image = { tag = local.eso_image_pin[1], flavour = "" }
  eso_labels = {
    "fabrik.example.org/factory" = local.spec.factory
    "fabrik.example.org/stream"  = "plattform"
    "fabrik.example.org/task"    = "t-1109-external-secrets"
    "fabrik.example.org/agent"   = "external-secrets"
  }
  # Requests are a proposal (Vorschlag) until the first measurement.
  eso_small = { requests = { cpu = "10m", memory = "32Mi" }, limits = { memory = "128Mi" } }
  eso_values = [jsonencode({
    global = {
      repository = "${local.registry}/${local.eso_image_pin[0]}@sha256"
      # The ARM system node is full (AK-48-19); m1-pilot runs Kueue and the workflow controller the same way.
      nodeSelector = { "fabrik.example.org/node-pool" = "m1-pilot", "kubernetes.io/arch" = "amd64" }
      tolerations  = [{ key = "fabrik.example.org/node-pool", operator = "Equal", value = "m1-pilot", effect = "NoSchedule" }]
      # images-aus-ecr admits only pods with these four labels.
      podLabels = local.eso_labels
    }
    image          = local.eso_image
    webhook        = { image = local.eso_image, resources = local.eso_small }
    certController = { image = local.eso_image, resources = local.eso_small }
    resources      = { requests = { cpu = "25m", memory = "64Mi" }, limits = { memory = "256Mi" } }
    # A cluster-wide store could name any ServiceAccount and cross the per-namespace boundary. PushSecret is on only for the
    # takeover of E14.14k (Spec 51, Übernahme mit PushSecret); the IAM role of a namespace may only create the named entries.
    processClusterStore          = false
    processClusterExternalSecret = false
    processClusterPushSecret     = false
    processPushSecret            = true
    processClusterGenerator      = false
    crds = {
      createClusterSecretStore    = false
      createClusterExternalSecret = false
      createClusterPushSecret     = false
      createPushSecret            = true
      createClusterGenerator      = false
    }
    # Token requests only for the ServiceAccounts a Role in addons/external-secrets/namensraeume/ names.
    rbac = { serviceAccountTokenCreate = false }
  })]
}

resource "kubernetes_namespace_v1" "external_secrets" {
  count = local.pilot ? 1 : 0
  metadata {
    name = "external-secrets"
    labels = merge(local.eso_labels, {
      "pod-security.kubernetes.io/enforce"         = "restricted"
      "pod-security.kubernetes.io/enforce-version" = "v1.37"
    })
  }
  lifecycle {
    prevent_destroy = true
  }
}

# The operator's render, like data.helm_template.argocd: read at plan, client-only with the cluster's version, and held to the
# per-namespace boundary (AK-51-145): the catalog's image only, no cluster-wide store, push or generator kind.
data "helm_template" "external_secrets" {
  count        = local.pilot ? 1 : 0
  name         = "external-secrets"
  namespace    = "external-secrets"
  chart        = local.eso_chart
  values       = local.eso_values
  validate     = false
  kube_version = data.aws_eks_cluster.cell.version

  lifecycle {
    postcondition {
      condition = alltrue([for m in regexall(local.bild, self.manifest) : m[0] == "${local.registry}/${local.eso_image_pin[0]}@sha256:${local.eso_image_pin[1]}"]) && length(regexall(local.aussen, self.manifest)) == 0 && length(regexall(
      "(?m)^[ \\t]*name:[ \\t]*(clustersecretstores|clusterexternalsecrets|clusterpushsecrets|clustergenerators\\.generators)\\.external-secrets\\.io[ \\t]*$", self.manifest)) == 0
      error_message = "The operator runs only the catalog's image digest from the mirror, no Service outside the cluster and no cluster-wide store, push or generator CRD."
    }
  }
}

resource "helm_release" "external_secrets" {
  count     = local.pilot ? 1 : 0
  name      = "external-secrets"
  namespace = kubernetes_namespace_v1.external_secrets[0].metadata[0].name
  chart     = local.eso_chart
  values    = local.eso_values

  lifecycle {
    prevent_destroy = true
  }
}

# The cluster these add-ons live in. A Cell rebuild keeps name and ARN but gets a new endpoint host; the record shows which
# cluster the state's objects belong to (E5.1i).
output "cluster" {
  value = { arn = data.aws_eks_cluster.cell.arn, endpoint = data.aws_eks_cluster.cell.endpoint }
}
