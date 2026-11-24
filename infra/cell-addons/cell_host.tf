# The Cell's host objects that belong to no Factory, rendered by Argo CD itself from the chart blaupause/cell-host (GitOps
# Bridge, spec 11 "Cell als Terragrunt-Unit"): this root hands the chart its values in the Application bootstrap, from the
# Cell input, the outputs of the roots before it and the public objects of the running Cell. For every Cell with a bootstrap
# (local.pilot) unless spec.cellHost is verzeichnis: Cell 01 keeps the committed directory blaupause/installations/<installation>/ and its
# bootstrap in main.tf.
locals {
  cell_host = local.pilot && try(local.spec.cellHost, "chart") == "chart"
  konto     = yamldecode(file("${path.module}/../konten/${local.spec.account}.yaml"))
  # A rebuild probe keeps its owner's trust domain and names its SPIRE root by its Factory and its own name; a permanent Cell
  # by its prefix (infra/installationen/namen.json spireWurzel, infra/spire/aws/main.tf locals scope).
  trust       = local.pilot ? local.spec.trustDomain : yamldecode(file("${path.module}/../installationen/${local.spec.wiederaufbauVon}.yaml")).spec.trustDomain
  spire_owner = local.pilot ? replace(jsondecode(file("${path.module}/../installationen/namen.json")).spireWurzel, "<praefix>", local.spec.namen.praefix) : "fabrik/${local.spec.factory}/${var.installation}"
  spire_scope = "${trimprefix(local.spire_owner, "fabrik/")}/${local.trust}"
  service     = try(local.spec.netz.serviceCidr, jsondecode(file("${path.module}/../installationen/installation.schema.json")).properties.spec.properties.netz.properties.serviceCidr.default)
  # The namespaces infra/external-secrets gives a role in this Cell; a namespace template renders only for those.
  eso_eingabe = "${path.module}/../external-secrets/eingabe/${var.installation}.yaml"
  eso_ns      = fileexists(local.eso_eingabe) ? try(keys(yamldecode(file(local.eso_eingabe)).namensraeume), null) : null
  # Spec 11 "Abbau einer Cell": the entries "<namespace>/<name>" whose Secrets Manager container an OpenTofu root declares
  # (infra/external-secrets containers and erzeugen, the Keycloak login of a Zentrale installed fresh). Their PushSecret keeps
  # deletionPolicy None, so the root that owns the container, and reads it at its destroy, removes it; one writer each.
  eso_doc          = try(yamldecode(file(local.eso_eingabe)), null)
  zentrale_eingabe = "${path.module}/../zentrale/eingabe/${var.installation}.yaml"
  wurzel_eintraege = sort(distinct(concat(
    flatten([for ns, names in try(local.eso_doc.namensraeume, {}) : [for n in names : "${ns}/${n}"]]),
    flatten([for ns, names in try(local.eso_doc.erzeugen, {}) : [for n, _ in names : "${ns}/${n}"]]),
    try(yamldecode(file(local.zentrale_eingabe)).uebernahme.zentrale, true) ? [] : ["zentrale/keycloak-bootstrap"],
  )))

  # The values of the Cell (values.schema.json of the chart): every property of cell there that is named like a field of the
  # Cell manifest or an output of infra/spire/aws comes from there as it is, so a new one needs no line here; the others
  # follow from the inputs by the naming rule spec 11 gives them, and win.
  cell_schema = keys(jsondecode(file("${path.module}/../../blaupause/cell-host/values.schema.json")).properties.cell.properties)
  cell_values = merge(
    { for k, v in local.spec : k => v if contains(local.cell_schema, k) },
    { for k, v in merge({}, one(data.terraform_remote_state.spire_aws[*].outputs)) : k => v if contains(local.cell_schema, k) },
    {
      name    = var.installation
      konto   = local.spec.account
      region  = local.spec.region
      typ     = local.spec.typ
      factory = local.spec.factory
      # Only a throw-away Cell (root.hcl endet, infra/installationen/check.py ende_grund) gives a volume up with its claim.
      wegwerf       = can(regex("^[0-9]{4}-[0-9]{2}-[0-9]{2}$", try(local.spec.lebensdauer, ""))) && local.pilot && try(local.konto.spec.kontoweiteInstallation, var.installation) != var.installation
      factoryKnoten = try(local.spec.factoryKnoten, 0)
      registry      = local.ecr
      secretPraefix = "fabrik/${local.spec.factory}/${var.installation}"
      vpcCidr       = local.spec.netz.cidr
      serviceCidr   = local.service
      # EKS gives the first address of the service network to kubernetes.default and the tenth to kube-dns.
      kubernetesApi   = cidrhost(local.service, 1)
      kubeDns         = cidrhost(local.service, 10)
      trustDomain     = local.trust
      spireScope      = local.spire_scope
      spireGeneration = uuidv5("dns", "${local.trust}:${trimprefix(local.spire_owner, "fabrik/")}/t-1101-spire:root-v1")
      # Without it the chart lays SPIRE out for a seeder; infra/spire/aws resolves default and owner (spec 51 Grundsatz 6).
      spireSchluessel = try(one(data.terraform_remote_state.spire_aws[*].outputs).spire_server.schluessel, try(local.spec.spireSchluessel, "disk"))
    },
    anytrue([for f in module.fabriken.namen : local.factory_host[f].bestand]) ? { bestand = local.spec.factory } : {},
    try(local.spec.grundlageVorForgejo, false) ? { grundlageVorForgejo = true } : {},
    local.eso_ns == null ? {} : { esoNamensraeume = sort(local.eso_ns) },
    # The workshop runners (Spec 60) only in a Cell with their input; Argo CD fails to compare their Application without it.
    { werkstattRunner = fileexists("${path.module}/../werkstatt-runner/eingabe/${var.installation}.yaml") },
    { wurzelEintraege = local.wurzel_eintraege },
  )
}

