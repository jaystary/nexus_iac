# Cluster add-ons of an installation: Argo CD Core, the External Secrets Operator, Argo CD's access to the registry and the
# Application host (host.tf). The EKS endpoint is private, so this root is applied after infra/cell through infra/tunnel.sh;
# the providers talk to its local port and still verify the EKS name and CA.
terraform {
  required_version = ">= 1.12.0"
  required_providers {
    aws        = { source = "hashicorp/aws", version = "6.69.1" }
    helm       = { source = "hashicorp/helm", version = "3.3.0" }
    kubernetes = { source = "hashicorp/kubernetes", version = "3.4.0" }
  }
  # Only the bucket comes from `tofu init -backend-config=bucket=…`; the workspace is the installation, so the state lands
  # at installations/<installation>/addons.tfstate next to installations/<installation>/cell.tfstate.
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
  description = "Name of the installation (its manifest is infra/installationen/<name>.yaml); must equal the workspace."
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{0,19}[a-z0-9]$", var.installation))
    error_message = "The installation name is 2 to 21 lower-case letters, digits and hyphens, starting with a letter."
  }
}

variable "argocd_reconciliation_timeout" {
  type        = string
  default     = "60s"
  description = "Argo CD application controller reconciliation interval (argocd-cm key timeout.reconciliation, Go seconds or minutes duration between 10s and 300s; default 60s)."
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
  description = "Optional Argo CD reconciliation jitter (argocd-cm key timeout.reconciliation.jitter, Go seconds or minutes duration between 0s and 120s, at most argocd_reconciliation_timeout; empty omits the key)."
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
  # The registry path; a disposable installation (wiederaufbauVon) pulls from its owner's registry (docs/SPEC.md 4.9).
  ecr_pfad = try(local.spec.registry.pfad, yamldecode(file("${path.module}/../installationen/${local.spec.wiederaufbauVon}.yaml")).spec.registry.pfad, "")
  ecr      = trimsuffix("${local.spec.account}.dkr.ecr.${local.spec.region}.amazonaws.com/${local.ecr_pfad}", "/")
  registry = "${local.ecr}/spiegel"
  # An installation of its own (no rebuild probe of another one) gets Argo CD Core, the External Secrets Operator and the host chart.
  standalone = !contains(keys(local.spec), "wiederaufbauVon")
  # The reviewed runtime pins; "<repository>@sha256" plus the bare digest as tag renders a pure digest reference
  # and keeps the chart's version label at its appVersion.
  pins = jsondecode(file("${path.module}/../argocd/runtime.json")).images
  # The chart is an OCI artifact in the same mirror, pinned by digest in the mirror catalog: one pin, no copy here.
  chart_pin    = one([for l in split("\n", file("${path.module}/../spiegel/images.txt")) : trimspace(l) if startswith(trimspace(l), "ghcr.io/argoproj/argo-helm/argo-cd:")])
  chart_source = regex("^([^@]+):[^:/@]+@(sha256:[0-9a-f]{64})$", local.chart_pin)
  argocd_image = { repository = "${local.registry}/quay.io/argoproj/argocd@sha256", tag = trimprefix(local.pins.argocd.digest, "sha256:") }
  redis_image  = { repository = "${local.registry}/docker.io/library/redis@sha256", tag = trimprefix(local.pins.redis.digest, "sha256:") }

  # The same bootstrap labels as the EKS add-on pods (infra/cell/eks.tf).
  labels = {
    "fabrik.example.org/factory" = local.spec.factory
    "fabrik.example.org/stream"  = "plattform"
    "fabrik.example.org/task"    = "t-1031-cell-bootstrap"
    "fabrik.example.org/agent"   = "bootstrap"
  }
  # Every base pod that is not a DaemonSet runs on the managed node group system-ondemand, whose label EKS writes, and so
  # never on a node of a Stream (docs/SPEC.md 4.1, "Placement of the base").
  basis        = { "eks.amazonaws.com/nodegroup" = "system-ondemand" }
  pod_security = { runAsNonRoot = true, runAsUser = 999, runAsGroup = 999, fsGroup = 999, seccompProfile = { type = "RuntimeDefault" } }
  # shortcut: CPU requests (proposal) sized for a small ARM system node, because the Redis pin is ARM64 only; raise them
  # with the first measurement on a probe.
  large = { requests = { cpu = "50m", memory = "128Mi" }, limits = { cpu = "500m", memory = "512Mi" } }
  # The application controller caches every object of the host and of each vCluster; 512Mi got it OOM-killed with one.
  steuerung = { requests = { cpu = "50m", memory = "384Mi" }, limits = { cpu = "500m", memory = "1536Mi" } }
  small     = { requests = { cpu = "20m", memory = "64Mi" }, limits = { cpu = "500m", memory = "256Mi" } }
  init      = { requests = { cpu = "10m", memory = "32Mi" }, limits = { cpu = "250m", memory = "128Mi" } }

  # Exactly the kinds the host chart and its Applications write; delete only where a rule names it, bind and escalate only on
  # roles, nothing on "*".
  rights = jsondecode(file("${path.module}/rechte.json"))
  # In a permanent installation the controller deletes only the workspace layer's kinds, which the layer prunes when a Stream
  # goes (rechte.json; rechte_test.py holds both lists). In an installation with an end the cascade of the Application host
  # deletes what it synced, so there each rule that may create may also delete; without it the teardown is refused.
  controller_rules = [for r in local.rights.clusterRules : merge(r, { verbs = distinct(concat(r.verbs, local.wegwerf && contains(r.verbs, "create") ? ["delete"] : [])) })]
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
      error_message = "The workspace must be this installation; the state key binds the add-ons to it."
    }
    precondition {
      condition     = try(floor(local.spec.zugang.tunnelPort) == local.spec.zugang.tunnelPort && local.spec.zugang.tunnelPort >= 1024 && local.spec.zugang.tunnelPort <= 65535, false)
      error_message = "The installation manifest must name spec.zugang.tunnelPort, the local port of infra/tunnel.sh, between 1024 and 65535."
    }
    postcondition {
      condition     = !self.vpc_config[0].endpoint_public_access
      error_message = "The add-on root expects the private-only endpoint behind infra/tunnel.sh."
    }
  }
}

