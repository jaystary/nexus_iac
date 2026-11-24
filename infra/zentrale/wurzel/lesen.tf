# What the root reads from the running Cell on every plan and apply (spec 51 "Wurzel der Zentrale", E23.321): only public objects,
# never a Secret with a private key (E14.26). An object that does not exist yet reads as empty, and what depends on it waits.

provider "kubernetes" {
  host                   = local.api_host
  tls_server_name        = local.api_name
  cluster_ca_certificate = local.api_ca
  insecure               = false
  exec {
    api_version = "client.authentication.k8s.io/v1beta1"
    command     = "aws"
    args        = ["eks", "get-token", "--cluster-name", local.name, "--region", local.spec.region]
  }
}

# The running Keycloak, read for the public trust it mounts (below). The provider answers a list without objects with an empty tuple
# or with null; every read here counts both as none (x == null ? ...) and lets any other answer or a failed read fail the plan.
data "kubernetes_resources" "keycloak" {
  api_version    = "apps/v1"
  kind           = "Deployment"
  namespace      = "zentrale"
  field_selector = "metadata.name=keycloak"
  lifecycle {
    postcondition {
      condition     = !local.keycloak_bereit || (self.objects == null ? 0 : length(self.objects)) == 1
      error_message = "keycloakBereit is true or unset in the input, but zentrale has no Deployment keycloak; only the first pass of an empty Cell sets keycloakBereit: false."
    }
  }
}

locals {
  # Whether the root writes Keycloak is declared, never read from the Cell (E23.321): keycloakBereit of the input, true unless the
  # first pass of an empty Cell sets false before the wait keycloak-admin (E23.350, E23.351). A read that fails stops the plan; it
  # never turns into "not ready" and so never plans Keycloak's objects away. In a Cell without an end prevent_destroy on each of
  # them (terragrunt.hcl) stops a plan that would remove one.
  keycloak_bereit = lookup(local.eingabe, "keycloakBereit", true)
  # The public CA of a cert-manager Certificate is status.ca of the one CertificateRequest it owns at its current revision. Keycloak's
  # verifies the provider's TLS; the Factory API's is read only with the BFF in the input, and before its Certificate exists (a new
  # Cell before its directory runs) the BFF and the Event Log wait (spec 47 "Ausrollen in der Zentrale", E23.342).
  zertifikate = merge(
    local.keycloak_bereit ? { keycloak = { namespace = "zentrale", name = "keycloak-tls" } } : {},
    # The Certificate of the own Factory's API keeps its name from before the chart only with bestand (infra/cell-addons/
    # factory-host.json); the chart factory-host names every other one agent-api-<factory>-tls. Read under the old name alone,
    # the BFF and the Event Log of a new Cell waited for ever (Cell 04, 19.11.2026).
    contains(keys(local.eingabe), "managementPlaneImage") ? { agent_api = { namespace = "stellwerk", name = try(
      jsondecode(file("${path.module}/../../cell-addons/factory-host.json"))[local.name][local.spec.factory].bestand, false
    ) == true ? "agent-api-tls" : "agent-api-${local.spec.factory}-tls" } } : {},
  )
}

data "kubernetes_resources" "zertifikat" {
  for_each       = local.zertifikate
  api_version    = "cert-manager.io/v1"
  kind           = "Certificate"
  namespace      = each.value.namespace
  field_selector = "metadata.name=${each.value.name}"
}

locals {
  zertifikat_da = { for k, z in data.kubernetes_resources.zertifikat : k => (z.objects == null ? 0 : length(z.objects)) == 1 }
}

data "kubernetes_resources" "zertifikatsanfrage" {
  for_each    = { for k, z in local.zertifikate : k => z if local.zertifikat_da[k] }
  api_version = "cert-manager.io/v1"
  kind        = "CertificateRequest"
  namespace   = each.value.namespace
}