# The outputs of the roots before this one (their states, as data.terraform_remote_state.memory in main.tf).
data "terraform_remote_state" "cell" {
  count     = local.cell_host ? 1 : 0
  backend   = "s3"
  workspace = var.installation
  config    = { bucket = local.konto.spec.stateBucket.name, key = "cell.tfstate", workspace_key_prefix = "installations", region = local.spec.region }
}

data "terraform_remote_state" "spire_aws" {
  count     = local.cell_host ? 1 : 0
  backend   = "s3"
  workspace = var.installation
  config    = { bucket = local.konto.spec.stateBucket.name, key = "spire-aws.tfstate", workspace_key_prefix = "installations", region = local.spec.region }
}

# What only the running Cell has, read from public objects, never a Secret: the JWT bundle SPIRE publishes, the CAs in the
# status of cert-manager's CertificateRequests, and the service subjects the roots after the Zentrale publish into the
# Cell's ConfigMap kube-system/fabrik-cell. An object that is not there yet leaves its file out until the next apply.
data "kubernetes_resources" "spire_bundle" {
  count          = local.cell_host ? 1 : 0
  api_version    = "v1"
  kind           = "ConfigMap"
  namespace      = "spire"
  field_selector = "metadata.name=spire-jwt-bundle"
}

data "kubernetes_resources" "fabrik_cell" {
  count          = local.cell_host ? 1 : 0
  api_version    = "v1"
  kind           = "ConfigMap"
  namespace      = "kube-system"
  field_selector = "metadata.name=fabrik-cell"
}

locals {
  # Certificate: the public certificate (field) of the request of that Certificate's current revision. Issuer: the CA every
  # request names that this Issuer signed (infra/observability/runtime.md).
  zertifikate = { for k, v in {
    knotenCa        = { namespace = "observability-knoten", art = "certificate", name = "knoten-ca", feld = "certificate" }
    keycloakCa      = { namespace = "zentrale", art = "certificate", name = "keycloak-tls", feld = "ca" }
    observabilityCa = { namespace = "observability", art = "issuer", name = "observability-ca", feld = "ca" }
    # The Factory's own self-signed CA, whose certificate is the CA: no value of this chart, main.tf hands it to factory-host.
    hookdClientCa = { namespace = "fab-${local.spec.factory}", art = "certificate", name = "hookd-client-ca", feld = "certificate" }
  } : k => v if local.cell_host }
}