locals {
  # infra/tunnel.sh forwards the installation's own local port to the private endpoint; the certificate names the EKS host.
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

# The Helm provider's registry client reads neither registry_config_path nor a credential helper; without a login it falls
# back to the machine's Docker login. Ephemeral, so the token is fetched at every plan and apply and never enters state or plan.
ephemeral "aws_ecr_authorization_token" "registry" {}

provider "helm" {
  # Helm saves this login in HELM_CONFIG_HOME, which the unit sets to its data directory (terragrunt.hcl).
  registries = [{
    url      = "oci://${split("/", local.ecr)[0]}"
    username = ephemeral.aws_ecr_authorization_token.registry.user_name
    password = ephemeral.aws_ecr_authorization_token.registry.password
  }]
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

# Argo CD and the External Secrets Operator never go with a plan of a permanent installation; the unit lifts this only for
# one with an end or a rebuild probe, whose add-ons go before the cluster.
resource "kubernetes_namespace_v1" "argocd" {
  metadata {
    name = "argocd"
    labels = merge(local.labels, {
      "pod-security.kubernetes.io/enforce"         = "restricted"
      "pod-security.kubernetes.io/enforce-version" = "v${local.spec.kubernetes.minor}"
    })
  }
  lifecycle {
    prevent_destroy = true
  }
}

# A namespace argocd that exists before this root's first apply is imported and the release adopts the rest. An empty
# installation has none to import: the import would read an object that is not there and fail the plan.
data "kubernetes_resources" "argocd_namespace" {
  api_version    = "v1"
  kind           = "Namespace"
  field_selector = "metadata.name=argocd"
}

import {
  for_each = local.standalone && length(coalesce(data.kubernetes_resources.argocd_namespace.objects, [])) == 1 ? toset(["argocd"]) : toset([])
  to       = kubernetes_namespace_v1.argocd
  id       = each.value
}

# Argo CD Core: application controller, repo server, ApplicationSet controller and Redis.
locals {
  # Pulled by digest from the installation's own mirror, at the catalog pin.
  chart = "oci://${local.registry}/${local.chart_source[0]}@${local.chart_source[1]}"
  # What a render may hold: pods only from the pinned mirror digests, no Service outside the cluster, only the kinds Argo CD
  # Core needs.
  argocd_images = ["${local.argocd_image.repository}:${local.argocd_image.tag}", "${local.redis_image.repository}:${local.redis_image.tag}"]
  argocd_kinds = concat(["ConfigMap", "CustomResourceDefinition", "Deployment", "Job", "NetworkPolicy", "Role", "RoleBinding", "Secret", "Service", "ServiceAccount", "StatefulSet"],
  local.standalone ? ["ClusterRole", "ClusterRoleBinding"] : [])
  # Line by line ([ \t], never \s across a line end): an image value, a top-level kind, a Service type reaching outside.
  bild   = "(?m)^[ \\t]*(?:-[ \\t]+)?image:[ \\t]*\"?([^\"\\s]+)\"?[ \\t]*$"
  art    = "(?m)^kind:[ \\t]*(\\S+)[ \\t]*$"
  aussen = "(?m)^[ \\t]*type:[ \\t]*\"?(LoadBalancer|NodePort)\"?[ \\t]*$"
  values = [jsonencode({
    server        = { enabled = false }
    dex           = { enabled = false }
    notifications = { enabled = false }
    # The controller writes outside argocd only what the Application host and its Applications sync.
    createClusterRoles = local.standalone
    global = {
      podLabels       = local.labels
      nodeSelector    = merge({ "kubernetes.io/os" = "linux", "kubernetes.io/arch" = "arm64" }, local.basis)
      securityContext = local.pod_security
      logging         = { format = "json" }
      # Keeps the Kubernetes client off the older x/net HTTP/2 transport (infra/argocd/README.md); Redis ignores it.
      env = [{ name = "DISABLE_HTTP2", value = "true" }]
      # After a sleep Argo CD must find room on the fresh system node to render NodePool shared again (docs/SPEC.md 7.1).
      priorityClassName = "system-cluster-critical"
    }
    configs = merge({
      cm = merge({
        "admin.enabled"    = "false"
        "kustomize.enable" = "false"
        # Applications render Helm charts pulled as OCI artifacts from the registry.
        "helm.enable"          = "true"
        "jsonnet.enable"       = "false"
        "resource.respectRBAC" = "strict"
        # (proposal) how often Argo CD compares each Application with its source.
        "timeout.reconciliation" = var.argocd_reconciliation_timeout
        # Every kind, written out because the chart drops empty values; RBAC and the project bound what Argo CD sees and writes.
        "resource.inclusions" = "- apiGroups: [\"*\"]\n  kinds: [\"*\"]\n"
      }, var.argocd_reconciliation_jitter != "" ? { "timeout.reconciliation.jitter" = var.argocd_reconciliation_jitter } : {})
      },
      # A sync that waits for a healthy wave ends after ten minutes (proposal): Argo CD deletes an Application only once its
      # operation is over, so without it the teardown's cascade waits forever behind one unhealthy object.
      { params = { "controller.sync.timeout.seconds" = "600" } },
      # Public CA of the installation's Forgejo certificate (read from CertificateRequest status in host.tf, never a Secret):
      # Argo CD's Helm release remains the single writer of argocd-tls-certs-cm (no second writer in infra/zentrale).
      local.forgejo_ca != null ? { tls = { certificates = { "forgejo.zentrale.svc.cluster.local" = "${local.forgejo_ca}\n" } } } : {}
    )
    controller = merge({
      image     = local.argocd_image
      resources = local.steuerung
      # Expose only the plain ClusterIP metrics Service (argocd-application-controller-metrics:8082); no ServiceMonitor or rules.
      metrics = { enabled = true, serviceMonitor = { enabled = false }, rules = { enabled = false } }
    }, local.standalone ? { clusterRoleRules = { enabled = true, rules = local.controller_rules } } : null)
    repoServer     = { image = local.argocd_image, resources = local.large, copyutil = { resources = local.init } }
    applicationSet = { image = local.argocd_image, resources = local.small }
    redis          = { image = local.redis_image, resources = local.small }
    # shortcut: the chart's redis-secret-init Job has no env field, so it runs without DISABLE_HTTP2; set it once the chart offers one.
    redisSecretInit = { image = local.argocd_image, resources = local.init, securityContext = local.pod_security }
    # Egress the repo server needs for OCI charts (ECR endpoints and S3 on 443), the declaration repository (the pods behind
    # the Service forgejo in zentrale, port 8444) and its Redis cache, and the secret-init Job for the API.
    extraObjects = [{
      apiVersion = "networking.k8s.io/v1"
      kind       = "NetworkPolicy"
      metadata   = { name = "argocd-egress", namespace = "argocd" }
      spec = {
        podSelector = { matchExpressions = [{ key = "app.kubernetes.io/name", operator = "In", values = ["argocd-repo-server", "argocd-redis-secret-init"] }] }
        policyTypes = ["Egress"]
        egress = [
          { ports = [{ protocol = "UDP", port = 53 }, { protocol = "TCP", port = 53 }, { protocol = "TCP", port = 443 }] },
          { to = [{ podSelector = { matchLabels = { "app.kubernetes.io/name" = "argocd-redis" } } }], ports = [{ protocol = "TCP", port = 6379 }] },
          {
            to = [{
              namespaceSelector = { matchLabels = { "kubernetes.io/metadata.name" = "zentrale" } }
              podSelector       = { matchLabels = { "app.kubernetes.io/name" = "forgejo" } }
            }]
            ports = [{ protocol = "TCP", port = 8444 }]
          },
        ]
      }
      }, {
      # The application controller's own egress: without it the first policy that selects the controller for egress would
      # leave it without DNS, the API, the repo server and Redis. For standalone workspace installations (docs/SPEC.md 4.2 Z9),
      # also allow TCP 8443 to vCluster control-plane pods in Stream namespaces (<labelPrefix>/stream) after Service DNAT.
      apiVersion = "networking.k8s.io/v1"
      kind       = "NetworkPolicy"
      metadata   = { name = "argocd-application-controller-egress", namespace = "argocd" }
      spec = {
        podSelector = { matchLabels = { "app.kubernetes.io/name" = "argocd-application-controller" } }
        policyTypes = ["Egress"]
        egress = concat([
          { ports = [{ protocol = "UDP", port = 53 }, { protocol = "TCP", port = 53 }, { protocol = "TCP", port = 443 }] },
          { to = [{ podSelector = { matchLabels = { "app.kubernetes.io/name" = "argocd-repo-server" } } }], ports = [{ protocol = "TCP", port = 8081 }] },
          { to = [{ podSelector = { matchLabels = { "app.kubernetes.io/name" = "argocd-redis" } } }], ports = [{ protocol = "TCP", port = 6379 }] },
          ], local.standalone && try(local.spec.workspaces.labelPrefix, null) != null ? [{
            to = [{
              namespaceSelector = { matchExpressions = [{ key = "${local.spec.workspaces.labelPrefix}/stream", operator = "Exists" }] }
              podSelector = {
                matchLabels      = { app = "vcluster" }
                matchExpressions = [{ key = "vcluster.loft.sh/managed-by", operator = "DoesNotExist" }]
              }
            }]
            ports = [{ protocol = "TCP", port = 8443 }]
        }] : [])
      }
      }, {
      # Default-deny ingress for every pod in argocd (including argocd-applicationset-controller and redis-secret-init);
      # the explicit component ingress policies below open only the required internal and metrics ports.
      apiVersion = "networking.k8s.io/v1"
      kind       = "NetworkPolicy"
      metadata   = { name = "argocd-default-deny-ingress", namespace = "argocd" }
      spec = {
        podSelector = {}
        policyTypes = ["Ingress"]
      }
      }, {
      # Strict ingress for Argo CD controller metrics (TCP 8082): only otel-collector in observability may scrape it.
      apiVersion = "networking.k8s.io/v1"
      kind       = "NetworkPolicy"
      metadata   = { name = "argocd-application-controller-ingress", namespace = "argocd" }
      spec = {
        podSelector = { matchLabels = { "app.kubernetes.io/name" = "argocd-application-controller" } }
        policyTypes = ["Ingress"]
        ingress = [{
          from = [{
            namespaceSelector = { matchLabels = { "kubernetes.io/metadata.name" = "observability" } }
            podSelector       = { matchLabels = { "app.kubernetes.io/name" = "otel-collector" } }
          }]
          ports = [{ protocol = "TCP", port = 8082 }]
        }]
      }
      }, {
      # Strict ingress for the repo server (TCP 8081): only Argo CD's own application and ApplicationSet controllers.
      apiVersion = "networking.k8s.io/v1"
      kind       = "NetworkPolicy"
      metadata   = { name = "argocd-repo-server-ingress", namespace = "argocd" }
      spec = {
        podSelector = { matchLabels = { "app.kubernetes.io/name" = "argocd-repo-server" } }
        policyTypes = ["Ingress"]
        ingress = [{
          from = [
            { podSelector = { matchLabels = { "app.kubernetes.io/name" = "argocd-application-controller" } } },
            { podSelector = { matchLabels = { "app.kubernetes.io/name" = "argocd-applicationset-controller" } } },
          ]
          ports = [{ protocol = "TCP", port = 8081 }]
        }]
      }
      }, {
      # Strict ingress for Redis (TCP 6379): only Argo CD's own repo server and application controller.
      apiVersion = "networking.k8s.io/v1"
      kind       = "NetworkPolicy"
      metadata   = { name = "argocd-redis-ingress", namespace = "argocd" }
      spec = {
        podSelector = { matchLabels = { "app.kubernetes.io/name" = "argocd-redis" } }
        policyTypes = ["Ingress"]
        ingress = [{
          from = [
            { podSelector = { matchLabels = { "app.kubernetes.io/name" = "argocd-repo-server" } } },
            { podSelector = { matchLabels = { "app.kubernetes.io/name" = "argocd-application-controller" } } },
          ]
          ports = [{ protocol = "TCP", port = 6379 }]
        }]
      }
    }]
  })]
}

# The release's render, read at plan and held to what it may hold. experiments.manifest would also diff the live objects
# (`resources`, provider 3.1.0+) and never converge. No reference to any managed resource, so under OpenTofu >= 1.12
# (where ephemeral.aws_ecr_authorization_token.registry on provider "helm" no longer writes a pending plan change; OpenTofu #3897)
# it is read and its postconditions are enforced at plan time.
data "helm_template" "argocd" {
  name      = "argocd"
  namespace = "argocd"
  chart     = local.chart
  values    = local.values
  # Client-only with the cluster's version: the install dry run behind validate refuses the objects the release adopts
  # (helm_template has no take_ownership), and with serviceMonitor/rules off the chart reads no other capability than the version.
  validate     = false
  kube_version = data.aws_eks_cluster.cell.version

  lifecycle {
    postcondition {
      condition     = alltrue([for m in regexall(local.bild, self.manifest) : contains(local.argocd_images, m[0])])
      error_message = "Every Argo CD pod runs a pinned digest of infra/argocd/runtime.json from the installation's mirror."
    }
    postcondition {
      condition     = alltrue([for m in regexall(local.art, self.manifest) : contains(local.argocd_kinds, m[0])]) && length(regexall(local.aussen, self.manifest)) == 0
      error_message = "The Argo CD release renders only the kinds of Argo CD Core, and no LoadBalancer or NodePort Service."
    }
  }
}

# The Applications of the host chart load each chart of rechte.json ociCharts from the mirror at the catalog digest; a chart
# missing there would be a ComparisonError in Argo CD, so the plan stops first. make spiegel copies them.
data "aws_ecr_image" "chart" {
  for_each        = local.standalone ? toset(local.rights.ociCharts) : toset([])
  repository_name = "${local.ecr_pfad}spiegel/${each.key}"
  image_digest    = regex("@(sha256:[0-9a-f]{64})$", one([for l in local.catalog : l if startswith(l, "${each.key}:")]))[0]
}

resource "helm_release" "argocd" {
  name      = "argocd"
  namespace = kubernetes_namespace_v1.argocd.metadata[0].name
  chart     = local.chart
  values    = local.values
  # Adopts objects of the same kind and name that no Helm release owns yet; a no-op in an empty installation.
  take_ownership = true
  depends_on     = [helm_release.cilium]

  lifecycle {
    prevent_destroy = true
  }
}

# External Secrets Operator: the second release of this root, so it needs no repo-creds from Argo CD; the stores and
# ExternalSecrets of the host namespaces come with the host chart, Argo CD's own registry access from host.tf.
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
  # Requests are a proposal until the first measurement.
  eso_small = { requests = { cpu = "10m", memory = "32Mi" }, limits = { memory = "128Mi" } }
  eso_values = [jsonencode({
    global = {
      repository = "${local.registry}/${local.eso_image_pin[0]}@sha256"
      podLabels  = local.eso_labels
    }
    # With the base on the system nodes (docs/SPEC.md 4.1); the chart names the selector of each of its three pods apart.
    nodeSelector = local.basis
    image        = local.eso_image
    # After a sleep each of the three must find room on the fresh system node before NodePool shared returns
    # (docs/SPEC.md 7.1): the controller refreshes Argo CD's registry token, the webhook (failurePolicy Fail) admits the
    # host chart's secret stores, the cert controller keeps the webhook's certificate.
    webhook           = { image = local.eso_image, resources = local.eso_small, priorityClassName = "system-cluster-critical", nodeSelector = local.basis }
    certController    = { image = local.eso_image, resources = local.eso_small, priorityClassName = "system-cluster-critical", nodeSelector = local.basis }
    resources         = { requests = { cpu = "25m", memory = "64Mi" }, limits = { memory = "256Mi" } }
    priorityClassName = "system-cluster-critical"
    # A cluster-wide store could name any ServiceAccount and cross the per-namespace boundary. PushSecret is on only for the
    # takeover of running Secrets; the IAM role of a namespace may only create the named entries.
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
    # Token requests only for the ServiceAccounts a Role names (host chart external-secrets/namensraeume/, host.tf).
    rbac = { serviceAccountTokenCreate = false }
  })]
}

resource "kubernetes_namespace_v1" "external_secrets" {
  count = local.standalone ? 1 : 0
  metadata {
    name = "external-secrets"
    labels = merge(local.eso_labels, {
      "pod-security.kubernetes.io/enforce"         = "restricted"
      "pod-security.kubernetes.io/enforce-version" = "v${local.spec.kubernetes.minor}"
    })
  }
  lifecycle {
    prevent_destroy = true
  }
}

# A namespace external-secrets left behind by a partial or failed teardown (destroy = false in abbau_override.tf) is
# adopted back on the next apply; an empty installation has none to import.
data "kubernetes_resources" "external_secrets_namespace" {
  count          = local.standalone ? 1 : 0
  api_version    = "v1"
  kind           = "Namespace"
  field_selector = "metadata.name=external-secrets"
}

import {
  for_each = local.standalone ? (length(coalesce(data.kubernetes_resources.external_secrets_namespace[0].objects, [])) == 1 ? toset(["external-secrets"]) : toset([])) : toset([])
  to       = kubernetes_namespace_v1.external_secrets[0]
  id       = each.value
}

# The operator's render, like data.helm_template.argocd: read and postcondition-checked at plan (no managed-resource
# dependency; requires OpenTofu >= 1.12 alongside the ephemeral Helm registry token), client-only with the cluster's version,
# and held to the per-namespace boundary: the catalog's image only, no cluster-wide store, push or generator kind.
data "helm_template" "external_secrets" {
  count        = local.standalone ? 1 : 0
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
  count     = local.standalone ? 1 : 0
  name      = "external-secrets"
  namespace = kubernetes_namespace_v1.external_secrets[0].metadata[0].name
  chart     = local.eso_chart
  values    = local.eso_values

  depends_on = [helm_release.cilium]

  lifecycle {
    prevent_destroy = true
  }
}

# An External Secrets release left behind by a partial or failed teardown (destroy = false in abbau_override.tf) is
# adopted back on the next apply; checks its public ServiceAccount (never a Helm release Secret, so no Secret enters state).
data "kubernetes_resources" "external_secrets_release" {
  count          = local.standalone ? 1 : 0
  api_version    = "v1"
  kind           = "ServiceAccount"
  namespace      = "external-secrets"
  field_selector = "metadata.name=external-secrets"
  label_selector = "app.kubernetes.io/managed-by=Helm"
}

import {
  for_each = local.standalone ? (length([
    for o in coalesce(data.kubernetes_resources.external_secrets_release[0].objects, []) : o
    if try(o.metadata.annotations["meta.helm.sh/release-name"], "") == "external-secrets"
    && try(o.metadata.annotations["meta.helm.sh/release-namespace"], "") == "external-secrets"
  ]) == 1 ? toset(["external-secrets/external-secrets"]) : toset([])) : toset([])
  to = helm_release.external_secrets[0]
  id = each.value
}

# The cluster these add-ons live in. A rebuild keeps name and ARN but gets a new endpoint host; the record shows which
# cluster the state's objects belong to.
output "cluster" {
  value = { arn = data.aws_eks_cluster.cell.arn, endpoint = data.aws_eks_cluster.cell.endpoint }
}