locals {
  # can() only sets aside requests of other owners (the CSI driver's have none) and requests not yet issued; a Certificate whose
  # current request has no CA leaves null, and the precondition at helm_release.zentrale stops the plan.
  ausgestellte_ca = { for k, anfragen in data.kubernetes_resources.zertifikatsanfrage : k => anfragen.objects == null ? null : one([
    for r in [for r in anfragen.objects : r if can(r.metadata.ownerReferences[0].uid) && can(r.metadata.annotations["cert-manager.io/certificate-revision"]) && can(r.status.ca)] :
    base64decode(r.status.ca)
    if r.metadata.ownerReferences[0].uid == data.kubernetes_resources.zertifikat[k].objects[0].metadata.uid &&
    r.metadata.annotations["cert-manager.io/certificate-revision"] == tostring(data.kubernetes_resources.zertifikat[k].objects[0].status.revision)
  ]) }
  keycloak_ca  = lookup(local.ausgestellte_ca, "keycloak", null)
  agent_api_ca = lookup(local.ausgestellte_ca, "agent_api", null)
}

# The Event Log writer (spec 51 E14.23) needs the public CA of the CNPG cluster: the reviewed public copy kontext-<factory>/
# postgres-public-ca, because the Secret postgres-ca also holds the CA's key. The copy comes with the second pass of the Cell's
# directory after the cluster (wait postgres-ca); before it the release gets no eventLog (E23.342).
# shortcut: the copy is renewed by hand when CNPG rotates its CA, replace it once the CA's owner publishes it in zentrale.
data "kubernetes_resources" "postgres_ca" {
  api_version    = "v1"
  kind           = "ConfigMap"
  namespace      = "kontext-${local.spec.factory}"
  field_selector = "metadata.name=postgres-public-ca"
}

locals {
  # A copy without ca.crt is not a CA: gelesen_vollstaendig stops the plan.
  postgres_ca = (data.kubernetes_resources.postgres_ca.objects == null ? 0 : length(data.kubernetes_resources.postgres_ca.objects)) == 0 ? null : lookup(data.kubernetes_resources.postgres_ca.objects[0].data, "ca.crt", "")
}

# The Temporal frontend trusts only the SPIRE bundle (spec 10 "Betrieb in der Zentrale der Cell 01"); read only for the server, so a
# new Cell's first run needs no SPIRE (E23.342).
data "kubernetes_resources" "spire_bundle" {
  count          = try(local.eingabe.temporal.server, false) == true ? 1 : 0
  api_version    = "v1"
  kind           = "ConfigMap"
  namespace      = "spire"
  field_selector = "metadata.name=spire-bundle"
}

# Forgejo, PostgreSQL and saat-upload move to the cell's data node (spec 10 "Forgejo und PostgreSQL auf dem Datenknoten"); without a
# Ready node of that pool they stay Pending after Recreate removed the running pods (10.11.2026: 21 minutes without Forgejo).
data "kubernetes_resources" "datenknoten" {
  count          = try(local.eingabe.datenknoten, false) ? 1 : 0
  api_version    = "v1"
  kind           = "Node"
  label_selector = "fabrik.example.org/node-pool=zentrale-daten"
}

# The pinned Keycloak provider (spec 51 E14.18): the JAR, its build info and the image result of the build round the input names,
# all from the account's build bucket; the chart checks the JAR's decoded SHA-256 against the pin (templates/_helpers.tpl).
locals {
  keycloak_provider_ort = local.keycloak_provider_source == null ? null : regex("^s3://([^/]+)/(.+)/result\\.json$", local.keycloak_provider_source.ergebnis)
  keycloak_provider_jar = "sfa-keycloak-delegation.jar"
}

data "aws_s3_object" "keycloak_provider" {
  for_each = local.keycloak_provider_ort == null ? {} : {
    ergebnis = "result.json", jar = local.keycloak_provider_jar, info = "keycloak-mapper-build-info.txt"
  }
  bucket        = local.keycloak_provider_ort[0]
  key           = "${local.keycloak_provider_ort[1]}/${each.value}"
  download_body = true
}

# The public trust the running Keycloak already mounts (spec 51 AK-51-75): each CA from the ConfigMap its volume names, bound to
# its hash by that name; the root keeps it in the release instead of inventing it.
locals {
  keycloak_pod = (data.kubernetes_resources.keycloak.objects == null ? 0 : length(data.kubernetes_resources.keycloak.objects)) == 1 ? data.kubernetes_resources.keycloak.objects[0].spec.template.spec : null
  keycloak_trust_quellen = local.keycloak_provider_source == null || local.keycloak_pod == null ? {} : merge(
    { for v in local.keycloak_pod.volumes : "keycloakIssuerTrust" => {
      name = v.configMap.name, schluessel = "issuer-ca.pem", praefix = "keycloak-issuer-ca-"
    } if v.name == "issuer-ca" },
    { for v in local.keycloak_pod.volumes : "keycloakRequesterTrust" => {
      name = one([for s in v.projected.sources : s.configMap.name if try(startswith(s.configMap.name, "keycloak-resolver-ca-"), false)]), schluessel = "ca.pem", praefix = "keycloak-resolver-ca-"
    } if v.name == "broker-resolver" },
  )
}