data "kubernetes_resources" "zertifikat" {
  for_each       = { for k, v in local.zertifikate : k => v if v.art == "certificate" }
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
  zertifikat = { for k, v in local.zertifikate : k => try(one(data.kubernetes_resources.zertifikat[k].objects), null) if v.art == "certificate" }
  # one() refuses two different certificates for one key, as the former read-back did.
  ca = { for k, v in local.zertifikate : k => one(distinct([for r in try(concat(data.kubernetes_resources.anfragen[k].objects), []) : trimspace(base64decode(r.status[v.feld]))
    if try(r.status[v.feld], null) != null && (v.art == "issuer" ? try(r.spec.issuerRef.name, "") == v.name : (
      try(local.zertifikat[k].metadata.uid, null) != null && anytrue([for o in try(r.metadata.ownerReferences, []) : o.uid == local.zertifikat[k].metadata.uid])
  && try(r.metadata.annotations["cert-manager.io/certificate-revision"], "") == tostring(try(local.zertifikat[k].status.revision, ""))))])) }

  installation_out = one(data.terraform_remote_state.cell[*].outputs)
  spire_out        = try(one(data.terraform_remote_state.spire_aws[*].outputs).runtime_config, null)
  receipt          = try(one(data.kubernetes_resources.fabrik_cell[0].objects).data, {})
  # Each value of the chart's .Values.rueck: the id part of an ARN the Cell's names give (regex refuses another account,
  # region or SPIRE scope), or the public value as published; null while it does not exist yet.
  kms = "^arn:aws:kms:${local.spec.region}:${local.spec.account}:key/([0-9a-f-]{36})$"
  sm  = "^arn:aws:secretsmanager:${local.spec.region}:${local.spec.account}:secret:fabrik/${local.spire_scope}/root-%s-([A-Za-z0-9]{6})$"
  rueck_roh = local.cell_host ? merge({
    ebsSchluessel              = regex(local.kms, local.installation_out.ebs_key_arn)[0]
    efsDateisystem             = try(local.installation_out.efs_file_system_id, null)
    karpenterSicherheitsgruppe = local.installation_out.cluster.security_group_id
    karpenterSubnetz           = local.installation_out.karpenter_subnet_id
    evidenzSchluessel          = try(local.installation_out.evidence.public_key_pem, null)
    # A Cell whose SPIRE keeps its keys itself (spireSchluessel disk) has no seeded root: the three are null there.
    spireWurzelZertifikatSuffix = try(regex(format(local.sm, "cert"), local.spire_out.ROOT_CERT_ARN)[0], null)
    spireWurzelSchluesselSuffix = try(regex(format(local.sm, "key"), local.spire_out.ROOT_KEY_ARN)[0], null)
    spireWurzelKmsSchluessel    = try(regex(local.kms, local.spire_out.ROOT_KMS_ARN)[0], null)
    spiffeBundle                = try(trimspace(one(data.kubernetes_resources.spire_bundle[0].objects).data["bundle.json"]), null)
    }, { for k, v in local.ca : k => v if k != "hookdClientCa" },
    { for k in ["API", "Broker", "Context", "Gate", "Hold", "Hookd", "Lease", "Registrar", "Revision"] : "native${k}ServiceSubject" => lookup(local.receipt, "native${k}ServiceSubject", null) },
  ) : {}
  # A key the chart takes optionally is left out while it has no value; every other missing key is the marker the chart's
  # template host.yaml leaves its file out for, until a later apply has the value (the former render waited the same way).
  rueck_optional = concat(["keycloakCa"], [for k in ["API", "Broker", "Context", "Gate", "Hold", "Hookd", "Lease", "Registrar", "Revision"] : "native${k}ServiceSubject"])
  rueck          = { for k, v in local.rueck_roh : k => coalesce(v, "<<rueck:${k}>>") if v != null || !contains(local.rueck_optional, k) }
}

