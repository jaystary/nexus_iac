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
  # Only a throw-away installation (root.hcl endet, infra/installationen/check.py ende_grund) gives a volume up with its claim.
  wegwerf = can(regex("^[0-9]{4}-[0-9]{2}-[0-9]{2}$", try(local.spec.lebensdauer, ""))) && local.standalone && try(local.konto.spec.kontoweiteInstallation, var.installation) != var.installation
  derived = {
    registry    = local.ecr
    serviceCidr = local.service
    # EKS gives the first address of the service network to kubernetes.default and the tenth to kube-dns.
    kubernetesApi   = cidrhost(local.service, 1)
    kubeDns         = cidrhost(local.service, 10)
    wegwerf         = local.wegwerf
    wurzelEintraege = local.wurzel_eintraege
  }
}

# The outputs of infra/cell, applied before this root.
data "terraform_remote_state" "cell" {
  count     = local.standalone ? 1 : 0
  backend   = "s3"
  workspace = var.installation
  config    = { bucket = local.konto.spec.stateBucket.name, key = "cell.tfstate", workspace_key_prefix = "installations", region = local.spec.region }
}

locals {
  has_core          = local.standalone && try(local.spec.core, null) != null
  kernel_ready      = local.has_core && try(local.spec.core.kernelReady, false)
  kernel_chart      = try(local.spec.core.kernelChart, null)
  kernel_image      = try(local.spec.core.kernelImage, null)
  kernel_chart_repo = "${local.ecr_pfad}spiegel/nexus-v2/charts/nexus-kernel"
  kernel_image_repo = "${local.ecr_pfad}spiegel/nexus-v2/kernel-node"
  kernel_pin_valid = !local.has_core ? true : (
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
  rds_host = local.kernel_ready ? (try(local.spec.datenbank.endpunkt, null) != null ? data.aws_db_instance.zentrale[0].address : try(local.datenbank_out.database.address, null)) : null
  rueck_core = local.has_core ? {
    observabilityCa   = local.observability_ca
    rdsCa             = file("${path.module}/../datenbank/rds-ca/${local.spec.region}-bundle.pem")
    s3Ca              = file("${path.module}/../datenbank/s3-ca/amazon-roots.pem")
    rdsHost           = local.rds_host
    kernBlobsBucket   = local.kernel_ready ? try(local.datenbank_out.kern_blobs.bucket, null) : null
    kernBlobsEndpoint = local.kernel_ready ? try(local.datenbank_out.kern_blobs.endpoint, null) : null
    kernBlobsRegion   = local.kernel_ready ? try(local.datenbank_out.kern_blobs.region, null) : null
  } : {}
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
      syncPolicy  = local.sync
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
      condition     = !local.kernel_ready || (local.kernel_pin_valid && try(data.aws_ecr_image.kernel_chart[0].image_digest == local.kernel_chart.digest, false) && try(data.aws_ecr_image.kernel_image[0].image_digest == local.kernel_image.digest, false))
      error_message = "spec.core.kernelReady is true, but spec.core.kernelChart.digest or spec.core.kernelImage.digest does not match ECR under spiegel/nexus-v2/{charts/nexus-kernel,kernel-node}."
    }
    precondition {
      condition     = !local.kernel_ready || (try(local.datenbank_out.kern_blobs.bucket, null) != null && local.rds_host != null)
      error_message = "spec.core.kernelReady is true, but infra/datenbank outputs (kern_blobs, database.address) are missing; apply infra/datenbank first."
    }
    precondition {
      condition     = !local.kernel_ready || (try(local.spec.core.signer.endpoint, null) != null && try(local.spec.core.signer.key, null) != null)
      error_message = "spec.core.kernelReady is true, but spec.core.signer (endpoint, key) is missing."
    }
  }

  depends_on = [helm_release.cilium, helm_release.project, helm_release.argocd_registry]
}