data "kubernetes_config_map_v1" "keycloak_trust" {
  for_each = local.keycloak_trust_quellen
  metadata {
    name      = each.value.name
    namespace = "zentrale"
  }
}

locals {
  keycloak_trust = { for k, q in local.keycloak_trust_quellen : k => {
    caPEM  = data.kubernetes_config_map_v1.keycloak_trust[k].data[q.schluessel]
    sha256 = sha256(data.kubernetes_config_map_v1.keycloak_trust[k].data[q.schluessel])
  } }
  # The provider fills body for a text object and body_base64 for a binary one; both as base64, a missing one fails the plan.
  keycloak_provider_inhalt = { for k, o in data.aws_s3_object.keycloak_provider : k => o.body_base64 != null ? o.body_base64 : base64encode(o.body) }
  keycloak_mapper = local.keycloak_provider_ort == null ? null : {
    jarBase64       = local.keycloak_provider_inhalt["jar"]
    sha256          = local.keycloak_provider_source.sha256
    sourceCommit    = local.keycloak_provider_source.commit
    buildInfoSHA256 = sha256(base64decode(local.keycloak_provider_inhalt["info"]))
    rootManaged     = true
  }
  # The result of a successful aarch64 image job at the pinned commit, and build info that names that commit and the JAR's digest.
  keycloak_provider_ready = local.keycloak_provider_source == null || try(
    startswith(local.keycloak_provider_source.ergebnis, "s3://${yamldecode(file("${path.module}/../../konten/${local.spec.account}.yaml")).spec.kontoweiteInstallation}-build-${local.spec.account}/results/") &&
    jsondecode(base64decode(local.keycloak_provider_inhalt["ergebnis"])).job == "image" &&
    jsondecode(base64decode(local.keycloak_provider_inhalt["ergebnis"])).architecture == "aarch64" &&
    jsondecode(base64decode(local.keycloak_provider_inhalt["ergebnis"])).exit_code == 0 &&
    jsondecode(base64decode(local.keycloak_provider_inhalt["ergebnis"])).commit == local.keycloak_provider_source.commit &&
    contains(split("\n", base64decode(local.keycloak_provider_inhalt["info"])), "commit=${local.keycloak_provider_source.commit}") &&
    length([for l in split("\n", base64decode(local.keycloak_provider_inhalt["info"])) : l
    if startswith(l, "${local.keycloak_provider_source.sha256}  ") && endswith(l, "/${local.keycloak_provider_jar}")]) == 1 &&
    alltrue([for k, q in local.keycloak_trust_quellen :
      q.name == "${q.praefix}${local.keycloak_trust[k].sha256}" && strcontains(local.keycloak_trust[k].caPEM, "-----BEGIN CERTIFICATE-----") &&
      !strcontains(local.keycloak_trust[k].caPEM, "PRIVATE KEY")
    ]) &&
    (!contains(keys(local.keycloak_trust_quellen), "keycloakRequesterTrust") || try(local.keycloak_pod.serviceAccountName, "") == "keycloak"),
  false)
  # A Certificate that exists has its CA; a ConfigMap that exists has its certificate; a Ready data node exists when declared.
  gelesen_vollstaendig = alltrue(concat(
    [for k in keys(data.kubernetes_resources.zertifikatsanfrage) : strcontains(coalesce(local.ausgestellte_ca[k], "-"), "BEGIN CERTIFICATE")],
    local.postgres_ca == null ? [] : [strcontains(local.postgres_ca, "BEGIN CERTIFICATE")],
    [for c in data.kubernetes_resources.spire_bundle : (c.objects == null ? 0 : length(c.objects)) == 1 ? strcontains(c.objects[0].data["bundle.crt"], "BEGIN CERTIFICATE") : false],
    [for n in data.kubernetes_resources.datenknoten : n.objects == null ? false : anytrue([for node in n.objects : anytrue([
      for c in node.status.conditions : c.type == "Ready" && c.status == "True"
    ])])],
  ))
}