# What the inputs of the Factory API take from the Cell's other inputs (former api() of tools/cell_host/render.py): the names
# of its objects in the shared namespace, the leaf groups of the Cell's Factory in the realm, and the Streams whose work graph
# it reads with an account of its own (the Cell's input of infra/forgejo-bau and infra/digest).
locals {
  f     = local.spec.factory
  own   = { for n in ["agent-api-eingabe", "agent-api-forgejo", "agent-api"] : n => local.f == "pilot" ? n : "${n}-${local.f}" }
  realm = try(yamldecode(file("${path.module}/../zentrale/eingabe/${var.installation}.yaml")).keycloak, {})
  rolle = try(local.realm.rollen, {})
  decl  = try(local.realm.factories[local.f], null)
  gruppen = local.decl == null ? [] : sort(concat(
    [for r in try(local.rolle.factory, []) : "/fabrik/${local.f}/${r}"],
    flatten([for s in try(local.decl.streams, []) : [for r in try(local.rolle.stream, []) : "/fabrik/${local.f}/stream/${s}/${r}"]]),
    [for g in try(local.decl.gruppen, []) : "/fabrik/${local.f}/gruppe/${g}"],
  ))
  api_eingaben = { for rel in ["digest/eingabe.json", "digest/eingabe/${var.installation}.json", "forgejo-bau/eingabe.json", "forgejo-bau/eingabe/${var.installation}.json"] :
  rel => jsondecode(file("${path.module}/../${rel}")) if fileexists("${path.module}/../${rel}") }
  eigene = { for rel, d in local.api_eingaben : rel => d if try(d.installation, "") == var.installation }
  graph_quellen = flatten([for rel, d in local.eigene : [for konto, e in try(d.konten, {}) : {
    stream = trimprefix(konto, "agent-api-leser-"), repository = e.repository, konto = konto, eingabe = "infra/${rel}",
    name   = local.f == "pilot" ? "agent-api-forgejo-${trimprefix(konto, "agent-api-leser-")}" : "agent-api-forgejo-${trimprefix(konto, "agent-api-leser-")}-${local.f}", ablage = e.ablage.name
  } if startswith(konto, "agent-api-leser-") && can(e.repository)]])
  kontext_repository = [for rel, d in local.eigene : d.forgejo.repository_id if can(d.forgejo.repository_id)]

  cell_host_values = merge({
    installation = local.cell_values
    rueck        = local.rueck
    agentApi     = { eingabe = local.own["agent-api-eingabe"], forgejo = local.own["agent-api-forgejo"], app = local.own["agent-api"] }
    # The reader takes no empty list (cmd/agent-api/mitglieder.schema.json): without a group its file is left out.
    gruppen      = length(local.gruppen) > 0 ? local.gruppen : ["<<eingabe:zentrale/eingabe/${var.installation}.yaml declares no group of the Factory ${local.f}>>"]
    graphQuellen = local.graph_quellen
    # The ApplicationSet factory-host (main.tf): bootstrap syncs it, so its cascade takes every Factory Application down
    # before the releases of Argo CD and ESO go.
    factoryHost = one([for o in local.bootstrap : o if o.kind == "ApplicationSet"])
  }, length(local.kontext_repository) > 0 ? { kontextRepositoryId = one(local.kontext_repository) } : {})
}

# The root Application of a cellHost-chart Cell: its own resource, so a destroy of this root removes it first (depends_on the
# Argo CD release) and its finalizer has Argo CD delete every object it synced while the operators still run (spec 11,
# "Abbau einer Cell"). The chart from the Cell's Forgejo, plus the shared sources the former directory linked to
# (blaupause/cell-host/verweise.yaml): the CRDs, the Factory manifest and two files of infra/basis.
# A Helm release of a one-template chart, not kubernetes_manifest: that provider cannot plan an Application with sources of
# different kinds once it exists (tuple against list), so neither a second apply nor a destroy would pass.
resource "helm_release" "bootstrap" {
  # The Application needs Argo CD's CRDs, which the release brings: an empty Cell gets it from the next apply.
  count     = local.cell_host && local.argocd_crds_bereit ? 1 : 0
  name      = "bootstrap"
  namespace = kubernetes_namespace_v1.argocd.metadata[0].name
  chart     = "${path.module}/bootstrap"
  values = [yamlencode({ application = {
    apiVersion = "argoproj.io/v1alpha1"
    kind       = "Application"
    metadata = {
      name       = "bootstrap"
      namespace  = "argocd"
      labels     = local.labels
      finalizers = ["resources-finalizer.argocd.argoproj.io"]
    }
    spec = {
      project = "default"
      sources = [
        { repoURL = local.repo_url, targetRevision = local.revision, path = "blaupause/cell-host", helm = { releaseName = "cell-host", values = yamlencode(local.cell_host_values) } },
        { repoURL = local.repo_url, targetRevision = local.revision, path = "blaupause/crds", directory = { include = "*.yaml" } },
        { repoURL = local.repo_url, targetRevision = local.revision, path = "blaupause/factories", directory = { include = "${local.spec.factory}.yaml" } },
        { repoURL = local.repo_url, targetRevision = local.revision, path = "infra/basis", directory = { include = "{bau-dns.yaml,images-aus-ecr.yaml}" } },
      ]
      destination = { server = local.in_cluster }
      syncPolicy  = local.sync
    }
  } })]

  # Argo CD deletes the synced objects before the finalizer goes; the uninstall waits for that up to this long: ten minutes
  # for a running sync to time out (controller.sync.timeout.seconds in main.tf), the rest for the cascade.
  wait    = true
  timeout = 1800

  depends_on = [helm_release.argocd, helm_release.external_secrets]
}

# The Cell values of the chart blaupause/factory-host (its values.schema.json, cell) for a cellHost-chart Cell: main.tf passes
# them in each element of the ApplicationSet factory-host instead of the committed file zellen/<installation>.yaml.
variable "postgres_ca_pem" {
  type        = string
  default     = ""
  description = "Public CA of the Zentrale's PostgreSQL (key ca.crt of Secret zentrale/postgres-ca), read fresh by the unit for a cellHost-chart Cell; empty until the Zentrale has it."
  validation {
    condition     = var.postgres_ca_pem == "" || can(regex("^-----BEGIN CERTIFICATE-----\n[A-Za-z0-9+/=\n]+-----END CERTIFICATE-----\n?$", var.postgres_ca_pem))
    error_message = "postgres_ca_pem is exactly one PEM certificate or empty."
  }
}

# The addresses the Factory's NetworkPolicies admit by ipBlock (so a ClusterIP, no DNS name).
data "kubernetes_resources" "zentrale_dienste" {
  count       = local.cell_host ? 1 : 0
  api_version = "v1"
  kind        = "Service"
  namespace   = "zentrale"
}

locals {
  dienste = { for s in try(concat(one(data.kubernetes_resources.zentrale_dienste[*].objects)), []) : s.metadata.name => s.spec.clusterIP if can(s.spec.clusterIP) }
  # openshellCa, the CA of the Factory's gateway, joined keycloakCa only from the tenant, which no read from the host reaches.
  # The test root's key goes only to a Cell that declares a Twin (AK-27-124: without one no input names it).
  host_cell = local.cell_host ? merge({
    name                = var.installation
    wegwerf             = local.cell_values.wegwerf
    wurzelEintraege     = local.wurzel_eintraege
    konto               = local.spec.account
    region              = local.spec.region
    secretPraefix       = local.cell_values.secretPraefix
    trustDomain         = local.trust
    netzCIDR            = local.spec.netz.cidr
    evidenzSchluesselId = regex(local.kms, local.installation_out.evidence.key_arn)[0]
    adressen = {
      kubernetesApi = local.cell_values.kubernetesApi
      kubeDns       = local.cell_values.kubeDns
      postgresRw    = lookup(local.dienste, "postgres-rw", null)
      agentcore     = try(data.terraform_remote_state.memory[0].outputs.memory[local.spec.factory].endpoint_ip, null)
      keycloak      = lookup(local.dienste, "keycloak", null)
      forgejo       = lookup(local.dienste, "forgejo", null)
    }
    postgresCa        = { pem = var.postgres_ca_pem == "" ? null : "${trimspace(var.postgres_ca_pem)}\n" }
    hostApi           = { server = local.installation_out.cluster.endpoint, ca = "${trimspace(local.installation_out.cluster.certificate_authority)}\n" }
    keycloakCa        = local.ca.keycloakCa == null ? null : "${local.ca.keycloakCa}\n"
    evidenzSchluessel = try("${trimspace(local.installation_out.evidence.public_key_pem)}\n", null)
    spiffeBundle      = local.rueck_roh.spiffeBundle
    graphStreams      = [for q in local.graph_quellen : q.stream]
    }, { for k, v in { pruefwurzelSchluesselId = try(regex(local.kms, local.installation_out.pruefwurzel.arn)[0], null) } : k => v if length(try(local.spec.twins, [])) > 0 }
  ) : null
  # A Factory gets its Application once every value is there; until then the next apply adds it (the former render waited).
  host_cell_fertig = local.cell_host ? !anytrue([for v in flatten([values(local.host_cell), values(local.host_cell.adressen), values(local.host_cell.postgresCa)]) : v == null]) : false
}
